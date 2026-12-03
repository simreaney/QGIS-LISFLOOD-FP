"""Sensitivity testing and calibration: run the model over roughness and inflow, then score."""

import os
import time

from qgis.core import (QgsProcessing, QgsProcessingException,
                       QgsProcessingMultiStepFeedback, QgsProcessingOutputFile,
                       QgsProcessingOutputNumber, QgsProcessingOutputString,
                       QgsProcessingParameterBoolean, QgsProcessingParameterEnum,
                       QgsProcessingParameterFeatureSource,
                       QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterNumber, QgsProcessingParameterString)

from ..core import gridio
from ..core import performance as P
from ..core import sensitivity as S
from ..gis import emulator_io as EIO
from ..gis import observed as OBS
from ..gis import rasterprep
from ..gis import settings
from ..qt_compat import advanced_flag
from . import ensemble
from .alg_build_model import BuildModelAlgorithm
from .alg_performance import observed_and_domain, warn_outside

#: what VARY offers, in order
VARY_CHOICES = (["roughness"], ["inflow"], ["roughness", "inflow"])
VARY_LABELS = ["Roughness", "Inflow", "Roughness and inflow"]
MANIFEST = "sensitivity.json"
TABLE = "results.csv"
FREQUENCY = "flood_frequency.tif"
SPREAD = "depth_range.tif"
CONTINGENCY = "agreement"
_LOAD_ERRORS = (S.SensitivityError, ValueError, KeyError, OSError)


def manifest_path(folder):
    return folder if folder.lower().endswith(".json") else os.path.join(folder, MANIFEST)


class SensitivityAlgorithm(BuildModelAlgorithm):
    """Everything BuildModelAlgorithm takes, plus the parameter ranges to test."""

    GROUP = "Calibration"
    GROUP_ID = "calibration"

    VARY = "VARY"
    ROUGHNESS_MODE = "ROUGHNESS_MODE"
    ROUGHNESS_VALUES = "ROUGHNESS_VALUES"
    INFLOW_VALUES = "INFLOW_VALUES"
    OBSERVED = "OBSERVED"
    AREA = "AREA"
    THRESHOLD = "THRESHOLD"
    MEASURE = "MEASURE"
    REUSE_RUNS = "REUSE_RUNS"
    THREADS = "THREADS"
    FOLDER = "FOLDER"

    #: set per scenario by the loop, so not offered as parameters
    EXCLUDED = (BuildModelAlgorithm.OUTPUT, BuildModelAlgorithm.OUTPUTS_P,
                BuildModelAlgorithm.SAVEINT, BuildModelAlgorithm.INFLOW_PEAK,
                BuildModelAlgorithm.ROUGHNESS_SCALE)

    def name(self):
        return "sensitivity"

    def displayName(self):
        return self.tr("Sensitivity test and calibration")

    def shortHelpString(self):
        return self.tr(
            "Runs LISFLOOD-FP for every combination of a set of roughness values and a "
            "set of inflows, and shows how much the flood depends on them. Given an "
            "observed maximum flood extent, it also scores every run against it and "
            "ranks them: the best-scoring parameters are the calibrated ones.\n\n"
            "The model is set up exactly as for 'Build model deck'. Roughness is "
            "either the floodplain Manning's n, which replaces the uniform value "
            "(channel n is unchanged), or a multiplier of all roughness -- the "
            "Manning's n grid, the uniform value and channel n -- which keeps a "
            "roughness map's pattern while changing its level. With a Manning's n "
            "grid, use the multiplier. Each inflow sets the combined peak of the "
            "discharge boundaries, keeping their locations and hydrograph shapes.\n\n"
            "For each run the results give the flooded area and the mean and greatest "
            "maximum depth over the flooded cells; a cell is flooded when its maximum "
            "depth reaches the threshold. Across the runs, two maps show where the "
            "answer is sensitive: the fraction of runs that flood each cell, and the "
            "range of its maximum depth. The relative sensitivity of the flooded area "
            "to each parameter is the percentage change in area per percentage change "
            "in the parameter, from its lowest value to its highest.\n\n"
            "With an observed extent, every run gets the statistics of 'Compare with "
            "observed flood extent' (CSI, hit rate, precision, bias and more) and an "
            "agreement map, and the runs are ranked by CSI or Cohen's kappa.\n\n"
            "With 'Reuse completed runs', a run is skipped when its deck is identical "
            "to one that already completed, so a cancelled test carries on where it "
            "stopped, and a new observed extent or threshold rescores the runs "
            "without running the model again.")

    def addParameter(self, definition, createOutput=True):
        # BuildModelAlgorithm adds its parameters through self.addParameter, so this
        # drops the ones the loop sets itself
        if definition.name() in self.EXCLUDED:
            return False
        return super(SensitivityAlgorithm, self).addParameter(definition, createOutput)

    def initAlgorithm(self, config=None):
        super(SensitivityAlgorithm, self).initAlgorithm(config)
        self.addParameter(QgsProcessingParameterEnum(
            self.VARY, self.tr("Vary"), options=VARY_LABELS, defaultValue=0))
        self.addParameter(QgsProcessingParameterEnum(
            self.ROUGHNESS_MODE, self.tr("Roughness values are"),
            options=[S.MODE_LABELS[m] for m in S.MODES], defaultValue=0))
        self.addParameter(QgsProcessingParameterString(
            self.ROUGHNESS_VALUES, self.tr("Roughness values (comma-separated)"),
            defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterString(
            self.INFLOW_VALUES,
            self.tr("Inflow values, m3/s (combined peak, comma-separated)"),
            defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.OBSERVED, self.tr("Observed flood extent, for calibration (polygons)"),
            types=[QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.AREA, self.tr("Evaluate only within (polygons, optional)"),
            types=[QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.THRESHOLD, self.tr("Flood depth threshold (m)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=P.DEFAULT_THRESHOLD,
            minValue=0.0))
        self.addParameter(QgsProcessingParameterEnum(
            self.MEASURE, self.tr("Rank runs by"),
            options=[label for _, label in P.MEASURES], defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(
            self.REUSE_RUNS, self.tr("Reuse completed runs"), defaultValue=True))
        self.addParameter(QgsProcessingParameterFolderDestination(
            self.FOLDER, self.tr("Sensitivity test folder")))
        threads = QgsProcessingParameterNumber(
            self.THREADS, self.tr("Threads (0 = automatic)"),
            type=QgsProcessingParameterNumber.Integer, defaultValue=0, minValue=0)
        threads.setFlags(threads.flags() | advanced_flag())
        self.addParameter(threads)
        self.addOutput(QgsProcessingOutputFile("MANIFEST", self.tr("Results file")))
        self.addOutput(QgsProcessingOutputFile("TABLE", self.tr("Results table (CSV)")))
        self.addOutput(QgsProcessingOutputNumber("RUNS_COMPLETED",
                                                 self.tr("Runs completed")))
        self.addOutput(QgsProcessingOutputFile("FREQUENCY",
                                               self.tr("Fraction of runs flooded")))
        self.addOutput(QgsProcessingOutputFile("SPREAD",
                                               self.tr("Range of maximum depth")))
        self.addOutput(QgsProcessingOutputString("BEST", self.tr("Best run")))
        self.addOutput(QgsProcessingOutputNumber("BEST_ROUGHNESS",
                                                 self.tr("Best roughness")))
        self.addOutput(QgsProcessingOutputNumber("BEST_INFLOW",
                                                 self.tr("Best inflow (m3/s)")))
        self.addOutput(QgsProcessingOutputNumber("BEST_SCORE", self.tr("Best score")))
        self.addOutput(QgsProcessingOutputString("REPORT", self.tr("Report")))

    # -- execution -------------------------------------------------------
    def processAlgorithm(self, parameters, context, feedback):
        variables = VARY_CHOICES[self.parameterAsEnum(parameters, self.VARY, context)]
        mode = S.MODES[self.parameterAsEnum(parameters, self.ROUGHNESS_MODE, context)]
        try:
            roughness = (S.parse_values(
                self.parameterAsString(parameters, self.ROUGHNESS_VALUES, context),
                "Manning's n" if mode == "manning" else "A roughness multiplier",
                positive=True) if "roughness" in variables else None)
            inflows = (S.parse_values(
                self.parameterAsString(parameters, self.INFLOW_VALUES, context),
                "Inflow") if "inflow" in variables else None)
        except S.SensitivityError as exc:
            raise QgsProcessingException(str(exc))
        if (roughness and mode == "manning"
                and self.parameterAsRasterLayer(parameters, self.MANNING, context)):
            raise QgsProcessingException(self.tr(
                "The model has a Manning's n grid, which a single floodplain Manning's "
                "n would not change: the grid sets the roughness wherever it has data. "
                "Give the roughness values as multipliers instead, to scale the grid."))
        observed = self.parameterAsSource(parameters, self.OBSERVED, context)
        area = self.parameterAsSource(parameters, self.AREA, context)
        threshold = self.parameterAsDouble(parameters, self.THRESHOLD, context)
        measure = P.MEASURES[self.parameterAsEnum(parameters, self.MEASURE, context)][0]

        binary, _caps = self.resolve_binary(feedback)
        folder = self.parameterAsString(parameters, self.FOLDER, context)
        if not os.path.isdir(os.path.join(folder, "runs")):
            os.makedirs(os.path.join(folder, "runs"))
        sim_time = self.parameterAsDouble(parameters, self.SIM_TIME, context)
        threads = self.parameterAsInt(parameters, self.THREADS, context) or settings.threads()
        reuse = self.parameterAsBoolean(parameters, self.REUSE_RUNS, context)

        crs = self.parameterAsCrs(parameters, self.CRS, context)
        if crs is None or not crs.isValid():
            dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
            crs = dem.crs() if dem is not None else None

        path = manifest_path(folder)
        previous = (ensemble.previous_runs(path, S.load_manifest, _LOAD_ERRORS)
                    if reuse else {})
        manifest = {
            "format": S.FORMAT,
            "kind": "sensitivity",
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "variables": variables,
            "roughness_mode": mode,
            "roughness_values": roughness,
            "inflow_values": inflows,
            "threshold": threshold,
            "measure": measure,
            "observed": None,
            "sim_time": sim_time,
            "crs": EIO.crs_to_dict(crs),
            "grid": None,
            "maps": None,
            "effects": None,
            "best": None,
            "runs": [],
        }
        for r, q in S.scenarios(roughness, inflows):
            label = S.label(r, q, mode)
            run = {"label": label, "roughness": r, "inflow": q, "deck": "runs/" + label,
                   "status": "pending", "message": "", "fingerprint": None,
                   "seconds": None, "summary": None, "scores": None, "agreement": None}
            if label in previous:
                # kept until the run is reached, so cancelling before then does not
                # forget that an earlier test already completed it
                run["previous"] = previous[label]
            manifest["runs"].append(run)
        S.save_manifest(path, manifest)

        runs = manifest["runs"]
        feedback.pushInfo("Testing %d scenario(s): %s."
                          % (len(runs), ", ".join(r["label"] for r in runs)))
        steps = QgsProcessingMultiStepFeedback(len(runs) + 1, feedback)

        def overrides(run):
            out = {self.INFLOW_PEAK: run["inflow"]}
            if run["roughness"] is not None:
                if mode == "manning":
                    out[self.MANNING_VALUE] = run["roughness"]
                else:
                    out[self.ROUGHNESS_SCALE] = run["roughness"]
            return out

        def describe(run):
            return ", ".join(S.describe_value(v, run[v], mode) for v in variables)

        cancelled = ensemble.run_all(
            self, parameters, context, feedback, steps, folder, runs,
            lambda: S.save_manifest(path, manifest), binary, sim_time, threads,
            overrides, describe)

        done = sum(1 for r in runs if r["status"] == "completed")
        out = {self.FOLDER: folder, "MANIFEST": path, "TABLE": None,
               "RUNS_COMPLETED": done, "FREQUENCY": None, "SPREAD": None, "BEST": None,
               "BEST_ROUGHNESS": None, "BEST_INFLOW": None, "BEST_SCORE": None,
               "REPORT": ""}
        if cancelled:
            feedback.pushWarning(
                "The test was cancelled after %d of %d run(s). Run it again with "
                "'Reuse completed runs' to carry on from there." % (done, len(runs)))
            return out

        steps.setCurrentStep(len(runs))
        feedback.pushInfo("")
        self._score(folder, manifest, observed, area, threshold, measure, crs,
                    context, feedback)
        S.save_manifest(path, manifest)
        table = S.write_csv(os.path.join(folder, TABLE), manifest)

        failed = [r["label"] for r in runs if r["status"] != "completed"]
        if failed:
            feedback.pushWarning("%d run(s) did not complete and are left out: %s"
                                 % (len(failed), ", ".join(failed)))
        text = S.report(manifest)
        feedback.pushInfo("")
        for line in text.splitlines():
            feedback.pushInfo(line)
        feedback.pushInfo("")
        feedback.pushInfo("Results saved to %s" % folder)

        out.update({"TABLE": table, "REPORT": text,
                    "RUNS_COMPLETED": len(S.completed(manifest)),
                    "FREQUENCY": os.path.join(folder, FREQUENCY),
                    "SPREAD": os.path.join(folder, SPREAD)})
        best = next((r for r in runs if r["label"] == manifest["best"]), None)
        if best is not None:
            out.update({"BEST": best["label"], "BEST_ROUGHNESS": best["roughness"],
                        "BEST_INFLOW": best["inflow"],
                        "BEST_SCORE": best["scores"][measure]})
        return out

    # -- scoring -----------------------------------------------------------
    def _score(self, folder, manifest, observed, area, threshold, measure, crs,
               context, feedback):
        """Summarise every completed run, build the ensemble maps and, with an
        observed extent, score and rank the runs."""
        runs = S.completed(manifest)
        if not runs:
            raise QgsProcessingException(self.tr(
                "No run completed, so there is nothing to summarise."))
        spec = None
        for run in runs:
            results = os.path.join(folder, run["deck"], "results")
            try:
                this = gridio.read_header(os.path.join(results, "res.max"))
            except (gridio.GridError, OSError) as exc:
                run["status"], run["message"] = "failed", str(exc)
                continue
            if spec is None:
                spec = this
            elif not gridio.same_grid(spec, this):
                run["status"] = "failed"
                run["message"] = ("Its grid (%s) differs from the other runs' (%s)."
                                  % (gridio.describe(this), gridio.describe(spec)))
        runs = S.completed(manifest)
        if spec is None:
            raise QgsProcessingException(self.tr("No run left a maximum-depth grid."))
        manifest["grid"] = EIO.spec_to_dict(spec)
        gt = gridio.geotransform(spec)
        shape = (spec.nrows, spec.ncols)
        area_m2 = spec.cellsize ** 2

        dem = os.path.join(folder, runs[0]["deck"], "dem.asc")
        dem = dem if os.path.exists(dem) else None
        mask = None
        if observed is not None:
            mask, domain, outline_area = observed_and_domain(
                observed, area, crs, gt, shape, context, feedback, dem)
            manifest["observed"] = {"layer": observed.sourceName(),
                                    "area_ha": outline_area / 1e4,
                                    "evaluation_area": area.sourceName() if area else None}
        else:
            domain = OBS.dem_domain(dem, shape) if dem else None
            if area is not None:
                feedback.pushWarning("The evaluation area is used only with an observed "
                                     "extent, so it is ignored.")

        accumulated = S.Ensemble(threshold, domain)
        warned = False
        for run in runs:
            results = os.path.join(folder, run["deck"], "results")
            try:
                depth, _ = EIO.read_max(results)
            except (EIO.EmulatorIOError, gridio.GridError,
                    rasterprep.RasterPrepError) as exc:
                run["status"], run["message"] = "failed", str(exc)
                continue
            run["summary"] = S.summarise(depth, threshold, domain, area_m2)
            accumulated.add(depth)
            run["scores"] = run["agreement"] = None
            if mask is None:
                continue
            try:
                result = P.compare(depth, mask, threshold, domain, area_m2)
            except P.PerformanceError as exc:
                raise QgsProcessingException(str(exc))
            if not warned:
                warn_outside(feedback, result, manifest["observed"]["area_ha"] * 1e4)
                warned = True
            run["scores"] = dict((k, result[k]) for k in
                                 [m for m, _, _, _ in P.METRICS] + list(S.CSV_COUNTS))
            rel = os.path.join(CONTINGENCY, run["label"] + ".tif")
            codes = P.contingency_map(P.flooded(depth, threshold), mask,
                                      P.evaluated(shape, domain))
            OBS.write_classes(os.path.join(folder, rel), codes, gt, crs)
            run["agreement"] = rel.replace(os.sep, "/")

        frequency, spread = accumulated.maps()
        EIO.write_bands(os.path.join(folder, FREQUENCY), [frequency], spec,
                        manifest["crs"], ["Fraction of runs flooded"], nodata=float("nan"))
        EIO.write_bands(os.path.join(folder, SPREAD), [spread], spec, manifest["crs"],
                        ["Range of maximum depth (m)"], nodata=float("nan"))
        manifest["maps"] = {"frequency": FREQUENCY, "spread": SPREAD}

        rows = [S.flatten(r) for r in S.completed(manifest)]
        manifest["effects"] = {"flooded_ha": S.main_effects(rows, manifest["variables"],
                                                            "flooded_ha")}
        if mask is not None:
            manifest["effects"][measure] = S.main_effects(rows, manifest["variables"],
                                                          measure)
            order = S.ranked(manifest["runs"], measure)
            manifest["best"] = order[0]["label"] if order else None
