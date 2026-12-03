"""
Download rainfall for a model area from Open-Meteo: the network half.

core/openmeteo.py builds the request and turns the answer into a series; this module
fetches it through QGIS's network stack, so proxy and SSL settings in QGIS apply. The
panel and the `downloadrainfall` algorithm both call download(), so they cannot
disagree. Safe on a worker thread.
"""

import json
import time

from qgis.core import (QgsBlockingNetworkRequest, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsCoordinateTransformContext)
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

from ..core import openmeteo as OM
from ..qt_compat import enum_value


def fetch_json(url):
    """GET a JSON document. Open-Meteo explains a refusal in the body, so it is kept."""
    request = QNetworkRequest(QUrl(url))
    request.setRawHeader(b"User-Agent", b"LISFLOOD-FP plugin for QGIS")
    blocking = QgsBlockingNetworkRequest()
    error = blocking.get(request, True)
    content = bytes(blocking.reply().content())
    body = None
    try:
        body = json.loads(content.decode("utf-8")) if content else None
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("error"):
        raise OM.OpenMeteoError("Open-Meteo refused the request: %s" % body.get("reason"))
    no_error = enum_value(QgsBlockingNetworkRequest, "ErrorCode.NoError", "NoError")
    if error != no_error or body is None:
        raise OM.OpenMeteoError("Could not reach Open-Meteo: %s"
                                % (blocking.errorMessage() or "no answer"))
    return body


def area_bounds(extent, crs, context=None):
    """(west, south, east, north) in degrees of an extent in `crs`."""
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    if crs is None or not crs.isValid():
        raise OM.OpenMeteoError("The area has no coordinate reference system, so it "
                                "cannot be placed on the globe.")
    transform = QgsCoordinateTransform(crs, wgs84, context or QgsCoordinateTransformContext())
    box = transform.transformBoundingBox(extent)
    return box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()


def download(extent, crs, model=OM.MODEL_IDS[0], start=None, hours=48, context=None):
    """Area-weighted rainfall for `hours` hours from `start` (UTC seconds; None = now).

    Returns a dict: times and rates (the stepped series, s and mm/hr), values (mm in
    each hour), start (seconds, on the hour), cells, total, peak, notes.
    """
    west, south, east, north = area_bounds(extent, crs, context)
    points = OM.sample_points(west, south, east, north)
    start = OM.hour_floor(time.time() if start is None else start)
    body = fetch_json(OM.request_url(points, model, start, int(hours)))
    values, cells, notes = OM.area_mean(body, start, int(hours))
    times, rates = OM.stepped_series(values)
    total, peak, peak_hour = OM.summary(values)
    return {"times": times, "rates": rates, "values": values, "start": start,
            "hours": len(values), "cells": cells, "points": len(points),
            "total": total, "peak": peak, "peak_hour": peak_hour, "notes": notes,
            "model": model, "centre": (0.5 * (south + north), 0.5 * (west + east))}


def describe(result):
    """One line for logs and the panel."""
    return ("%s from %s: %d h, %.1f mm in total, peak %.1f mm/hr (hour %d), averaged "
            "over %d model cell(s)."
            % (OM.LABELS.get(result["model"], result["model"]), OM.iso_hour(result["start"]),
               result["hours"], result["total"], result["peak"], result["peak_hour"],
               result["cells"]))
