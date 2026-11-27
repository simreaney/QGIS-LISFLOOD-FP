"""Export a rainfall emulator as a surface-water flood forecast web page."""

from qgis.core import (QgsProcessingException, QgsProcessingOutputFile,
                       QgsProcessingOutputNumber, QgsProcessingParameterCrs,
                       QgsProcessingParameterEnum, QgsProcessingParameterFile,
                       QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterNumber, QgsProcessingParameterString)

from ..core import emulator as E
from ..core import forecast as F
from ..gis import emulator_io as EIO
from ..gis import forecast_page as FP
from ..qt_compat import advanced_flag
from .base import LisfloodAlgorithm


class ExportForecastPageAlgorithm(LisfloodAlgorithm):
    GROUP = "Emulator"
    GROUP_ID = "emulator"

    EMULATOR = "EMULATOR"
    TITLE = "TITLE"
    MODEL = "MODEL"
    THRESHOLD = "THRESHOLD"
    ALERT_AREA = "ALERT_AREA"
    INFLOW = "INFLOW"
    METHOD = "METHOD"
    WINDOW = "WINDOW"
    CRS = "CRS"
    MAX_PIXELS = "MAX_PIXELS"
    OUTPUT = "OUTPUT"

    def name(self):
        return "exportforecast"

    def displayName(self):
        return self.tr("Export flood forecast webpage")

    def shortHelpString(self):
        return self.tr(
            "Builds a web page that forecasts surface-water flooding for the emulator's "
            "area, in the manner of ManyFEWS. When the page is opened, the browser fetches "
            "the latest rainfall forecast from Open-Meteo for the middle of the area, takes "
            "each forecast's heaviest spell of rain, and maps the flooding it would cause "
            "from depth maps the emulator predicted at export. No server is needed: the "
            "folder holds index.html and flood-data.js, which work opened from disk or "
            "put on any static host such as GitHub Pages.\n\n"
            "The emulator must have been trained on rainfall. A spell is the heaviest "
            "mean rate over as many hours as the training storm lasted, read from the "
            "training runs. Use a constant rate on the Model tab for the closest match.\n\n"
            "The page maps flood depth at the median or 90th percentile of the forecasts, "
            "and the chance of flooding (the share of forecasts that flood each spot). It "
            "flags flooding when more than the alert area is deeper than the flood depth. "
            "Ensembles give that chance; convection-permitting models (ICON-D2 over "
            "central Europe, MOGREPS-UK over the UK) show heavy showers best but reach only "
            "two to five days ahead. Viewers can switch model on the page.\n\n"
            "Rainfall forecasts are from Open-Meteo.com (CC BY 4.0), free for "
            "non-commercial use.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile(
            self.EMULATOR, self.tr("Emulator (emulator.json)"),
            fileFilter="Emulator (emulator.json)"))
        self.addParameter(QgsProcessingParameterString(
            self.TITLE, self.tr("Page title"), defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterEnum(
            self.MODEL, self.tr("Forecast shown first"),
            options=[label for _, label in F.MODELS], defaultValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            self.THRESHOLD, self.tr("Flood depth (m): shallower water is not flooding"),
            type=QgsProcessingParameterNumber.Double, defaultValue=F.DEFAULT_DEPTH,
            minValue=0.001))
        self.addParameter(QgsProcessingParameterNumber(
            self.ALERT_AREA, self.tr("Flag flooding when more than this floods (ha)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=F.DEFAULT_ALERT_HA,
            minValue=0.0))
        self.addParameter(QgsProcessingParameterNumber(
            self.INFLOW, self.tr("River inflow to hold (m3/s, empty = lowest trained)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=None, minValue=0.0,
            optional=True))
        self.addParameter(QgsProcessingParameterFolderDestination(
            self.OUTPUT, self.tr("Web page folder")))
        for param in (
            QgsProcessingParameterEnum(
                self.METHOD, self.tr("Method"),
                options=[self.tr("As chosen for the emulator")] +
                        [E.LABELS[m] for m in E.METHODS], defaultValue=0),
            QgsProcessingParameterNumber(
                self.WINDOW, self.tr("Rainfall spell (hours, empty = training storm)"),
                type=QgsProcessingParameterNumber.Integer, defaultValue=None, minValue=1,
                maxValue=240, optional=True),
            QgsProcessingParameterCrs(
                self.CRS, self.tr("Grid CRS (only if the emulator has none)"),
                optional=True),
            QgsProcessingParameterNumber(
                self.MAX_PIXELS, self.tr("Most web-map pixels"),
                type=QgsProcessingParameterNumber.Integer, defaultValue=F.MAX_PIXELS,
                minValue=10000),
        ):
            param.setFlags(param.flags() | advanced_flag())
            self.addParameter(param)
        self.addOutput(QgsProcessingOutputFile("PAGE", self.tr("Web page")))
        self.addOutput(QgsProcessingOutputNumber("SIZE_MB", self.tr("Size (MB)")))

    def processAlgorithm(self, parameters, context, feedback):
        path = EIO.manifest_path(self.parameterAsFile(parameters, self.EMULATOR, context))
        folder = self.parameterAsString(parameters, self.OUTPUT, context)
        choice = self.parameterAsEnum(parameters, self.METHOD, context)
        method = None if choice == 0 else E.METHODS[choice - 1]

        def optional(key, as_int=False):
            if parameters.get(key) in (None, ""):
                return None
            return (self.parameterAsInt if as_int else self.parameterAsDouble)(
                parameters, key, context)

        crs = self.parameterAsCrs(parameters, self.CRS, context)
        crs_info = EIO.crs_to_dict(crs) if crs is not None and crs.isValid() else None

        def say(text, level=0):
            (feedback.pushWarning if level else feedback.pushInfo)(text)

        try:
            result = FP.build(
                path, folder,
                title=self.parameterAsString(parameters, self.TITLE, context) or "",
                model=F.MODEL_IDS[self.parameterAsEnum(parameters, self.MODEL, context)],
                window_hours=optional(self.WINDOW, as_int=True),
                threshold=self.parameterAsDouble(parameters, self.THRESHOLD, context),
                alert_ha=self.parameterAsDouble(parameters, self.ALERT_AREA, context),
                inflow=optional(self.INFLOW), method=method, crs_info=crs_info,
                max_pixels=self.parameterAsInt(parameters, self.MAX_PIXELS, context),
                say=say)
        except (F.ForecastError, E.EmulatorError, EIO.EmulatorIOError, OSError,
                ValueError) as exc:
            raise QgsProcessingException(str(exc))
        feedback.pushInfo("Web page written to %s. Open it in a browser, or put the "
                          "folder on any web host." % result["page"])
        return {self.OUTPUT: folder, "PAGE": result["page"], "SIZE_MB": result["size_mb"]}
