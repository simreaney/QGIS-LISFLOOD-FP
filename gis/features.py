"""
Walls, ponds, leaky dams, culverts, ground changes and areas: QGIS layers -> a deck.

Heights and depths come from fields of the layers and are relative to the ground, which
is the model's own DEM once the ground changes and relief channels are in it, and before
any pond is dug. How
each feature is represented is decided in core/features.py; this module reads the
layers, measures them on the model grid and applies the result.
"""

from collections import namedtuple

import numpy as np
from osgeo import gdal, ogr
from qgis.core import QgsGeometry, QgsPointXY, QgsRectangle

from ..core import features as F
from ..core import gridio
from ..qt_compat import flat_cap, round_join
from .observed import _ogr_geometry, _transform, memory_driver
from .vectorprep import _attr

FeatureError = F.FeatureError

#: a polygon's share of a cell is measured on this many sub-cells a side
SUBCELLS = 10
#: fewer are used for a polygon so large that they would not fit in memory
MAX_SUBCELLS = 4e7

Item = namedtuple("Item", "id geom values")
Window = namedtuple("Window", "row col coverage")


#: roles that are a yes or a no, and how a field may say so
YES_NO = ("flap", "remove")
YES, NO = ("yes", "y", "true", "t"), ("no", "n", "false", "f")


def _value(role, text):
    if text is None:
        return None
    if role in YES_NO:
        word = text.lower()
        return True if word in YES else False if word in NO else float(text) != 0
    return float(text)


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
                values[role] = _value(role, text)
            except ValueError:
                raise FeatureError("%s %s: %r in field %r is not %s." % (
                    label, feature.id(), text, name,
                    "yes or no" if role in YES_NO else "a number"))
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


def _longer(line, by):
    """A polyline with both ends carried on by a distance."""
    def beyond(end, before):
        size = ((end[0] - before[0]) ** 2 + (end[1] - before[1]) ** 2) ** 0.5
        if not size > 0:
            return end
        return tuple(e + (e - b) / size * by for e, b in zip(end, before))
    return [beyond(line[0], line[1])] + line[1:-1] + [beyond(line[-1], line[-2])]


#: a model's ground once the features are in it, and what stands on it
Shaped = namedtuple("Shaped", "ground terrain start groups")


class FloodFeatures(object):
    """The features of one deck. Each list holds Items; any of them may be empty."""

    def __init__(self, walls=(), ponds=(), dams=(), areas=(), culverts=(), spillways=(),
                 changes=(), channels=()):
        self.walls, self.ponds = list(walls), list(ponds)
        self.dams, self.areas = list(dams), list(areas)
        self.culverts, self.spillways = list(culverts), list(spillways)
        self.changes, self.channels = list(changes), list(channels)

    def on_the_ground(self):
        """True when anything but an area is present, so that the DEM matters."""
        return any((self.walls, self.ponds, self.dams, self.culverts, self.spillways,
                    self.changes, self.channels))

    def shape(self, original, spec, feedback):
        """Put everything but the areas on the model's ground, in order."""
        ground = self.reshape(original, spec, feedback)
        terrain, start, rims = self.dig(ground, spec, feedback)
        groups = rims + self.barriers(ground, spec, feedback)
        groups += self.lowered(groups, ground, spec, feedback)
        openings, cuts = self.openings(groups, ground, spec, feedback)
        for cell, floor in cuts.items():
            terrain[cell] = min(terrain[cell], floor)
        return Shaped(ground, terrain, start, groups + openings)

    # -- ground changes ------------------------------------------------------------
    def reshape(self, original, spec, feedback):
        """Raise, lower and clear the ground, then cut the relief channels."""
        ground = original.copy()
        outside, moved = [], 0.0
        for item in self.changes:
            change, remove = item.values["change"], item.values["remove"]
            if remove and change:
                raise FeatureError("Ground change %d: give a change or ask for the ground "
                                   "to be removed, not both." % item.id)
            if not remove and change is None:
                raise FeatureError("Ground change %d: it needs a change in metres, or a yes "
                                   "for a bank to remove." % item.id)
            window = coverage(item.geom, spec)
            if window is None:
                outside.append(item.id)
                continue
            view = _view(ground, window)
            if remove:
                self._clear(view, window.coverage > 0, item, feedback)
            else:
                view += change * window.coverage
        if self.changes:
            difference = np.nan_to_num(ground - original) * spec.cellsize ** 2
            feedback.pushInfo("Ground changes: %.0f m3 cut and %.0f m3 filled." % (
                -difference[difference < 0].sum(), difference[difference > 0].sum()))
        if outside:
            feedback.pushWarning("Ground change outside the model, left out: %s."
                                 % _ids(outside))
        return self._cut_channels(ground, spec, feedback) if self.channels else ground

    @staticmethod
    def _clear(view, mask, item, feedback):
        """Replace the ground under a bank with a surface joining the ground round it."""
        mask = mask & ~np.isnan(view)
        rows, cols = view.shape
        keep = ~mask & ~np.isnan(view)
        if not mask.any() or not keep.any():
            feedback.pushWarning("Ground change %d: there is no ground round it to level it "
                                 "with, so it was left as it is." % item.id)
            return
        mem = gdal.GetDriverByName("MEM").Create("", cols, rows, 2, gdal.GDT_Float64)
        mem.GetRasterBand(1).WriteArray(np.where(keep, view, 0.0))
        mem.GetRasterBand(2).WriteArray(keep.astype(np.uint8))
        gdal.FillNodata(mem.GetRasterBand(1), mem.GetRasterBand(2), rows + cols, 0)
        filled = np.where(np.isnan(view), np.nan, mem.GetRasterBand(1).ReadAsArray())
        mem = None
        view[mask] = F.relax(filled, mask)[mask]

    def _cut_channels(self, ground, spec, feedback):
        out = ground.copy()
        outside, narrow = [], []
        for item in self.channels:
            width, depth = item.values["width"], item.values["depth"]
            try:
                cut = F.channel_depth(width, depth, spec.cellsize)
            except FeatureError as exc:
                raise FeatureError("Relief channel %d: %s." % (item.id, exc))
            met = False
            for line in _lines(item.geom):
                cells = F.cells_along(line, spec)
                levels = np.array([ground[c] for c in cells])
                if not cells or np.isnan(levels).all():
                    continue
                met = True
                beds = F.channel_bed(levels, cut)
                for cell, bed in zip(cells, beds):
                    out[cell] = np.minimum(out[cell], bed)
                if width > spec.cellsize:
                    self._widen(out, line, width, cells, beds, spec)
            if not met:
                outside.append(item.id)
            elif width < spec.cellsize:
                narrow.append(item.id)
        if outside:
            feedback.pushWarning("Relief channel outside the model or its DEM, left out: %s."
                                 % _ids(outside))
        if narrow:
            feedback.pushWarning(
                "Relief channel narrower than a %g m cell: %s. It was made shallower, so that "
                "it carries the right flow when full, but it holds too much water. Use "
                "smaller cells." % (spec.cellsize, _ids(narrow)))
        feedback.pushInfo("Relief channels: %d, cutting %.0f m3." % (
            len(self.channels) - len(outside),
            np.nansum(ground - out) * spec.cellsize ** 2))
        return out

    @staticmethod
    def _widen(out, line, width, cells, beds, spec):
        """Cut the cells beside a wide channel to the bed level alongside them."""
        middle = QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in line])
        window = coverage(middle.buffer(width / 2.0, 8, flat_cap(), round_join(), 2.0),
                          spec)
        if window is None:
            return

        def along(row, col):
            x = spec.xll + (col + 0.5) * spec.cellsize
            y = spec.yll + (spec.nrows - row - 0.5) * spec.cellsize
            return middle.lineLocatePoint(QgsGeometry.fromPointXY(QgsPointXY(x, y)))

        stations = np.array([along(r, c) for r, c in cells])
        for r, c in np.argwhere(window.coverage >= 0.5):
            row, col = int(r) + window.row, int(c) + window.col
            bed = beds[int(np.argmin(np.abs(stations - along(row, col))))]
            out[row, col] = np.minimum(out[row, col], bed)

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

    # -- spillways and culverts ----------------------------------------------------
    @staticmethod
    def _standing(groups, kinds):
        weirs, _ = F.merge([[w for w in group if w.kind in kinds] for group in groups])
        return {w.face: w for w in weirs}

    def lowered(self, groups, ground, spec, feedback):
        """Lower crests for the spillways and gaps, on the walls and rims beside them."""
        barriers = self._standing(groups, (F.WALL, F.RIM))
        out, missed = [], []
        for item in self.spillways:
            try:
                weirs = F.spillway_weirs(_lines(item.geom), item.values["height"],
                                         item.geom.length(), barriers, ground, spec, item.id)
            except FeatureError as exc:
                raise FeatureError("Spillway %d: %s." % (item.id, exc))
            if weirs:
                out.append(weirs)
            else:
                missed.append(item.id)
        if missed:
            feedback.pushWarning(
                "Spillway with no higher wall or pond rim within a cell of it, left out: %s."
                % _ids(missed))
        if out:
            feedback.pushInfo("Spillways and gaps: %d, on %d cell faces." % (
                len(out), sum(len(w) for w in out)))
        return out

    def openings(self, groups, ground, spec, feedback):
        """Slots for the culverts. Returns (groups of weirs, {cell: level to cut it to})."""
        merged, _ = F.merge(groups)
        barriers = {w.face: w for w in merged if w.kind != F.LEAKY}
        out, cuts, missed, squeezed = [], {}, [], []
        for item in self.culverts:
            v, found = item.values, None
            try:
                for line in _lines(item.geom):
                    # a short culvert's ends can lie in cells on one side of the wall
                    for extra in (0.0, 0.5, 1.0):
                        cells = F.cells_along(_longer(line, extra * spec.cellsize), spec)
                        found = F.culvert(cells, v["width"], v["height"], v["sill"],
                                          v["flap"], v["flow"], barriers, ground,
                                          spec.cellsize, item.id)
                        if found:
                            break
                    if found:
                        break
            except FeatureError as exc:
                raise FeatureError("Culvert %d: %s." % (item.id, exc))
            if not found:
                missed.append(item.id)
                continue
            out.append(found.weirs)
            for cell in found.cuts:
                cuts[cell] = min(cuts.get(cell, np.inf), found.sill)
            if found.weirs[0].width >= spec.cellsize:
                squeezed.append(item.id)
            feedback.pushInfo(
                "Culvert %d: floor at %.2f m, %.3g m3/s with water at %.2f m, %s%s." % (
                    item.id, found.sill, found.flow, found.top,
                    "one way" if v["flap"] else "either way",
                    ", through %d cells of higher ground" % len(found.cuts)
                    if found.cuts else ""))
        if missed:
            feedback.pushWarning(
                "Culvert that meets no wall, pond rim or higher ground, left out: %s. Draw it "
                "from low ground on one side to low ground on the other." % _ids(missed))
        if squeezed:
            feedback.pushWarning(
                "Culvert that needs more than one %g m cell side for its flow: %s. It passes "
                "less than it should." % (spec.cellsize, _ids(squeezed)))
        return out, cuts

    def structures(self, groups, spec, river_segments, feedback):
        """Every weir in the deck, sorted, with clashes resolved."""
        weirs, clashes = F.merge(groups)
        if clashes:
            feedback.pushWarning(
                "%d cell face(s) have more than one structure, and the model takes one. "
                "The higher wall or wider culvert was kept, and a leaky dam was kept over a "
                "wall." % clashes)
        weirs, on_channel = F.split_by_channel(
            weirs, F.channel_cells(river_segments, spec))
        culverts = sorted(set(w.feature for w in on_channel if w.kind == F.CULVERT))
        if culverts:
            raise FeatureError(
                "Culvert %s runs along the 1D channel network, where LISFLOOD-FP has no "
                "structures. A culvert may end in the channel, but must start outside it."
                % _ids(culverts))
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
