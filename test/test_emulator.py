"""Headless tests for the per-cell emulators. Needs numpy only, no QGIS."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from core import emulator as E

# the two sample cells quoted in floodEm.py, for inflows of 25..300 m3/s
FLOWS = [25, 50, 75, 100, 125, 150, 175, 200, 250, 300]
RIVER = [2.09, 2.524, 2.845, 3.14, 3.423, 3.622, 3.736, 3.882, 4.184, 4.514]
FLOODPLAIN = [0, 0, 0.567, 0.862, 1.144, 1.345, 1.459, 1.606, 1.909, 2.238]


def check(condition, message="check failed"):
    # explicit raise rather than assert, which python -O strips (and the QGIS
    # plugin validator rejects)
    if not condition:
        raise AssertionError(message)


def _rating_cells(x, onsets, a=0.05, b=0.6):
    """Depths (N, M) for cells following a * (x - x0)^b above each onset x0."""
    x = np.asarray(x, dtype=float)[:, None]
    x0 = np.asarray(onsets, dtype=float)[None, :]
    dx = np.clip(x - x0, 0.0, None)
    return (a * dx ** b).astype(np.float32)


def _sample():
    X = np.array(FLOWS, dtype=float)[:, None]
    Y = np.array([RIVER, FLOODPLAIN], dtype=np.float32).T
    return X, Y


def test_design_values():
    check(E.design_values(25, 300, 12)[:2] == [25.0, 50.0])
    check(E.design_values(0, 40, 5, "log") == [0.0, 5.0, 10.0, 20.0, 40.0])
    logs = E.design_values(10, 1000, 3, "log")
    check(abs(logs[1] - 100.0) < 1e-6, "geometric spacing: %r" % logs)
    for bad in ((10, 5, 3), (0, 10, 1), (-1, 10, 3)):
        try:
            E.design_values(*bad)
            raise AssertionError("%r should be refused" % (bad,))
        except E.EmulatorError:
            pass


def test_parse_values():
    check(E.parse_values("50, 25; 75 25") == [25.0, 50.0, 75.0])
    for bad in ("10", "10, -5", "ten, 20"):
        try:
            E.parse_values(bad)
            raise AssertionError("%r should be refused" % bad)
        except E.EmulatorError:
            pass


def test_grid_and_labels():
    grid = E.full_grid([10, 20], [0, 5, 10])
    check(len(grid) == 6 and grid[0] == (10, 0) and grid[-1] == (20, 10))
    check(E.full_grid([10, 20]) == [(10, None), (20, None)])
    check(E.scenario_label(12.5, None) == "q12.5")
    check(E.scenario_label(100, 2.5) == "q100_r2.5")


def test_compress_and_expand():
    stack = np.zeros((3, 2, 3), dtype=np.float32)
    stack[2, 0, 1] = 0.5
    stack[1, 1, 2] = -9999.0               # nodata must count as dry
    active, Y = E.compress(stack, wet=0.01)
    check(list(active) == [1], "only the cell that ever got wet is active")
    full = E.expand(Y[2], active, (2, 3))
    check(full[0, 1] == 0.5 and full.sum() == 0.5)


def test_interpolation_reproduces_runs_and_never_falls():
    X, Y = _sample()
    model = E.fit("interp", X, Y)
    for k, q in enumerate(FLOWS):
        pred, sd = model.predict([q])
        check(np.allclose(pred, Y[k], atol=1e-5), "training run at %g not reproduced" % q)
        check(sd is None)
    qs = np.linspace(25, 300, 400)
    preds = np.array([model.predict([q])[0] for q in qs])
    check(np.all(np.diff(preds, axis=0) >= -1e-6), "depth must never fall as flow rises")
    check(np.all(preds >= 0))
    # the floodplain cell is dry at 25 and 50 and must stay exactly dry between them
    check(model.predict([40])[0][1] == 0.0)


def test_interpolation_refuses_extrapolation_unless_allowed():
    X, Y = _sample()
    model = E.fit("interp", X, Y)
    try:
        model.predict([400])
        raise AssertionError("prediction beyond the runs must be refused by default")
    except E.EmulatorError as exc:
        check("25 to 300" in str(exc))
    pred, _ = model.predict([400], allow_extrapolation=True)
    check(pred[0] > RIVER[-1])


def test_interpolation_on_a_grid():
    qs, rs = [10.0, 20.0, 40.0], [0.0, 5.0, 10.0, 20.0]
    X = np.array(E.full_grid(qs, rs), dtype=float)
    f = lambda q, r: 0.1 * q ** 0.6 + 0.02 * r          # monotone in both
    Y = np.array([[f(q, r), 2 * f(q, r)] for q, r in X], dtype=np.float32)
    model = E.fit("interp", X, Y)
    for k, (q, r) in enumerate(X):
        check(np.allclose(model.predict([q, r])[0], Y[k], atol=1e-5))
    mid = model.predict([15, 7.5])[0][0]
    check(f(10, 5) < mid < f(20, 10), "between the four surrounding runs")
    # runs given in any order still form the grid
    shuffled = np.random.RandomState(1).permutation(len(X))
    again = E.fit("interp", X[shuffled], Y[shuffled])
    check(np.allclose(again.predict([15, 7.5])[0], model.predict([15, 7.5])[0]))


def test_incomplete_grid_names_the_missing_run():
    X = np.array(E.full_grid([10, 20], [0, 5]), dtype=float)[:-1]
    Y = np.ones((3, 1), dtype=np.float32)
    try:
        E.fit("interp", X, Y)
        raise AssertionError("an incomplete grid must be refused")
    except E.EmulatorError as exc:
        check("20 m3/s with 5 mm/hr" in str(exc), str(exc))


def test_rating_curve_recovers_the_onset():
    x = np.array(FLOWS, dtype=float)
    onsets = [-40.0, 60.0, 110.0, 180.0]
    Y = _rating_cells(x, onsets)
    model = E.fit("rating", x[:, None], Y)
    p = model.arrays()
    check(np.all(np.abs(p["onset"][1:] - onsets[1:]) < 2.0), "onsets %r" % p["onset"])
    check(np.all(np.abs(p["exponent"] - 0.6) < 0.05), "exponents %r" % p["exponent"])
    for q in (40, 90, 140, 230, 290):
        truth = _rating_cells([q], onsets)[0]
        pred = model.predict([q])[0]
        check(np.all(np.abs(pred - truth) < 0.02 + 0.05 * truth),
              "at %g: %r vs %r" % (q, pred, truth))
    # dry below its onset
    check(model.predict([100])[0][3] == 0.0)


def test_rating_curve_one_wet_run_uses_the_hydraulic_exponent():
    x = np.array([10.0, 20.0, 40.0])
    Y = np.array([[0.0], [0.0], [0.3]], dtype=np.float32)
    model = E.fit("rating", x[:, None], Y)
    check(abs(model.b[0] - E.HYDRAULIC_EXPONENT) < 1e-9)
    check(abs(model.x0[0] - 30.0) < 1e-9, "onset midway between the runs")
    check(abs(model.predict([40])[0][0] - 0.3) < 1e-5)


def test_polynomial_matches_floodem():
    X, Y = _sample()
    model = E.fit("poly", X, Y)
    p = model.arrays()
    # floodEm.py keeps the last dry run, so the floodplain cell starts at 50 m3/s
    check(p["onset"][0] == 25.0 and p["onset"][1] == 50.0, "onsets %r" % p["onset"])
    x = np.array(FLOWS, dtype=float)
    reference = [np.poly1d(np.polyfit(x, RIVER, 3)),
                 np.poly1d(np.polyfit(x[1:], FLOODPLAIN[1:], 3))]
    for q in (60, 130, 210, 290):
        pred = model.predict([q])[0]
        want = [max(ref(q), 0.0) for ref in reference]
        check(np.allclose(pred, want, atol=1e-4), "at %g: %r vs %r" % (q, pred, want))
    check(model.predict([40])[0][1] == 0.0, "dry below the anchoring dry run")


def test_polynomial_order_follows_wet_run_count():
    x = np.array([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0])
    Y = np.zeros((7, 3), dtype=np.float32)
    Y[3:, 0] = [0.1, 0.4, 0.5, 0.9]          # 4 wet + 1 anchor = 5 points: quadratic
    Y[5:, 1] = [0.2, 0.3]                    # 2 wet + 1 anchor = 3 points: straight line
    Y[:, 2] = np.linspace(1, 2, 7) ** 2      # 7 points: cubic
    model = E.fit("poly", x[:, None], Y)
    check(abs(model.coef[0, 3]) < 1e-9 and abs(model.coef[0, 2]) > 1e-6)
    check(abs(model.coef[1, 2]) < 1e-9 and abs(model.coef[1, 3]) < 1e-9)


def test_gaussian_process_interpolates_with_uncertainty():
    X, Y = _sample()
    model = E.fit("gp", X, Y)
    for k, q in enumerate(FLOWS):
        pred, sd = model.predict([q])
        check(np.allclose(pred, Y[k], atol=2e-3), "run at %g: %r vs %r" % (q, pred, Y[k]))
        check(np.all(sd < 1e-2), "sd at a training run should be ~0, got %r" % sd)
    pred, sd = model.predict([225])
    check(np.all(sd > 1e-3), "sd between runs should be above 0, got %r" % sd)
    check(np.all(pred >= 0))
    # restoring from the saved length scales gives the same prediction
    again = E.fit("gp", X, Y, meta=model.meta())
    check(np.allclose(again.predict([180])[0], model.predict([180])[0]))


def test_gaussian_process_two_variables():
    X = np.array(E.full_grid([10.0, 20.0, 30.0, 40.0], [0.0, 10.0, 20.0]), dtype=float)
    Y = np.array([[0.05 * q ** 0.6 + 0.01 * r] for q, r in X], dtype=np.float32)
    model = E.fit("gp", X, Y)
    truth = 0.05 * 25 ** 0.6 + 0.01 * 15
    check(abs(model.predict([25, 15])[0][0] - truth) < 0.01)


def test_one_variable_methods_refuse_two():
    X = np.array(E.full_grid([10, 20], [0, 5]), dtype=float)
    for method in E.ONE_D_ONLY:
        try:
            E.fit(method, X, np.ones((4, 1), dtype=np.float32))
            raise AssertionError("%s must refuse two variables" % method)
        except E.EmulatorError:
            pass
    check(E.applicable(2) == ["interp", "gp"])
    check(E.applicable(1) == list(E.METHODS))


def test_metrics_by_hand():
    obs = np.array([0.0, 0.5, 1.0, 0.0])
    pred = np.array([0.2, 0.5, 0.0, 0.0])
    m = E.metrics(pred, obs, wet=0.1)
    check((m["hits"], m["misses"], m["false_alarms"]) == (1, 1, 1))
    check(abs(m["csi"] - 1.0 / 3.0) < 1e-12)
    check(abs(m["rmse"] - np.sqrt((0.04 + 0 + 1.0) / 3)) < 1e-12)
    check(abs(m["bias"] - (0.2 - 1.0) / 3) < 1e-12)
    check(E.metrics(np.zeros(3), np.zeros(3))["csi"] == 1.0)


def test_cross_validation_skips_the_edges():
    x = np.array(FLOWS, dtype=float)
    Y = _rating_cells(x, np.linspace(-40, 280, 60))
    out = E.cross_validate("interp", x[:, None], Y)
    check(out["summary"]["folds"] == len(FLOWS) - 2, "end runs are extrapolation")
    check(out["summary"]["csi"] > 0.8 and out["summary"]["rmse"] < 0.1, out["summary"])
    rating = E.cross_validate("rating", x[:, None], Y)
    check(rating["summary"]["rmse"] <= out["summary"]["rmse"] + 1e-6,
          "the true model shape should validate at least as well")
    check(rating["summary"]["csi"] > 0.9, rating["summary"])
    short = E.cross_validate("interp", x[:2, None], Y[:2])
    check(short["summary"]["folds"] == 0 and "note" in short["summary"])


def test_cross_validation_on_a_grid_drops_whole_levels():
    X = np.array(E.full_grid([10.0, 20.0, 30.0], [0.0, 5.0, 10.0]), dtype=float)
    Y = np.array([[0.05 * q ** 0.6 + 0.01 * r] for q, r in X], dtype=np.float32)
    out = E.cross_validate("interp", X, Y)
    labels = [f["label"] for f in out["folds"]]
    check(labels == ["inflow 20 m3/s", "rainfall 5 mm/hr"], labels)
    check(all(f["runs"] == 3 for f in out["folds"]))


def test_manifest_roundtrip():
    manifest = {"format": E.FORMAT, "variables": ["inflow"],
                "runs": [{"label": "q10", "inflow": 10.0, "rain": None,
                          "status": "completed", "band": 1},
                         {"label": "q20", "inflow": 20.0, "rain": None,
                          "status": "failed", "band": None}],
                "stack": "training_depth.tif", "active": "interp"}
    path = os.path.join(tempfile.mkdtemp(), "emulator.json")
    E.save_manifest(path, manifest)
    back = E.load_manifest(path)
    check(back == manifest)
    check([r["label"] for r in E.completed_runs(back)] == ["q10"])
    check(E.design_matrix(back, E.completed_runs(back)).tolist() == [[10.0]])
    check(E.describe(back) == "1 of 2 run(s) completed: inflow 10 to 10 m3/s; "
                              "method: Monotone interpolation", E.describe(back))
    del back["stack"]
    check("not fitted yet" in E.describe(back))
    back["format"] = 99
    E.save_manifest(path, back)
    try:
        E.load_manifest(path)
        raise AssertionError("an unknown format must be refused")
    except E.EmulatorError:
        pass
