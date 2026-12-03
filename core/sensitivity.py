"""
Sensitivity testing and calibration over roughness and inflow.

The model is run for every combination of a set of roughness values and a set of
inflows. Each run is summarised by its flooded area and depths; across the runs, two
maps show where the answer depends on the parameters -- the fraction of runs that
flood each cell, and how much its maximum depth changes. Given an observed flood
outline, each run is also scored (see core/performance.py) and the runs are ranked,
which is the calibration: the best-scoring parameters are the calibrated ones.

Roughness is either the floodplain Manning's n itself, or a multiplier applied to all
of the model's roughness (a Manning's n grid, the uniform value and channel n), which
keeps a spatially varying roughness map's pattern while changing its level.

QGIS-free; numpy only.
"""

import csv
import json

import numpy as np

from . import performance as P

FORMAT = 1
VARIABLES = ("roughness", "inflow")
#: roughness as Manning's n, or as a multiplier of all of the model's roughness
MODES = ("manning", "scale")
MODE_LABELS = {"manning": "Floodplain Manning's n",
               "scale": "Multiplier of all roughness (grid, uniform value and channel)"}
NAMES = {"roughness": "Roughness", "inflow": "Inflow"}


class SensitivityError(Exception):
    pass


# -- design -------------------------------------------------------------------
def parse_values(text, what="value", positive=False):
    """Parse '0.03, 0.05' into a sorted list of distinct numbers.

    One value is allowed: a single run is still worth scoring against an observation.
    """
    values = []
    for token in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            v = float(token)
        except ValueError:
            raise SensitivityError("%r is not a number." % token)
        if v != v or v < 0 or (positive and v == 0):
            raise SensitivityError("%s must be %s (got %s)."
                                   % (what, "above 0" if positive else "0 or more", token))
        values.append(v)
    values = sorted(set(values))
    if not values:
        raise SensitivityError("Give at least one %s." % what.lower())
    return values


def unit(variable, mode="manning"):
    if variable == "inflow":
        return "m3/s"
    return "" if mode == "manning" else "x"


def describe_value(variable, value, mode="manning"):
    """'n = 0.035', 'roughness x 1.5' or '100 m3/s'."""
    if value is None:
        return ""
    if variable == "inflow":
        return "%g m3/s" % value
    return ("n = %g" % value) if mode == "manning" else ("roughness x %g" % value)


def scenarios(roughness=None, inflows=None):
    """Every (roughness, inflow) pair; None marks a variable left as given."""
    rs = list(roughness) if roughness else [None]
    qs = list(inflows) if inflows else [None]
    return [(r, q) for r in rs for q in qs]


def label(roughness, inflow, mode="manning"):
    """A short, space-free folder name made from the parameters alone.

    So a scenario keeps its folder, and its completed run can be reused, when values
    are added to or removed from the design.
    """
    parts = []
    if roughness is not None:
        parts.append(("n%g" if mode == "manning" else "x%g") % roughness)
    if inflow is not None:
        parts.append("q%g" % inflow)
    return "_".join(parts) or "as_given"


# -- per-run summaries and ensemble maps -------------------------------------------
def summarise(depth, threshold=P.DEFAULT_THRESHOLD, domain=None, cell_area=1.0):
    """Flooded area (ha), mean and greatest maximum depth over the flooded cells."""
    depth = np.asarray(depth, dtype=float)
    cells = P.evaluated(depth.shape, domain, depth)
    wet = P.flooded(depth, threshold) & cells
    n = int(np.count_nonzero(wet))
    return {"flooded_ha": n * float(cell_area) / 1e4,
            "flooded_cells": n,
            "mean_depth": float(depth[wet].mean()) if n else 0.0,
            "max_depth": float(depth[wet].max()) if n else 0.0}


class Ensemble(object):
    """Accumulates runs one at a time, so memory stays at a few grids however many."""

    def __init__(self, threshold=P.DEFAULT_THRESHOLD, domain=None):
        self.threshold = float(threshold)
        self.domain = None if domain is None else np.asarray(domain, dtype=bool)
        self.count = 0
        self.wet = self.lo = self.hi = None

    def add(self, depth):
        depth = np.asarray(depth, dtype=np.float32)
        wet = P.flooded(depth, self.threshold).astype(np.int32)
        clean = np.where(np.isfinite(depth), depth, 0.0).astype(np.float32)
        if self.wet is None:
            self.wet, self.lo, self.hi = wet, clean.copy(), clean.copy()
        elif depth.shape != self.wet.shape:
            raise SensitivityError("Run grids differ in size: %s and %s."
                                   % (depth.shape, self.wet.shape))
        else:
            self.wet += wet
            np.minimum(self.lo, clean, out=self.lo)
            np.maximum(self.hi, clean, out=self.hi)
        self.count += 1

    def maps(self):
        """(fraction of runs flooded, range of maximum depth), NaN outside the domain."""
        if not self.count:
            raise SensitivityError("No completed runs to summarise.")
        frequency = (self.wet / float(self.count)).astype(np.float32)
        spread = (self.hi - self.lo).astype(np.float32)
        if self.domain is not None:
            frequency[~self.domain] = np.nan
            spread[~self.domain] = np.nan
        return frequency, spread


# -- sensitivity and calibration ------------------------------------------------------
def main_effects(runs, variables, key):
    """The mean of `key` at each level of each varied parameter.

    With both parameters varied, each level's mean is over the other parameter's
    values (a main effect). The relative sensitivity compares the lowest and highest
    levels: the percentage change in the output per percentage change in the
    parameter, so 1 means proportional and 0 no effect.
    """
    out = {}
    for v in variables:
        levels = sorted(set(r[v] for r in runs if r.get(v) is not None))
        means = []
        for level in levels:
            got = [r[key] for r in runs if r.get(v) == level and r.get(key) is not None]
            means.append(float(np.mean(got)) if got else None)
        index = None
        if len(levels) > 1 and means[0] is not None and means[-1] is not None:
            p_mid = 0.5 * (levels[0] + levels[-1])
            y_mid = 0.5 * (means[0] + means[-1])
            if p_mid > 0 and y_mid != 0:
                index = (((means[-1] - means[0]) / y_mid)
                         / ((levels[-1] - levels[0]) / p_mid))
        out[v] = {"levels": levels, "means": means, "relative": index}
    return out


def ranked(runs, measure="csi"):
    """Scored runs, best first; runs without a score are left out."""
    scored = [r for r in runs if (r.get("scores") or {}).get(measure) is not None]
    return sorted(scored, key=lambda r: -r["scores"][measure])


def flatten(run):
    """One run as a flat dict: its parameters, summary and scores."""
    row = {"label": run["label"], "roughness": run.get("roughness"),
           "inflow": run.get("inflow"), "status": run.get("status")}
    row.update(run.get("summary") or {})
    row.update(run.get("scores") or {})
    return row


# -- the manifest ----------------------------------------------------------------
def save_manifest(path, manifest):
    with open(path, "w") as fh:
        json.dump(manifest, fh, indent=1)
    return path


def load_manifest(path):
    with open(path) as fh:
        manifest = json.load(fh)
    if manifest.get("format") != FORMAT or manifest.get("kind") != "sensitivity":
        raise SensitivityError("%s is not a sensitivity test this version of the "
                               "plugin can read." % path)
    return manifest


def completed(manifest):
    return [r for r in manifest.get("runs", []) if r.get("status") == "completed"]


CSV_SUMMARY = ("flooded_ha", "mean_depth", "max_depth")
CSV_COUNTS = ("hits", "false_alarms", "misses", "correct_negatives")


def write_csv(path, manifest):
    """One row per run: parameters, status, summary and, when scored, every statistic."""
    scored = manifest.get("observed") is not None
    head = ["rank", "label", "roughness", "inflow_m3s", "status"] + list(CSV_SUMMARY)
    if scored:
        head += list(CSV_COUNTS) + [key for key, _, _, _ in P.METRICS]
    order = dict((r["label"], i + 1)
                 for i, r in enumerate(ranked(manifest["runs"], manifest.get("measure",
                                                                                "csi"))))
    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(head)
        for run in manifest["runs"]:
            row = flatten(run)
            values = [order.get(run["label"], ""), run["label"], row["roughness"],
                      row["inflow"], row["status"]]
            values += [row.get(k) for k in CSV_SUMMARY]
            if scored:
                values += [row.get(k) for k in CSV_COUNTS]
                values += [row.get(k) for k, _, _, _ in P.METRICS]
            writer.writerow(["" if v is None else v for v in values])
    return path


def report(manifest):
    """A plain-text summary: the runs (ranked, if scored) and the main effects."""
    mode = manifest.get("roughness_mode", "manning")
    variables = manifest["variables"]
    measure = manifest.get("measure", "csi")
    runs = completed(manifest)
    scored = manifest.get("observed") is not None
    lines = []

    def params(run):
        return ", ".join(describe_value(v, run.get(v), mode) for v in variables)

    if scored:
        lines.append("Runs ranked by %s against the observed extent (%.2f ha):"
                     % (P.SHORT[measure], manifest["observed"].get("area_ha") or 0.0))
        lines.append("  %4s  %-28s %10s %7s %9s %9s %10s"
                     % ("Rank", "Parameters", "Flooded ha", "CSI", "Hit rate",
                        "Precision", "Error bias"))
        order = ranked(runs, measure)
        for i, run in enumerate(order):
            s = run["scores"]
            lines.append("  %4d  %-28s %10.2f %7s %9s %9s %10s"
                         % (i + 1, params(run), run["summary"]["flooded_ha"],
                            P.fmt(s["csi"]), P.fmt(s["hit_rate"]),
                            P.fmt(s["precision"]), P.fmt(s["error_bias"], 2)))
        if order:
            best = order[0]
            lines += ["", "Best: %s, %s %s." % (params(best), P.SHORT[measure],
                                                P.fmt(best["scores"][measure]))]
    else:
        lines.append("Runs (flooded where the maximum depth is at least %g m):"
                     % manifest.get("threshold", P.DEFAULT_THRESHOLD))
        lines.append("  %-28s %10s %10s %10s"
                     % ("Parameters", "Flooded ha", "Mean m", "Max m"))
        for run in runs:
            s = run["summary"]
            lines.append("  %-28s %10.2f %10.3f %10.3f"
                         % (params(run), s["flooded_ha"], s["mean_depth"], s["max_depth"]))

    effects = manifest.get("effects") or {}
    if any(len(e.get("levels", [])) > 1 for out in effects.values() for e in out.values()):
        lines += ["", "Relative sensitivity (% change in output per % change in the "
                      "parameter, lowest to highest value):"]
        for key in ["flooded_ha"] + sorted(k for k in effects if k != "flooded_ha"):
            name = "flooded area" if key == "flooded_ha" else P.SHORT.get(key, key)
            for v in variables:
                e = (effects.get(key) or {}).get(v)
                if not e or len(e["levels"]) < 2:
                    continue
                lines.append("  %-14s to %-10s %7s" % (name, NAMES[v].lower(),
                                                      P.fmt(e["relative"], 2)))
    return "\n".join(lines)
