"""Predict a maximum-depth map from a trained emulator."""

from qgis.core import (QgsProcessingException, QgsProcessingLayerPostProcessorInterface,
                       QgsProcessingOutputString, QgsProcessingParameterBoolean,
                       QgsProcessingParameterEnum, QgsProcessingParameterFile,
                       QgsProcessingParameterNumber,
                       QgsProcessingParameterRasterDestination)

from ..core import emulator as E
from ..gis import emulator_io as EIO
from ..gis.loader import style_depth
from .base import LisfloodAlgorithm


class _DepthStyler(QgsProcessingLayerPostProcessorInterface):
    """Gives a predicted depth layer the plugin's depth style when it is loaded."""

    instance = None

    def postProcessLayer(self, layer, context, feedback):
        style_depth(layer)

    @staticmethod
    def create():
        # Processing does not take ownership, so the styler must outlive the run
        _DepthStyler.instance = _DepthStyler()
        return _DepthStyler.instance


class PredictEmulatorAlgorithm(LisfloodAlgorithm):
    GROUP = "Emulator"
    GROUP_ID = "emulator"

    EMULATOR = "EMULATOR"
    INFLOW = "INFLOW"
    RAIN = "RAIN"
    METHOD = "METHOD"
    ALLOW_EXTRAPOLATION = "ALLOW_EXTRAPOLATION"
    OUTPUT = "OUTPUT"
    OUTPUT_SD = "OUTPUT_SD"

    def name(self):
        return "predictemulator"

    def displayName(self):
        return self.tr("Predict flood depth with emulator")

    def shortHelpString(self):
        return self.tr(
            "Predicts the maximum flood depth for an inflow and/or rainfall rate from "
            "an emulator built by 'Train flood emulator', in seconds rather than a "
            "model run.\n\n"
            "Give a value for each variable the emulator was trained on: the combined "
            "peak inflow in m3/s and the peak rainfall in mm/hr. Values outside the "
            "training range are refused unless extrapolation is allowed, because the "
            "emulator knows only what the model did between the runs it saw.\n\n"
            "The standard deviation map is produced by the Gaussian process only.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile(
            self.EMULATOR, self.tr("Emulator (emulator.json)"),
            fileFilter="Emulator (emulator.json)"))
        self.addParameter(QgsProcessingParameterNumber(
            self.INFLOW, self.tr("Combined peak inflow (m3/s)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=None, minValue=0.0,
            optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.RAIN, self.tr("Peak rainfall (mm/hr)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=None, minValue=0.0,
            optional=True))
        self.addParameter(QgsProcessingParameterEnum(
            self.METHOD, self.tr("Method"),
            options=[self.tr("As chosen for the emulator")] +
                    [E.LABELS[m] for m in E.METHODS],
            defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(
            self.ALLOW_EXTRAPOLATION,
            self.tr("Allow extrapolation beyond the training runs"), defaultValue=False))
        self.addParameter(QgsProcessingParameterRasterDestination(
            self.OUTPUT, self.tr("Predicted maximum depth")))
        self.addParameter(QgsProcessingParameterRasterDestination(
            self.OUTPUT_SD, self.tr("Standard deviation (Gaussian process only)"),
            optional=True, createByDefault=False))
        self.addOutput(QgsProcessingOutputString("METHOD", self.tr("Method used")))

    def processAlgorithm(self, parameters, context, feedback):
        path = EIO.manifest_path(self.parameterAsFile(parameters, self.EMULATOR, context))
        values = {}
        for key, name in ((self.INFLOW, "inflow"), (self.RAIN, "rain")):
            if parameters.get(key) not in (None, ""):
                values[name] = self.parameterAsDouble(parameters, key, context)
        choice = self.parameterAsEnum(parameters, self.METHOD, context)
        method = None if choice == 0 else E.METHODS[choice - 1]
        allow = self.parameterAsBoolean(parameters, self.ALLOW_EXTRAPOLATION, context)
        try:
            depth, sd, method, training = EIO.predict(path, values, method, allow)
        except (E.EmulatorError, EIO.EmulatorIOError, OSError, ValueError) as exc:
            raise QgsProcessingException(str(exc))
        if allow:
            ranges = training.ranges()
            outside = [v for v in training.variables
                       if not ranges[v][0] <= values[v] <= ranges[v][1]]
            if outside:
                feedback.pushWarning(
                    "Extrapolating beyond the training runs for %s: treat the result "
                    "with caution." % ", ".join(E.NAMES[v].lower() for v in outside))

        name = EIO.prediction_name(training, values, method)
        out_path = self.parameterAsOutputLayer(parameters, self.OUTPUT, context)
        EIO.write_prediction(out_path, depth, training, name)
        feedback.pushInfo("%s: wet area %.0f m2, deepest %.2f m."
                          % (name, float((depth >= training.wet).sum())
                             * training.spec.cellsize ** 2, float(depth.max())))
        if context.willLoadLayerOnCompletion(out_path):
            context.layerToLoadOnCompletionDetails(out_path).setPostProcessor(
                _DepthStyler.create())
        results = {self.OUTPUT: out_path, "METHOD": method, self.OUTPUT_SD: None}

        sd_path = self.parameterAsOutputLayer(parameters, self.OUTPUT_SD, context)
        if sd_path:
            if sd is None:
                feedback.pushWarning("%s gives no uncertainty; only the Gaussian "
                                     "process does." % E.LABELS[method])
            else:
                EIO.write_prediction(sd_path, sd, training, "Standard deviation (m)")
                results[self.OUTPUT_SD] = sd_path
        return results
