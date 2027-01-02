"""Headless tests for the with/without comparison. No QGIS needed."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from core import comparison as C


def check(condition, message="check failed"):
    # explicit raise rather than assert, which python -O strips (and the QGIS
    # plugin validator rejects)
    if not condition:
        raise AssertionError(message)


def _mass(flows, volumes, error=0.0):
    rows = []
    for i, (q, v) in enumerate(zip(flows, volumes)):
        row = [0.0] * 12
        row[C.TIME], row[C.OUTFLOW], row[C.VOLUME] = 60.0 * i, q, v
        row[C.VOLUME_ERROR] = error
        rows.append(row)
    return rows


STAGE = """Stage output, depth (m). Stage locations from: out.stage

Stage information (stage,x,y,elev):
1 105.0000 45.0000 10.5000
2 900.0000 45.0000 n/a

Output, depths:
Time; stages 1 to 2
0.00 0.0000 -
60.00 1.2500 -
120.00 0.7500 -
"""


def test_stage_file():
    path = os.path.join(tempfile.mkdtemp(), "res.stage")
    with open(path, "w") as fh:
        fh.write(STAGE)
    check(C.read_stage(path) == [(105.0, 45.0, 10.5, 1.25), (900.0, 45.0, None, None)],
          str(C.read_stage(path)))
    check(C.read_stage(path + "x") == [])


def test_summary_and_change():
    before = {"mass": _mass([0, 2, 1], [0, 50, 20]),
              "depth": np.array([[0.0, 0.5, 0.2, 0.0]]), "stage": [(0, 0, 10.0, 0.5)]}
    after = {"mass": _mass([0, 1, 1.5], [0, 60, 20], 1.2),
             "depth": np.array([[0.0, 0.3, 2.0, 0.4]]), "stage": [(0, 0, 10.0, 0.0)]}
    pond = np.array([[False, False, True, False]])
    rows = {r[0]: r[2:] for r in C.summarise(before, after, 100.0, 0.1, pond)}
    check(rows["Peak outflow"] == (2, 1.5))
    check(rows["Time of peak outflow"] == (1.0, 2.0))
    check(rows["Most water in the model"] == (50, 60))
    check(rows["Flooded area outside reshaped ground"] == (0.01, 0.02), str(rows))
    check(rows["Stage point 1, peak level"] == (10.5, None), "a dry point has no level")
    change = C.depth_change(before["depth"], after["depth"], pond)
    check(np.isnan(change[0, [0, 2]]).all(), "dry cells and ponds are left out")
    check(np.allclose(change[0, [1, 3]], [-0.2, 0.4]))
    check(C.areas_changed(change, 1e4) == (1.0, 1.0))
    check(C.volume_errors(before, after) == [0.0, 1.2 / 60])


def test_report_and_table():
    rows = [("Peak outflow", "m3/s", 2.0, 1.5), ("Time of peak outflow", "min", None, None)]
    text = C.report(rows, (0.5, 0.25))
    check("-0.500" in text and "0.50 ha" in text, text)
    path = C.write_csv(os.path.join(tempfile.mkdtemp(), "t.csv"), rows)
    check(open(path).read().splitlines() == [
        "measure,unit,without,with,change", "Peak outflow,m3/s,2,1.5,-0.5",
        "Time of peak outflow,min,,,"])


def test_no_outflow_has_no_peak_time():
    check(C.peak(_mass([0, 0], [1, 2]), C.OUTFLOW) == (0, None))
    check(C.peak([], C.OUTFLOW) == (None, None))
