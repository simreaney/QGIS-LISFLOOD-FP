"""
Model output -> styled, georeferenced QGIS layers.

Three things need care.

**No CRS.** LISFLOOD-FP never writes a .prj, so every output loads as CRS-less. The
plugin writes sidecars *and* sets the CRS on the layer. The sidecars are cheap: GDAL
finds them by swapping the extension, so one `res-0001.prj` serves `res-0001.wd`,
`.elev`, `.Qx` and `.Qy` at once.

**Depth grids have no nodata.** `write_ascfile` writes `H` for every cell, so dry land
is a literal 0.000 and the declared `NODATA_value -9999` never appears in a `.wd`.
Without an explicit transparency range the whole domain renders as solid blue. By
contrast `.elev`/`.mxe` *are* masked with -9999, so they need the opposite treatment.

**Flux grids are edge-centred and already offset.** `.Qx` carries ncols+1 and an
origin shifted by -dx/2; the model applies that when writing, so the file is correct
as delivered. Shifting it again on load is the bug.
"""

import os

from qgis.core import (QgsRasterLayer, QgsProject, QgsDateTimeRange,
                       QgsColorRampShader, QgsRasterShader, QgsRasterTransparency,
                       QgsSingleBandPseudoColorRenderer, QgsInterval)
from qgis.PyQt.QtCore import QDateTime, QDate, QTime
from qgis.PyQt.QtGui import QColor

from ..core import gridio, results as R
from ..qt_compat import crs_to_esri_wkt, raster_temporal_mode, temporal_unit_seconds

#: depth classes in metres, with colours. Fixed, never a per-layer stretch: a stretch
#: makes a spreading flood look like it is shrinking as the maximum rises.
DEPTH_CLASSES = [
    (0.05, "#d6ecfa"), (0.10, "#abd9f0"), (0.25, "#74b8e3"),
    (0.50, "#4292c6"), (1.00, "#2166ac"), (2.00, "#15497d"), (5.00, "#0b2a4f"),
]
ELEV_RAMP = [(0.0, "#f7fbff"), (1.0, "#08306b")]


def _shader(classes, minv=None, maxv=None):
    ramp = QgsColorRampShader()
    ramp.setColorRampType(QgsColorRampShader.Interpolated)
    items = []
    for value, colour in classes:
        items.append(QgsColorRampShader.ColorRampItem(
            value, QColor(colour), "%g" % value))
    ramp.setColorRampItemList(items)
    shader = QgsRasterShader()
    shader.setRasterShaderFunction(ramp)
    return shader


def _transparent_range(renderer, lo, hi):
    """Make values from `lo` to `hi` fully transparent."""
    transparency = QgsRasterTransparency()
    entry = QgsRasterTransparency.TransparentSingleValuePixel()
    try:
        entry.min = float(lo)
        entry.max = float(hi)
        entry.percentTransparent = 100.0
    except AttributeError:          # Qt6/QGIS4 spelling
        entry.setMin(float(lo))
        entry.setMax(float(hi))
        entry.setPercentTransparent(100.0)
    transparency.setTransparentSingleValuePixelList([entry])
    renderer.setRasterTransparency(transparency)


def style_depth(layer, min_depth=0.01):
    """Blue depth ramp with everything below `min_depth` fully transparent."""
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(), 1, _shader(DEPTH_CLASSES))
    # cover the dry 0.000 cells and anything below the display threshold
    _transparent_range(renderer, -0.001, min_depth)
    layer.setRenderer(renderer)
    layer.triggerRepaint()
    return layer


#: sequential ramps for maps that are not depths (fractions of the band's range)
UNCERTAINTY_RAMP = [(0.0, "#efedf5"), (0.5, "#9e9ac8"), (1.0, "#3f007d")]
ONSET_RAMP = [(0.0, "#7f0000"), (0.5, "#fc8d59"), (1.0, "#fff7ec")]


def style_ramp(layer, ramp, band=1, transparent_below=None):
    """Stretch `ramp` over one band's range; optionally hide values below a threshold.

    Used for the emulator's uncertainty and onset maps, where a per-layer stretch is
    what is wanted -- unlike depths, these are not compared between layers.
    """
    prov = layer.dataProvider()
    stats = prov.bandStatistics(band)
    lo, hi = stats.minimumValue, stats.maximumValue
    if not hi > lo:
        hi = lo + 1.0
    classes = [(lo + f * (hi - lo), c) for f, c in ramp]
    renderer = QgsSingleBandPseudoColorRenderer(prov, band, _shader(classes))
    if transparent_below is not None:
        _transparent_range(renderer, min(lo, 0.0) - 1.0, transparent_below)
    layer.setRenderer(renderer)
    layer.triggerRepaint()
    return layer


#: fraction of sensitivity runs that flood a cell, fixed 0..1 so maps compare
FREQUENCY_CLASSES = [(0.0, "#fff7bc"), (0.5, "#fe9929"), (1.0, "#662506")]
#: spread of maximum depth across sensitivity runs
SPREAD_RAMP = [(0.0, "#f2f0f7"), (0.5, "#9e9ac8"), (1.0, "#54278f")]


def style_fraction(layer):
    """0..1 on a fixed ramp; cells no run floods are transparent."""
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(), 1, _shader(FREQUENCY_CLASSES))
    _transparent_range(renderer, -1.0, 1e-6)
    layer.setRenderer(renderer)
    layer.triggerRepaint()
    return layer


#: change in maximum depth, m: blue is shallower, red is deeper. Fixed, so maps compare.
CHANGE_CLASSES = [(-1.0, "#053061"), (-0.3, "#4393c3"), (-0.05, "#d1e5f0"), (0.0, "#f7f7f7"),
                  (0.05, "#fddbc7"), (0.3, "#d6604d"), (1.0, "#67001f")]


def style_change(layer, min_change=0.01):
    """Diverging ramp centred on no change; changes under `min_change` are transparent."""
    renderer = QgsSingleBandPseudoColorRenderer(
        layer.dataProvider(), 1, _shader(CHANGE_CLASSES))
    _transparent_range(renderer, -min_change, min_change)
    layer.setRenderer(renderer)
    layer.triggerRepaint()
    return layer


def style_contingency(layer):
    """Hits, false alarms and misses as categories, with readable legend labels."""
    from qgis.core import QgsPalettedRasterRenderer
    from ..core import performance as P
    classes = []
    for code, label, colour, alpha in P.CLASSES:
        c = QColor(colour)
        c.setAlpha(alpha)
        classes.append(QgsPalettedRasterRenderer.Class(code, c, label))
    layer.setRenderer(QgsPalettedRasterRenderer(layer.dataProvider(), 1, classes))
    layer.triggerRepaint()
    return layer


def style_elevation(layer):
    """`.elev`/`.mxe` are already masked with -9999, so nodata alone is enough."""
    prov = layer.dataProvider()
    prov.setNoDataValue(1, gridio.NODATA)
    stats = prov.bandStatistics(1)
    lo, hi = stats.minimumValue, stats.maximumValue
    if hi <= lo:
        hi = lo + 1.0
    classes = [(lo + f * (hi - lo), c) for f, c in ELEV_RAMP]
    layer.setRenderer(QgsSingleBandPseudoColorRenderer(prov, 1, _shader(classes)))
    layer.triggerRepaint()
    return layer


#: what blocks a cell side in the check layer -> line colour
STRUCTURE_COLOURS = (("wall", "#b30000"), ("pond rim", "#08519c"), ("leaky dam", "#8c510a"),
                     ("spillway", "#e08214"), ("culvert", "#1b7837"))


def load_structures(path, project=None):
    """Load a deck's check layer, or refresh the one already in the project."""
    from qgis.core import (QgsCategorizedSymbolRenderer, QgsLineSymbol, QgsPalLayerSettings,
                           QgsRendererCategory, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
    project = project or QgsProject.instance()
    for layer in project.mapLayers().values():
        if layer.source().split("|")[0] == path:
            layer.dataProvider().reloadData()
            layer.triggerRepaint()
            return layer
    layer = QgsVectorLayer(path, "Blocked cell sides", "ogr")
    if not layer.isValid():
        return None
    layer.setRenderer(QgsCategorizedSymbolRenderer("type", [
        QgsRendererCategory(kind, QgsLineSymbol.createSimple(
            {"line_color": colour, "line_width": "0.8"}), kind.capitalize())
        for kind, colour in STRUCTURE_COLOURS]))
    arrows = QgsPalLayerSettings()              # the way a flap valve lets water through
    arrows.fieldName = ("CASE \"one_way\" WHEN 'E' THEN '\u2192' WHEN 'W' THEN '\u2190' "
                        "WHEN 'N' THEN '\u2191' WHEN 'S' THEN '\u2193' END")
    arrows.isExpression = True
    layer.setLabeling(QgsVectorLayerSimpleLabeling(arrows))
    layer.setLabelsEnabled(True)
    project.addMapLayer(layer)
    return layer


def load_raster(path, name, crs=None, kind="depth", min_depth=0.01, write_prj=True):
    """Load one model grid as a styled, georeferenced layer."""
    if write_prj and crs is not None:
        prj = os.path.splitext(path)[0] + ".prj"
        if not os.path.exists(prj):
            gridio.write_prj(prj, crs_to_esri_wkt(crs))
    layer = QgsRasterLayer(path, name, "gdal")
    if not layer.isValid():
        return None
    if crs is not None:
        layer.setCrs(crs)
    if kind == "depth":
        style_depth(layer, min_depth)
    elif kind == "elev":
        style_elevation(layer)
    else:
        layer.dataProvider().setNoDataValue(1, gridio.NODATA)
    return layer


def _t0(start_datetime=None):
    if start_datetime is not None:
        return start_datetime
    return QDateTime(QDate(2000, 1, 1), QTime(0, 0, 0))


def build_series_vrt(paths, vrt_path):
    """Stack a -NNNN series into one multiband VRT.

    One layer with one style and one legend entry beats N layers with N of each, and
    it is what makes the temporal controller usable.
    """
    from osgeo import gdal
    gdal.BuildVRT(vrt_path, list(paths), separate=True)
    return vrt_path if os.path.exists(vrt_path) else None


def load_series(paths, name, crs, saveint, kind="depth",
                min_depth=0.01, start_datetime=None, vrt_dir=None):
    """Load a -NNNN raster series as a single temporal multiband layer."""
    if not paths:
        return None
    if crs is not None:
        for p in paths:
            prj = os.path.splitext(p)[0] + ".prj"
            if not os.path.exists(prj):
                gridio.write_prj(prj, crs_to_esri_wkt(crs))
    vrt_dir = vrt_dir or os.path.dirname(paths[0])
    vrt = build_series_vrt(paths, os.path.join(vrt_dir, "_%s.vrt" % name.replace(" ", "_")))
    if vrt is None:
        return None
    layer = QgsRasterLayer(vrt, name, "gdal")
    if not layer.isValid():
        return None
    if crs is not None:
        layer.setCrs(crs)
    if kind == "depth":
        style_depth(layer, min_depth)
    elif kind == "elev":
        style_elevation(layer)

    try:
        props = layer.temporalProperties()
        props.setMode(raster_temporal_mode("FixedRangePerBand"))
        t0 = _t0(start_datetime)
        ranges = {}
        for i in range(len(paths)):
            ranges[i + 1] = QgsDateTimeRange(
                t0.addSecs(int(i * saveint)), t0.addSecs(int((i + 1) * saveint)))
        props.setFixedRangePerBand(ranges)
        props.setIsActive(True)
    except (AttributeError, TypeError):
        pass       # temporal support is a bonus, not a requirement
    return layer


def load_results(results_dir, resroot, crs, saveint=None, min_depth=0.01,
                 start_datetime=None, project=None, group_name=None, what=None):
    """Discover and load everything a run produced. Returns the layers added."""
    found = R.discover(results_dir, resroot)
    project = project or QgsProject.instance()
    root = project.layerTreeRoot()
    group = root.insertGroup(0, group_name or resroot) if group_name else None
    layers = []

    for ext, path in sorted(found["single"].items()):
        if what and ext not in what:
            continue
        layer = load_raster(path, R.label_for(ext), crs, R.kind_for(ext), min_depth)
        if layer is None:
            continue
        project.addMapLayer(layer, group is None)
        if group is not None:
            group.addLayer(layer)
        layers.append(layer)

    for ext, paths in sorted(found["series"].items()):
        if what and ext not in what:
            continue
        label = "%s (%d steps)" % (R.label_for(ext), len(paths))
        layer = load_series(paths, label, crs, saveint or 1.0,
                            R.kind_for(ext), min_depth, start_datetime)
        if layer is None:
            continue
        project.addMapLayer(layer, group is None)
        if group is not None:
            group.addLayer(layer)
        layers.append(layer)

    return layers


def configure_temporal_controller(iface, n_steps, saveint, start_datetime=None):
    """Point the canvas temporal controller at the run's time span."""
    try:
        controller = iface.mapCanvas().temporalController()
        t0 = _t0(start_datetime)
        controller.setTemporalExtents(
            QgsDateTimeRange(t0, t0.addSecs(int(n_steps * saveint))))
        controller.setFrameDuration(QgsInterval(saveint, temporal_unit_seconds()))
    except (AttributeError, TypeError):
        pass
