"""Run one model without and with its flood features, and report the difference."""

import os
import time

import numpy as np
from qgis.core import (QgsProcessingException, QgsProcessingMultiStepFeedback,
                       QgsProcessingOutputFile, QgsProcessingOutputNumber,
                       QgsProcessingOutputString, QgsProcessingParameterBoolean,
                       QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterNumber)

from ..core import comparison as C
from ..core import gridio
from ..core import performance as P
from ..core.progress import scan_mass
from ..gis import emulator_io as EIO
from ..gis import features as FF
from ..gis import settings
from ..qt_compat import advanced_flag
from . import ensemble
from .alg_build_model import BuildModelAlgorithm

MANIFEST = "comparison.json"
TABLE = "comparison.csv"
CHANGE = "depth_change.tif"
_LOAD_ERRORS = (C.ComparisonError, ValueError, KeyError, OSError)


class CompareFeaturesAlgorithm(BuildModelAlgorithm):
    """Everything BuildModelAlgorithm takes, run twice."""

    GROUP = "Flood features"
    GROUP_ID = "features"

    THRESHOLD = "THRESHOLD"
    REUSE_RUNS = "REUSE_RUNS"
    THREADS = "THREADS"
    FOLDER = "FOLDER"

    #: set for each run by the loop, so not offered as parameters
    EXCLUDED = (BuildModelAlgorithm.OUTPUT, BuildModelAlgorithm.OUTPUTS_P,
                BuildModelAlgorithm.SAVEINT, BuildModelAlgorithm.WITHOUT_FEATURES)

    def name(self):
        return "comparefeatures"

    def displayName(self):
        return self.tr("Compare with and without flood features")

    def shortHelpString(self):
        return self.tr(
            "Runs LISFLOOD-FP twice: without the flood features, then with them. "
            "Everything else is the same in both runs, the solver included, so any "
            "difference comes from the walls, ponds, leaky dams and areas.\n\n"
            "Results, in the comparison folder:\n"
            "- depth_change.tif: the change in maximum depth. Negative is shallower with "
            "the features. Cells dug out for a pond have no value, because a pond is "
            "meant to hold deep water.\n"
            "- comparison.csv: peak outflow and its time, the most water held, the "
            "flooded area, and the peak depth and level at each stage output point.\n"
            "- runs/without and runs/with: the two models, which can be loaded as usual."
            "\n\n"
            "Peak outflow is the flow leaving through the model's open boundaries. With "
            "no open boundary it is zero, and stage output points are the better "
            "measure.\n\n"
            "Completed runs are reused when their model is unchanged.")

    # -- parameters --------------------------------------------------------
    def addParameter(self, definition, createOutput=True):
        if definition.name() in self.EXCLUDED:
            return False
        return super(CompareFeaturesAlgorithm, self).addParameter(definition, createOutput)

    def initAlgorithm(self, config=None):
        super(CompareFeaturesAlgorithm, self).initAlgorithm(config)
        self.addParameter(QgsProcessingParameterNumber(
            self.THRESHOLD, self.tr("Depth that counts as flooded (m)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=P.DEFAULT_THRESHOLD,
            minValue=0.001))
        self.addParameter(QgsProcessingParameterBoolean(
            self.REUSE_RUNS, self.tr("Reuse completed runs"), defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(
            self.FOLDER, self.tr("Comparison folder")))
        threads = QgsProcessingParameterNumber(
            self.THREADS, self.tr("Threads (0 = automatic)"),
            type=QgsProcessingParameterNumber.Integer, defaultValue=0, minValue=0)
        threads.setFlags(threads.flags() | advanced_flag())
        self.addParameter(threads)
        self.addOutput(QgsProcessingOutputFile("CHANGE", self.tr("Change in depth")))
        self.addOutput(QgsProcessingOutputFile("TABLE", self.tr("Comparison table (CSV)")))
        self.addOutput(QgsProcessingOutputNumber("RUNS_COMPLETED",
                                                 self.tr("Runs completed")))
        self.addOutput(QgsProcessingOutputString("REPORT", self.tr("Report")))

    # -- execution -----------------------------------------------------------
    def processAlgorithm(self, parameters, context, feedback):
        if not any(self.parameterAsSource(parameters, layer, context)
                   for layer in self.FEATURE_LAYERS):
            raise QgsProcessingException(self.tr(
                "There is nothing to compare: choose at least one layer of walls, ponds, "
                "leaky dams or areas."))
        threshold = self.parameterAsDouble(parameters, self.THRESHOLD, context)
        binary, _caps = self.resolve_binary(feedback)
        folder = self.parameterAsString(parameters, self.FOLDER, context)
        if not os.path.isdir(os.path.join(folder, "runs")):
            os.makedirs(os.path.join(folder, "runs"))
        sim_time = self.parameterAsDouble(parameters, self.SIM_TIME, context)
        threads = self.parameterAsInt(parameters, self.THREADS, context) or settings.threads()
        crs = self.parameterAsCrs(parameters, self.CRS, context)
        if crs is None or not crs.isValid():
            dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
            crs = dem.crs() if dem is not None else None

        path = os.path.join(folder, MANIFEST)
        previous = (ensemble.previous_runs(path, C.load_manifest, _LOAD_ERRORS)
                    if self.parameterAsBoolean(parameters, self.REUSE_RUNS, context) else {})
        runs = []
        for label in ("without", "with"):
            run = {"label": label, "deck": "runs/" + label, "status": "pending",
                   "message": "", "fingerprint": None, "seconds": None}
            if label in previous:
                run["previous"] = previous[label]
            runs.append(run)
        manifest = {"format": C.FORMAT, "kind": "comparison",
                    "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "threshold": threshold, "sim_time": sim_time, "runs": runs}
        C.save_manifest(path, manifest)

        steps = QgsProcessingMultiStepFeedback(len(runs), feedback)
        cancelled = ensemble.run_all(
            self, parameters, context, feedback, steps, folder, runs,
            lambda: C.save_manifest(path, manifest), binary, sim_time, threads,
            lambda run: {self.WITHOUT_FEATURES: run["label"] == "without"},
            lambda run: "%s the flood features" % run["label"])
        out = {self.FOLDER: folder, "CHANGE": None, "TABLE": None, "REPORT": "",
               "RUNS_COMPLETED": sum(1 for r in runs if r["status"] == "completed")}
        if cancelled:
            feedback.pushWarning("The comparison was cancelled. Completed runs are kept.")
            return out
        for run in runs:
            if run["status"] != "completed":
                raise QgsProcessingException(self.tr(
                    "The run %s the flood features did not complete, so there is nothing "
                    "to compare. %s") % (run["label"], run["message"]))

        change, rows, changed, errors, spec = self._compare(folder, runs, threshold)
        change_path = os.path.join(folder, CHANGE)
        EIO.write_bands(change_path, [change], spec, EIO.crs_to_dict(crs),
                        ["Change in maximum depth (m)"], nodata=float("nan"))
        table = C.write_csv(os.path.join(folder, TABLE), rows)
        text = C.report(rows, changed)
        feedback.pushInfo("")
        for line in text.splitlines():
            feedback.pushInfo(line)
        for run, error in zip(runs, errors):
            if error > 0.01:
                feedback.pushWarning(
                    "The run %s the features gained or lost %.1f%% of its water to "
                    "numerical error, so small changes may not be real."
                    % (run["label"], 100 * error))
        feedback.pushInfo("")
        feedback.pushInfo("Comparison saved to %s" % folder)
        out.update({"CHANGE": change_path, "TABLE": table, "REPORT": text})
        return out

    @staticmethod
    def _compare(folder, runs, threshold):
        results, grounds, spec = [], [], None
        for run in runs:
            deck = os.path.join(folder, run["deck"])
            where = os.path.join(deck, "results")
            try:
                depth, this = EIO.read_max(where)
            except (EIO.EmulatorIOError, gridio.GridError) as exc:
                raise QgsProcessingException(str(exc))
            if spec is not None and not gridio.same_grid(spec, this):
                raise QgsProcessingException("The two runs are not on the same grid.")
            spec = this
            results.append({"mass": scan_mass(os.path.join(where, "res.mass")),
                            "depth": depth,
                            "stage": C.read_stage(os.path.join(where, "res.stage"))})
            grounds.append(FF.read_ground(os.path.join(deck, "dem.asc")))
        dug = np.nan_to_num(np.abs(grounds[1] - grounds[0])) > 1e-6
        before, after = results
        change = C.depth_change(before["depth"], after["depth"], dug)
        cell_area = spec.cellsize ** 2
        return (change, C.summarise(before, after, cell_area, threshold, dug),
                C.areas_changed(change, cell_area), C.volume_errors(before, after), spec)
