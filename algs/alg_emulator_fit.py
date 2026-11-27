"""Refit an emulator with another method, without re-running the model."""

from qgis.core import (QgsProcessingException, QgsProcessingMultiStepFeedback,
                       QgsProcessingOutputNumber, QgsProcessingOutputString,
                       QgsProcessingParameterBoolean, QgsProcessingParameterEnum,
                       QgsProcessingParameterFile, QgsProcessingParameterNumber)

from ..core import emulator as E
from ..gis import emulator_io as EIO
from ..qt_compat import advanced_flag
from .base import LisfloodAlgorithm

ALL = "all"


def report(manifest):
    """A plain-text table of every fitted method's cross-validation scores."""
    rows = ["%-26s %9s %9s %6s  %s" % ("Method", "RMSE (m)", "Bias (m)", "CSI", "Worst")]
    for method in E.METHODS:
        info = manifest.get("fits", {}).get(method)
        if not info:
            continue
        s = info.get("cv", {}).get("summary", {})
        mark = " *" if manifest.get("active") == method else ""
        if "rmse" in s:
            rows.append("%-26s %9.3f %+9.3f %6.3f  %s"
                        % (E.LABELS[method] + mark, s["rmse"], s["bias"], s["csi"],
                           s["worst"]))
        else:
            rows.append("%-26s %s" % (E.LABELS[method] + mark,
                                      s.get("note", "not cross-validated")))
    return "\n".join(rows)


class FitEmulatorAlgorithm(LisfloodAlgorithm):
    GROUP = "Emulator"
    GROUP_ID = "emulator"

    EMULATOR = "EMULATOR"
    METHOD = "METHOD"
    MAKE_ACTIVE = "MAKE_ACTIVE"
    WET_THRESHOLD = "WET_THRESHOLD"

    def name(self):
        return "fitemulator"

    def displayName(self):
        return self.tr("Fit flood emulator")

    def shortHelpString(self):
        return self.tr(
            "Fits a trained emulator with a different statistical method, or with all "
            "of them, and scores each one by predicting held-out runs from the rest. "
            "No model runs are needed: the maximum depths of the training runs are "
            "already stored with the emulator.\n\n"
            "With one variable, each interior run is held out in turn (predicting the "
            "lowest or highest run would be extrapolation). With both, each interior "
            "level of a variable is held out, because removing a single run would "
            "break the grid. Either way the gap between runs doubles at the held-out "
            "point, so the scores are pessimistic.\n\n"
            "RMSE and bias are over cells wet in either the prediction or the model "
            "run. CSI is the critical success index of the flooded area: 1 is a "
            "perfect match, 0 no overlap.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile(
            self.EMULATOR, self.tr("Emulator (emulator.json)"),
            fileFilter="Emulator (emulator.json)"))
        self.addParameter(QgsProcessingParameterEnum(
            self.METHOD, self.tr("Method"),
            options=[self.tr("All applicable methods")] + [E.LABELS[m] for m in E.METHODS],
            defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(
            self.MAKE_ACTIVE,
            self.tr("Use this method for predictions (ignored for 'All')"),
            defaultValue=True))
        wet = QgsProcessingParameterNumber(
            self.WET_THRESHOLD, self.tr("Wet depth threshold (m, empty = as trained)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=None, minValue=0.0,
            optional=True)
        wet.setFlags(wet.flags() | advanced_flag())
        self.addParameter(wet)
        self.addOutput(QgsProcessingOutputString("METHOD", self.tr("Active method")))
        self.addOutput(QgsProcessingOutputNumber("RMSE", self.tr("Cross-validated RMSE (m)")))
        self.addOutput(QgsProcessingOutputNumber("CSI", self.tr("Cross-validated CSI")))
        self.addOutput(QgsProcessingOutputString("REPORT", self.tr("Comparison")))

    def processAlgorithm(self, parameters, context, feedback):
        path = EIO.manifest_path(self.parameterAsFile(parameters, self.EMULATOR, context))
        choice = self.parameterAsEnum(parameters, self.METHOD, context)
        wet = parameters.get(self.WET_THRESHOLD)
        wet = None if wet in (None, "") else self.parameterAsDouble(
            parameters, self.WET_THRESHOLD, context)
        try:
            training = EIO.Training(path)
        except (EIO.EmulatorIOError, E.EmulatorError, OSError, ValueError) as exc:
            raise QgsProcessingException(str(exc))

        methods = (E.applicable(len(training.variables)) if choice == 0
                   else [E.METHODS[choice - 1]])
        make_active = choice != 0 and self.parameterAsBoolean(
            parameters, self.MAKE_ACTIVE, context)
        steps = QgsProcessingMultiStepFeedback(len(methods), feedback)
        summaries = {}
        for i, method in enumerate(methods):
            if feedback.isCanceled():
                break
            steps.setCurrentStep(i)
            feedback.pushInfo("")
            feedback.pushInfo(E.LABELS[method])
            try:
                summaries[method] = EIO.fit_method(path, method, wet=wet,
                                                   make_active=make_active,
                                                   feedback=steps)
            except (E.EmulatorError, EIO.EmulatorIOError) as exc:
                if len(methods) == 1:
                    raise QgsProcessingException(str(exc))
                feedback.reportError("%s: %s" % (E.LABELS[method], exc))
            wet = None                    # only the first fit needs to change it

        manifest = E.load_manifest(path)
        table = report(manifest)
        feedback.pushInfo("")
        for line in table.splitlines():
            feedback.pushInfo(line)
        active = manifest.get("active")
        summary = summaries.get(active) or (
            manifest.get("fits", {}).get(active, {}).get("cv", {}).get("summary", {}))
        return {"METHOD": active, "RMSE": summary.get("rmse"), "CSI": summary.get("csi"),
                "REPORT": table}
