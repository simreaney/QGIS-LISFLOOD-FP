"""
Observed flood outlines onto the model grid, and the grids that compare with them.

An outline is burnt into the grid by the cell-centre rule: a cell counts as observed
flooded when its centre is inside a polygon. That is GDAL's default, and the fairest
rule for a comparison -- "all touched" would flood every cell the outline grazes and
bias the model towards false alarms and misses at the edge.

The statistics are in core/performance.py; this module only moves data between QGIS,
GDAL and numpy.
"""

import os

import numpy as np
from osgeo import gdal, ogr, osr
from qgis.core import QgsCoordinateTransform, QgsGeometry, QgsProject

from ..core import performance as P
from . import rasterprep


class ObservedError(Exception):
    pass


def _transform(source, crs, context=None):
    if not source.sourceCrs().isValid() or not crs.isValid() or source.sourceCrs() == crs:
        return None
    project = context.project() if context is not None else None
    return QgsCoordinateTransform(source.sourceCrs(), crs, project or QgsProject.instance())


def _ogr_geometry(geom):
    data = geom.asWkb()
    data = bytes(data.data()) if hasattr(data, "data") else bytes(data)
    return ogr.CreateGeometryFromWkb(data)


def memory_driver():
    """OGR's in-memory vector driver: "MEM" from GDAL 3.11, "Memory" before it."""
    driver = ogr.GetDriverByName("MEM")
    if driver is not None and driver.GetMetadataItem("DCAP_VECTOR") == "YES":
        return driver
    return ogr.GetDriverByName("Memory")


def rasterize(source, crs, geotransform, ncols, nrows, context=None):
    """Burn polygons onto a grid. Returns (mask, area of the polygons in map units^2).

    `source` is a QgsFeatureSource (or layer) of polygons; they are transformed into
    `crs` first. The mask is a (nrows, ncols) bool array, north row first, as GDAL
    reads rasters.
    """
    transform = _transform(source, crs, context)
    store = memory_driver().CreateDataSource("observed")
    layer = store.CreateLayer("observed", None, ogr.wkbUnknown)
    area = 0.0
    count = 0
    for feature in source.getFeatures():
        geom = QgsGeometry(feature.geometry())
        if geom.isEmpty():
            continue
        if transform is not None:
            geom.transform(transform)
        geom.convertToStraightSegment()
        ogr_geom = _ogr_geometry(geom)
        if ogr_geom is None:
            continue
        out = ogr.Feature(layer.GetLayerDefn())
        out.SetGeometry(ogr_geom)
        layer.CreateFeature(out)
        area += geom.area()
        count += 1
    if not count:
        raise ObservedError("The flood outline layer has no polygons.")
    mem = gdal.GetDriverByName("MEM").Create("", int(ncols), int(nrows), 1, gdal.GDT_Byte)
    mem.SetGeoTransform(tuple(geotransform))
    gdal.RasterizeLayer(mem, [1], layer, burn_values=[1])
    mask = mem.GetRasterBand(1).ReadAsArray().astype(bool)
    mem = store = None
    return mask, area


def read_depth(path, band=1):
    """A depth raster as (float array with nodata as NaN, geotransform, projection WKT)."""
    ds = gdal.Open(path)
    if ds is None:
        raise ObservedError("Could not open %s." % path)
    if not 1 <= band <= ds.RasterCount:
        raise ObservedError("%s has %d band(s); band %d was asked for."
                            % (path, ds.RasterCount, band))
    rb = ds.GetRasterBand(band)
    arr = rb.ReadAsArray().astype(np.float64)
    nodata = rb.GetNoDataValue()
    if nodata is not None:
        arr[arr == nodata] = np.nan
    gt, wkt = ds.GetGeoTransform(), ds.GetProjection()
    ds = None
    return arr, gt, wkt


def cell_area(geotransform):
    return abs(geotransform[1] * geotransform[5] - geotransform[2] * geotransform[4])


def deck_dem(depth_path):
    """The deck's dem.asc for a result in <deck>/results/, or None."""
    folder = os.path.dirname(os.path.abspath(depth_path))
    dem = os.path.join(os.path.dirname(folder), "dem.asc")
    return dem if os.path.basename(folder) == "results" and os.path.exists(dem) else None


def dem_domain(dem_path, shape=None):
    """Cells with terrain in a deck's DEM: LISFLOOD-FP treats nodata cells as walls.

    Returns None when the DEM's grid does not match `shape`, so a mismatched DEM is
    ignored rather than misapplied.
    """
    arr, nodata = rasterprep.read_grid_values(dem_path)
    arr = np.asarray(arr, dtype=float)
    if shape is not None and arr.shape != tuple(shape):
        return None
    valid = np.isfinite(arr)
    if nodata is not None:
        valid &= arr != nodata
    return valid


def _srs_wkt(crs):
    text = (crs.authid() or crs.toWkt()) if crs is not None and crs.isValid() else ""
    if not text:
        return ""
    srs = osr.SpatialReference()
    return srs.ExportToWkt() if srs.SetFromUserInput(text) == 0 else ""


def write_classes(path, codes, geotransform, crs=None, projection=None):
    """Write a contingency map: uint8 codes, 0 as nodata, with a colour table."""
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    if os.path.exists(path):
        os.remove(path)
    nrows, ncols = codes.shape
    ds = gdal.GetDriverByName("GTiff").Create(path, ncols, nrows, 1, gdal.GDT_Byte,
                                              options=["COMPRESS=DEFLATE"])
    if ds is None:
        raise ObservedError("Could not create %s." % path)
    ds.SetGeoTransform(tuple(geotransform))
    wkt = projection or _srs_wkt(crs)
    if wkt:
        ds.SetProjection(wkt)
    band = ds.GetRasterBand(1)
    # the colour table must be set before any pixels are written
    table = gdal.ColorTable()
    names = [""] * (max(c for c, _, _, _ in P.CLASSES) + 1)
    for code, label, colour, alpha in P.CLASSES:
        rgb = tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))
        table.SetColorEntry(code, rgb + (alpha,))
        names[code] = label
    band.SetRasterColorTable(table)
    band.SetCategoryNames(names)
    band.SetNoDataValue(P.OUTSIDE)
    band.SetDescription("Flood extent agreement")
    band.WriteArray(np.asarray(codes, dtype=np.uint8))
    ds.FlushCache()
    ds = None
    return path
