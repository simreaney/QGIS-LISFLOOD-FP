"""
Download GEM-15 elevation for an area: mosaic, reproject, fill the gaps.

core/gem15.py says which files cover an area; this module reads only the part of each
that is needed, over HTTP range requests (GDAL's /vsicurl/ on Cloud-Optimized
GeoTIFFs), so a few square kilometres take seconds rather than a 140 MB tile each.
The panel and the `downloadgem15` algorithm both call download(). Safe on a worker
thread.
"""

import math
import os

import numpy as np
from osgeo import gdal, osr
from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsCoordinateTransformContext)

from ..core import gem15 as G
from ..core import gridio

#: GDAL settings for reading public COGs over HTTPS without listing directories
_CONFIG = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_MAX_RETRY": "3",
    "GDAL_HTTP_RETRY_DELAY": "1",
    "VSI_CACHE": "TRUE",
}


class _Settings(object):
    """Set GDAL configuration options for a block, then put the old values back."""

    def __enter__(self):
        self.saved = dict((k, gdal.GetConfigOption(k)) for k in _CONFIG)
        for k, v in _CONFIG.items():
            gdal.SetConfigOption(k, v)
        gdal.PushErrorHandler("CPLQuietErrorHandler")
        return self

    def __exit__(self, *exc):
        gdal.PopErrorHandler()
        for k, v in self.saved.items():
            gdal.SetConfigOption(k, v)
        return False


def _open(path):
    try:
        return gdal.Open(path)
    except RuntimeError:                # when gdal.UseExceptions() is on
        return None


def _transform(src, dst, context):
    return QgsCoordinateTransform(src, dst, context or QgsCoordinateTransformContext())


def _fill(band, reach):
    """Fill every no-data cell of a band, and return its values.

    GDAL's FillNodata interpolates from the nearest valid cells it finds searching
    along a few directions, so where valid cells are sparse some holes survive a pass.
    Passes are repeated while they help; anything still left takes the value of the
    nearest filled cell in its row or column, so the model never sees a hole.
    """
    data = band.ReadAsArray()
    left = int((data == gridio.NODATA).sum())
    for _ in range(8):
        if not left:
            return data
        gdal.FillNodata(targetBand=band, maskBand=None, maxSearchDist=reach,
                        smoothingIterations=0)
        data = band.ReadAsArray()
        now = int((data == gridio.NODATA).sum())
        if now >= left:
            break
        left = now
    holes = data == gridio.NODATA
    while holes.any():
        grown = False
        for axis in (0, 1):
            for shift in (1, -1):
                src = np.roll(data, shift, axis=axis)
                ok = np.roll(~holes, shift, axis=axis)
                edge = [slice(None)] * 2
                edge[axis] = slice(0, 1) if shift == 1 else slice(-1, None)
                ok[tuple(edge)] = False        # nothing wraps round the edges
                take = holes & ok
                data[take] = src[take]
                holes = holes & ~take
                grown = grown or bool(take.any())
        if not grown:
            break
    band.WriteArray(data)
    return data


def target_crs(crs, lon, lat):
    """The output CRS: the area's own if it is projected, else the local UTM zone."""
    if crs is not None and crs.isValid() and not crs.isGeographic():
        return crs
    return QgsCoordinateReferenceSystem("EPSG:%d" % G.utm_epsg(lon, lat))


def download(extent, crs, out_path, product="dtm", cellsize=G.NATIVE, target=None,
             fill=True, gaps_path=None, context=None, feedback=None):
    """Write GEM-15 elevation for `extent` (in `crs`) to a GeoTIFF at `out_path`.

    `target` is the output CRS (None: the area's own if projected, else UTM). Gaps are
    filled by interpolation when `fill`; `gaps_path`, if given, gets a 0/1 raster of
    where they were. Returns a dict describing what was written.
    """
    if crs is None or not crs.isValid():
        raise G.Gem15Error("The area has no coordinate reference system.")
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    box = _transform(crs, wgs84, context).transformBoundingBox(extent)
    west, south, east, north = box.xMinimum(), box.yMinimum(), box.xMaximum(), box.yMaximum()
    target = target if target is not None and target.isValid() else target_crs(
        crs, 0.5 * (west + east), 0.5 * (south + north))
    if target.isGeographic():
        raise G.Gem15Error("The flood model needs a grid in metres: choose a projected "
                           "CRS for the output.")
    bounds = _transform(crs, target, context).transformBoundingBox(extent) \
        if target != crs else extent
    cs = float(cellsize)
    xmin = math.floor(bounds.xMinimum() / cs) * cs
    ymin = math.floor(bounds.yMinimum() / cs) * cs
    xmax = math.ceil(bounds.xMaximum() / cs) * cs
    ymax = math.ceil(bounds.yMaximum() / cs) * cs
    G.check_size(xmax - xmin, ymax - ymin, cs)

    wanted = G.cells(west, south, east, north)
    srs = osr.SpatialReference()
    srs.SetFromUserInput(target.authid() or target.toWkt())

    def progress(fraction, _message, _data):
        if feedback is None:
            return 1
        feedback.setProgress(10.0 + 80.0 * fraction)
        return 0 if feedback.isCanceled() else 1

    with _Settings():
        sources, found, missing = [], [], []
        for k, (group, cell) in enumerate(wanted):
            tile = _open("/vsicurl/" + G.url(group, cell, product))
            if tile is not None:
                # band 1 only: the DSM's other bands are percentiles and spread
                sources.append(gdal.Translate("", tile, format="VRT", bandList=[1]))
                found.append(cell)
            else:
                missing.append(cell)
            if feedback is not None:
                feedback.setProgress(10.0 * (k + 1) / len(wanted))
        if not sources:
            raise G.Gem15Error(
                "GEM-15 has no data here (tiles %s). It leaves out open sea, Russia, "
                "China, Mongolia, Greenland and Antarctica, or the tiles could not be "
                "reached." % ", ".join(missing))
        # bilinear keeps a 15 m surface smooth when resampled finer or similar;
        # coarser cells take the mean of the 15 m cells they cover
        method = "bilinear" if cs <= 1.5 * G.NATIVE else "average"
        try:
            ds = gdal.Warp("", sources, format="MEM", dstSRS=srs.ExportToWkt(),
                           outputBounds=(xmin, ymin, xmax, ymax), xRes=cs, yRes=cs,
                           resampleAlg=method, srcNodata="nan", dstNodata=gridio.NODATA,
                           outputType=gdal.GDT_Float32, multithread=True, callback=progress)
        except RuntimeError as exc:
            ds = None
            error = str(exc)
        else:
            error = gdal.GetLastErrorMsg()
    if ds is None:
        if feedback is not None and feedback.isCanceled():
            raise G.Gem15Error("Cancelled.")
        raise G.Gem15Error("The GEM-15 tiles could not be read: %s" % (error or "unknown error"))

    band = ds.GetRasterBand(1)
    data = band.ReadAsArray()
    gaps = ~np.isfinite(data) | (data == gridio.NODATA)
    if gaps.all():
        raise G.Gem15Error("GEM-15 has no elevations in this area: it is all water, ice "
                           "or a gap in the data.")
    share = float(gaps.mean())
    if gaps.any():
        data[gaps] = gridio.NODATA
        band.WriteArray(data)
    band.SetNoDataValue(gridio.NODATA)
    if fill and gaps.any():
        data = _fill(band, max(ds.RasterXSize, ds.RasterYSize))
    band.SetDescription(G.LABELS[product])
    ds.SetMetadata({"SOURCE": "GEM-15 v1 %s, tiles %s" % (product.upper(), ", ".join(found)),
                    "ATTRIBUTION": G.ATTRIBUTION,
                    "VERTICAL_DATUM": "EGM96 geoid (EPSG:5773), metres",
                    "GAPS_FILLED": "%.2f%% of cells" % (100 * share) if fill else "none"})

    folder = os.path.dirname(out_path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    out = gdal.GetDriverByName("GTiff").CreateCopy(
        out_path, ds, options=["COMPRESS=DEFLATE", "PREDICTOR=3", "TILED=YES"])
    if out is None:
        raise G.Gem15Error("Could not write %s." % out_path)
    out = None
    if gaps_path:
        mask = gdal.GetDriverByName("GTiff").Create(
            gaps_path, ds.RasterXSize, ds.RasterYSize, 1, gdal.GDT_Byte,
            options=["COMPRESS=DEFLATE", "TILED=YES"])
        mask.SetGeoTransform(ds.GetGeoTransform())
        mask.SetProjection(ds.GetProjection())
        mask.GetRasterBand(1).WriteArray(gaps.astype(np.uint8))
        mask.GetRasterBand(1).SetDescription("1 where GEM-15 had no data")
        mask = None
    valid = data[data != gridio.NODATA]
    result = {"path": out_path, "gaps_path": gaps_path, "product": product,
              "tiles": found, "missing": missing, "gap_share": share, "filled": bool(fill),
              "crs": target.authid() or target.description(), "cellsize": cs,
              "width": ds.RasterXSize, "height": ds.RasterYSize,
              "min": float(valid.min()) if valid.size else None,
              "max": float(valid.max()) if valid.size else None}
    ds = None
    if feedback is not None:
        feedback.setProgress(100.0)
    return result


def describe(result):
    """One line for logs and the panel."""
    text = ("%s: %d x %d cells of %g m in %s, %.1f to %.1f m (EGM96), from tile(s) %s."
            % (G.LABELS[result["product"]], result["width"], result["height"],
               result["cellsize"], result["crs"], result["min"], result["max"],
               ", ".join(result["tiles"])))
    if result["gap_share"] > 0:
        text += (" %.1f%% of cells had no data (water, or where the stereo matching "
                 "failed) and %s." % (100 * result["gap_share"],
                                      "were filled by interpolation" if result["filled"]
                                      else "are left as no data"))
    if result["filled"] and result["gap_share"] > 0.2:
        text += (" Filled gaps that large are smooth guesses, not terrain: check where "
                 "they are before trusting the flooding there.")
    return text
