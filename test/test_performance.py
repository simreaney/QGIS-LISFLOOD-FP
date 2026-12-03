"""Headless tests for flood-extent statistics and sensitivity testing. numpy only."""
import csv
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from core import performance as P
from core import river as R
from core import sensitivity as S


def check(condition, message="check failed"):
    # explicit raise rather than assert, which python -O strips (and the QGIS
    # plugin validator rejects)
    if not condition:
        raise AssertionError(message)


def close(a, b, tol=1e-9):
    return a is not None and abs(a - b) <= tol


def _example():
    """A 4 x 5 grid: 3 hits, 2 false alarms, 1 miss and 14 correct negatives."""
    depth = np.zeros((4, 5))
    observed = np.zeros((4, 5), dtype=bool)
    depth[0, 0:3] = [0.5, 1.0, 0.2]     # hits
    observed[0, 0:3] = True
    depth[1, 0:2] = [0.3, 0.15]         # false alarms
    observed[2, 0] = True               # miss
    depth[3, 4] = 0.05                  # wet, but below the 0.1 m threshold
    return depth, observed


def test_contingency_counts():
    depth, observed = _example()
    counts = P.contingency(P.flooded(depth, 0.1), observed)
    check(counts == {"hits": 3, "false_alarms": 2, "misses": 1,
                     "correct_negatives": 14, "cells": 20}, counts)
    # with a 1 cm threshold the shallow cell becomes a false alarm
    counts = P.contingency(P.flooded(depth, 0.01), observed)
    check(counts["false_alarms"] == 3 and counts["correct_negatives"] == 13, counts)


def test_scores_by_hand():
    s = P.scores({"hits": 3, "false_alarms": 2, "misses": 1, "correct_negatives": 14})
    check(close(s["csi"], 3 / 6.0), s)
    check(close(s["hit_rate"], 3 / 4.0), s)
    check(close(s["precision"], 3 / 5.0), s)
    check(close(s["far"], 2 / 5.0), s)
    check(close(s["f1"], 6 / 9.0), s)
    check(close(s["accuracy"], 17 / 20.0), s)
    check(close(s["error_bias"], 2.0), s)
    check(close(s["extent_ratio"], 5 / 4.0), s)
    # kappa: po = 0.85, pe = (5*4 + 15*16) / 400 = 0.65
    check(close(s["kappa"], (0.85 - 0.65) / 0.35), s)


def test_f1_and_csi_agree():
    """F1 = 2 CSI / (1 + CSI), so ranking by either gives the same order."""
    for counts in ({"hits": 7, "false_alarms": 3, "misses": 5, "correct_negatives": 9},
                   {"hits": 1, "false_alarms": 0, "misses": 8, "correct_negatives": 0}):
        s = P.scores(counts)
        check(close(s["f1"], 2 * s["csi"] / (1 + s["csi"])), s)


def test_undefined_scores_are_none():
    perfect = P.scores({"hits": 4, "false_alarms": 0, "misses": 0, "correct_negatives": 0})
    check(perfect["csi"] == 1.0 and perfect["precision"] == 1.0)
    check(perfect["error_bias"] is None, "no misses: error bias is undefined")
    check(perfect["kappa"] is None, "a single class leaves kappa undefined")
    dry = P.scores({"hits": 0, "false_alarms": 0, "misses": 3, "correct_negatives": 5})
    check(dry["precision"] is None and dry["far"] is None and dry["csi"] == 0.0, dry)


def test_compare_respects_the_domain_and_nodata():
    depth, observed = _example()
    domain = np.ones_like(observed)
    domain[1, :] = False                       # drops both false alarms
    out = P.compare(depth, observed, 0.1, domain, cell_area=100.0)
    check(out["false_alarms"] == 0 and out["cells"] == 15, out)
    check(close(out["csi"], 0.75) and close(out["observed_ha"], 0.04), out)
    depth = depth.copy()
    depth[0, 0] = np.nan                       # nodata: not a miss, not counted
    out = P.compare(depth, observed, 0.1)
    check(out["hits"] == 2 and out["misses"] == 1 and out["cells"] == 19, out)


def test_compare_refuses_an_outline_off_the_grid():
    depth, _ = _example()
    try:
        P.compare(depth, np.zeros(depth.shape, dtype=bool))
        raise AssertionError("an empty observation must be refused")
    except P.PerformanceError as exc:
        check("nothing to compare" in str(exc), str(exc))


def test_contingency_map_codes():
    depth, observed = _example()
    domain = np.ones(depth.shape, dtype=bool)
    domain[3, 4] = False
    codes = P.contingency_map(P.flooded(depth, 0.1), observed, domain)
    check(codes.dtype == np.uint8)
    check(codes[0, 0] == P.HIT and codes[1, 0] == P.FALSE_ALARM, codes)
    check(codes[2, 0] == P.MISS and codes[2, 2] == P.DRY and codes[3, 4] == P.OUTSIDE,
          codes)
    check(int((codes == P.HIT).sum()) == 3 and int((codes == P.MISS).sum()) == 1)


def test_report_groups_accuracy_precision_and_bias():
    depth, observed = _example()
    text = P.report(P.compare(depth, observed, 0.1, cell_area=25.0), "Run 1")
    for needle in ("Run 1", "Accuracy", "Precision", "Bias",
                   "Critical success index (CSI)", "0.500", "B false alarms 2"):
        check(needle in text, "%r missing from:\n%s" % (needle, text))
    rows = dict(P.csv_rows(P.compare(depth, observed, 0.1)))
    check(rows["hits"] == 3 and close(rows["csi"], 0.5), rows)


def test_parse_values():
    check(S.parse_values("0.05, 0.03; 0.03 0.08", positive=True) == [0.03, 0.05, 0.08])
    check(S.parse_values("40") == [40.0], "a single value is a valid design")
    check(S.parse_values("0, 10", "Inflow") == [0.0, 10.0], "an inflow of 0 is allowed")
    for text, positive in (("0, 0.05", True), ("-1", False), ("abc", False), ("", False)):
        try:
            S.parse_values(text, positive=positive)
            raise AssertionError("%r should be refused" % text)
        except S.SensitivityError:
            pass


def test_scenarios_and_labels():
    grid = S.scenarios([0.03, 0.06], [10, 20, 40])
    check(len(grid) == 6 and grid[0] == (0.03, 10) and grid[-1] == (0.06, 40), grid)
    check(S.scenarios(None, [10, 20]) == [(None, 10), (None, 20)])
    check(S.label(0.035, 100) == "n0.035_q100")
    check(S.label(1.5, None, "scale") == "x1.5")
    check(S.label(None, 25) == "q25" and S.label(None, None) == "as_given")
    check(S.describe_value("roughness", 0.04) == "n = 0.04")
    check(S.describe_value("roughness", 2, "scale") == "roughness x 2")


def test_summarise():
    depth, _ = _example()
    s = S.summarise(depth, 0.1, cell_area=100.0)
    check(s["flooded_cells"] == 5 and close(s["flooded_ha"], 0.05), s)
    check(close(s["mean_depth"], (0.5 + 1.0 + 0.2 + 0.3 + 0.15) / 5) and
          close(s["max_depth"], 1.0), s)
    dry = S.summarise(np.zeros((2, 2)), 0.1)
    check(dry["flooded_ha"] == 0.0 and dry["mean_depth"] == 0.0, dry)


def test_ensemble_frequency_and_range():
    runs = [np.array([[0.0, 0.2], [0.5, 0.05]]),
            np.array([[0.0, 0.4], [0.0, 0.05]]),
            np.array([[0.3, 0.6], [1.0, 0.05]])]
    domain = np.array([[True, True], [True, False]])
    ens = S.Ensemble(0.1, domain)
    for r in runs:
        ens.add(r)
    freq, spread = ens.maps()
    check(np.allclose(freq[0], [1 / 3.0, 1.0]) and close(freq[1, 0], 2 / 3.0), freq)
    check(np.allclose(spread[0], [0.3, 0.4]) and close(spread[1, 0], 1.0, 1e-6), spread)
    check(np.isnan(freq[1, 1]) and np.isnan(spread[1, 1]), "outside the domain is NaN")
    try:
        S.Ensemble().maps()
        raise AssertionError("an empty ensemble has no maps")
    except S.SensitivityError:
        pass


def test_main_effects_and_relative_sensitivity():
    # flooded area = 100 * q / n: proportional to inflow, inversely to roughness
    runs = [{"roughness": n, "inflow": q, "area": 100.0 * q / n}
            for n in (0.02, 0.04) for q in (10.0, 30.0)]
    effects = S.main_effects(runs, ["roughness", "inflow"], "area")
    q = effects["inflow"]
    check(q["levels"] == [10.0, 30.0], q)
    # mean over roughness at q = 10: (50000 + 25000) / 2
    check(close(q["means"][0], 37500.0) and close(q["means"][1], 112500.0), q)
    check(close(q["relative"], 1.0), "area is proportional to inflow: %r" % q)
    n = effects["roughness"]
    check(n["relative"] < 0, "more roughness, less area here: %r" % n)
    one = S.main_effects([{"inflow": 5.0, "area": 1.0}], ["inflow"], "area")
    check(one["inflow"]["relative"] is None, "one level has no sensitivity")


def test_ranking_and_report():
    def run(label, n, q, csi, area):
        return {"label": label, "roughness": n, "inflow": q, "status": "completed",
                "summary": {"flooded_ha": area, "flooded_cells": 1, "mean_depth": 0.2,
                            "max_depth": 1.0},
                "scores": {"csi": csi, "hit_rate": 0.9, "precision": 0.8,
                           "error_bias": 1.2, "kappa": None if csi is None else csi - 0.1}}
    runs = [run("n0.03", 0.03, None, 0.61, 12.0), run("n0.05", 0.05, None, 0.72, 10.0),
            run("n0.08", 0.08, None, None, 8.0),
            {"label": "n0.1", "roughness": 0.1, "inflow": None, "status": "failed"}]
    order = S.ranked(runs)
    check([r["label"] for r in order] == ["n0.05", "n0.03"], order)
    manifest = {"format": S.FORMAT, "kind": "sensitivity", "variables": ["roughness"],
                "roughness_mode": "manning", "measure": "csi", "threshold": 0.1,
                "observed": {"area_ha": 11.0}, "runs": runs,
                "effects": {"flooded_ha": S.main_effects(
                    [S.flatten(r) for r in runs[:3]], ["roughness"], "flooded_ha")}}
    text = S.report(manifest)
    check("Best: n = 0.05, CSI 0.720." in text, text)
    check("flooded area   to roughness" in text, text)
    path = os.path.join(tempfile.mkdtemp(), "results.csv")
    S.write_csv(path, manifest)
    rows = list(csv.DictReader(open(path)))
    check(len(rows) == 4 and rows[1]["rank"] == "1" and rows[0]["rank"] == "2", rows)
    check(rows[3]["status"] == "failed" and rows[3]["csi"] == "", rows[3])

    S.save_manifest(os.path.join(os.path.dirname(path), "s.json"), manifest)
    back = S.load_manifest(os.path.join(os.path.dirname(path), "s.json"))
    check(back["runs"][1]["scores"]["csi"] == 0.72)
    back["kind"] = "emulator"
    S.save_manifest(path + ".json", back)
    try:
        S.load_manifest(path + ".json")
        raise AssertionError("another kind of manifest must be refused")
    except S.SensitivityError:
        pass


def test_unscored_report_lists_areas():
    manifest = {"variables": ["inflow"], "roughness_mode": "manning", "threshold": 0.1,
                "observed": None,
                "runs": [{"label": "q10", "roughness": None, "inflow": 10.0,
                          "status": "completed",
                          "summary": {"flooded_ha": 1.5, "mean_depth": 0.25,
                                      "max_depth": 0.9}}]}
    text = S.report(manifest)
    check("10 m3/s" in text and "1.50" in text and "Best" not in text, text)


def test_channel_roughness_scales_with_geometry_only():
    segment = [R.point(0, 0, 10, 0.035, 5.0), R.point(50, 0),
               R.point(100, 0, 10, 0.04, 4.0, "FREE", 0.001)]
    scaled = R.scale_roughness([segment], 2.0)[0]
    check(close(scaled[0].n, 0.07) and close(scaled[2].n, 0.08), scaled)
    check(scaled[1].n is None, "a point without geometry is interpolated by the model")
    check(scaled[2].bctype == "FREE" and scaled[0].width == 10, scaled)
