"""
Boundary conditions (.bci) and time series (.bdy, rainfall, evaporation).

Two traps live here, both silent, both verified against the model source.

**1. `.bdy` rows are `value` then `time`, not `time` then `value`.**
`LoadTimeSeries` (input.cpp:1903) does
`sscanf(line, "%lf%lf", &series.value[i], &series.time[i])`.
Reversing the columns is the single most common authoring error and produces a
running model with a nonsense hydrograph. Times must also be *strictly* increasing
or the model calls `exit(-1)`.

**2. Discharge in a `.bci` is per metre of cell width (m2/s), not m3/s.**
The model multiplies the supplied value by the cell size
(iterateq.cpp:500-501, `H += PS_Val * dx * Tstep / dA`; sgm_fast.cpp:2037 sets
`Q_multiplier = dx` whenever `latlong` is off). So to inject X m3/s at a point you
must write `X / cellsize`, and across an edge spanning N cells, `X / (cellsize * N)`.
`to_model_discharge` does this conversion so callers can work in m3/s throughout.

Note the exception: discharges in a `.river` file really are m3/s. Do not convert those.
"""

from collections import namedtuple

#: A point source. x/y are real-world coordinates; the model takes the containing cell.
PointBC = namedtuple("PointBC", "x y type value series")
#: An edge segment. `edge` is N/S/E/W; start/finish are map coordinates along that edge.
EdgeBC = namedtuple("EdgeBC", "edge start finish type value series")
#: A named time series. `times` in `units`; `values` in the model's own units.
Series = namedtuple("Series", "name units times values")

BC_TYPES = ("FREE", "HFIX", "QFIX", "HVAR", "QVAR")
VARYING = ("HVAR", "QVAR")
UNITS = ("seconds", "minutes", "hours", "days")
_UNIT_SECONDS = {"seconds": 1.0, "minutes": 60.0, "hours": 3600.0, "days": 86400.0}


class BCError(Exception):
    pass


def to_model_discharge(q_cumecs, cellsize, n_cells=1):
    """Convert a discharge in m3/s to the per-metre value a .bci expects.

    `n_cells` is 1 for a point source, or the number of cells an edge segment spans.
    """
    if cellsize <= 0:
        raise BCError("cellsize must be positive")
    if n_cells < 1:
        raise BCError("n_cells must be at least 1")
    return q_cumecs / (cellsize * n_cells)


def from_model_discharge(q_model, cellsize, n_cells=1):
    """Inverse of `to_model_discharge`, for reading a deck back."""
    return q_model * cellsize * n_cells


def infiltration_to_model(mm_per_hr):
    """Convert an infiltration rate in mm/hr to the m/s the `infiltration` keyword takes.

    The two infiltration keywords disagree on units. `infiltration` is read straight
    into InfilRate and applied as metres per second (infevap.cpp:28), while an
    `infilfile` grid is read in mm/hr and divided by 3.6e6 on load (input.cpp:904).
    Working in mm/hr throughout, as rainfall does, keeps the plugin's inputs consistent.
    """
    return mm_per_hr / 3.6e6


def _discharge_series_uses(points, edges, river_segments):
    """Names of the series used as discharge, with how many boundaries use each.

    A series shared by two boundaries is injected twice, so it counts twice towards
    the combined peak. HVAR series are water levels and are not counted.
    """
    uses = {}
    for bc in list(points) + list(edges):
        if bc.type.upper() == "QVAR" and bc.series:
            uses[bc.series] = uses.get(bc.series, 0) + 1
    for segment in river_segments or ():
        for p in segment:
            if p.bctype == "QVAR" and p.bcvalue:
                name = str(p.bcvalue).strip()
                uses[name] = uses.get(name, 0) + 1
    return uses


def inflow_peak(points, edges, series, river_segments, spec):
    """The combined peak inflow, in m3/s, of every discharge boundary in a deck.

    `points` and `edges` carry QFIX values already converted to the per-metre
    convention (as the build algorithm reads them); `series` and channel values are
    still in m3/s. The result is the sum of each boundary's own peak, which is the
    quantity `scale_inflows` scales.
    """
    total = 0.0
    for p in points:
        if p.type.upper() == "QFIX" and p.value is not None:
            total += from_model_discharge(float(p.value), spec.cellsize)
    for e in edges:
        if e.type.upper() == "QFIX" and e.value is not None:
            cells = edge_cell_count(e.edge, e.start, e.finish, spec)
            total += from_model_discharge(float(e.value), spec.cellsize, cells)
    for segment in river_segments or ():
        for p in segment:
            if p.bctype == "QFIX" and p.bcvalue is not None:
                total += float(p.bcvalue)
    peaks = dict((s.name, max(s.values) if s.values else 0.0) for s in series)
    for name, count in _discharge_series_uses(points, edges, river_segments).items():
        total += count * peaks.get(name, 0.0)
    return total


def scale_inflows(points, edges, series, river_segments, factor):
    """Multiply every discharge boundary by `factor`, keeping hydrograph shapes.

    Scales QFIX values at points, edges and channel ends, and the values of every
    series a QVAR boundary uses. Water levels (HFIX, HVAR) and FREE boundaries are
    left alone. Returns new (points, edges, series, river_segments).
    """
    factor = float(factor)
    points = [p._replace(value=p.value * factor)
              if p.type.upper() == "QFIX" and p.value is not None else p for p in points]
    edges = [e._replace(value=e.value * factor)
             if e.type.upper() == "QFIX" and e.value is not None else e for e in edges]
    scaled_rivers = None
    if river_segments is not None:
        scaled_rivers = [
            [p._replace(bcvalue=float(p.bcvalue) * factor)
             if p.bctype == "QFIX" and p.bcvalue is not None else p for p in segment]
            for segment in river_segments]
    used = _discharge_series_uses(points, edges, river_segments)
    series = [s._replace(values=[v * factor for v in s.values]) if s.name in used else s
              for s in series]
    return points, edges, series, scaled_rivers


def rain_at_peak(rain, peak, sim_time, units="seconds"):
    """A rainfall series whose peak intensity is `peak` mm/hr.

    The profile's shape is kept. With no profile, a constant rate is applied for the
    whole simulation. A peak of 0 means no rainfall, so None is returned.
    """
    peak = float(peak)
    if peak < 0:
        raise BCError("Rainfall cannot be negative (got %g mm/hr)." % peak)
    if peak == 0:
        return None
    if rain is None or not rain.values:
        return Series("rain", units, [0.0, float(sim_time)], [peak, peak])
    top = max(rain.values)
    if top <= 0:
        raise BCError(
            "The rainfall profile is zero throughout, so it cannot be scaled to a peak "
            "of %g mm/hr. Give it a non-zero shape, or remove it to apply a constant "
            "rate." % peak)
    return rain._replace(values=[v * peak / top for v in rain.values])


def lowest_edge_cell(spec, elev, nodata):
    """The perimeter cell with the lowest elevation, as (edge, row, col).

    `elev[row][col]` must follow the ESRI ASCII convention gridio uses: row 0 is the
    grid's *northern* edge, matching the raster's own top-left origin.

    Only perimeter cells are considered. LISFLOOD-FP applies boundary conditions
    strictly along the N/S/E/W edges (`boundary.cpp`'s BC loop runs over exactly
    `2*xsz + 2*ysz` perimeter slots) -- a FREE condition anywhere else in the domain
    is not a boundary at all, just an unreachable interior sink. Worse, a point-source
    FREE condition (a `P ... FREE` row in the .bci) is silently dropped outright unless
    sub-grid-channel mode is on (`input.cpp` gates it on `Statesptr->SGC == ON`), so a
    "lowest point in the whole DEM" search that ignored this and landed on an interior
    cell would produce a deck that looks complete but drains nothing.

    Returns None if every perimeter cell is NODATA.
    """
    ncols, nrows = spec.ncols, spec.nrows
    candidates = [("N", 0, col) for col in range(ncols)]
    candidates += [("S", nrows - 1, col) for col in range(ncols)]
    candidates += [("W", row, 0) for row in range(nrows)]
    candidates += [("E", row, ncols - 1) for row in range(nrows)]

    best = None
    for edge, row, col in candidates:
        v = elev[row][col]
        if v is None or v == nodata or v != v:      # v != v catches NaN
            continue
        if best is None or v < best[0]:
            best = (v, edge, row, col)
    return None if best is None else best[1:]


def outflow_edge_bc(spec, edge, row, col, elev, nodata, width=1, slope=None):
    """A FREE EdgeBC spanning up to `width` perimeter cells, centred on (row, col).

    `edge`, `row` and `col` normally come straight from `lowest_edge_cell`. `slope`,
    if given, is the floodplain slope LISFLOOD-FP falls back to at the boundary
    (m/m); the default `None` lets the model use the local water-surface slope
    instead, which is the usual choice for an open outflow.

    The window only ever grows into cells that are real data. Growing blindly by
    index can walk straight off the edge of a clipped catchment's valid footprint
    into NODATA, and LISFLOOD-FP treats a NODATA DEM cell as a ~1e7 m wall (see
    `nodata_elevation` in pars.cpp/lisflood.cpp) -- silently turning part of a
    requested opening into a dam instead of an outflow. So the returned segment can
    be narrower than `width` if the valid run around (row, col) is that short; it is
    never wider, and it never includes a NODATA cell.
    """
    if width < 1:
        raise BCError("width must be at least 1")

    def is_valid(r, c):
        v = elev[r][c]
        return not (v is None or v == nodata or v != v)   # v != v catches NaN

    if edge in ("N", "S"):
        n = spec.ncols
        lo = hi = col
    elif edge in ("E", "W"):
        n = spec.nrows
        lo = hi = row
    else:
        raise BCError("edge must be one of N/S/E/W, got %r" % edge)

    r_or_c = row if edge in ("N", "S") else col       # the fixed index (row for N/S, col for E/W)
    while hi - lo + 1 < width:
        grew = False
        if lo > 0 and is_valid(*((r_or_c, lo - 1) if edge in ("N", "S") else (lo - 1, r_or_c))):
            lo -= 1
            grew = True
            if hi - lo + 1 >= width:
                break
        if hi < n - 1 and is_valid(*((r_or_c, hi + 1) if edge in ("N", "S") else (hi + 1, r_or_c))):
            hi += 1
            grew = True
        if not grew:
            break

    if edge in ("N", "S"):
        start = spec.xll + lo * spec.cellsize
        finish = spec.xll + (hi + 1) * spec.cellsize
    else:
        start = spec.yll + (n - 1 - hi) * spec.cellsize
        finish = spec.yll + (n - lo) * spec.cellsize
    return EdgeBC(edge, start, finish, "FREE", slope, None)


def edge_cell_count(edge, start, finish, spec):
    """How many cells an edge segment covers, mirroring the model's index arithmetic.

    input.cpp converts the map coordinates to cell indices and then decrements the
    upper bound, so a segment shorter than one cell collapses to nothing and the
    boundary is silently dropped.
    """
    lo, hi = (start, finish) if start <= finish else (finish, start)
    if edge.upper().startswith(("N", "S")):
        lo = max(lo, spec.xll); hi = min(hi, spec.xll + spec.ncols * spec.cellsize)
    else:
        lo = max(lo, spec.yll); hi = min(hi, spec.yll + spec.nrows * spec.cellsize)
    if hi <= lo:
        return 0
    i1 = int((lo - (spec.xll if edge.upper().startswith(("N", "S")) else spec.yll)) / spec.cellsize)
    i2 = int((hi - (spec.xll if edge.upper().startswith(("N", "S")) else spec.yll)) / spec.cellsize)
    return max(0, i2 - i1)


def _bc_tail(type_, value, series):
    t = type_.upper()
    if t not in BC_TYPES:
        raise BCError("Unknown boundary type %r; expected one of %s"
                      % (type_, ", ".join(BC_TYPES)))
    if t in VARYING:
        if not series:
            raise BCError("%s boundary needs the name of a .bdy series" % t)
        if len(series) > 79:
            raise BCError("Series name %r exceeds the model's 79-character limit" % series)
        return "\t%s" % series
    if t == "FREE":
        # optional slope; omitted means "use the local water-surface slope"
        return "" if value is None else "\t%g" % value
    if value is None:
        raise BCError("%s boundary needs a value" % t)
    return "\t%g" % value


def write_bci(path, points=(), edges=()):
    """Write a .bci. Edge rows first, then point sources.

    Ordering matters: input.cpp tests the first character for N/S/E/W before it tests
    for P/F, and its point-source branch is only well defined once at least one `P`
    row has been seen.
    """
    lines = []
    for e in edges:
        edge = e.edge.upper()[:1]
        if edge not in ("N", "S", "E", "W"):
            raise BCError("Edge must be one of N/S/E/W, got %r" % e.edge)
        lines.append("%s\t%.6f\t%.6f\t%s%s"
                     % (edge, e.start, e.finish, e.type.upper(),
                        _bc_tail(e.type, e.value, e.series)))
    for p in points:
        lines.append("P\t%.6f\t%.6f\t%s%s"
                     % (p.x, p.y, p.type.upper(), _bc_tail(p.type, p.value, p.series)))
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def validate_series(s, sim_time=None):
    """Return a list of problems with a Series. Empty means it is safe to write."""
    problems = []
    if not s.name or " " in s.name:
        problems.append("Series name %r must be a single whitespace-free token." % s.name)
    if len(s.name) > 79:
        problems.append("Series name %r exceeds the model's 79-character limit." % s.name)
    if s.units not in UNITS:
        problems.append(
            "Units %r are not recognised. LISFLOOD-FP accepts only seconds/minutes/"
            "hours/days and silently falls back to *seconds* otherwise, so a 48-hour "
            "hydrograph would run in 48 seconds." % (s.units,))
    if len(s.times) != len(s.values):
        problems.append("Series %r has %d times but %d values."
                        % (s.name, len(s.times), len(s.values)))
    if not s.times:
        problems.append("Series %r is empty." % s.name)
    for i in range(1, len(s.times)):
        if s.times[i] <= s.times[i - 1]:
            problems.append(
                "Series %r has a non-increasing time at row %d (%g after %g). "
                "LISFLOOD-FP exits with an error on this."
                % (s.name, i + 1, s.times[i], s.times[i - 1]))
            break
    if sim_time is not None and s.times:
        end = s.times[-1] * _UNIT_SECONDS.get(s.units, 1.0)
        if end < sim_time:
            problems.append(
                "WARN Series %r ends at %g s but sim_time is %g s. LISFLOOD-FP holds "
                "the final value constant for the remaining %g s."
                % (s.name, end, sim_time, sim_time - end))
    return problems


def _series_block(s):
    rows = ["%s" % s.name, "%d\t%s" % (len(s.times), s.units)]
    # value first, then time -- input.cpp:1903
    # times to 10 significant figures: %g would write 1000799 s as 1.0008e+06,
    # the same as the next row, which the model rejects as non-increasing
    rows += ["%g\t%.10g" % (v, t) for t, v in zip(s.times, s.values)]
    return rows


def write_bdy(path, series, comment="Generated by LISFLOOD-FP for QGIS"):
    """Write a .bdy.

    The reader unconditionally discards line 1 of the whole file, then expects
    repeating `name` / `count units` / rows blocks. Only one leading comment line is
    permitted -- a stray comment between blocks is read as a series name.
    """
    for s in series:
        bad = [p for p in validate_series(s) if not p.startswith("WARN ")]
        if bad:
            raise BCError("; ".join(bad))
    lines = ["# %s" % comment]
    for s in series:
        lines += _series_block(s)
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def write_timeseries(path, s, comment="Generated by LISFLOOD-FP for QGIS"):
    """Write a rainfall (mm/hr) or evaporation (mm/day) series.

    Same reader as .bdy but with no name line: one skipped comment, then
    `count units`, then `value time` rows.
    """
    bad = [p for p in validate_series(s) if not p.startswith("WARN ")]
    if bad:
        raise BCError("; ".join(bad))
    lines = ["# %s" % comment, "%d\t%s" % (len(s.times), s.units)]
    lines += ["%g\t%.10g" % (v, t) for t, v in zip(s.times, s.values)]
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def read_timeseries(path, name="rain"):
    """Read a rainfall or evaporation file in the layout write_timeseries writes.

    Line 1 is skipped whatever it holds, as the model does; then `count units`, then
    `value time` rows. Units missing from the count line mean seconds, as in the model.
    """
    try:
        with open(path) as fh:
            rows = [line.split() for line in fh.read().splitlines()[1:]]
    except (IOError, OSError) as exc:
        raise BCError("Could not read %s: %s" % (path, exc))
    rows = [r for r in rows if r]
    try:
        count = int(float(rows[0][0]))
        units = rows[0][1] if len(rows[0]) > 1 else "seconds"
        pairs = [(float(r[1]), float(r[0])) for r in rows[1:1 + count]]
    except (IndexError, ValueError):
        raise BCError("%s is not a time series file: expected 'count units' and then "
                      "'value time' rows." % path)
    if len(pairs) != count:
        raise BCError("%s promises %d rows but has %d." % (path, count, len(pairs)))
    return Series(name, units, [t for t, _ in pairs], [v for _, v in pairs])


def series_seconds(s):
    """A series' times in seconds."""
    return [t * _UNIT_SECONDS.get(s.units, 1.0) for t in s.times]


def write_rain_csv(path, times, rates, comments=()):
    """A rainfall series as CSV: '# ' comment lines, a header, then time (s), mm/hr."""
    lines = ["# %s" % c for c in comments] + ["time_s,rain_mm_hr"]
    lines += ["%.10g,%g" % (t, v) for t, v in zip(times, rates)]
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def read_rain_file(path):
    """A rainfall series from a CSV of time (s) and mm/hr, or from a model rainfall file.

    CSV lines that are blank, start with '#' or do not hold two numbers (a header) are
    skipped. A file with no such rows is read as the model's own format.
    """
    times, values = [], []
    try:
        with open(path) as fh:
            lines = fh.read().splitlines()
    except (IOError, OSError) as exc:
        raise BCError("Could not read %s: %s" % (path, exc))
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#") or "," not in line:
            continue
        parts = [p.strip() for p in line.split(",")]
        try:
            t, v = float(parts[0]), float(parts[1])
        except (IndexError, ValueError):
            continue
        times.append(t)
        values.append(v)
    if times:
        return Series("rain", "seconds", times, values)
    return read_timeseries(path)


def write_stage(path, points):
    """Write a .stage: a count, then x/y map coordinates."""
    lines = ["%d" % len(points)] + ["%.6f\t%.6f" % (x, y) for x, y in points]
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def write_gauge(path, gauges):
    """Write a .gauge: a count, then x/y, direction (NSEW) and section length."""
    lines = ["%d" % len(gauges)]
    lines += ["%.6f\t%.6f\t%s\t%g" % (x, y, d.upper()[:1], w) for x, y, d, w in gauges]
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def cross_validate(points, edges, series):
    """Check that every QVAR/HVAR name resolves, and flag unreferenced series.

    An unresolved name does not stop the model: it disables the boundary and carries
    on, giving a complete-looking run with no inflow at all.
    """
    problems = []
    names = set(s.name for s in series)
    used = set()
    for bc in list(points) + list(edges):
        if bc.type.upper() in VARYING:
            used.add(bc.series)
            if bc.series not in names:
                problems.append(
                    "Boundary %r refers to series %r, which is not in the .bdy file. "
                    "Names are matched case-sensitively. Depending on the boundary type "
                    "LISFLOOD-FP either disables the boundary silently -- giving a "
                    "complete-looking run with no inflow -- or segfaults part way "
                    "through. Verified: a mismatched point-source name crashes it."
                    % (bc.type.upper(), bc.series))
    for n in sorted(names - used):
        problems.append("WARN Series %r is not referenced by any boundary; it will be ignored." % n)
    return problems
