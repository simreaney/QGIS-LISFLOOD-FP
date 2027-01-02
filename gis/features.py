"""
Walls, ponds, leaky dams and land-use areas: QGIS layers -> changes to a deck.

Heights and depths come from fields of the layers and are relative to the ground, which
is the model's own DEM: the dem.asc the deck is built on, before any pond is dug. How
each feature is represented is decided in core/features.py; this module reads the
layers, measures them on the model grid and applies the result.
"""

from collections import namedtuple

import numpy as np
from osgeo import gdal, ogr
from qgis.core import QgsGeometry, QgsRectangle

from ..core import features as F
from ..core import gridio
from .observed import _ogr_geometry, _transform, memory_driver
from .vectorprep import _attr

FeatureError = F.FeatureError

#: a polygon's share of a cell is measured on this many sub-cells a side
SUBCELLS = 10
#: fewer are used for a polygon so large that they would not fit in memory
MAX_SUBCELLS = 4e7

Item = namedtuple("Item", "id geom values")
Window = namedtuple("Window", "row col coverage")


def read_items(source, crs, context, fields, label):
    """Read a layer's features as [Item], in the model CRS.

    `fields` maps a role ("height") to the name of the field that holds it. Empty
    values are None; text that is not a number is an error, not a missing value.
    """
    transform = _transform(source, crs, context)
    items = []
    for feature in source.getFeatures():
        geom = QgsGeometry(feature.geometry())
        if geom.isNull() or geom.isEmpty():
            continue
        if transform is not None:
            geom.transform(transform)
        geom.convertToStraightSegment()
        values = {}
        for role, name in fields.items():
            text = _attr(feature, name)
            try:
                values[role] = None if text is None else float(text)
            except ValueError:
                raise FeatureError("%s %s: %r in field %r is not a number."
                                   % (label, feature.id(), text, name))
            if values[role] is not None and not np.isfinite(values[role]):
                values[role] = None
        items.append(Item(int(feature.id()), geom, values))
    return items


def _lines(geom):
    parts = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
    return [[(p.x(), p.y()) for p in part] for part in parts if len(part) > 1]


def coverage(geom, spec):
    """The share of each cell a polygon covers, as a Window, or None outside the grid.

    The window has a margin of one cell where the grid allows, so that the faces round
    the polygon lie inside it. The shares add up to the polygon's area in the model.
    """
    cs = spec.cellsize
    extent = QgsRectangle(spec.xll, spec.yll, spec.xll + spec.ncols * cs,
                          spec.yll + spec.nrows * cs)
    if not geom.isGeosValid():
        # Processing stops at an outline that crosses itself, unless told not to check
        geom = geom.makeValid()
    clipped = geom.intersection(QgsGeometry.fromRect(extent))
    area = clipped.area() if not clipped.isEmpty() else 0.0
    if not area > 0:
        return None
    box = clipped.boundingBox()
    top = extent.yMaximum()
    col0 = max(0, int(np.floor((box.xMinimum() - extent.xMinimum()) / cs)) - 1)
    col1 = min(spec.ncols, int(np.ceil((box.xMaximum() - extent.xMinimum()) / cs)) + 1)
    row0 = max(0, int(np.floor((top - box.yMaximum()) / cs)) - 1)
    row1 = min(spec.nrows, int(np.ceil((top - box.yMinimum()) / cs)) + 1)
    nrows, ncols = row1 - row0, col1 - col0

    k = max(1, min(SUBCELLS, int(np.sqrt(MAX_SUBCELLS / (nrows * ncols)))))
    store = memory_driver().CreateDataSource("coverage")
    layer = store.CreateLayer("coverage", None, ogr.wkbUnknown)
    out = ogr.Feature(layer.GetLayerDefn())
    out.SetGeometry(_ogr_geometry(clipped))
    layer.CreateFeature(out)
    mem = gdal.GetDriverByName("MEM").Create("", ncols * k, nrows * k, 1, gdal.GDT_Byte)
    mem.SetGeoTransform((extent.xMinimum() + col0 * cs, cs / k, 0.0,
                         top - row0 * cs, 0.0, -cs / k))
    gdal.RasterizeLayer(mem, [1], layer, burn_values=[1])
    fine = mem.GetRasterBand(1).ReadAsArray()
    mem = out = layer = store = None
    share = fine.reshape(nrows, k, ncols, k).mean(axis=(1, 3), dtype=np.float64)
    cells = area / cs ** 2
    if share.any():
        share *= cells / share.sum()
    else:                                   # smaller than a sub-cell
        p = clipped.centroid().asPoint()
        row = min(nrows - 1, int((top - p.y()) / cs) - row0)
        col = min(ncols - 1, int((p.x() - extent.xMinimum()) / cs) - col0)
        share[row, col] = cells
    return Window(row0, col0, share)


def _view(array, window):
    rows, cols = window.coverage.shape
    return array[window.row:window.row + rows, window.col:window.col + cols]


class FloodFeatures(object):
    """The features of one deck. Each list holds Items; any of them may be empty."""

    def __init__(self, walls=(), ponds=(), dams=(), areas=()):
        self.walls, self.ponds = list(walls), list(ponds)
        self.dams, self.areas = list(dams), list(areas)

    def has_area_value(self, role):
        return any(a.values.get(role) is not None for a in self.areas)

    # -- ponds -------------------------------------------------------------------
    def dig(self, ground, spec, feedback):
        """Dig the ponds. Returns (terrain, starting depth or None, rim weirs)."""
        terrain = ground.copy()
        start = np.zeros_like(ground)
        taken = np.zeros(ground.shape, dtype=bool)
        dug, volume, overlap = [], 0.0, False
        for item in self.ponds:
            name = "Pond %d" % item.id
            v = item.values
            window = coverage(item.geom, spec)
            if window is None:
                feedback.pushWarning("%s is outside the model and was left out." % name)
                continue
            try:
                p = F.pond(window.coverage, v["depth"], v["bund"],
                           _view(ground, window), spec.cellsize)
            except FeatureError as exc:
                raise FeatureError("%s: %s." % (name, exc))
            if p is None:
                feedback.pushWarning("%s lies where the DEM has no data and was left out."
                                     % name)
                continue
            water = v["water"] or 0.0
            if water < 0:
                raise FeatureError("%s: the starting water depth cannot be negative." % name)
            mask = p.mask & ~_view(taken, window)
            overlap = overlap or mask.sum() < p.mask.sum()
            if not mask.any():
                continue
            view = _view(terrain, window)
            if p.bed is not None:
                view[mask] = p.bed
            if water:
                level = (p.datum if p.bed is None else p.bed) + water * p.scale
                if level > p.rim + 1e-6:
                    feedback.pushWarning(
                        "%s starts with water above its rim, so it spills from the "
                        "start." % name)
                _view(start, window)[mask] = np.maximum(0.0, level - view[mask])
            _view(taken, window)[mask] = True
            volume += p.volume
            dug.append((item, window, mask, p))
        if overlap:
            feedback.pushWarning("Some ponds overlap. Shared cells belong to the pond that "
                                 "comes first in the layer.")
        rims = []
        for item, window, mask, p in dug:       # once every bed is in place
            rims.append([w._replace(face=F.Face(w.face.axis, w.face.row + window.row,
                                                w.face.col + window.col))
                         for w in F.rim_weirs(mask, p.rim, _view(terrain, window),
                                              spec.cellsize, item.id)])
        if dug:
            feedback.pushInfo("Ponds: %d, holding %.0f m3 below the ground around them, "
                              "over %d cells." % (len(dug), volume, int(taken.sum())))
        return terrain, (start if start.any() else None), rims

    # -- walls and leaky dams ----------------------------------------------------
    def barriers(self, ground, spec, feedback):
        """Weirs for the walls and leaky dams, one list for each feature."""
        groups, no_crest = [], []
        for items, label, build in (
                (self.walls, "Wall", self._wall), (self.dams, "Leaky dam", self._dam)):
            faces, outside, short, crests = 0, [], [], []
            for item in items:
                lines = _lines(item.geom)
                found, moved = F.line_faces(lines, spec) if lines else ([], True)
                try:
                    weirs = build(item, found, ground, spec)
                except FeatureError as exc:
                    raise FeatureError("%s %d: %s." % (label, item.id, exc))
                if not weirs:
                    outside.append(item.id)
                    continue
                if items is self.dams and F.lacks_crest(weirs, ground):
                    no_crest.append(item.id)
                if moved or item.geom.length() < spec.cellsize:
                    short.append(item.id)
                faces += len(weirs)
                crests += [w.crest for w in weirs]
                groups.append(weirs)
            if outside:
                feedback.pushWarning("%s outside the model or its DEM, left out: %s."
                                     % (label, _ids(outside)))
            if short:
                feedback.pushWarning(
                    "%s shorter than a %g m cell: %s. Each closes a whole cell side, so it "
                    "blocks more than it should. Use smaller cells."
                    % (label, spec.cellsize, _ids(short)))
            if faces:
                feedback.pushInfo("%ss: %d, on %d cell faces, crests from %.2f to %.2f m."
                                  % (label, len(items) - len(outside), faces, min(crests),
                                     max(crests)))
        if no_crest:
            feedback.pushWarning(
                "Leaky dam on a single cell side: %s. One slot has to stand for the whole "
                "dam, so too little water passes once the dam is overtopped. Cells half the "
                "width of the stream or smaller avoid this." % _ids(no_crest))
        return groups

    @staticmethod
    def _wall(item, faces, ground, spec):
        return F.wall_weirs(faces, item.values["height"], item.geom.length(), ground,
                            spec.cellsize, item.id)

    @staticmethod
    def _dam(item, faces, ground, spec):
        v = item.values
        return F.leaky_weirs(faces, v["height"], v["gap"], v["leak"], item.geom.length(),
                             ground, spec.cellsize, item.id)

    def structures(self, ground, rims, spec, river_segments, feedback):
        """Every weir in the deck, sorted, with clashes resolved."""
        weirs, clashes = F.merge(rims + self.barriers(ground, spec, feedback))
        if clashes:
            feedback.pushWarning(
                "%d cell face(s) have more than one structure, and the model takes one. "
                "The higher wall was kept, and a leaky dam was kept over a wall." % clashes)
        weirs, on_channel = F.split_by_channel(
            weirs, F.channel_cells(river_segments, spec))
        dams = sorted(set(w.feature for w in on_channel if w.kind == F.LEAKY))
        if dams:
            raise FeatureError(
                "Leaky dam %s stands on the 1D channel network, where LISFLOOD-FP has no "
                "structures, so the channel would flow through it untouched. Model that "
                "stream in the DEM instead: leave it out of the channel layer, and use "
                "cells no wider than the stream." % _ids(dams))
        if on_channel:
            feedback.pushWarning(
                "%d cell face(s) of walls or pond rims cross the 1D channel and were left "
                "open, so the river can flow through." % len(on_channel))
        return weirs

    # -- land use ------------------------------------------------------------------
    def blend(self, role, base, spec, feedback):
        """Lay the areas' values over a grid, each in proportion to its share of a cell."""
        out = np.array(base, dtype=np.float64)
        outside, used = [], 0
        for item in self.areas:
            value = item.values.get(role)
            if value is None:
                continue
            if value < 0 or (role == "manning" and value == 0):
                raise FeatureError("Area %d: %s cannot be %g." % (
                    item.id, "Manning's n" if role == "manning" else "infiltration", value))
            window = coverage(item.geom, spec)
            if window is None:
                outside.append(item.id)
                continue
            share = np.minimum(window.coverage, 1.0)
            view = _view(out, window)
            view += share * (value - view)
            used += 1
        if outside:
            feedback.pushWarning("Area outside the model, left out: %s." % _ids(outside))
        feedback.pushInfo("%s set from %d area(s)." % (
            "Roughness" if role == "manning" else "Infiltration", used))
        return out


def read_ground(path):
    """A written grid as float64, with nodata as NaN.

    Read in double precision: the default single precision turns 50.123 into 50.123001,
    and crests would then be raised a hair above the ground they are meant to match.
    """
    ds = gdal.OpenEx(path, open_options=["DATATYPE=Float64"])
    if ds is None:
        raise FeatureError("could not read %s back" % path)
    arr = ds.GetRasterBand(1).ReadAsArray()
    nodata = ds.GetRasterBand(1).GetNoDataValue()
    ds = None
    if nodata is not None:
        arr[arr == nodata] = np.nan
    return arr


def with_nodata(array):
    return np.where(np.isnan(array), gridio.NODATA, array)


def _ids(ids, most=8):
    text = ", ".join(str(i) for i in ids[:most])
    return text + (" and %d more" % (len(ids) - most) if len(ids) > most else "")
