"""Headless tests for the forecast web page. Needs numpy; the browser half needs Node."""
import json, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from core import bc as BC
from core import forecast as F

HERE = os.path.dirname(os.path.abspath(__file__))


def check(condition, message="check failed"):
    if not condition:
        raise AssertionError(message)


def test_storm_profile_of_a_constant_rate():
    s = F.storm_profile([0, 10800], [20, 20], 10800)
    check(abs(s["hours"] - 3.0) < 1e-6 and s["window_hours"] == 3, s)
    check(abs(s["peak_to_mean"] - 1.0) < 1e-6, s)
    # a ten-minute run still compares with an hour of forecast rain
    check(F.storm_profile([0, 600], [40, 40], 600)["window_hours"] == 1)


def test_storm_profile_of_a_shaped_storm():
    # a triangle over 2 hours peaking at 30 mm/hr, inside a 4 hour run
    s = F.storm_profile([0, 3600, 7200, 14400], [30, 0, 0, 0], 14400)
    check(abs(s["hours"] - 1.0) < 0.01, s)
    check(abs(s["peak_to_mean"] - 2.0) < 0.02, s)
    s = F.storm_profile([0, 3600, 7200], [0, 10, 0], 7200)
    check(abs(s["hours"] - 2.0) < 0.01 and abs(s["peak_to_mean"] - 2.0) < 0.02, s)
    try:
        F.storm_profile([0, 100], [0, 0], 100)
        raise AssertionError("a storm with no rain must be refused")
    except F.ForecastError:
        pass


def test_read_timeseries_round_trip():
    path = os.path.join(tempfile.mkdtemp(), "rain.txt")
    BC.write_timeseries(path, BC.Series("rain", "hours", [0, 1, 3], [5, 10, 0]))
    s = BC.read_timeseries(path)
    check(s.units == "hours" and s.times == [0, 1, 3] and s.values == [5, 10, 0], s)
    check(BC.series_seconds(s) == [0, 3600, 10800])


def test_page_levels_keep_training_rates_and_fill_gaps():
    levels = F.page_levels([10, 20, 40], 8)
    check(levels[0] == 0.0 and all(v in levels for v in (10.0, 20.0, 40.0)), levels)
    check(len(levels) == 8 and levels == sorted(set(levels)), levels)
    # the gap below the lowest run is not split: there is no run to split it with
    check(not any(0 < v < 10 for v in levels), levels)
    check(max(np.diff(levels[1:])) <= 10.0 + 1e-9, "the widest gaps are split first")
    check(F.page_levels([0, 5, 10], 3) == [0.0, 5.0, 10.0])
    check(len(F.page_levels(range(0, 50, 2), 16)) == 25, "all training rates are kept")


def test_depth_classes_start_at_the_flood_depth():
    classes = [(0.05, "a"), (0.10, "b"), (0.25, "c"), (0.5, "d")]
    check(F.depth_classes(classes, 0.1) == [[0.1, "b"], [0.25, "c"], [0.5, "d"]])
    check(F.depth_classes(classes, 0.3) == [[0.3, "c"], [0.5, "d"]])
    check(F.depth_classes(classes, 0.01) == [[0.01, "a"], [0.05, "a"], [0.1, "b"],
                                             [0.25, "c"], [0.5, "d"]])


def test_encoding_is_fine_where_it_matters_and_monotone():
    depths = np.linspace(0, 3.0, 3001)
    back = F.decode(F.encode(depths, 3.0), 3.0)
    near = np.abs(depths - 0.1) < 0.02
    check(np.abs(back - depths)[near].max() < 0.003, "a few mm near the flood depth")
    check(np.abs(back - depths).max() < 0.015, "about a centimetre at worst")
    check(np.all(np.diff(F.encode(depths, 3.0).astype(int)) >= 0))
    stack = np.array([[0.0, 0.3], [0.2, 0.1], [0.1, 0.4]], dtype=np.float32)
    check(F.make_monotone(stack) == 2)
    check(np.allclose(stack, [[0.0, 0.3], [0.2, 0.3], [0.2, 0.4]]), stack.tolist())


def test_pack_round_trip():
    positions = np.array([3, 7, 8, 100], dtype=np.uint32)
    codes = np.arange(12, dtype=np.uint8).reshape(3, 4)
    blob = F.pack(positions, codes)
    p, c = F.unpack(blob, 4, 3)
    check(p.tolist() == positions.tolist() and c.tolist() == codes.tolist())
    check(F.pack(positions, codes) == blob, "the same maps give the same file")


def test_render_page():
    page = F.render_page("Flood <test> & co", "A description")
    check("<title>Flood &lt;test&gt; &amp; co</title>" in page)
    check("{{" not in page and F.CORE_MARKER not in page)
    check("ForecastCore" in page and "class Emulator" in page, "the core script is inlined")
    check('src="flood-data.js"' in page)
    script = F.data_script({"title": "x"}, "AAAA")
    body = script.split("window.FLOOD_DATA = ", 1)[1].rstrip().rstrip(";")
    check(json.loads(body) == {"meta": {"title": "x"}, "data": "AAAA"})


def _fixture():
    """A six-cell emulator over four rainfall levels, packed as the export packs it."""
    levels = [0.0, 5.0, 10.0, 20.0]
    depths = np.array([
        [0.00, 0.00, 0.05, 0.30],      # floods between 10 and 20
        [0.20, 0.20, 0.30, 0.40],      # wet with no rain: a river
        [0.00, 0.12, 0.20, 0.30],      # floods between 0 and 5
        [0.00, 0.00, 0.00, 0.05],      # never floods
        [0.00, 0.50, 1.00, 2.00],      # floods early and deep
        [0.00, 0.00, 0.00, 0.15],      # floods between 10 and 20
    ], dtype=np.float32).T             # (levels, cells)
    dmax, threshold = 2.0, 0.1
    codes = F.encode(depths, dmax)
    decoded = F.decode(codes, dmax)
    onsets = []
    for i in range(depths.shape[1]):
        d = decoded[:, i]
        if d[0] >= threshold:
            onsets.append(-1)
            continue
        onset = None
        for j in range(1, len(levels)):
            if d[j] >= threshold:
                onset = levels[j - 1] + (threshold - d[j - 1]) / (d[j] - d[j - 1]) * (
                    levels[j] - levels[j - 1])
                break
        onsets.append(onset)
    positions = np.array([0, 1, 2, 5, 6, 7], dtype=np.uint32)
    meta = {"grid": {"cells": 6, "width": 3, "height": 3, "pixel_m2": 100.0},
            "levels": levels, "dmax": dmax, "threshold": threshold}
    return {"meta": meta, "data": F.pack(positions, codes),
            "expect": {"positions": positions.tolist(), "onsets": onsets,
                       "at75": (0.5 * (decoded[1] + decoded[2])).tolist(),
                       "at20": decoded[3].tolist()}}


def test_browser_core_with_node():
    node = shutil.which("node")
    if not node:
        print("  (skipped: Node is not installed)")
        return
    path = os.path.join(tempfile.mkdtemp(), "fixture.json")
    with open(path, "w") as fh:
        json.dump(_fixture(), fh)
    script = os.path.join(HERE, "web", "forecast_core_test.js")
    run = subprocess.run([node, script, os.path.join(F.WEB_DIR, F.CORE_JS), path],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True, timeout=60)
    check(run.returncode == 0, "the browser core failed under Node:\n" + run.stdout)
    check("forecast core: all passed" in run.stdout, run.stdout)
