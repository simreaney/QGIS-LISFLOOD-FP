"""Export a finished run as a 3D animation of the water flowing."""

import os

from qgis.core import (QgsProcessing, QgsProcessingException, QgsProcessingOutputNumber,
                       QgsProcessingOutputString, QgsProcessingParameterBoolean,
                       QgsProcessingParameterCrs, QgsProcessingParameterDateTime,
                       QgsProcessingParameterFile, QgsProcessingParameterFileDestination,
                       QgsProcessingParameterMultipleLayers, QgsProcessingParameterNumber,
                       QgsProcessingParameterString)
from qgis.PyQt.QtCore import QThread

from ..core import flow as F
from ..gis import flow_page as FP
from ..qt_compat import advanced_flag, enum_value
from .base import LisfloodAlgorithm


class ExportFlowAnimationAlgorithm(LisfloodAlgorithm):
    GROUP = "Results"
    GROUP_ID = "results"

    FOLDER = "FOLDER"
    RESROOT = "RESROOT"
    TITLE = "TITLE"
    DRAPE = "DRAPE"
    MIN_DEPTH = "MIN_DEPTH"
    START = "START"
    PAR_FILE = "PAR_FILE"
    DEM_FILE = "DEM_FILE"
    SAVEINT = "SAVEINT"
    CRS = "CRS"
    CROP = "CROP"
    MAX_CELLS = "MAX_CELLS"
    MAX_FRAMES = "MAX_FRAMES"
    IMAGE_SIZE = "IMAGE_SIZE"
    OUTPUT = "OUTPUT"

    def __init__(self):
        super(ExportFlowAnimationAlgorithm, self).__init__()
        self._layers = []

    def name(self):
        return "exportflow"

    def displayName(self):
        return self.tr("Export flow animation")

    def shortHelpString(self):
        return self.tr(
            "Makes a 3D animation of a finished run as one web page. The flood rises and "
            "falls over the terrain, and particles drift on the water with trails behind "
            "them, so you can see where it is going and how fast.\n\n"
            "Open the page in a browser. It needs no server and no internet connection, so "
            "it can be emailed or put on any web host. On the page you can turn and zoom "
            "the view, colour the water by depth or speed, click a point to follow its "
            "depth and speed, and save an image or a video.\n\n"
            "The run must have saved depth grids at intervals. For the model's own "
            "velocities, also choose the Velocity output when building the deck. With "
            "Discharge only, velocities are worked out from the discharge. With neither, "
            "they are estimated from the slope of the water, and the page says so.\n\n"
            "Maps to drape are drawn over the terrain in place of the shaded relief: an "
            "aerial photo or a street map, for example. They become part of the page, so "
            "check that their licence lets you share them.")

    def initAlgorithm(self, config=None):
        number = QgsProcessingParameterNumber
        self.addParameter(QgsProcessingParameterFile(
            self.FOLDER, self.tr("Results folder"),
            behavior=enum_value(QgsProcessingParameterFile, "Behavior.Folder", "Folder")))
        self.addParameter(QgsProcessingParameterString(
            self.RESROOT, self.tr("Results prefix"), defaultValue="res"))
        self.addParameter(QgsProcessingParameterString(
            self.TITLE, self.tr("Title"), defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterMultipleLayers(
            self.DRAPE, self.tr("Maps to drape over the terrain"),
            enum_value(QgsProcessing, "SourceType.TypeMapLayer", "TypeMapLayer"),
            optional=True))
        self.addParameter(number(
            self.MIN_DEPTH, self.tr("Hide water shallower than (m)"), type=number.Double,
            defaultValue=F.DEFAULT_DEPTH, minValue=0.001))
        self.addParameter(QgsProcessingParameterDateTime(
            self.START, self.tr("Date and time at the start of the run"), optional=True))
        self.addParameter(QgsProcessingParameterFileDestination(
            self.OUTPUT, self.tr("Flow animation"), fileFilter="HTML (*.html)"))
        for param in (
            QgsProcessingParameterFile(
                self.PAR_FILE, self.tr("Parameter file (found beside the results if empty)"),
                fileFilter="LISFLOOD-FP (*.par);;All files (*)", optional=True),
            QgsProcessingParameterFile(
                self.DEM_FILE, self.tr("DEM as run, .asc (from the parameter file if empty)"),
                fileFilter="ESRI ASCII grid (*.asc *.txt);;All files (*)", optional=True),
            number(self.SAVEINT, self.tr("Save interval (s, from the parameter file if empty)"),
                   type=number.Double, defaultValue=None, minValue=0.001, optional=True),
            QgsProcessingParameterCrs(
                self.CRS, self.tr("Grid CRS (from the deck if empty)"), optional=True),
            QgsProcessingParameterBoolean(
                self.CROP, self.tr("Show only the area around the flood"), defaultValue=True),
            number(self.MAX_CELLS, self.tr("Most cells to draw"), type=number.Integer,
                   defaultValue=F.MAX_CELLS, minValue=1000, maxValue=2000000),
            number(self.MAX_FRAMES, self.tr("Most saved moments to use"), type=number.Integer,
                   defaultValue=F.MAX_FRAMES, minValue=2),
            number(self.IMAGE_SIZE, self.tr("Size of the draped map (pixels)"),
                   type=number.Integer, defaultValue=FP.IMAGE_SIZE, minValue=256,
                   maxValue=8192),
        ):
            param.setFlags(param.flags() | advanced_flag())
            self.addParameter(param)
        self.addOutput(QgsProcessingOutputNumber("SIZE_MB", self.tr("Size (MB)")))
        self.addOutput(QgsProcessingOutputString("SOURCE", self.tr("Where velocity came from")))

    def prepareAlgorithm(self, parameters, context, feedback):
        # layers belong to the main thread, which this runs on; the drawing happens on a
        # worker thread, so hand it copies that belong to no thread yet
        self._layers = []
        for layer in self.parameterAsLayerList(parameters, self.DRAPE, context) or []:
            copy = layer.clone()
            copy.moveToThread(None)
            self._layers.append(copy)
        return True

    def processAlgorithm(self, parameters, context, feedback):
        for layer in self._layers:
            layer.moveToThread(QThread.currentThread())
        folder = self.parameterAsFile(parameters, self.FOLDER, context)
        if not folder or not os.path.isdir(folder):
            raise QgsProcessingException(self.tr("No results folder given."))
        path = self.parameterAsFileOutput(parameters, self.OUTPUT, context)
        start = ""
        if parameters.get(self.START) not in (None, ""):
            when = self.parameterAsDateTime(parameters, self.START, context)
            if when.isValid():
                start = when.toString("yyyy-MM-ddTHH:mm:ss")
        saveint = None
        if parameters.get(self.SAVEINT) not in (None, ""):
            saveint = self.parameterAsDouble(parameters, self.SAVEINT, context)

        def say(text, level=0):
            (feedback.pushWarning if level else feedback.pushInfo)(text)

        try:
            result = FP.build(
                folder, path,
                resroot=self.parameterAsString(parameters, self.RESROOT, context) or "res",
                par_path=self.parameterAsFile(parameters, self.PAR_FILE, context) or None,
                dem_path=self.parameterAsFile(parameters, self.DEM_FILE, context) or None,
                saveint=saveint, crs=self.parameterAsCrs(parameters, self.CRS, context),
                title=self.parameterAsString(parameters, self.TITLE, context) or "",
                start=start, layers=self._layers,
                image_size=self.parameterAsInt(parameters, self.IMAGE_SIZE, context),
                min_depth=self.parameterAsDouble(parameters, self.MIN_DEPTH, context),
                max_cells=self.parameterAsInt(parameters, self.MAX_CELLS, context),
                max_frames=self.parameterAsInt(parameters, self.MAX_FRAMES, context),
                crop=self.parameterAsBool(parameters, self.CROP, context),
                transform_context=context.transformContext(), say=say,
                progress=lambda share: feedback.setProgress(100.0 * share),
                cancelled=feedback.isCanceled)
        except (F.FlowError, OSError) as exc:
            if feedback.isCanceled():
                return {}
            raise QgsProcessingException(str(exc))
        finally:
            self._layers = []
        feedback.setProgress(100)
        feedback.pushInfo("Open %s in a web browser to watch it." % path)
        return {self.OUTPUT: path, "SIZE_MB": result["size_mb"], "SOURCE": result["source"]}
