"""Headless tests for walls, ponds and leaky dams. No QGIS needed."""
import collections, json, math, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from core import features as F
from core.gridio import GridSpec
from core.par import ParFile
from core.progress import UNKNOWN_PARAM, classify
from core.river import RiverPoint


def check(condition, message="check failed"):
    # explicit raise rather than assert, which python -O strips (and the QGIS
    # plugin validator rejects)
    if not condition:
        raise AssertionError(message)


def raises(function, *args):
    try:
        function(*args)
    except F.FeatureError as exc:
        return str(exc)
    raise AssertionError("expected a FeatureError")


SPEC = GridSpec(20, 12, 1000.0, 2000.0, 10.0, -9999.0)          # ncols, nrows


def _reachable(start, faces, spec=SPEC):
    """Cells water can reach from `start` without passing one of the faces."""
    blocked = {((f.row, f.col), F.other_cell(f)) for f in faces}
    blocked |= {(b, a) for a, b in blocked}
    seen, queue = {start}, collections.deque([start])
    while queue:
        r, c = queue.popleft()
        for n in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
            if (0 <= n[0] < spec.nrows and 0 <= n[1] < spec.ncols and n not in seen
                    and ((r, c), n) not in blocked):
                seen.add(n)
                queue.append(n)
    return seen


def test_tags_name_the_faces_the_model_blocks():
    # Found by running LISFLOOD-FP 8.2: E on a cell blocks its west face and N its south
    # face, the opposite of the manual.
    east = F.Weir(F.Face("x", 3, 9), 5.0, 10.0, F.WALL, 1)
    x, y, tag = F.weir_line(east, SPEC).split()[:3]
    check((float(x), float(y), tag) == (1105.0, 2085.0, "E"), F.weir_line(east, SPEC))
    south = F.Weir(F.Face("y", 3, 9), 5.0, 10.0, F.WALL, 1)
    x, y, tag = F.weir_line(south, SPEC).split()[:3]
    check((float(x), float(y), tag) == (1095.0, 2085.0, "N"), F.weir_line(south, SPEC))


def test_weir_file():
    path = os.path.join(tempfile.mkdtemp(), "a.weir")
    F.write_weirs(path, [F.Weir(F.Face("x", 0, 0), 5.00001, 7.5, F.WALL, 1)], SPEC)
    rows = open(path).read().splitlines()
    check(rows[0] == "1" and len(rows) == 2)
    check(rows[1].split()[3:] == ["1.7", "5.0001", "0.9", "7.5000"],
          "a crest must round up, never below the ground: " + rows[1])


def test_lines_leave_no_gaps():
    top = 2000.0 + 12 * 10.0
    for name, line in {
            "straight on cell edges": [(1100, 1990), (1100, 2130)],
            "straight through centres": [(1105, 1990), (1105, 2130)],
            "diagonal through centres": [(1000, 2000), (1120, top)],
            "diagonal the other way": [(1200, 2000), (1080, top)],
            "shallow": [(1010, 1990), (1190, 2130)],
            "bent": [(1052, 1990), (1052, 2061), (1133, 2064), (1139, 2130)],
    }.items():
        faces = F.faces_crossed([line], SPEC)
        got = _reachable((0, 0), faces)
        total = SPEC.nrows * SPEC.ncols
        check(0 < len(got) < total, "%s: water gets through" % name)
        check(len(got) + len(_reachable((11, 19), faces)) == total,
              "%s: the wall blocks faces away from the line" % name)


def test_closed_line_holds_water():
    ring = [(1050 + 33 * math.cos(a), 2060 + 33 * math.sin(a))
            for a in np.linspace(0, 2 * math.pi, 40)]
    inside = _reachable((5, 5), F.faces_crossed([ring], SPEC))
    check(abs(len(inside) * 100 - math.pi * 33 ** 2) < 500, "%d cells" % len(inside))


def test_short_and_outside_lines():
    faces, moved = F.line_faces([[(1101, 2081), (1101, 2084)]], SPEC)
    check(faces == [F.Face("x", 3, 9)] and moved, str(faces))
    faces, moved = F.line_faces([[(1101, 2081), (1104, 2081)]], SPEC)
    check(faces == [F.Face("y", 3, 10)] and moved, str(faces))
    check(F.line_faces([[(0, 0), (1, 5)]], SPEC)[0] == [])
    # the edge of the grid has no cell beyond it
    check(F.line_faces([[(1000, 2000), (1000, 2120)]], SPEC)[0] == [])


def test_wall_crest_and_width():
    ground = np.full((12, 20), 5.0)
    ground[3, 10] = 5.5
    ground[4, 10] = np.nan
    faces = [F.Face("x", 3, 9), F.Face("x", 4, 9), F.Face("x", 5, 9)]
    weirs = F.wall_weirs(faces, 1.5, 20.0, ground, 10.0, 7)
    check([w.crest for w in weirs] == [7.0, 6.5], "higher side; no weir beside nodata")
    check(all(w.width == 10.0 for w in weirs))
    # a staircase is longer than the diagonal it stands for
    line = [(1020, 2010), (1090, 2080)]
    faces = F.faces_crossed([line], SPEC)
    weirs = F.wall_weirs(faces, 1.0, math.hypot(70, 70), np.zeros((12, 20)), 10.0)
    check(abs(sum(w.width for w in weirs) - math.hypot(70, 70)) < 1e-9)
    for bad in (None, 0.0, -1.0):
        check("height" in raises(F.wall_weirs, faces, bad, 10.0, ground, 10.0))


def test_pond_volume_is_area_times_depth():
    ground = np.add.outer(np.zeros(6), 20.0 - 0.5 * np.arange(8.0))       # a slope
    coverage = np.zeros((6, 8))
    coverage[1:4, 2:6] = 1.0
    coverage[4, 2:6] = 0.3
    p = F.pond(coverage, 1.2, None, ground, 10.0)
    check(p.mask.sum() == 12 and p.datum == 17.5 and p.rim == 17.5)
    held = (p.datum - p.bed) * p.mask.sum() * 100
    check(abs(held - 13.2 * 100 * 1.2) < 1e-9 and abs(p.volume - held) < 1e-9)
    # much smaller than a cell: one cell, lowered by less
    coverage = np.zeros((6, 8))
    coverage[2, 2], coverage[2, 3] = 0.05, 0.15
    p = F.pond(coverage, 2.0, None, ground, 10.0)
    check(p.mask.sum() == 1 and p.mask[2, 3])
    check(abs((p.datum - p.bed) * 100 - 0.2 * 100 * 2.0) < 1e-9)


def test_pond_rim():
    ground = np.add.outer(np.zeros(5), 20.0 - 0.5 * np.arange(7.0))
    coverage = np.zeros((5, 7))
    coverage[1:4, 2:5] = 1.0
    p = F.pond(coverage, 1.0, None, ground, 10.0)
    terrain = ground.copy()
    terrain[p.mask] = p.bed
    weirs = F.rim_weirs(p.mask, p.rim, terrain, 10.0)
    # only the downhill side needs holding, at the level of the lowest ground inside
    check({w.face for w in weirs} == {F.Face("x", r, 4) for r in (1, 2, 3)}, str(weirs))
    check(all(w.crest == 18.0 for w in weirs))
    bunded = F.pond(coverage, 1.0, 0.8, ground, 10.0)
    weirs = F.rim_weirs(p.mask, bunded.rim, terrain, 10.0)
    check(all(w.crest == 18.8 for w in weirs))
    check(not any(w.face.col == 1 for w in weirs), "runoff must be able to enter uphill")
    # a bund on undug ground
    p = F.pond(coverage, None, 0.5, ground, 10.0)
    check(p.bed is None and p.volume == 0.0 and p.rim == 18.5)


def test_pond_refusals():
    ground, coverage = np.zeros((3, 3)), np.eye(3)
    check("depth" in raises(F.pond, coverage, None, None, ground, 10.0))
    check("negative" in raises(F.pond, coverage, -1.0, None, ground, 10.0))
    check(F.pond(coverage, 1.0, None, ground * np.nan, 10.0) is None)
    check(F.pond(coverage * 0, 1.0, None, ground, 10.0) is None)


def test_leaky_dam_flow_at_the_brim():
    ground = np.full((12, 20), 5.0)
    faces = [F.Face("x", r, 9) for r in (3, 4, 5)]
    ground[3, :], ground[5, :] = 5.4, 9.0             # stream in row 4, bank above the dam
    weirs = F.leaky_weirs(faces, 1.0, 0.2, 10.0, 30.0, ground, 10.0, 2)
    check([w.face.row for w in weirs] == [4, 3], "the high bank needs no weir")
    slot, crest = weirs
    check(slot.crest == 5.0 and crest.crest == 6.0 and crest.width == 10.0)
    target = F.leaky_discharge(6.0, 5.0, 1.0, 0.2, 10.0, [5.0, 5.4], [10.0, 10.0])
    check(abs(F.WEIR_COEFFICIENT * slot.width - target) < 1e-9)
    # by hand: an orifice 10 x 0.2 m under 0.9 m, and a tenth of the body above it
    gap = 0.6 * 10 * 0.2 * math.sqrt(2 * 9.81 * 0.9)
    under = 0.1 * 0.6 * 2 / 3.0 * math.sqrt(2 * 9.81) * 10
    by_hand = gap + under * 0.8 ** 1.5 + under * 0.6 ** 1.5
    check(abs(target - by_hand) < 1e-9, "%g against %g" % (target, by_hand))
    # defaults: no gap, 10% open
    a = F.leaky_weirs(faces, 1.0, None, None, 30.0, ground, 10.0)
    check(a == F.leaky_weirs(faces, 1.0, 0.0, F.DEFAULT_LEAK, 30.0, ground, 10.0))


def test_leaky_dam_edges():
    ground = np.full((12, 20), 5.0)
    one = [F.Face("x", 4, 9)]
    # fully open dams cannot pass more than the whole face
    weirs = F.leaky_weirs(one, 1.0, 0.9, 100.0, 10.0, ground, 10.0)
    check(len(weirs) == 1 and weirs[0].width <= 10.0)
    # no openings: a wall
    weirs = F.leaky_weirs(one, 1.0, 0.0, 0.0, 10.0, ground, 10.0)
    check(weirs[0].crest == 6.0 and weirs[0].width == 10.0)
    check(not F.lacks_crest(weirs, ground), "a solid dam has its crest")
    check(F.lacks_crest(F.leaky_weirs(one, 1.0, 0.0, 10.0, 10.0, ground, 10.0), ground))
    two = one + [F.Face("x", 5, 9)]
    check(not F.lacks_crest(F.leaky_weirs(two, 1.0, 0.0, 10.0, 20.0, ground, 10.0), ground))
    check("gap" in raises(F.leaky_weirs, one, 1.0, 1.0, 10.0, 10.0, ground, 10.0))
    check("percent" in raises(F.leaky_weirs, one, 1.0, 0.0, 110.0, 10.0, ground, 10.0))
    check("height" in raises(F.leaky_weirs, one, None, 0.0, 10.0, 10.0, ground, 10.0))


def test_one_structure_per_face():
    face, other = F.Face("x", 1, 1), F.Face("y", 1, 1)
    low, high = F.Weir(face, 5.0, 10.0, F.WALL, 1), F.Weir(face, 6.0, 10.0, F.WALL, 2)
    dam = F.Weir(face, 4.0, 2.0, F.LEAKY, 3)
    rim = F.Weir(other, 4.0, 10.0, F.RIM, 4)
    check(F.merge([[low], [high]]) == ([high], 1))
    check(F.merge([[high], [low]]) == ([high], 1))
    check(F.merge([[dam], [high]]) == ([dam], 1) == F.merge([[high], [dam]]))
    check(F.merge([[rim], [rim._replace(crest=5.0, feature=5)]])[1] == 0,
          "ponds side by side share a rim")
    check([w.face for w in F.merge([[rim], [low]])[0]] == [face, other])


def test_channel_cells_keep_flowing():
    points = [RiverPoint(1005.0, 2065.0, 5, .03, 1, None, None),
              RiverPoint(1195.0, 2065.0, 5, .03, 0, None, None)]
    cells = F.channel_cells([points], SPEC)
    check(cells == {(5, c) for c in range(20)}, str(sorted(cells)))
    weirs = F.wall_weirs(F.faces_crossed([[(1100, 2000), (1100, 2120)]], SPEC), 1.0, 120.0,
                         np.zeros((12, 20)), 10.0)
    keep, dropped = F.split_by_channel(weirs, cells)
    check(len(keep) == 11 and [w.face.row for w in dropped] == [5])


def test_check_layer_is_repeatable():
    weirs = [F.Weir(F.Face("x", 3, 9), 5.0, 10.0, F.WALL, 1)]
    folder = tempfile.mkdtemp()
    a = open(F.write_geojson(os.path.join(folder, "a"), weirs, SPEC, "EPSG:27700")).read()
    b = open(F.write_geojson(os.path.join(folder, "b"), weirs, SPEC, "EPSG:27700")).read()
    check(a == b)
    doc = json.loads(a)
    check(doc["features"][0]["geometry"]["coordinates"] == [[1100, 2090], [1100, 2080]])
    check(doc["crs"]["properties"]["name"] == "urn:ogc:def:crs:EPSG::27700")


def _levels(text):
    par = ParFile()
    par.set("sim_time", "10")
    par.merge_text(text)
    return {(i.key, i.level) for i in par.validate()}


def test_solvers_that_would_lose_the_structures():
    for solver in ("Roe", "Roe_slow", "fv1", "dg2"):
        check(("weirfile", "ERROR") in _levels("weirfile a.weir\n" + solver), solver)
    for solver in ("acceleration", "adaptoff", "SGC_enable"):
        check(("weirfile", "ERROR") not in _levels("weirfile a.weir\n" + solver), solver)
    check(("weirfile", "WARN") in _levels("weirfile a.weir\nSGCwidth w.asc"))
    check(("riverfile", "ERROR") in _levels("riverfile a.river\nSGC_enable"))
    check(("riverfile", "ERROR") not in _levels("riverfile a.river\nacceleration"))
    check(("rainfallmask", "WARN") in _levels("rainfallmask m.asc\nSGC_enable"))


def test_sgc_enable_is_not_reported_as_a_typo():
    line = "Unknown parameter ignored: %s."
    check(not UNKNOWN_PARAM.findall(line % "SGC_enable"))
    check(UNKNOWN_PARAM.findall(line % "sim_tme") == ["sim_tme"])
    check(UNKNOWN_PARAM.findall(line % "SGC_enabled") == ["SGC_enabled"])
    check(classify(line % "SGC_enable") != classify(line % "sim_tme"),
          repr(classify(line % "SGC_enable")))
