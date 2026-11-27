"""Headless tests for the QGIS-free core. Run with any Python 3.9+, no QGIS needed."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import bc, gridio, keywords as kw
from core.par import ParFile
from core.progress import classify, MassProgress
from core.results import (COMPLETED, TRUNCATED, adjudicate, died_on_signal, discover,
                          output_stamp)


def check(condition, message="check failed"):
    # explicit raise rather than assert, which python -O strips (and the QGIS
    # plugin validator rejects)
    if not condition:
        raise AssertionError(message)


def test_keyword_registry():
    check(kw.canonical("SIM_TIME") == "sim_time")      # case-insensitive
    check(kw.canonical("dir") == "dirroot")            # alias resolves
    check(kw.canonical("nfp") == "fpfric")
    check(kw.canonical("SGClevee") is None)            # commented out in pars.cpp
    check("sim_time" in kw.suggest("sim_tme"))
    check("log" in kw.DENIED and "gzip" in kw.DENIED)


def test_discharge_conversion_roundtrip():
    # the model multiplies by cellsize, so the deck value is per metre
    check(bc.to_model_discharge(100.0, 50.0) == 2.0)
    check(bc.to_model_discharge(100.0, 50.0, 4) == 0.5)
    check(abs(bc.from_model_discharge(bc.to_model_discharge(73.0, 25.0), 25.0) - 73.0) < 1e-9)


def test_bdy_writes_value_before_time():
    d = tempfile.mkdtemp()
    s = bc.Series("inflow", "seconds", [0, 3600], [10.0, 50.0])
    rows = open(bc.write_bdy(os.path.join(d, "a.bdy"), [s])).read().splitlines()
    check(rows[0].startswith("#"))          # exactly one skipped comment line
    check(rows[1] == "inflow")
    check(rows[2] == "2\tseconds")
    check(rows[3].split() == ["10", "0"])   # value first, then time
    check(rows[4].split() == ["50", "3600"])


def test_series_validation_catches_the_traps():
    bad_time = bc.Series("q", "seconds", [0, 100, 100], [1, 2, 3])
    check(any("non-increasing" in p for p in bc.validate_series(bad_time)))
    bad_units = bc.Series("q", "hrs", [0, 1], [1, 2])
    check(any("not recognised" in p for p in bc.validate_series(bad_units)))
    short = bc.Series("q", "seconds", [0, 10], [1, 2])
    check(any(p.startswith("WARN") for p in bc.validate_series(short, sim_time=1000)))


def test_cross_validate_catches_name_mismatch():
    s = [bc.Series("Inflow", "seconds", [0, 1], [1, 2])]
    p = [bc.PointBC(1, 2, "QVAR", None, "inflow")]        # differs only in case
    check(any("not in the .bdy" in m for m in bc.cross_validate(p, [], s)))


def test_grid_geometry():
    dem_path = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                              "LISFLOOD-FP-code", "testing", "T001_buscot",
                              "buscot.dem.ascii")
    if os.path.exists(dem_path):
        spec = gridio.read_header(dem_path)
        check((spec.ncols, spec.nrows, spec.cellsize) == (76, 48, 50.0))
        check(gridio.qx_spec(spec).ncols == spec.ncols + 1)
        check(gridio.qy_spec(spec).nrows == spec.nrows + 1)
    try:
        gridio.spec_from_geotransform((0, 50, 0, 1000, 0, -25), 10, 10)
        raise AssertionError("non-square cells must be rejected")
    except gridio.NonSquareCellsError:
        pass


def test_par_validation():
    p = ParFile()
    p._entries["sim_tme"] = "3600"       # typo
    p._entries["DEMfile"] = "my dem.asc" # space in path
    p._entries["log"] = None             # denied
    p._entries["routing"] = None         # needs acceleration/SGC
    msgs = [str(i) for i in p.validate()]
    check(any("sim_time" in m for m in msgs))
    check(any("space" in m for m in msgs))
    check(any("log" in m for m in msgs))
    check(any("routing" in m for m in msgs))


def test_par_roundtrip():
    d = tempfile.mkdtemp()
    p = ParFile().set("DEMfile", "dem.asc").set("sim_time", 1000).set("acceleration")
    path = p.write(os.path.join(d, "m.par"))
    q = ParFile.parse(path)
    check(q.get("DEMfile") == "dem.asc")
    check(q.get("sim_time") == "1000")
    check(q.has("acceleration"))


def test_progress_classification():
    k, d = classify("T(mins): M: 500.0, C: 5.3, M/C: 94.94, ETot: 17.6, EFin: 12.3")
    check(k == "progress" and d["efin"] == 12.3)
    k, d = classify("Unknown parameter ignored: sim_tme.")
    check(k == "warn" and d["keyword"] == "sim_tme")
    check(classify("ERROR: Loading DEM. Aborting.")[0] == "error")


def test_signal_detection():
    check(died_on_signal(139) and died_on_signal(-11))
    check(not died_on_signal(0) and not died_on_signal(1))


def test_qvar_series_needs_conversion_too():
    """Regression: a QVAR series carries discharge in the .bdy and must be converted.

    Converting only the QFIX point value leaves QVAR hydrographs raw, and the model
    multiplies them by the cell size -- an end-to-end run asking for 40 m3/s delivered
    400 m3/s on a 10 m grid. Nothing in the model reports this.
    """
    cellsize = 10.0
    hydrograph = [0.0, 40.0, 0.0]                       # m3/s, as a user thinks of it
    converted = [bc.to_model_discharge(q, cellsize) for q in hydrograph]
    check(converted == [0.0, 4.0, 0.0])
    # what the model then applies internally is value * cellsize
    check([v * cellsize for v in converted] == hydrograph)


def test_edge_series_conversion_uses_cell_count():
    spec = gridio.GridSpec(60, 60, 0.0, 0.0, 10.0, -9999.0)
    n = bc.edge_cell_count("W", 0.0, 600.0, spec)
    check(n == 60)
    # 40 m3/s spread over the whole 60-cell edge
    check(bc.to_model_discharge(40.0, spec.cellsize, n) == 40.0 / 600.0)


def test_lowest_edge_cell_ignores_interior_minimum():
    # row 0 = north edge, row (nrows-1) = south edge, col 0 = west, col (ncols-1) = east
    elev = [
        [10,   9,   8,   7, 6],
        [5,  100, 0.5, 100, 5],
        [5,  100, 100, 100, 5],
        [4,   3,   1,   3, 4],
    ]
    spec = gridio.GridSpec(ncols=5, nrows=4, xll=0.0, yll=0.0, cellsize=10.0, nodata=-9999.0)
    # 0.5 is the lowest cell in the whole grid but sits in the interior, where
    # LISFLOOD-FP cannot apply a boundary condition at all -- must be ignored.
    check(bc.lowest_edge_cell(spec, elev, spec.nodata) == ("S", 3, 2))


def test_lowest_edge_cell_skips_nodata():
    elev = [
        [-9999, -9999, -9999],
        [-9999,     5, -9999],   # interior, non-nodata but must still be ignored
        [-9999,     1, -9999],   # south edge, the only real candidate
    ]
    spec = gridio.GridSpec(ncols=3, nrows=3, xll=0.0, yll=0.0, cellsize=1.0, nodata=-9999.0)
    check(bc.lowest_edge_cell(spec, elev, spec.nodata) == ("S", 2, 1))


def test_lowest_edge_cell_all_nodata_returns_none():
    elev = [[-9999, -9999], [-9999, -9999]]
    spec = gridio.GridSpec(ncols=2, nrows=2, xll=0.0, yll=0.0, cellsize=1.0, nodata=-9999.0)
    check(bc.lowest_edge_cell(spec, elev, spec.nodata) is None)


def test_outflow_edge_bc_geometry_matches_cell():
    spec = gridio.GridSpec(ncols=5, nrows=4, xll=0.0, yll=0.0, cellsize=10.0, nodata=-9999.0)
    all_valid = [[0.0] * spec.ncols for _ in range(spec.nrows)]
    # south edge, column 2 -> x in [20, 30)
    single = bc.outflow_edge_bc(spec, "S", 3, 2, all_valid, spec.nodata, width=1)
    check((single.edge, single.start, single.finish, single.type) == ("S", 20.0, 30.0, "FREE"))
    check(single.value is None and single.series is None)   # local water-surface slope

    # widening keeps it centred on the same cell
    wide = bc.outflow_edge_bc(spec, "S", 3, 2, all_valid, spec.nodata, width=3)
    check((wide.start, wide.finish) == (10.0, 40.0))

    # west edge, row 1 (north-to-south indexing) -> y in [20, 30)
    west = bc.outflow_edge_bc(spec, "W", 1, 0, all_valid, spec.nodata, width=1)
    check((west.start, west.finish) == (20.0, 30.0))


def test_outflow_edge_bc_does_not_widen_into_nodata():
    """Regression: widening used to walk into NODATA by index alone.

    LISFLOOD-FP turns a NODATA DEM cell into a ~1e7 m wall (nodata_elevation), so an
    opening that silently included one wasn't the width it claimed to be -- part of
    it was a dam. The window must stop at the edge of the real data instead.
    """
    spec = gridio.GridSpec(ncols=6, nrows=1, xll=0.0, yll=0.0, cellsize=10.0, nodata=-9999.0)
    # south == only row here; valid data only at columns 2 and 3
    elev = [[-9999, -9999, 5.0, 4.0, -9999, -9999]]
    bc_edge = bc.outflow_edge_bc(spec, "S", 0, 3, elev, spec.nodata, width=4)
    # requested 4 cells, but only 2 (columns 2-3, x in [20, 40)) are real data
    check((bc_edge.start, bc_edge.finish) == (20.0, 40.0))
    check(bc.edge_cell_count("S", bc_edge.start, bc_edge.finish, spec) == 2)


def test_par_blocks_gpu_keywords_without_cuda():
    p = ParFile()
    p._entries["cuda"] = None
    msgs = [str(i) for i in p.validate(caps={"cuda": False})]
    check(any("CUDA" in m for m in msgs))


# --- infiltration -----------------------------------------------------------

def _infil_issues(entries, extra=""):
    p = ParFile().set("DEMfile", "dem.asc").set("sim_time", 3600)
    for key, value in entries:
        p.set(key, value)
    p.merge_text(extra)
    return [i for i in p.validate() if i.key in ("infiltration", "infilfile")]


def test_infiltration_converts_mm_per_hour_to_m_per_s():
    check(abs(bc.infiltration_to_model(3.6) - 1e-6) < 1e-18)
    check(bc.infiltration_to_model(0.0) == 0.0)


def test_uniform_infiltration_on_the_standard_solver_is_clean():
    check(_infil_issues([("acceleration", None), ("infiltration", "1e-06")]) == [])


def test_infiltration_grid_without_subgrid_is_rejected():
    issues = _infil_issues([("acceleration", None), ("infilfile", "infil.asc")])
    check(any(i.blocking and "sub-grid" in i.message for i in issues),
          "the standard solvers ignore an infilfile grid")


def test_infiltration_grid_with_subgrid_in_extra_lines_is_accepted():
    # SGC set up through the free-form keyword field must still count
    issues = _infil_issues([("infilfile", "infil.asc")], extra="SGCwidth width.asc\n")
    check(not any(i.blocking for i in issues), [str(i) for i in issues])


def test_uniform_infiltration_on_subgrid_is_rejected():
    issues = _infil_issues([("infiltration", "1e-06")], extra="SGCr 0.1\nSGCp 0.7\n")
    check(any(i.blocking for i in issues), "the sub-grid model ignores the uniform rate")


def test_subgrid_needs_a_switch_not_just_a_subgrid_keyword():
    # SGCn sets a parameter but does not put the model on the sub-grid path
    issues = _infil_issues([("infilfile", "infil.asc"), ("SGCn", "0.035")])
    check(any(i.blocking for i in issues))


def test_infiltration_with_fv1_is_rejected():
    issues = _infil_issues([("fv1", None), ("infiltration", "1e-06")])
    check(any(i.blocking and "FV1" in i.message for i in issues))


def test_infiltration_in_mm_per_hour_by_mistake_warns():
    issues = _infil_issues([("acceleration", None)], extra="infiltration 10\n")
    check(any(not i.blocking and "mm/hr" in i.message for i in issues),
          "10 m/s is almost certainly 10 mm/hr")


# --- 1D channel network -----------------------------------------------------

def test_river_reproduces_reference_structure():
    """The writer must match the hand-authored CTBranchFine network exactly."""
    from core.river import point as P, write_river, validate
    segs = [
        [P(0, 5050, 1000, 0.035, 10, "QFIX", 200.0),
         P(4050, 5050, bctype="TRIB", bcvalue=1),
         P(8050, 5050, bctype="TRIB", bcvalue=2),
         P(10000, 5050, 1000, 0.035, 0, "HFIX", 0.929)],
        [P(0, 9050, 1000, 0.035, 14, "QFIX", 200.0), P(4050, 9050),
         P(4050, 5050, 1000, 0.035, 6, "QOUT", 0)],
        [P(2050, 1050, 1000, 0.035, 9.65685, "QFIX", 200.0), P(4050, 1050),
         P(6050, 3050, 1000, 0.035, 4.82843, "TRIB", 3),
         P(8050, 5050, 1000, 0.035, 2, "QOUT", 0)],
        [P(10000, 1050, 1000, 0.035, 9.65685, "QFIX", 200.0), P(8050, 1050),
         P(6050, 3050, 1000, 0.035, 4.82843, "QOUT", 2)],
    ]
    check(validate(segs) == [])
    d = tempfile.mkdtemp()
    lines = open(write_river(os.path.join(d, "t.river"), segs)).read().splitlines()
    check(lines[0] == "Tribs 4")
    check(lines[1] == "4")                     # segment 0 point count
    check(lines[2].split()[2:] == ["1000", "0.035", "10", "QFIX", "200"])
    check(lines[3].split()[2:] == ["TRIB", "1"])       # no geometry, BC only
    check(lines[6] == "3")                     # segment 1 point count


def test_river_file_ends_with_newline():
    """The reader scans to '\\n' with fgetc, so a missing final newline overruns."""
    from core.river import point as P, write_river
    d = tempfile.mkdtemp()
    path = write_river(os.path.join(d, "t.river"),
                       [[P(0, 0, 10, 0.03, 5, "QFIX", 1.0), P(50, 0, 10, 0.03, 4)]])
    check(open(path, "rb").read().endswith(b"\n"))


def test_river_rejects_unanswered_junction():
    from core.river import point as P, validate
    segs = [[P(0, 0, 10, 0.03, 5, "QFIX", 10.0), P(100, 0, 10, 0.03, 4, "QOUT", 1)],
            [P(0, 100, 10, 0.03, 5, "QFIX", 10.0), P(200, 200, 10, 0.03, 4, "HFIX", 1.0)]]
    problems = validate(segs)
    check(any("no point at those coordinates" in p for p in problems))


def test_river_rejects_bad_segment_reference():
    from core.river import point as P, validate
    segs = [[P(0, 0, 10, 0.03, 5, "QFIX", 1.0), P(50, 0, 10, 0.03, 4, "QOUT", 7)]]
    check(any("only 1 segments" in p for p in validate(segs)))


def test_river_rejects_partial_geometry():
    from core.river import point as P, RiverError
    try:
        P(0, 0, width=10)                      # n and bed missing
        raise AssertionError("partial cross-section geometry must be rejected")
    except RiverError:
        pass


def test_channel_discharge_is_not_converted():
    """Channel Q is m3/s; only .bci discharge is per metre of cell width."""
    from core.river import point as P, format_point
    line = format_point(P(0, 0, 20, 0.035, 10, "QFIX", 30.0))
    check(line.split()[-2:] == ["QFIX", "30"])     # written through unchanged


def _write_mass(work, massint, count):
    """A mass file with records at massint, 2*massint, ... count*massint."""
    with open(os.path.join(work, "res.mass"), "w") as fh:
        fh.write("Time Tstep MinTstep NumTsteps Area Vol Qin Hds Qout Qerror Verror Rain-Inf+Evap\n")
        for k in range(1, count + 1):
            fh.write("%.3f 1.0 1.0 %d 1000.0 50.0 1.0 0.0 0.5 0.0 0.0 0.0\n" % (k * massint, k))


def _write_max(work, text="fresh"):
    with open(os.path.join(work, "res.max"), "w") as fh:
        fh.write(text)


def test_mass_tolerance_is_between_one_and_two_intervals():
    """One massint short is a complete run; two short is truncated, for any sim_time."""
    for sim_time in (1000, 3600, 21600):
        massint = sim_time / 500.0                    # the plugin's automatic massint
        work = tempfile.mkdtemp(prefix="lf_adj_")
        _write_max(work)
        _write_mass(work, massint, 499)               # last record one interval short
        check(adjudicate(work, "res", sim_time, 0).status == COMPLETED,
              "sim_time %g: one interval short must count as complete" % sim_time)
        _write_mass(work, massint, 498)               # two intervals short
        check(adjudicate(work, "res", sim_time, 0).status == TRUNCATED,
              "sim_time %g: two intervals short must count as truncated" % sim_time)


def test_missing_max_inside_the_tolerance_is_truncated():
    work = tempfile.mkdtemp(prefix="lf_adj_")
    _write_mass(work, 43.2, 499)
    out = adjudicate(work, "res", 21600, 0)
    check(out.status == TRUNCATED and "no maximum-depth grid" in out.message,
          "reaching the end of the mass file without a .max must count as truncated")


def test_max_left_by_an_earlier_run_does_not_count():
    """A run that stops inside the tolerance must not be vouched for by an old .max."""
    work = tempfile.mkdtemp(prefix="lf_adj_")
    _write_max(work, "earlier run")
    before = output_stamp(work, "res")
    _write_mass(work, 43.2, 499)
    out = adjudicate(work, "res", 21600, 1, max_before=before)
    check(out.status == TRUNCATED and "earlier run" in out.detail,
          "an unchanged .max from an earlier run must not make the run complete")
    _write_max(work, "this run's grid")             # the run rewrote it
    check(adjudicate(work, "res", 21600, 0, max_before=before).status == COMPLETED,
          "a .max the run rewrote must count")
    check(output_stamp(work, "missing") is None)


def test_single_mass_record_gets_no_tolerance():
    work = tempfile.mkdtemp(prefix="lf_adj_")
    _write_max(work)
    _write_mass(work, 43.2, 1)
    check(adjudicate(work, "res", 21600, 0).status == TRUNCATED,
          "a run with one mass record has no measurable interval and stopped early")


def _scaling_deck():
    """A point QFIX, an edge QVAR, a channel QFIX and an HVAR, on a 10 m grid."""
    from core.river import point as P
    spec = gridio.GridSpec(20, 20, 0.0, 0.0, 10.0, -9999.0)
    points = [bc.PointBC(55, 55, "QFIX", bc.to_model_discharge(4.0, 10.0), None),
              bc.PointBC(105, 105, "HVAR", None, "tide")]
    edges = [bc.EdgeBC("W", 0.0, 50.0, "QVAR", None, "hydro")]       # 5 cells
    series = [bc.Series("hydro", "seconds", [0, 600, 1200], [0.0, 10.0, 2.0]),
              bc.Series("tide", "seconds", [0, 1200], [3.0, 3.5])]
    rivers = [[P(0, 100, 5, 0.03, 9, "QFIX", "6.0"), P(190, 100, 5, 0.03, 8, "FREE", None)]]
    return spec, points, edges, series, rivers


def test_inflow_peak_sums_every_discharge_boundary():
    spec, points, edges, series, rivers = _scaling_deck()
    # 4 (point QFIX) + 10 (edge QVAR peak) + 6 (channel QFIX); the HVAR is a level
    check(abs(bc.inflow_peak(points, edges, series, rivers, spec) - 20.0) < 1e-9)
    # a series shared by two boundaries is injected twice
    twice = edges + [bc.EdgeBC("E", 0.0, 50.0, "QVAR", None, "hydro")]
    check(abs(bc.inflow_peak(points, twice, series, rivers, spec) - 30.0) < 1e-9)


def test_scale_inflows_keeps_shapes_and_levels():
    spec, points, edges, series, rivers = _scaling_deck()
    p, e, s, r = bc.scale_inflows(points, edges, series, rivers, 2.5)
    check(abs(bc.inflow_peak(p, e, s, r, spec) - 50.0) < 1e-9)
    hydro = [x for x in s if x.name == "hydro"][0]
    check(hydro.values == [0.0, 25.0, 5.0] and hydro.times == [0, 600, 1200])
    tide = [x for x in s if x.name == "tide"][0]
    check(tide.values == [3.0, 3.5], "water levels must not be scaled")
    check(p[1] == points[1] and r[0][1] == rivers[0][1])
    check(abs(float(r[0][0].bcvalue) - 15.0) < 1e-9)


def test_rain_at_peak():
    profile = bc.Series("rain", "seconds", [0, 600, 1200], [0.0, 8.0, 2.0])
    scaled = bc.rain_at_peak(profile, 20.0, 3600)
    check(scaled.values == [0.0, 20.0, 5.0] and scaled.times == profile.times)
    constant = bc.rain_at_peak(None, 12.0, 3600)
    check(constant.times == [0.0, 3600.0] and constant.values == [12.0, 12.0])
    check(bc.rain_at_peak(profile, 0.0, 3600) is None, "a peak of 0 means no rain")
    try:
        bc.rain_at_peak(bc.Series("rain", "seconds", [0, 10], [0.0, 0.0]), 5.0, 3600)
        raise AssertionError("an all-zero profile has no shape to scale")
    except bc.BCError:
        pass
