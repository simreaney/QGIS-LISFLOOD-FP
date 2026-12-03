"""
How well a modelled flood matches an observed one: binary flood-extent statistics.

A cell is flooded in the model when its maximum depth reaches a threshold, and flooded
in the observation when it falls inside the observed outline. Over the cells being
evaluated, every cell is then one of four kinds (Bates and De Roo, 2000; Wing et al.,
2017):

    A  hit                 flooded in both
    B  false alarm         flooded in the model only (over-prediction)
    C  miss                flooded in the observation only (under-prediction)
    D  correct negative    dry in both

Every statistic below is a ratio of those four counts. Some depend on D and so on how
much dry land happens to be in the domain -- overall accuracy and kappa rise just by
enlarging the domain -- which is why the critical success index, which ignores D, is
the usual measure for calibrating flood models.

QGIS-free; numpy only.
"""

import numpy as np

DEFAULT_THRESHOLD = 0.10      # m; shallower water is not counted as flooding

#: contingency map codes; 0 is nodata (outside the cells evaluated)
OUTSIDE, DRY, HIT, FALSE_ALARM, MISS = 0, 1, 2, 3, 4
#: (code, legend label, colour, opacity 0-255)
CLASSES = [
    (DRY, "Dry in both", "#d9d9d9", 90),
    (HIT, "Hit: flooded in both", "#2166ac", 255),
    (FALSE_ALARM, "False alarm: modelled only (over-prediction)", "#f4a582", 255),
    (MISS, "Miss: observed only (under-prediction)", "#b2182b", 255),
]

#: the statistics, in report order: (key, label, group, formula)
METRICS = [
    ("csi", "Critical success index (CSI)", "Accuracy", "A / (A + B + C)"),
    ("hit_rate", "Hit rate (recall, producer's accuracy)", "Accuracy", "A / (A + C)"),
    ("f1", "F1 score", "Accuracy", "2A / (2A + B + C)"),
    ("accuracy", "Overall accuracy", "Accuracy", "(A + D) / N"),
    ("kappa", "Cohen's kappa", "Accuracy", "agreement beyond chance"),
    ("precision", "Precision (user's accuracy)", "Precision", "A / (A + B)"),
    ("far", "False alarm ratio", "Precision", "B / (A + B)"),
    ("error_bias", "Error bias", "Bias", "B / C; above 1 over-predicts"),
    ("extent_ratio", "Modelled / observed flooded area", "Bias", "(A + B) / (A + C)"),
]
LABELS = dict((key, label) for key, label, _, _ in METRICS)
#: measures runs can be ranked by when calibrating: (key, label)
MEASURES = [("csi", "Critical success index (CSI)"), ("kappa", "Cohen's kappa")]
#: short column headings, for tables
SHORT = {"csi": "CSI", "hit_rate": "Hit rate", "f1": "F1", "accuracy": "Accuracy",
         "kappa": "Kappa", "precision": "Precision", "far": "FAR",
         "error_bias": "Error bias", "extent_ratio": "Area ratio"}


class PerformanceError(Exception):
    pass


def _ratio(num, den):
    return None if den == 0 else float(num) / float(den)


def flooded(depth, threshold=DEFAULT_THRESHOLD):
    """Cells at or above the threshold; nodata (NaN) cells are never flooded."""
    depth = np.asarray(depth, dtype=float)
    with np.errstate(invalid="ignore"):
        return np.isfinite(depth) & (depth >= float(threshold))


def evaluated(shape, domain=None, depth=None):
    """The cells to count: inside `domain` (all by default) and not nodata in `depth`."""
    cells = np.ones(shape, dtype=bool) if domain is None else np.asarray(domain, bool)
    if cells.shape != tuple(shape):
        raise PerformanceError("The evaluation mask is %s cells but the grid is %s."
                               % (cells.shape, tuple(shape)))
    if depth is not None:
        cells = cells & np.isfinite(np.asarray(depth, dtype=float))
    return cells


def contingency(modelled, observed, domain=None):
    """Counts of hits, false alarms, misses and correct negatives over `domain`."""
    modelled = np.asarray(modelled, dtype=bool)
    observed = np.asarray(observed, dtype=bool)
    if modelled.shape != observed.shape:
        raise PerformanceError("The modelled grid is %s cells but the observed one is %s."
                               % (modelled.shape, observed.shape))
    cells = evaluated(modelled.shape, domain)
    m, o = modelled & cells, observed & cells
    hits = int(np.count_nonzero(m & o))
    false_alarms = int(np.count_nonzero(m & ~o))
    misses = int(np.count_nonzero(o & ~m))
    total = int(np.count_nonzero(cells))
    return {"hits": hits, "false_alarms": false_alarms, "misses": misses,
            "correct_negatives": total - hits - false_alarms - misses, "cells": total}


def scores(counts):
    """Every statistic in METRICS from contingency counts; None where undefined."""
    a, b = counts["hits"], counts["false_alarms"]
    c, d = counts["misses"], counts["correct_negatives"]
    n = a + b + c + d
    kappa = None
    if n:
        observed_agreement = (a + d) / float(n)
        chance = ((a + b) * (a + c) + (c + d) * (b + d)) / float(n) ** 2
        if chance < 1.0:
            kappa = (observed_agreement - chance) / (1.0 - chance)
    return {
        "csi": _ratio(a, a + b + c),
        "hit_rate": _ratio(a, a + c),
        "f1": _ratio(2 * a, 2 * a + b + c),
        "accuracy": _ratio(a + d, n),
        "kappa": kappa,
        "precision": _ratio(a, a + b),
        "far": _ratio(b, a + b),
        "error_bias": _ratio(b, c),
        "extent_ratio": _ratio(a + b, a + c),
    }


def compare(depth, observed, threshold=DEFAULT_THRESHOLD, domain=None, cell_area=1.0):
    """Score a maximum-depth grid against an observed flood mask.

    Returns one flat dict: the counts, every statistic, the threshold and the flooded
    areas in hectares. Cells that are NaN in `depth`, or False in `domain`, are left
    out altogether.
    """
    depth = np.asarray(depth, dtype=float)
    cells = evaluated(depth.shape, domain, depth)
    counts = contingency(flooded(depth, threshold), observed, cells)
    if counts["hits"] + counts["misses"] == 0:
        raise PerformanceError(
            "None of the %d cells evaluated is inside the observed flood extent, so "
            "there is nothing to compare against. Check that the outline overlaps the "
            "model, and that it is in a CRS QGIS can transform." % counts["cells"])
    out = dict(counts)
    out.update(scores(counts))
    ha = float(cell_area) / 1e4
    out.update({
        "threshold": float(threshold),
        "cell_area": float(cell_area),
        "observed_ha": (counts["hits"] + counts["misses"]) * ha,
        "modelled_ha": (counts["hits"] + counts["false_alarms"]) * ha,
        "evaluated_ha": counts["cells"] * ha,
    })
    return out


def contingency_map(modelled, observed, domain=None):
    """A uint8 grid of the CLASSES codes, with OUTSIDE where nothing is evaluated."""
    modelled = np.asarray(modelled, dtype=bool)
    observed = np.asarray(observed, dtype=bool)
    cells = evaluated(modelled.shape, domain)
    out = np.full(modelled.shape, OUTSIDE, dtype=np.uint8)
    out[cells] = DRY
    out[cells & modelled & observed] = HIT
    out[cells & modelled & ~observed] = FALSE_ALARM
    out[cells & ~modelled & observed] = MISS
    return out


# -- formatting --------------------------------------------------------------------
def fmt(value, digits=3):
    return "-" if value is None else "%.*f" % (digits, value)


def report(result, title=None):
    """A plain-text report of one comparison, grouped as accuracy, precision, bias."""
    lines = [title] if title else []
    lines += [
        "Flooded where the maximum depth is at least %g m." % result["threshold"],
        "Observed flooded area %.2f ha, modelled %.2f ha, over %.2f ha evaluated "
        "(%d cells)." % (result["observed_ha"], result["modelled_ha"],
                         result["evaluated_ha"], result["cells"]),
        "",
        "  A hits %d   B false alarms %d   C misses %d   D correct negatives %d"
        % (result["hits"], result["false_alarms"], result["misses"],
           result["correct_negatives"]),
    ]
    group = None
    for key, label, this, formula in METRICS:
        if this != group:
            group = this
            lines += ["", group]
        lines.append("  %-40s %7s   %s" % (label, fmt(result.get(key)), formula))
    notes = []
    if result.get("error_bias") is None and result["false_alarms"]:
        notes.append("Error bias is undefined: the model misses no observed flooding.")
    if notes:
        lines += [""] + notes
    return "\n".join(lines)


def csv_rows(result):
    """(statistic, value) rows for a CSV of one comparison."""
    rows = [("threshold_m", result["threshold"])]
    for key in ("hits", "false_alarms", "misses", "correct_negatives", "cells"):
        rows.append((key, result[key]))
    for key in ("observed_ha", "modelled_ha", "evaluated_ha"):
        rows.append((key, result[key]))
    for key, _, _, _ in METRICS:
        rows.append((key, result.get(key)))
    return rows
