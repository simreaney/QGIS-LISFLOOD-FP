"""
Export a finished run as a flow animation: the QGIS half.

core/flow.py reads the grids and packs them; this module finds the CRS, draws the map
that is draped over the terrain, and names the page.
"""

import base64
import os
import re
import time

from qgis.core import (QgsCoordinateReferenceSystem, QgsMapRendererCustomPainterJob,
                       QgsMapSettings, QgsRectangle)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QSize
from qgis.PyQt.QtGui import QColor, QImage, QPainter

from ..core import flow as F
from ..qt_compat import enum_value
from .loader import DEPTH_CLASSES

DEFAULT_NAME = "flow_animation.html"
IMAGE_SIZE = 2560           # pixels along the longer side of the draped map


def crs_of(run):
    """The run's CRS, from the .prj beside its terrain or its results."""
    beside = [run.dem_path] + [run.series[".wd"][n] for n in run.numbers[:1]]
    for path in beside:
        prj = os.path.splitext(path)[0] + ".prj"
        if os.path.exists(prj):
            try:
                with open(prj) as fh:
                    crs = QgsCoordinateReferenceSystem.fromWkt(fh.read())
            except (OSError, UnicodeDecodeError):
                continue
            if crs.isValid():
                return crs
    return QgsCoordinateReferenceSystem()


def credit_of(layers):
    """What the layers say about who made them, for the page's credits."""
    found = []
    for layer in layers:
        texts = []
        try:
            texts = list(layer.metadata().rights())
        except AttributeError:
            pass
        if not any(texts):
            try:
                texts = [layer.serverProperties().attribution()]       # QGIS 3.38 and later
            except AttributeError:
                texts = [layer.attribution()]
        for text in texts:
            text = re.sub(r"<[^>]+>", "", text or "").strip()
            if text and text not in found:
                found.append(text)
    return "; ".join(found)


def draw_map(layers, crs, bounds, size=IMAGE_SIZE, transform_context=None):
    """Draw layers over `bounds` (xmin, ymin, xmax, ymax) as a JPEG data: URI."""
    xmin, ymin, xmax, ymax = bounds
    per_pixel = max(xmax - xmin, ymax - ymin) / float(size)
    width = max(int(round((xmax - xmin) / per_pixel)), 1)
    height = max(int(round((ymax - ymin) / per_pixel)), 1)
    settings = QgsMapSettings()
    settings.setLayers(layers)                 # the first is drawn on top
    settings.setDestinationCrs(crs)
    if transform_context is not None:
        settings.setTransformContext(transform_context)
    settings.setOutputSize(QSize(width, height))
    settings.setOutputDpi(96)
    settings.setExtent(QgsRectangle(xmin, ymin, xmax, ymax))
    settings.setBackgroundColor(QColor("#7d8a70"))
    image = QImage(QSize(width, height), enum_value(
        QImage, "Format.Format_ARGB32_Premultiplied", "Format_ARGB32_Premultiplied"))
    image.fill(settings.backgroundColor())
    painter = QPainter(image)
    try:
        job = QgsMapRendererCustomPainterJob(settings, painter)
        job.renderSynchronously()
        problems = ["%s: %s" % (e.layerID, e.message) for e in job.errors()]
    finally:
        painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(enum_value(QIODevice, "OpenModeFlag.WriteOnly", "WriteOnly"))
    if not image.convertToFormat(enum_value(
            QImage, "Format.Format_RGB32", "Format_RGB32")).save(buffer, "JPEG", 86):
        raise F.FlowError("The map to drape over the terrain could not be saved.")
    buffer.close()
    text = base64.b64encode(bytes(data)).decode("ascii")
    return "data:image/jpeg;base64," + text, problems


def build(results_dir, path, resroot="res", par_path=None, dem_path=None, saveint=None,
          crs=None, title="", start="", layers=(), image_size=IMAGE_SIZE,
          min_depth=F.DEFAULT_DEPTH, max_cells=F.MAX_CELLS, max_frames=F.MAX_FRAMES,
          crop=True, transform_context=None, say=None, progress=None, cancelled=None):
    """Write the animation of one run to `path`. Returns a dict describing it.

    `say(text, level)` receives progress (level 0) and warnings (level 1).
    """
    def tell(text, level=0):
        if say is not None:
            say(text, level)

    geographic = crs is not None and crs.isValid() and crs.isGeographic()
    run = F.Run(results_dir, resroot, par_path=par_path, dem_path=dem_path, saveint=saveint,
                geographic=geographic)
    if crs is None or not crs.isValid():
        crs = crs_of(run)
        if crs.isValid() and crs.isGeographic() and run.dx == run.spec.cellsize:
            run = F.Run(results_dir, resroot, par_path=par_path, dem_path=dem_path,
                        saveint=saveint, geographic=True)
    tell("Reading %d saved grids, %s..." % (len(run.numbers), F.gridio.describe(run.spec)))
    meta, blobs = F.prepare(run, min_depth=min_depth, max_cells=max_cells,
                            max_frames=max_frames, crop=crop, say=tell, progress=progress,
                            cancelled=cancelled)

    image, credit = None, ""
    if layers:
        if not crs.isValid():
            tell("The run has no coordinate reference system, so no map can be draped over "
                 "it. Give the grid's CRS.", 1)
        else:
            tell("Drawing the map to drape over the terrain...")
            image, problems = draw_map(layers, crs, meta["grid"]["bounds"], image_size,
                                       transform_context)
            for problem in problems:
                tell("The draped map may be incomplete. %s" % problem, 1)
            credit = credit_of(layers)

    deck = os.path.basename(run.deck or os.path.dirname(os.path.abspath(results_dir)))
    meta.update({
        "title": title.strip() or "%s flood" % (
            deck.replace("_", " ").replace("-", " ").strip().capitalize() or "Modelled"),
        "created": time.strftime("%d %B %Y").lstrip("0"),
        "start": start or None,
        "crs": crs.authid() if crs.isValid() else "",
        "image_credit": credit,
        "depth_classes": [[float(v), c] for v, c in DEPTH_CLASSES],
    })
    size = F.write_page(path, meta, blobs, image)
    grid = meta["grid"]
    tell("Animation written: %d moments, %d x %d cells, %.1f MB."
         % (len(meta["times"]), grid["width"], grid["height"], size / 1e6))
    if size > 40e6:
        tell("The page is large, so it may be slow to open or email. Fewer cells or fewer "
             "moments would make it smaller.", 1)
    return {"page": path, "size_mb": size / 1e6, "source": meta["source"], "meta": meta}
