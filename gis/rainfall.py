"""
Download past rainfall for a model area: the network half.

core/reanalysis.py builds the requests and turns the answers into a series; this
module fetches them through QGIS's network stack, so proxy and SSL settings in QGIS
apply. The panel and the `downloadrainfall` algorithm both call download(), so they
cannot disagree. Safe on a worker thread.
"""

import json
import os
import time

from qgis.core import (QgsBlockingNetworkRequest, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsCoordinateTransformContext)
from qgis.PyQt.QtCore import QByteArray, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

from ..core import reanalysis as RA
from ..qt_compat import enum_value
from . import settings

KEY_SETTING = "cdsKey"
WAIT = 900.0                # s to wait for Copernicus before giving up
POLL = (1.0, 10.0)          # s between looks at a job: first, and at most


def cds_key():
    """The user's Copernicus key: saved in the plugin, or where its own client looks."""
    key = settings.get(KEY_SETTING) or os.environ.get("CDSAPI_KEY")
    if key:
        return str(key).strip()
    path = os.environ.get("CDSAPI_RC") or os.path.expanduser("~/.cdsapirc")
    try:
        with open(path) as fh:
            return RA.parse_cdsapirc(fh.read())
    except (OSError, UnicodeDecodeError):
        return None


def set_cds_key(key):
    settings.set_(KEY_SETTING, (key or "").strip())


def _request(url, body=None, key=None):
    """GET, or POST JSON. Returns (HTTP status or None, bytes, error message)."""
    request = QNetworkRequest(QUrl(url))
    request.setRawHeader(b"User-Agent", b"LISFLOOD-FP plugin for QGIS")
    if key:
        request.setRawHeader(b"PRIVATE-TOKEN", key.encode("ascii", "ignore"))
    blocking = QgsBlockingNetworkRequest()
    if body is None:
        blocking.get(request, True)
    else:
        request.setRawHeader(b"Content-Type", b"application/json")
        blocking.post(request, QByteArray(body.encode("utf-8")))
    reply = blocking.reply()
    status = reply.attribute(enum_value(
        QNetworkRequest, "Attribute.HttpStatusCodeAttribute", "HttpStatusCodeAttribute"))
    return status, bytes(reply.content()), blocking.errorMessage()


def _json(content):
    try:
        return json.loads(content.decode("utf-8")) if content else None
    except ValueError:
        return None


def _open_meteo(box, start, hours):
    status, content, error = _request(
        RA.open_meteo_url(RA.sample_points(*box), start, hours))
    body = _json(content)
    # Open-Meteo explains a refusal in the body
    if body is None or (status and status >= 400 and not isinstance(body, dict)):
        raise RA.RainfallError("Could not reach Open-Meteo: %s" % (error or "no answer"))
    return RA.open_meteo_cells(body)


def _cds_json(url, key, body=None):
    status, content, error = _request(url, body, key)
    answer = _json(content)
    if status is None:
        raise RA.RainfallError("Could not reach Copernicus: %s" % (error or "no answer"))
    if status >= 400 or not isinstance(answer, dict):
        raise RA.RainfallError(RA.cds_problem(status, answer))
    return answer


def _pause(seconds, cancelled):
    until = time.time() + seconds
    while time.time() < until:
        if cancelled is not None and cancelled():
            raise RA.RainfallError("Cancelled.")
        time.sleep(0.1)


def _copernicus(box, start, hours, key, cancelled=None, say=None):
    """One job per ERA5-Land cell: submit them all, then collect each as it finishes."""
    key = key or cds_key()
    if not key:
        raise RA.RainfallError(
            "ERA5-Land needs a Copernicus key. It is free: register, then copy the key "
            "from %s. Save it on the panel's Model tab. Or choose ERA5, which needs no "
            "key." % RA.CDS_KEY_PAGE)
    weights = RA.land_cells(*box)
    jobs = {}
    for cell in weights:
        answer = _cds_json("%s/processes/%s/execution" % (RA.CDS_URL, RA.CDS_DATASET), key,
                           RA.cds_request(cell, start, hours))
        jobs[cell] = answer["jobID"]
    if say is not None:
        say("Copernicus has %d job(s). They usually take under a minute." % len(jobs))

    done, pause, give_up = [], POLL[0], time.time() + WAIT
    while jobs:
        for cell, job in list(jobs.items()):
            url = "%s/jobs/%s" % (RA.CDS_URL, job)
            state = _cds_json(url, key).get("status")
            if state in ("accepted", "running"):
                continue
            if state != "successful":
                raise RA.RainfallError("Copernicus could not finish the request (%s). See "
                                       "https://cds.climate.copernicus.eu/requests" % state)
            href = _cds_json(url + "/results", key)["asset"]["value"]["href"]
            status, content, error = _request(href)
            if not content or (status and status >= 400):
                raise RA.RainfallError("The rainfall could not be fetched from Copernicus: "
                                       "%s" % (error or "HTTP %s" % status))
            done.append((weights[cell], RA.read_cds(content)))
            del jobs[cell]
        if jobs:
            if time.time() > give_up:
                raise RA.RainfallError("Copernicus is busy: %d job(s) were still waiting "
                                       "after %d minutes. Try again later."
                                       % (len(jobs), WAIT // 60))
            _pause(pause, cancelled)
            pause = min(pause * 1.5, POLL[1])
    return done


def area_bounds(extent, crs, context=None):
    """(west, south, east, north) in degrees of an extent in `crs`."""
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    if crs is None or not crs.isValid():
        raise RA.RainfallError("The area has no coordinate reference system, so it "
                               "cannot be placed on the globe.")
    transform = QgsCoordinateTransform(crs, wgs84, context or QgsCoordinateTransformContext())
    box = transform.transformBoundingBox(extent)
    return box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()


def download(extent, crs, source, start, hours=48, context=None, key=None, cancelled=None,
             say=None):
    """Area-weighted rainfall for `hours` hours from `start` (UTC seconds).

    `key` is a Copernicus key, if not the saved one; only ERA5-Land uses it.
    Returns a dict: times and rates (the stepped series, s and mm/hr), values (mm in
    each hour), start (seconds, on the hour), cells, total, peak, notes.
    """
    start, hours = RA.hour_floor(start), int(hours)
    RA.check_period(source, start, hours)
    box = area_bounds(extent, crs, context)
    if source in RA.NEEDS_KEY:
        cells = _copernicus(box, start, hours, key, cancelled, say)
    else:
        cells = _open_meteo(box, start, hours)
    values, used, notes = RA.area_mean(cells, start, hours)
    times, rates = RA.stepped_series(values)
    total, peak, peak_hour = RA.summary(values)
    return {"times": times, "rates": rates, "values": values, "start": start,
            "hours": len(values), "cells": used, "total": total, "peak": peak,
            "peak_hour": peak_hour, "notes": notes, "source": source,
            "centre": (0.5 * (box[1] + box[3]), 0.5 * (box[0] + box[2]))}


def describe(result):
    """One line for logs and the panel."""
    return ("%s from %s: %d h, %.1f mm in total, peak %.1f mm/hr (hour %d), averaged "
            "over %d grid cell(s)."
            % (RA.LABELS[result["source"]], RA.iso_hour(result["start"]),
               result["hours"], result["total"], result["peak"], result["peak_hour"],
               result["cells"]))
