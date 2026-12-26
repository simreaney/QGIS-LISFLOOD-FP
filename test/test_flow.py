"""Headless tests for the flow animation. Needs numpy; the browser half needs Node."""
import json, os, re, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import numpy as np

import flow_example as X
from core import flow as F
from core import river
from core.gridio import GridSpec


def check(condition, message="check failed"):
    if not condition:
        raise AssertionError(message)


def refused(work, *args, **kwargs):
    try:
        work(*args, **kwargs)
    except F.FlowError as exc:
        return str(exc)
    raise AssertionError("expected this to be refused")


_DECK = {}


def _deck():
    """One small example flood, shared by the tests that only read it."""
    if not _DECK:
        _DECK["folder"] = tempfile.mkdtemp(prefix="lf_flow_")
        _DECK["results"] = X.write_deck(_DECK["folder"], rows=40, cols=60, saves=7)
    return _DECK["results"]


def _copy():
    folder = os.path.join(tempfile.mkdtemp(prefix="lf_flow_"), "deck")
    shutil.copytree(os.path.dirname(_deck()), folder)
    return folder, os.path.join(folder, "results")


def _set_par(folder, drop=(), add=""):
    path = os.path.join(folder, "model.par")
    with open(path) as fh:
        lines = [line for line in fh if line.split()[0] not in drop]
    with open(path, "w") as fh:
        fh.write("".join(lines) + add)


def test_read_grid():
    path = os.path.join(tempfile.mkdtemp(), "a.wd")
    X.write_grid(path, [[1.5, 2], [3, 4], [7, 8]], 10, 20, 5)
    spec, values = F.read_grid(path)
    check((spec.ncols, spec.nrows, spec.cellsize) == (2, 3, 5.0), spec)
    check(values.tolist() == [[1.5, 2], [3, 4], [7, 8]], values)
    text = open(path).read()
    with open(path, "w") as fh:
        fh.write(text.replace("7.000", "-nan").replace("8.000", "1.#IND"))
    check(F.read_grid(path)[1][2].tolist() == [-9999, -9999], "values that are not numbers")
    with open(path, "w") as fh:
        fh.write(text.rsplit("\t", 1)[0])
    check("holds 5 values" in refused(F.read_grid, path))


def test_frames_are_thinned_evenly():
    check(F.pick_frames([3, 0, 1, 2], 10) == [0, 1, 2, 3])
    got = F.pick_frames(range(101), 11)
    check(got == list(range(0, 101, 10)), got)
    got = F.pick_frames(range(100), 7)
    check(len(got) == 7 and got[0] == 0 and got[-1] == 99, got)


def test_velocity_from_faces():
    # one more column than the depth grid, so averaged; the same shape is left alone
    faces = np.array([[0.0, 2.0, 4.0]])
    check(F.to_centres(faces, (1, 2), 1).tolist() == [[1.0, 3.0]])
    check(F.to_centres(faces.T, (2, 1), 0).tolist() == [[1.0], [3.0]])
    check(F.to_centres(faces, (1, 3), 1) is faces)
    refused(F.to_centres, faces, (1, 5), 1)
    # 6 m3/s through a 10 m wide face: surfaces 3 and 2.5, beds 1 and 2 -> 1 m of flow
    v = F.face_velocity(np.array([[0.0, 6.0, 0.0]]), np.array([[1.0, 2.0]]),
                        np.array([[2.0, 0.5]]), 10.0, 1)
    check(abs(v[0, 1] - 0.6) < 1e-12, v)
    v = F.face_velocity(np.array([[0.0, 6.0, 0.0]]).T, np.array([[1.0, 2.0]]).T,
                        np.array([[2.0, 0.5]]).T, 10.0, 0)
    check(abs(v[1, 0] - 0.6) < 1e-12, v)
    # discharge across a face with no water in it is not a speed
    v = F.face_velocity(np.array([[0.0, 6.0, 0.0]]), np.zeros((1, 2)), np.zeros((1, 2)), 10.0, 1)
    check(v[0, 1] == 0.0, v)


def test_estimate_matches_manning_on_a_plane():
    # uniform flow 1 m deep down a 1 in 1000 slope to the south: v = h^(2/3) S^(1/2) / n
    rows = np.arange(30)[:, None] * np.ones((1, 20))
    bed = 50.0 - rows * 10.0 * 0.001
    u, v = F.estimate_velocity(bed, np.ones_like(bed), 10.0, 10.0, 0.05)
    want = np.sqrt(0.001) / 0.05
    check(np.allclose(v[5:-5, 5:-5], want, rtol=0.06), v[15, 10])
    check(np.abs(u).max() < 1e-9 and v.min() >= 0, "south is positive")
    # a level pool written to the nearest millimetre is still water
    rng = np.random.default_rng(1)
    bed = np.round(rng.random((30, 30)), 3)
    u, v = F.estimate_velocity(bed, 3.0 - bed + rng.choice([-0.0005, 0.0005], bed.shape),
                               10.0, 10.0, 0.03)
    check(np.median(np.hypot(u, v)) < 0.02, np.median(np.hypot(u, v)))


def test_sources_agree():
    """Velocity grids, discharge grids and the estimate describe the same flood."""
    run = F.Run(_deck())
    check(run.source == F.VELOCITY and run.saveint == 1200.0, (run.source, run.saveint))
    number = 3
    depth = run.depth(number)
    u, v = run.velocity(number, depth)
    wet = (depth > 0.05) & (np.hypot(u, v) > 0.1)
    check(wet.sum() > 100, "the example should be flooded here")
    run.source = F.DISCHARGE
    a, b = run.velocity(number, depth)
    check(np.abs(np.hypot(u - a, v - b))[wet].max() < 0.05, "from discharge")
    run.source, run.manning = F.ESTIMATE, 0.035
    a, b = run.velocity(number, depth)
    cosine = (u * a + v * b)[wet] / np.maximum(np.hypot(u, v) * np.hypot(a, b), 1e-9)[wet]
    check(np.median(cosine) > 0.95, "direction of the estimate: %.3f" % np.median(cosine))
    ratio = np.median(np.hypot(a, b)[wet] / np.hypot(u, v)[wet])
    check(0.7 < ratio < 1.4, "speed of the estimate: %.2f" % ratio)


def test_choice_of_source():
    folder, results = _copy()
    for name in os.listdir(results):
        if name.endswith((".Vx", ".Vy")) and "0000" in name:
            os.remove(os.path.join(results, name))
    run = F.Run(results)
    check(run.source == F.VELOCITY, "the first save may lack velocity")
    check(not run.velocity(0, run.depth(0))[0].any())
    os.remove(os.path.join(results, "res-0003.Vy"))
    check(F.Run(results).source == F.DISCHARGE, "a gap in the velocities")
    os.remove(os.path.join(results, "res-0003.Qx"))
    check(F.Run(results).source == F.ESTIMATE, "a gap in both")


def test_leftovers_of_an_earlier_run_are_not_used():
    folder, results = _copy()
    _set_par(folder, drop=("voutput", "sim_time"), add="sim_time 4800\n")
    run = F.Run(results)
    check(run.numbers == [0, 1, 2, 3, 4], run.numbers)
    check(run.source == F.DISCHARGE, "the deck did not ask for velocity")
    check(len(run.notes) == 2 and "earlier" in " ".join(run.notes), run.notes)


def test_flow_the_wrong_way_is_turned_round():
    folder, results = _copy()
    said = []
    want, _ = F.prepare(F.Run(results), say=lambda t, level=0: said.append(t))
    check(not any("reversed" in t for t in said), said)
    for name in os.listdir(results):
        if name.endswith(".Vx"):
            path = os.path.join(results, name)
            spec, values = F.read_grid(path)
            X.write_grid(path, -values, spec.xll, spec.yll, spec.cellsize)
    meta, blobs = F.prepare(F.Run(results), say=lambda t, level=0: said.append(t))
    check(sum("west-east" in t for t in said) == 1 and
          not any("north-south" in t for t in said), said)
    check(blobs["speed"] == F.prepare(F.Run(_deck()))[1]["speed"], "the same flow comes out")


def test_centred_grids_of_the_shallow_water_solvers():
    """FV1 and DG2 write cell centres, with y towards the north and discharge per metre."""
    want, _ = F.prepare(F.Run(_deck()))
    for per_metre in (False, True):
        folder, results = _copy()
        for n in range(7):
            stem = os.path.join(results, "res-%04d" % n)
            spec, depth = F.read_grid(stem + ".wd")
            for ext, axis, sign in ((".Vx", 1, 1.0), (".Vy", 0, -1.0)):
                _spec, faces = F.read_grid(stem + ext)
                speed = sign * F.to_centres(faces, depth.shape, axis)
                X.write_grid(stem + ext, speed, spec.xll, spec.yll, spec.cellsize)
                X.write_grid(stem + ext.replace("V", "Q"), speed * depth, spec.xll, spec.yll,
                             spec.cellsize)
        if per_metre:
            _set_par(folder, drop=("voutput",))
        run, said = F.Run(results), []
        check(run.source == (F.DISCHARGE if per_metre else F.VELOCITY), run.source)
        depth = run.depth(3)
        a, b = run.velocity(3, depth)
        u, v = F.Run(_deck()).velocity(3, depth)
        check(np.hypot(a - u, b - v)[depth > 0.1].max() < 0.02, "the same flow comes out")
        F.prepare(run, say=lambda t, level=0: said.append(t))
        check(not any("reversed" in t for t in said), said)


def test_grids_of_zeros_are_passed_over():
    folder, results = _copy()
    for name in os.listdir(results):
        if name.endswith((".Vx", ".Vy")):
            path = os.path.join(results, name)
            spec, values = F.read_grid(path)
            X.write_grid(path, 0 * values, spec.xll, spec.yll, spec.cellsize)
    run = F.Run(results)
    check(run.source == F.DISCHARGE and "zeros" in run.notes[0], (run.source, run.notes))


def test_subgrid_channels_use_both_discharges():
    # a 4 m channel, 1.5 m deep to its banks, in 10 m cells with 0.5 m over the floodplain
    ground, bed = np.full((3, 5), 10.0), np.full((3, 5), 10.0)
    bed[1], width = 8.5, np.zeros((3, 5))
    width[1] = 4.0
    depth = 10.5 - bed
    q, qc = np.full((3, 6), 1.5), np.zeros((3, 6))
    qc[1] = 16.0
    v = F.subgrid_velocity(q, qc, bed, ground, depth, width, 10.0, 1)
    check(np.allclose(v[0], 1.5 / 5.0), "floodplain: %s" % v[0])
    check(np.allclose(v[1], 17.5 / (0.5 * 6 + 2.0 * 4)), "channel: %s" % v[1])
    turned = F.subgrid_velocity(q.T, qc.T, bed.T, ground.T, depth.T, width.T, 10.0, 0)
    check(np.allclose(turned, v.T))


def test_terrain_the_model_ran_with_is_preferred():
    folder, results = _copy()
    spec, dem = F.read_grid(os.path.join(folder, "dem.asc"))
    dem[20, 10:20] -= 2.0
    X.write_grid(os.path.join(results, "res.dem"), dem, spec.xll, spec.yll, spec.cellsize)
    run = F.Run(results)
    check(np.allclose(run.bed, dem) and np.allclose((run.ground - run.bed)[20, 10:20], 2.0))
    os.remove(os.path.join(folder, "dem.asc"))
    _set_par(folder, drop=("DEMfile",))
    check(np.allclose(F.Run(results).bed, dem), "the results are enough on their own")


def test_channel_cells_get_a_velocity():
    spec = GridSpec(20, 10, 0.0, 0.0, 10.0, -9999.0)
    points = [river.point(5, 55, 8, 0.03, 9.0), river.point(100, 55),
              river.point(195, 55, 8, 0.03, 8.62, "FREE")]
    path = os.path.join(tempfile.mkdtemp(), "a.river")
    river.write_river(path, [points])
    back = river.read_river(path)
    check([p[:5] for p in back[0]] == [p[:5] for p in points], back)
    cells = F.channel_cells(back, spec)
    order = np.argsort(cells["col"])
    check(cells["col"][order].tolist() == list(range(20)) and set(cells["row"]) == {4}, cells)
    check(np.allclose(cells["east"], 1.0) and np.allclose(cells["south"], 0.0, atol=1e-9))
    check(np.all(np.diff(cells["bed"][order]) < 0), "the bed falls downstream")
    bed = np.full((10, 20), 12.0)
    bed[cells["row"], cells["col"]] = cells["bed"]
    depth = np.zeros((10, 20))
    depth[4] = 1.0
    u, v = np.zeros((10, 20)), np.zeros((10, 20))
    check(F.channel_velocity(u, v, bed, depth, cells, 10.0, 10.0) == 20)
    want = np.sqrt(0.38 / 190) / 0.03
    check(np.allclose(u[4, 4:-4], want, rtol=0.05), (u[4], want))
    check(not v.any() and not u[:4].any(), "only the channel moves")
    # flow over the banks is not the flow of the channel; a pool with a level surface
    # still moves under the kinematic solver, and is still under the diffusive one
    depth[4] = 12.0 - bed[4]
    u[4] = 0.4
    F.channel_velocity(u, v, bed, depth, cells, 10.0, 10.0)
    check(u[4].min() > 1.0, u[4])
    F.channel_velocity(u, v, bed, depth, cells, 10.0, 10.0, diffusive=True)
    check(np.abs(u[4]).max() < 0.05, u[4])
    # cells the model cut, one row off the line, take the nearest point's properties
    cut = np.zeros((10, 20), dtype=bool)
    cut[5, 3:9] = True
    cells = F.channel_cells(back, spec, cut)
    check(set(cells["row"]) == {5} and cells["col"].tolist() == list(range(3, 9)), cells)
    check(np.allclose(cells["fall"], 0.002) and np.allclose(cells["n"], 0.03), cells)


def test_read_river_with_tributaries():
    main = [river.point(0, 5, 5, 0.03, 9), river.point(50, 5, None, None, None, "TRIB", 1),
            river.point(90, 5, 5, 0.03, 8, "FREE")]
    trib = [river.point(50, 60, 3, 0.04, 10, "QFIX", 2.5),
            river.point(50, 5, 3, 0.04, 8.5, "QOUT", 0)]
    path = os.path.join(tempfile.mkdtemp(), "b.river")
    river.write_river(path, [main, trib])
    back = river.read_river(path)
    check([len(s) for s in back] == [3, 2], back)
    check(back[0][1].width is None and back[0][1].bctype == "TRIB" and back[0][1].bcvalue == "1")
    check(back[1][0].n == 0.04 and back[1][0].bctype == "QFIX", back[1][0])
    with open(path, "w") as fh:
        fh.write("4\n0 0\n")
    try:
        river.read_river(path)
        raise AssertionError("a file cut short must be refused")
    except river.RiverError:
        pass


def test_blocks_keep_volume_and_discharge():
    rng = np.random.default_rng(2)
    depth, u, v = rng.random((6, 9)), rng.random((6, 9)), rng.random((6, 9))
    d, a, b = F.coarsen(np.ones((6, 9), bool), depth, u, v, 3)
    check(d.shape == (2, 3) and abs(d.sum() * 9 - depth.sum()) < 1e-9, "volume")
    check(abs((d * a).sum() * 9 - (depth * u).sum()) < 1e-9, "discharge")
    check(F.block_size(100, 100, 10000) == 1 and F.block_size(100, 101, 10000) == 2)
    check(F.block_size(1000, 1000, 250000) == 2 and F.block_size(3000, 3000, 250000) == 6)


def test_window_follows_the_flood():
    wet = np.zeros((100, 200), dtype=bool)
    wet[40:51, 100:151] = True
    check(F.flood_window(wet, 0.1) == (35, 56, 95, 156), F.flood_window(wet, 0.1))
    wet[:, :] = True
    check(F.flood_window(wet) == (0, 100, 0, 200))


def test_speed_codes():
    values = np.array([-3.0, -0.5, 0.0, 0.01, 1.0, 3.0, 9.0])
    back = F.decode_speed(F.encode_speed(values, 3.0), 3.0)
    check(np.allclose(back[:-1], values[:-1], atol=0.02) and back[-1] == 3.0, back)


def test_what_cannot_be_animated_is_explained():
    empty = tempfile.mkdtemp()
    check("saved depth grids" in refused(F.Run, empty))
    folder, results = _copy()
    os.remove(os.path.join(folder, "model.par"))
    check(".par" in refused(F.Run, results))
    check("save interval" in refused(F.Run, results, dem_path=os.path.join(folder, "dem.asc")))
    run = F.Run(results, dem_path=os.path.join(folder, "dem.asc"), saveint=1200)
    check("never reaches" in refused(F.prepare, run, min_depth=50.0))
    check(refused(F.prepare, run, cancelled=lambda: True) == "Cancelled.")
    X.write_grid(os.path.join(folder, "small.asc"), np.ones((5, 5)), 0, 0, 10)
    check("different" in refused(F.Run, results, dem_path=os.path.join(folder, "small.asc"),
                                 saveint=1200))


def test_page_is_one_file_and_escapes_its_title():
    meta, blobs = F.prepare(F.Run(_deck()))
    title = "</script><b>{{TITLE}} /*FLOW_CORE*/ & co"
    meta.update(title=title, depth_classes=[[0.05, "#d6ecfa"]])
    path = os.path.join(tempfile.mkdtemp(), "new folder", "a.html")
    size = F.write_page(path, meta, blobs, "data:image/jpeg;base64,AAAA")
    page = open(path, encoding="utf-8").read()
    check(size == os.path.getsize(path) and size < 1.5e6, size)
    check("<title>&lt;/script&gt;&lt;b&gt;{{TITLE}} /*FLOW_CORE*/ &amp; co</title>" in page)
    stored = re.search(r'id="meta">(.*?)</script>', page, re.S).group(1)
    check(json.loads(stored)["title"] == title, "the title survives")
    check(page.count("FlowCore = factory()") == 1, "the scripts go in once")
    check(not re.search(r'(src|href)="https?:', page), "nothing is fetched")


def test_browser_core_with_node():
    node = shutil.which("node")
    if not node:
        print("  (skipped: Node is not installed)")
        return
    run = F.Run(_deck())
    meta, blobs = F.prepare(run)
    grid, spec = meta["grid"], run.spec
    r0 = int(round((spec.yll + spec.nrows * spec.cellsize - grid["bounds"][3]) / spec.cellsize))
    c0 = int(round((grid["bounds"][0] - spec.xll) / spec.cellsize))
    window = (slice(r0, r0 + grid["height"]), slice(c0, c0 + grid["width"]))
    depths, us, vs = [], [], []
    for n in run.numbers:
        d = run.depth(n)
        u, v = run.velocity(n, d)
        dry = d < meta["min_depth"]
        for out, a in ((depths, d), (us, u), (vs, v)):
            out.append(np.where(dry, 0.0, a)[window].ravel().round(5).tolist())
    path = os.path.join(tempfile.mkdtemp(), "fixture.json")
    with open(path, "w") as fh:
        json.dump({"meta": meta, "blobs": blobs, "bed": run.bed[window].ravel().tolist(),
                   "depth": depths, "u": us, "v": vs}, fh)
    done = subprocess.run([node, os.path.join(HERE, "web", "flow_core_test.js"),
                           os.path.join(F.WEB_DIR, F.CORE_JS), path],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=60)
    check(done.returncode == 0, "the browser core failed under Node:\n" + done.stdout)
    check("flow core: all passed" in done.stdout, done.stdout)
