"""The films' layers and their map styles."""
import os
import sys

from qgis.core import (QgsBilinearRasterResampler, QgsColorRampShader, QgsCoordinateReferenceSystem,
                       QgsFillSymbol, QgsHillshadeRenderer, QgsLineSymbol, QgsMarkerSymbol, QgsPalLayerSettings, QgsProject,
                       QgsRasterLayer, QgsRasterShader, QgsRectangle, QgsSingleBandPseudoColorRenderer,
                       QgsTextBufferSettings, QgsTextFormat, QgsVectorLayer,
                       QgsVectorLayerSimpleLabeling)
from qgis.PyQt.QtGui import QColor, QFont, QPainter

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "build", "appleby")  # the walkthrough's: prep_data.py
CARLISLE = os.path.join(HERE, "build", "carlisle")  # the Reel's: reel_prep.py
AXE = os.path.join(HERE, "build", "axe")        # the direct-rainfall film's: rain_prep.py

# Appleby: the Eden's floodplain at 119 m up to the hills at 179 m.
TERRAIN = [(118, "#b3cf8c"), (124, "#c4d796"), (132, "#d8d6a0"), (142, "#d3bf8e"),
           (155, "#b8a07c"), (168, "#a59b8f"), (180, "#ece8e1")]
# The River Axe runs from 300 m on the chalk and greensand hills to 2 m at its outlet.
AXE_TERRAIN = [(0, "#b3cf8c"), (25, "#c4d796"), (70, "#d8d6a0"), (130, "#d3bf8e"),
               (190, "#b8a07c"), (250, "#a59b8f"), (310, "#ece8e1")]
# Carlisle: the Eden's floodplain at 7 m in the west and 18 m in the east, hills to 60 m.
CARLISLE_TERRAIN = [(7, "#8fb97a"), (12, "#9cc27c"), (14, "#b3cf8c"), (17, "#c9d998"),
                    (21, "#d8d6a0"), (28, "#d3bf8e"), (38, "#b8a07c")]
# Where decks go: it shows on screen, so no home folder. The space is deliberate.
DECKS = "/Users/Shared/LISFLOOD-FP demo" if sys.platform == "darwin" else "/tmp/LISFLOOD-FP demo"
DEM_NAME = "Appleby DTM (1 m)"
# The town beside the Eden where the flood spreads: the east bank and the meander.
TOWN = QgsRectangle(368060, 520180, 368900, 520720)


def smooth(layer):
    """Bilinear when zoomed in, so a coarse grid does not show its cells."""
    layer.resampleFilter().setZoomedInResampler(QgsBilinearRasterResampler())
    layer.resampleFilter().setZoomedOutResampler(QgsBilinearRasterResampler())
    return layer


def _blend(name):
    mode = getattr(QPainter, "CompositionMode", QPainter)
    return getattr(mode, name)


def dem(path=None, name=DEM_NAME, stops=TERRAIN):
    layer = QgsRasterLayer(path or os.path.join(DATA, "dem.tif"), name)
    shader = QgsColorRampShader()
    shader.setColorRampType(QgsColorRampShader.Type.Interpolated)
    shader.setColorRampItemList([QgsColorRampShader.ColorRampItem(v, QColor(c), "%g m" % v)
                                 for v, c in stops])
    raster_shader = QgsRasterShader()
    raster_shader.setRasterShaderFunction(shader)
    layer.setRenderer(QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, raster_shader))
    return smooth(layer)


def hillshade(path=None, z_factor=2.5):
    layer = QgsRasterLayer(path or os.path.join(DATA, "dem.tif"), "Hillshade")
    renderer = QgsHillshadeRenderer(layer.dataProvider(), 1, 315, 40)
    renderer.setZFactor(z_factor)
    renderer.setMultiDirectional(True)
    layer.setRenderer(renderer)
    layer.setBlendMode(_blend("CompositionMode_Multiply"))
    layer.setOpacity(0.6)
    return smooth(layer)


def inflow():
    layer = QgsVectorLayer(os.path.join(DATA, "inflow.gpkg"), "Inflow point", "ogr")
    layer.renderer().setSymbol(QgsMarkerSymbol.createSimple(
        {"name": "circle", "color": "#1764ab", "outline_color": "#ffffff",
         "outline_width": "0.6", "size": "4.2"}))
    settings = QgsPalLayerSettings()
    settings.fieldName = "name"
    text = QgsTextFormat()
    font = QFont("Helvetica Neue" if sys.platform == "darwin" else "Inter")
    font.setBold(True)
    text.setFont(font)
    text.setSize(10)
    text.setColor(QColor("#0d3c6e"))
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(1.2)
    buffer.setColor(QColor(255, 255, 255, 230))
    text.setBuffer(buffer)
    settings.setFormat(text)
    settings.dist = 2.5
    try:
        settings.placement = QgsPalLayerSettings.Placement.OverPoint
    except AttributeError:
        settings.placement = QgsPalLayerSettings.OverPoint
    settings.quadOffset = getattr(QgsPalLayerSettings, "QuadrantLeft", 3)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    return layer


def _add(layers):
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:27700"))
    for layer in layers:
        assert layer.isValid(), layer.name()
    project.addMapLayers(layers, False)
    root = project.layerTreeRoot()
    for layer in layers:
        root.addLayer(layer)
    return {layer.name(): layer for layer in layers}


def load_project():
    """The walkthrough's layers, in Layers-panel order (top first)."""
    return _add([inflow(), hillshade(), dem()])


def load_axe():
    """The direct-rainfall film's project: the River Axe DEM, trimmed at its outlet, and its hillshade."""
    path = os.path.join(AXE, "dem.tif")
    return _add([hillshade(path), dem(path, "River Axe DEM (20 m)", AXE_TERRAIN)])


def outline():
    """The made-up observed extent, for the calibration: a plain dashed line."""
    layer = QgsVectorLayer(os.path.join(CARLISLE, "outline.gpkg"), "Observed outline (made up)", "ogr")
    layer.renderer().setSymbol(QgsFillSymbol.createSimple(
        {"style": "no", "outline_color": "#7a1f4b", "outline_width": "0.5", "outline_style": "dash"}))
    return layer


def scheme():
    """The made-up flood scheme, {the panel's name for it: layer}: see reel_prep.py."""
    path = os.path.join(CARLISLE, "scheme.gpkg")
    looks = (
        ("WALLS", "walls", "Flood wall (made up)", QgsLineSymbol, {"line_color": "#b3261e", "line_width": "1.3"}),
        ("GROUND", "ground", "Lowered floodplain (made up)", QgsFillSymbol,
         {"color": "46,125,50,50", "outline_color": "#1b5e20", "outline_width": "0.7"}),
        ("CULVERTS", "culverts", "Flapped outfall (made up)", QgsLineSymbol,
         {"line_color": "#f9a825", "line_width": "1.8"}))
    layers = {}
    for key, table, name, symbol, look in looks:
        layer = QgsVectorLayer("%s|layername=%s" % (path, table), name, "ogr")
        assert layer.isValid(), name
        layer.renderer().setSymbol(symbol.createSimple(look))
        layers[key] = layer
    return layers


def load_carlisle(name):
    """The Reel's project: Carlisle's terrain and the made-up hydrograph, a table."""
    path = os.path.join(CARLISLE, "dem.tif")
    table = QgsVectorLayer("file://%s?delimiter=,&detectTypes=yes&geomType=none"
                           % os.path.join(CARLISLE, "hydrograph.csv"), "Hydrograph (made up)", "delimitedtext")
    return _add([table, hillshade(path, 2.0), dem(path, name, CARLISLE_TERRAIN)])
