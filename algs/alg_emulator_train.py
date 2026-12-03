"""Train a statistical emulator: run the model over a range of forcing, then fit."""

import os
import time

from qgis.core import (QgsProcessingException, QgsProcessingMultiStepFeedback,
                       QgsProcessingOutputFile, QgsProcessingOutputNumber,
                       QgsProcessingOutputString, QgsProcessingParameterBoolean,
                       QgsProcessingParameterEnum, QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterNumber, QgsProcessingParameterString)

from ..core import emulator as E
from ..gis import emulator_io as EIO
from ..gis import settings
from ..qt_compat import advanced_flag
from . import ensemble
from .alg_build_model import BuildModelAlgorithm

#: what VARIABLES offers, in order
VARIABLE_CHOICES = (["inflow"], ["rain"], ["inflow", "rain"])
VARIABLE_LABELS = ["Inflow", "Rainfall", "Inflow and rainfall"]
_LOAD_ERRORS = (E.EmulatorError, ValueError, KeyError, OSError)


class TrainEmulatorAlgorithm(BuildModelAlgorithm):
    """Everything BuildModelAlgorithm takes, plus the training design."""

    GROUP = "Emulator"
    GROUP_ID = "emulator"

    VARIABLES = "VARIABLES"
    INFLOW_VALUES = "INFLOW_VALUES"
    RAIN_VALUES = "RAIN_VALUES"
    METHOD = "METHOD"
    REUSE_RUNS = "REUSE_RUNS"
    WET_THRESHOLD = "WET_THRESHOLD"
    THREADS = "THREADS"
    EMULATOR = "EMULATOR"

    #: set per scenario by the training loop, so not offered as parameters
    EXCLUDED = (BuildModelAlgorithm.OUTPUT, BuildModelAlgorithm.OUTPUTS_P,
                BuildModelAlgorithm.SAVEINT, BuildModelAlgorithm.INFLOW_PEAK,
                BuildModelAlgorithm.RAIN_PEAK)

    def name(self):
        return "trainemulator"

    def displayName(self):
        return self.tr("Train flood emulator")

    def shortHelpString(self):
        return self.tr(
            "Runs LISFLOOD-FP over a range of inflows, rainfall rates or both, then "
            "fits a statistical model to every cell's maximum depth, so that the depth "
            "for any other inflow or rainfall can be predicted in a second rather than "
            "a model run.\n\n"
            "The model is set up exactly as for 'Build model deck'. Each inflow value "
            "sets the combined peak of the discharge boundaries, keeping their "
            "locations and hydrograph shapes; each rainfall value sets the peak of the "
            "rainfall profile, or a constant rate if there is none. When both vary, "
            "every inflow is run with every rainfall value.\n\n"
            "Methods:\n"
            "- Monotone interpolation: passes through every run and never lets depth "
            "fall as forcing rises. The recommended default. No extrapolation.\n"
            "- Rating curve: depth = a(x - x0)^b above an onset x0. One variable only. "
            "Its onset map shows the forcing at which each cell first floods.\n"
            "- Gaussian process: also gives an uncertainty map.\n"
            "- Polynomial: the per-cell polynomial of floodEm.py, for comparison. One "
            "variable only.\n\n"
            "Each method is checked by predicting held-out runs from the rest. Use "
            "'Fit flood emulator' to try another method without re-running the model.\n\n"
            "With 'Reuse completed runs', a run is skipped when its deck is identical "
            "to one that already completed, so a cancelled training run carries on "
            "where it stopped.")

    def addParameter(self, definition, createOutput=True):
        # BuildModelAlgorithm adds its parameters through self.addParameter, so this
        # drops the ones the training loop sets itself
        if definition.name() in self.EXCLUDED:
            return False
        return super(TrainEmulatorAlgorithm, self).addParameter(definition, createOutput)

    def initAlgorithm(self, config=None):
        super(TrainEmulatorAlgorithm, self).initAlgorithm(config)
        self.addParameter(QgsProcessingParameterEnum(
            self.VARIABLES, self.tr("Vary"), options=VARIABLE_LABELS, defaultValue=0))
        self.addParameter(QgsProcessingParameterString(
            self.INFLOW_VALUES,
            self.tr("Inflow values, m3/s (combined peak, comma-separated)"),
            defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterString(
            self.RAIN_VALUES,
            self.tr("Rainfall values, mm/hr (peak, comma-separated)"),
            defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterEnum(
            self.METHOD, self.tr("Emulator method"),
            options=[E.LABELS[m] for m in E.METHODS], defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(
            self.REUSE_RUNS, self.tr("Reuse completed runs"), defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(
            self.EMULATOR, self.tr("Emulator folder")))
        for param in (
            QgsProcessingParameterNumber(
                self.WET_THRESHOLD, self.tr("Wet depth threshold (m)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=E.DEFAULT_WET,
                minValue=0.0),
            QgsProcessingParameterNumber(
                self.THREADS, self.tr("Threads (0 = automatic)"),
                type=QgsProcessingParameterNumber.Integer, defaultValue=0, minValue=0),
        ):
            param.setFlags(param.flags() | advanced_flag())
            self.addParameter(param)
        self.addOutput(QgsProcessingOutputFile("MANIFEST", self.tr("Emulator file")))
        self.addOutput(QgsProcessingOutputNumber("RUNS_COMPLETED",
                                                 self.tr("Runs completed")))
        self.addOutput(QgsProcessingOutputString("METHOD", self.tr("Method")))
        self.addOutput(QgsProcessingOutputNumber("RMSE", self.tr("Cross-validated RMSE (m)")))
        self.addOutput(QgsProcessingOutputNumber("CSI", self.tr("Cross-validated CSI")))

    # -- execution -------------------------------------------------------
    def processAlgorithm(self, parameters, context, feedback):
        variables = VARIABLE_CHOICES[self.parameterAsEnum(parameters, self.VARIABLES, context)]
        try:
            inflows = (E.parse_values(self.parameterAsString(
                parameters, self.INFLOW_VALUES, context)) if "inflow" in variables else None)
            rains = (E.parse_values(self.parameterAsString(
                parameters, self.RAIN_VALUES, context)) if "rain" in variables else None)
        except E.EmulatorError as exc:
            raise QgsProcessingException(str(exc))
        method = E.METHODS[self.parameterAsEnum(parameters, self.METHOD, context)]
        if method in E.ONE_D_ONLY and len(variables) > 1:
            raise QgsProcessingException(self.tr(
                "The %s emulates one variable at a time. Use monotone interpolation or "
                "the Gaussian process when both inflow and rainfall vary."
                % E.LABELS[method].lower()))

        binary, _caps = self.resolve_binary(feedback)
        folder = self.parameterAsString(parameters, self.EMULATOR, context)
        if not os.path.isdir(os.path.join(folder, "runs")):
            os.makedirs(os.path.join(folder, "runs"))
        sim_time = self.parameterAsDouble(parameters, self.SIM_TIME, context)
        threads = self.parameterAsInt(parameters, self.THREADS, context) or settings.threads()
        reuse = self.parameterAsBoolean(parameters, self.REUSE_RUNS, context)
        wet = self.parameterAsDouble(parameters, self.WET_THRESHOLD, context)

        crs = self.parameterAsCrs(parameters, self.CRS, context)
        if crs is None or not crs.isValid():
            dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
            crs = dem.crs() if dem is not None else None

        path = EIO.manifest_path(folder)
        previous = (ensemble.previous_runs(path, E.load_manifest, _LOAD_ERRORS)
                    if reuse else {})
        manifest = {
            "format": E.FORMAT,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "variables": variables,
            "inflow_values": inflows,
            "rain_values": rains,
            "wet_threshold": wet,
            "sim_time": sim_time,
            "emulates": "maximum depth (res.max)",
            "crs": EIO.crs_to_dict(crs),
            "grid": None,
            "stack": None,
            "runs": [],
            "fits": {},
            "active": None,
        }
        for q, r in E.full_grid(inflows, rains):
            label = E.scenario_label(q, r)
            run = {"label": label, "inflow": q, "rain": r, "deck": "runs/" + label,
                   "status": "pending", "message": "", "band": None,
                   "fingerprint": None, "seconds": None}
            if label in previous:
                # kept until the run is reached, so cancelling before then does not
                # forget that an earlier training run already completed it
                run["previous"] = previous[label]
            manifest["runs"].append(run)
        E.save_manifest(path, manifest)

        runs = manifest["runs"]
        feedback.pushInfo("Training on %d scenario(s): %s."
                          % (len(runs), ", ".join(r["label"] for r in runs)))
        steps = QgsProcessingMultiStepFeedback(len(runs) + 1, feedback)
        cancelled = ensemble.run_all(
            self, parameters, context, feedback, steps, folder, runs,
            lambda: E.save_manifest(path, manifest), binary, sim_time, threads,
            lambda run: {self.INFLOW_PEAK: run["inflow"], self.RAIN_PEAK: run["rain"]},
            self._describe)

        done = sum(1 for r in runs if r["status"] == "completed")
        out = {self.EMULATOR: folder, "MANIFEST": path, "RUNS_COMPLETED": done,
               "METHOD": None, "RMSE": None, "CSI": None}
        if cancelled:
            feedback.pushWarning(
                "Training was cancelled after %d of %d run(s). Run it again with "
                "'Reuse completed runs' to carry on from there." % (done, len(runs)))
            return out

        steps.setCurrentStep(len(runs))
        try:
            EIO.build_stack(folder, manifest)
        except EIO.EmulatorIOError as exc:
            E.save_manifest(path, manifest)
            raise QgsProcessingException(str(exc))
        E.save_manifest(path, manifest)
        failed = [r["label"] for r in runs if r["status"] != "completed"]
        if failed:
            feedback.pushWarning("%d run(s) did not complete and are left out: %s"
                                 % (len(failed), ", ".join(failed)))

        feedback.pushInfo("")
        try:
            summary = EIO.fit_method(path, method, make_active=True, feedback=steps)
        except (E.EmulatorError, EIO.EmulatorIOError) as exc:
            raise QgsProcessingException(self.tr(
                "The runs are saved, but the emulator could not be fitted: %s" % exc))
        out.update({"METHOD": method, "RMSE": summary.get("rmse"),
                    "CSI": summary.get("csi")})
        feedback.pushInfo("Emulator saved to %s" % path)
        return out

    # -- pieces ----------------------------------------------------------
    @staticmethod
    def _describe(run):
        parts = []
        if run["inflow"] is not None:
            parts.append("inflow %g m3/s" % run["inflow"])
        if run["rain"] is not None:
            parts.append("rainfall %g mm/hr" % run["rain"])
        return ", ".join(parts)
