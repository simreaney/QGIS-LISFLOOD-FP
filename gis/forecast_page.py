"""
Export a rainfall emulator as a flood forecast web page: the GDAL half.

core/forecast.py describes the page and does the packing; this module reads the
emulator, predicts the depth maps the page needs, and puts them on the web map. Web
maps are in Web Mercator (EPSG:3857), so the model grid is reprojected there.
It is done once, on an index raster rather than the depths: every web pixel is
mapped to the model cell under it (nearest neighbour), and every depth map is then
gathered through that index. Each pixel keeps an exact model depth, and a grid
rotated against the web map (British National Grid is, by up to a few degrees)
still lands where it belongs.
"""

import math
import os
import time

import numpy as np
from osgeo import gdal, osr

from ..core import bc as BC
from ..core import emulator as E
from ..core import forecast as F
from ..core import gridio
from ..core.par import ParFile
from . import emulator_io as EIO
from .loader import DEPTH_CLASSES

DEFAULT_FOLDER = "forecast_page"


def _srs(crs_info):
    text = (crs_info or {}).get("authid") or (crs_info or {}).get("wkt")
    if not text:
        return None
    srs = osr.SpatialReference()
    if srs.SetFromUserInput(text) != 0:
        return None
    if hasattr(srs, "SetAxisMappingStrategy"):
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def _wgs84():
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    if hasattr(srs, "SetAxisMappingStrategy"):
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def web_grid(spec, srs, max_pixels=F.MAX_PIXELS):
    """The model cell under every pixel of a Web Mercator grid covering the model.

    Returns (index, mercator bounds (xmin, ymin, xmax, ymax)), where `index` is a
    (height, width) int32 array of flat model-cell indices (row-major, north row
    first), -1 off the model grid. Above `max_pixels` the web grid is made coarser,
    which samples the model cells rather than averaging them.
    """
    n = spec.ncols * spec.nrows
    if n >= 2 ** 31 - 1:
        raise F.ForecastError("The model grid is too large for a web page.")
    src = gdal.GetDriverByName("MEM").Create("", spec.ncols, spec.nrows, 1, gdal.GDT_Int32)
    src.SetGeoTransform(gridio.geotransform(spec))
    src.SetProjection(srs.ExportToWkt())
    band = src.GetRasterBand(1)
    band.WriteArray(np.arange(n, dtype=np.int32).reshape(spec.nrows, spec.ncols))
    band.SetNoDataValue(-1)

    def warp(res=None):
        options = dict(format="MEM", dstSRS="EPSG:3857", resampleAlg="near",
                       srcNodata=-1, dstNodata=-1, outputType=gdal.GDT_Int32)
        if res:
            options.update(xRes=res, yRes=res)
        out = gdal.Warp("", src, **options)
        if out is None:
            raise F.ForecastError("The model grid could not be reprojected to the web map: %s"
                                  % gdal.GetLastErrorMsg())
        return out

    out = warp()
    if out.RasterXSize * out.RasterYSize > max_pixels:
        gt = out.GetGeoTransform()
        out = warp(gt[1] * math.sqrt(out.RasterXSize * out.RasterYSize / float(max_pixels)))
    gt = out.GetGeoTransform()
    index = out.GetRasterBand(1).ReadAsArray()
    width, height = out.RasterXSize, out.RasterYSize
    bounds = (gt[0], gt[3] + height * gt[5], gt[0] + width * gt[1], gt[3])
    return index, bounds


def outline(spec, srs, per_side=24):
    """The model grid's edge in latitude and longitude, as [[lat, lon], ...]."""
    x0, y0 = spec.xll, spec.yll
    x1, y1 = x0 + spec.ncols * spec.cellsize, y0 + spec.nrows * spec.cellsize
    steps = np.linspace(0.0, 1.0, per_side, endpoint=False)
    pts = ([(x0 + s * (x1 - x0), y0) for s in steps] + [(x1, y0 + s * (y1 - y0)) for s in steps]
           + [(x1 - s * (x1 - x0), y1) for s in steps] + [(x0, y1 - s * (y1 - y0)) for s in steps])
    transform = osr.CoordinateTransformation(srs, _wgs84())
    out = []
    for x, y in pts:
        lon, lat = transform.TransformPoint(float(x), float(y))[:2]
        out.append([round(lat, 7), round(lon, 7)])
    return out


def training_storm(training):
    """The training storm's duration and shape, read from the heaviest run's deck.

    Falls back to a constant rate for the whole run, with a note, when the deck's
    rainfall file cannot be read.
    """
    sim_time = float(training.manifest.get("sim_time") or 0.0)
    runs = [r for r in training.runs if r.get("rain")]
    notes = []
    if runs:
        run = max(runs, key=lambda r: r["rain"])
        deck = os.path.join(training.folder, run["deck"])
        try:
            par = ParFile.parse(os.path.join(deck, "model.par"))
            sim_time = float(par.get("sim_time") or sim_time)
            series = BC.read_timeseries(os.path.join(deck, par.get("rainfall") or "rain.txt"))
            return F.storm_profile(BC.series_seconds(series), series.values, sim_time), notes
        except (OSError, IOError, BC.BCError, F.ForecastError, ValueError, TypeError) as exc:
            notes.append("Could not read the training rainfall (%s), so it is taken to be "
                         "a constant rate for the whole run." % exc)
    if sim_time <= 0:
        raise F.ForecastError("The emulator does not record how long its runs were.")
    return F.storm_profile([0.0, sim_time], [1.0, 1.0], sim_time), notes


def build(path, folder, title="", model=F.MODEL_IDS[0], window_hours=None,
          threshold=F.DEFAULT_DEPTH, alert_ha=F.DEFAULT_ALERT_HA, inflow=None, method=None,
          crs_info=None, max_pixels=F.MAX_PIXELS, levels=F.DEFAULT_LEVELS, say=None):
    """Write the forecast page for the emulator at `path` into `folder`.

    Returns a dict with the page path, its size and what was stored. `say(text, level)`
    receives progress (level 0) and warnings (level 1).
    """
    def tell(text, level=0):
        if say is not None:
            say(text, level)

    training = EIO.load(EIO.manifest_path(path))
    manifest = training.manifest
    if "rain" not in training.variables:
        raise F.ForecastError(
            "This emulator was trained on inflow only, so a rainfall forecast cannot drive "
            "it. Train one that varies rainfall (or inflow and rainfall) for a "
            "surface-water forecast.")
    if model not in F.MODEL_IDS:
        raise F.ForecastError("Unknown forecast model %r." % model)
    threshold = float(threshold)
    if threshold <= 0:
        raise F.ForecastError("The flood depth must be above 0 m.")
    method = method or manifest.get("active") or "interp"
    if method not in E.applicable(len(training.variables)):
        raise F.ForecastError("The %s cannot be used with this emulator."
                              % E.LABELS.get(method, method).lower())
    srs = _srs(crs_info) or _srs(manifest.get("crs"))
    if srs is None:
        raise F.ForecastError(
            "The emulator has no coordinate reference system, so it cannot be placed on "
            "a web map. Give the grid's CRS.")

    ranges = training.ranges()
    values = {}
    if "inflow" in training.variables:
        lo, hi = ranges["inflow"]
        values["inflow"] = lo if inflow is None else float(inflow)
        if not lo <= values["inflow"] <= hi:
            raise F.ForecastError("The inflow to hold must be within the training range, "
                                  "%g to %g m3/s." % (lo, hi))
        tell("River inflow held at %g m3/s." % values["inflow"])
    elif inflow is not None:
        tell("This emulator does not vary inflow, so the inflow given is not used.", 1)

    storm, notes = training_storm(training)
    for note in notes:
        tell(note, 1)
    window = int(window_hours) if window_hours else storm["window_hours"]
    ratio = storm["peak_to_mean"]
    tell("Training storm: %.1f hour(s), peak %.2f times its mean. The page matches each "
         "forecast's heaviest %d-hour mean rate to it." % (storm["hours"], ratio, window))
    if storm["hours"] < 0.5:
        tell("The training runs had under half an hour of rain. Forecast rain is hourly, "
             "so the page compares hourly rates with it: train on storms of an hour or "
             "more for a closer match.", 1)

    trained = sorted(set(float(r["rain"]) for r in training.runs))
    ladder = F.page_levels(trained, levels)
    rmin = trained[0]
    if rmin > 0:
        tell("The lowest training rainfall is %g mm/hr. Below it, depths are taken to "
             "fall in proportion to nothing at no rain; include 0 mm/hr in training to "
             "capture water that is there without rain." % rmin, 1)

    tell("Reprojecting the %d x %d model grid to the web map..."
         % (training.spec.ncols, training.spec.nrows))
    index, merc = web_grid(training.spec, srs, max_pixels)
    height, width = index.shape
    inside = np.flatnonzero(index.ravel() >= 0)
    source = index.ravel()[inside]
    if not inside.size:
        raise F.ForecastError("The model grid does not reproject to any web-map pixel.")
    pixel_x = (merc[2] - merc[0]) / width
    pixel_y = (merc[3] - merc[1]) / height
    lon0, lat0 = F.mercator_to_lonlat(merc[0], merc[1])
    lon1, lat1 = F.mercator_to_lonlat(merc[2], merc[3])
    scale = math.cos(math.radians(0.5 * (lat0 + lat1)))
    pixel_m2 = pixel_x * pixel_y * scale * scale
    coarser = math.sqrt(pixel_m2) / training.spec.cellsize if srs.IsProjected() else 1.0
    tell("Web map: %d x %d pixels of about %.1f m%s." % (
        width, height, math.sqrt(pixel_m2),
        " (sampled: the model grid is too large to show every cell)" if coarser > 1.5 else ""))

    tell("Predicting depth at %d rainfall rates with the %s..."
         % (len(ladder), E.LABELS[method].lower()))
    stack = np.zeros((len(ladder), inside.size), dtype=np.float32)
    for k, rain in enumerate(ladder):
        if rain < rmin:
            # below the lowest run: in proportion to the depth there
            continue
        values["rain"] = rain
        depth, _sd, _m, _t = EIO.predict(path, values, method, allow_extrapolation=False)
        stack[k] = depth.ravel()[source]
    if rmin > 0:
        for k, rain in enumerate(ladder):
            if rain < rmin:
                stack[k] = stack[ladder.index(rmin)] * (rain / rmin)
    changed = F.make_monotone(stack)
    if changed:
        tell("In %d pixel(s) the %s let depth fall as rain rose; the page holds them at "
             "their deepest." % (changed, E.SHORT[method]), 1)

    keep = stack[-1] >= threshold
    if not keep.any():
        raise F.ForecastError(
            "No cell reaches %g m at the heaviest training rainfall (%g mm/hr), so there "
            "is no flooding to forecast. Lower the flood depth." % (threshold, trained[-1]))
    positions = inside[keep].astype(np.uint32)
    stack = stack[:, keep]
    dmax = max(float(stack.max()), threshold * 2.0)
    blob = F.pack(positions, F.encode(stack, dmax))

    centre = srs_point(training.spec, srs)
    skill = manifest.get("fits", {}).get(method, {}).get("cv", {}).get("summary", {})
    page_title = title.strip() or "%s flood forecast" % os.path.basename(
        os.path.normpath(training.folder)).replace("_", " ").capitalize()
    meta = {
        "format": F.FORMAT,
        "title": page_title,
        "created": time.strftime("%d %B %Y"),
        "centre": centre,
        "bounds": [[lat0, lon0], [lat1, lon1]],
        "mercator": [float(v) for v in merc],
        "outline": outline(training.spec, srs),
        "grid": {"width": int(width), "height": int(height), "cells": int(positions.size),
                 "pixel_m2": float(pixel_m2), "model_cellsize": float(training.spec.cellsize),
                 "crs": (manifest.get("crs") or {}).get("authid", "")},
        "levels": [round(v / ratio, 6) for v in ladder],
        "trained": [round(trained[0] / ratio, 6), round(trained[-1] / ratio, 6)],
        "runs": len(training.runs),
        "tapered": rmin > 0,
        "dmax": round(dmax, 6),
        "threshold": threshold,
        "alert_ha": float(alert_ha),
        "window_hours": window,
        "storm_hours": round(storm["hours"], 3),
        "peak_to_mean": round(ratio, 4),
        "depth_classes": F.depth_classes(DEPTH_CLASSES, threshold),
        "chance_classes": [[v, c] for v, c in F.CHANCE_CLASSES],
        "inflow": values.get("inflow"),
        "method": E.LABELS[method],
        "skill": ({"rmse": skill["rmse"], "csi": skill["csi"]}
                  if "rmse" in skill and "csi" in skill else None),
        "model": model,
        "models": [list(m) for m in F.MODELS],
    }
    description = ("Surface-water flood forecast for %s from a live Open-Meteo rainfall "
                   "forecast and LISFLOOD-FP flood maps." % page_title)
    page = F.write_page(folder, meta, blob, description)
    size = sum(os.path.getsize(os.path.join(folder, f)) for f in (F.PAGE, F.DATA))
    tell("Stored %d flooding pixel(s) at %d rainfall rates: %.1f MB."
         % (positions.size, len(ladder), size / 1e6))
    if size > 25e6:
        tell("The page is large. It may load slowly on a phone; a coarser web grid "
             "(fewer maximum pixels) would make it smaller.", 1)
    return {"page": page, "folder": folder, "size_mb": size / 1e6, "pixels": int(positions.size),
            "levels": len(ladder), "window_hours": window, "meta": meta}


def srs_point(spec, srs):
    """The middle of the model grid, as [lat, lon]: where the forecast is fetched for."""
    transform = osr.CoordinateTransformation(srs, _wgs84())
    x = spec.xll + 0.5 * spec.ncols * spec.cellsize
    y = spec.yll + 0.5 * spec.nrows * spec.cellsize
    lon, lat = transform.TransformPoint(float(x), float(y))[:2]
    return [round(lat, 6), round(lon, 6)]
