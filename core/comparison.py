"""
Two runs of one model, without and with its flood features, side by side.

Pure Python and numpy: the runs are described by their mass balance rows, their maximum
depth grids and their stage records, whoever produced them.
"""

import csv
import json
import math

import numpy as np

FORMAT = 1
#: smallest change in maximum depth counted as a change, m (the grids hold whole mm)
MIN_CHANGE = 0.01

# columns of the .mass file
TIME, VOLUME, OUTFLOW, VOLUME_ERROR = 0, 5, 8, 10


class ComparisonError(Exception):
    pass


def peak(rows, column):
    """(largest value in a mass balance column, when it happened), or (None, None)."""
    if not rows:
        return None, None
    top = max(rows, key=lambda r: r[column])          # the first, if it is held
    return top[column], (top[TIME] if top[column] > 0 else None)


def read_stage(path):
    """A .stage file as [(x, y, ground or None, peak depth or None)].

    Points outside the model are listed without a ground level and with `-` for depths.
    """
    points, peaks, section = [], [], "header"
    try:
        with open(path) as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    for line in lines:
        text = line.strip()
        if text.startswith("Stage information"):
            section = "points"
        elif text.startswith("Output"):
            section = "skip"
        elif text.startswith("Time"):
            section, peaks = "depths", [None] * len(points)
        elif text and section == "points":
            parts = text.split()
            points.append((float(parts[1]), float(parts[2]), _number(parts[3:4])))
        elif text and section == "depths":
            for i, value in enumerate(text.split()[1:len(points) + 1]):
                value = _number([value])
                if value is not None:
                    peaks[i] = value if peaks[i] is None else max(peaks[i], value)
    return [(x, y, z, peaks[i] if i < len(peaks) else None)
            for i, (x, y, z) in enumerate(points)]


def _number(parts):
    try:
        value = float(parts[0])
    except (IndexError, ValueError):
        return None
    return value if math.isfinite(value) else None


def depth_change(before, after, reshaped=None):
    """Change in maximum depth, NaN where both runs are dry or the ground was dug.

    A pond is meant to hold deep water, so its depth says nothing about flooding.
    """
    change = np.asarray(after, dtype=np.float64) - np.asarray(before, dtype=np.float64)
    change[(before <= 0) & (after <= 0)] = np.nan
    if reshaped is not None:
        change[reshaped] = np.nan
    return change


def summarise(before, after, cell_area, threshold, reshaped=None):
    """Rows of (measure, unit, without, with) for two runs.

    Each run is a dict of `mass` (rows of the .mass file), `depth` (the maximum depth
    grid) and `stage` (from read_stage).
    """
    runs = (before, after)
    rows = []
    flow = [peak(r["mass"], OUTFLOW) for r in runs]
    rows.append(("Peak outflow", "m3/s", flow[0][0], flow[1][0]))
    rows.append(("Time of peak outflow", "min") + tuple(
        None if t is None else t / 60.0 for _, t in flow))
    rows.append(("Most water in the model", "m3") + tuple(
        peak(r["mass"], VOLUME)[0] for r in runs))
    keep = np.ones(np.shape(before["depth"]), dtype=bool) if reshaped is None else ~reshaped
    rows.append(("Flooded area%s" % (" outside reshaped ground" if reshaped is not None
                                     and reshaped.any() else ""), "ha") + tuple(
        float(np.count_nonzero((r["depth"] >= threshold) & keep)) * cell_area / 1e4
        for r in runs))
    for i, (a, b) in enumerate(zip(before["stage"], after["stage"]), 1):
        rows.append(("Stage point %d, peak depth" % i, "m", a[3], b[3]))
        rows.append(("Stage point %d, peak level" % i, "m", _level(a), _level(b)))
    return rows


def _level(point):
    """Peak water level, or None for a point that stays dry or lies off the model."""
    _, _, ground, depth = point
    return None if ground is None or not depth else ground + depth


def difference(a, b):
    return None if a is None or b is None else b - a


def areas_changed(change, cell_area):
    """(hectares shallower, hectares deeper) by at least MIN_CHANGE."""
    with np.errstate(invalid="ignore"):
        less = np.count_nonzero(change <= -MIN_CHANGE + 1e-6)
        more = np.count_nonzero(change >= MIN_CHANGE - 1e-6)
    return less * cell_area / 1e4, more * cell_area / 1e4


def volume_errors(before, after):
    """The largest volume error of each run as a share of its most water, or 0."""
    out = []
    for run in (before, after):
        most = peak(run["mass"], VOLUME)[0] or 0.0
        worst = max([abs(r[VOLUME_ERROR]) for r in run["mass"]] or [0.0])
        out.append(worst / most if most > 0 else 0.0)
    return out


def write_csv(path, rows):
    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["measure", "unit", "without", "with", "change"])
        for name, unit, a, b in rows:
            writer.writerow([name, unit] + [
                "" if v is None else "%.6g" % v for v in (a, b, difference(a, b))])
    return path


def report(rows, changed=None):
    def fmt(value, sign=False):
        return "-" if value is None else ("%+.3f" if sign else "%.3f") % value
    width = max(len("%s (%s)" % r[:2]) for r in rows)
    lines = ["%-*s  %12s  %12s  %12s" % (width, "", "Without", "With", "Change")]
    for name, unit, a, b in rows:
        lines.append("%-*s  %12s  %12s  %12s" % (
            width, "%s (%s)" % (name, unit), fmt(a), fmt(b), fmt(difference(a, b), True)))
    if changed is not None:
        lines += ["", "Maximum depth is lower by %g cm or more over %.2f ha, and higher "
                      "over %.2f ha." % ((MIN_CHANGE * 100,) + tuple(changed))]
    return "\n".join(lines)


def save_manifest(path, manifest):
    with open(path, "w") as fh:
        json.dump(manifest, fh, indent=1)


def load_manifest(path):
    with open(path) as fh:
        manifest = json.load(fh)
    if manifest.get("kind") != "comparison" or manifest.get("format") != FORMAT:
        raise ComparisonError("%s is not a comparison this version can read." % path)
    return manifest
