"""
A 3D animation of a finished run: water rising over the terrain, with particles drifting
on its surface and leaving trails.

QGIS-free; numpy only. gis/flow_page.py finds the CRS and draws the map to drape over
the terrain; the page is web/flow.html, with its arithmetic in web/flow-core.js. The
export is one HTML file holding everything, so it can be opened from disk, emailed or
put on any web host. It fetches nothing.

**Where the velocity comes from**, best first:

1. `.Vx`/`.Vy`, the model's own velocities (the `voutput` keyword).
2. `.Qx`/`.Qy` (`qoutput`), divided by the depth of flow through each cell face. That
   depth is the higher water surface less the higher bed, as in the model.
3. Neither: Manning's equation on the slope of the water surface. This gives a
   believable direction and a rough speed, not a model result, and the page says so.

The model writes `.Vx` and `.Qx` on the faces between cells, with one column more than
the depth grid (one row more for `.Vy` and `.Qy`); a cell takes the mean of its two
faces. The FV1 and DG2 solvers keep velocity at cell centres, so a grid with the
depth grid's shape is used as it is. Rows run north to south, and so does a positive y
velocity. `flow_sense` checks both signs against the slope of the water surface, because
an animation of water running uphill would be worse than none.

**1D channels.** The channel solver carries the flow of `.river` cells itself and leaves
their floodplain velocity at zero, so particles would stop dead at the river. In those
cells the velocity is estimated from Manning's equation along the channel. The model
also swaps the DEM for the channel bed there, so the terrain is lowered to match.

**What is stored.** The part of the grid the flood reaches, with a margin. A grid with
more cells than the limit is averaged in square blocks: bed and depth as means, and
velocity as mean discharge over mean depth, which keeps the volume and the discharge.
Each saved depth grid becomes one keyframe. Depths are whole multiples of `quantum`
(at least 1 mm, the precision the model writes), stored as the change since the last
keyframe. Velocity components are one signed byte each on a square-root scale. Only
cells that are ever wet are kept.
"""

import base64
import gzip
import html
import json
import math
import os
import re

import numpy as np

from . import gridio
from . import results as R
from .par import ParFile
from .river import RiverError, read_river

FORMAT = 1
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
TEMPLATE = "flow.html"
CORE_JS = "flow-core.js"
VIEW_JS = "flow-view.js"

DEFAULT_DEPTH = 0.05        # m; shallower water is not drawn
MAX_CELLS = 250000          # cells drawn; larger grids are averaged
MAX_FRAMES = 120            # keyframes; a longer series is thinned evenly
MARGIN = 0.12               # dry land kept around the flood, as a share of its size
GRAVITY = 9.81
MIN_FLOW_DEPTH = 1e-3       # m; the model's own default depth threshold
MAX_SPEED = 20.0            # m/s; faster is a division by almost no depth

VELOCITY, DISCHARGE, ESTIMATE = "velocity", "discharge", "estimate"
SOURCE_LABELS = {
    VELOCITY: "Velocities saved by the model.",
    DISCHARGE: "Velocities worked out from the discharges saved by the model.",
    ESTIMATE: "Velocities are an estimate from the slope of the water surface: this run "
              "did not save velocity or discharge.",
}


class FlowError(Exception):
    pass


# -- reading ----------------------------------------------------------------------
def read_grid(path):
    """(GridSpec, float32 array) of an ESRI ASCII grid. Anything not finite becomes nodata."""
    try:
        spec = gridio.read_header(path)
    except (OSError, gridio.GridError, UnicodeDecodeError) as exc:
        raise FlowError("Could not read %s: %s" % (path, exc))
    with open(path, "r") as fh:
        for _ in range(6):
            fh.readline()
        text = fh.read()
    # nan, inf and MSVC's 1.#IND stop numpy's parser, so take them out first
    if re.search(r"[nN#]", text):
        text = re.sub(r"\S*[nN#]\S*", "%g" % gridio.NODATA, text)
    values = np.array(text.split(), dtype=np.float32)
    if values.size != spec.ncols * spec.nrows:
        raise FlowError("%s holds %d values, but its header gives %d x %d."
                        % (path, values.size, spec.ncols, spec.nrows))
    return spec, values.reshape(spec.nrows, spec.ncols)


def find_par(results_dir, resroot):
    """The .par beside a results folder whose own settings point back to it, or None."""
    here = os.path.normpath(os.path.abspath(results_dir))
    for folder in (os.path.dirname(here), here):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.lower().endswith(".par"):
                continue
            path = os.path.join(folder, name)
            try:
                par = ParFile.parse(path)
            except (OSError, UnicodeDecodeError):
                continue
            target = os.path.normpath(os.path.join(folder, par.get("dirroot") or "."))
            if target == here and (par.get("resroot") or "res") == resroot:
                return path
    return None


def save_number(path):
    """The NNNN of `res-NNNN.wd`."""
    return int(re.search(r"-(\d+)\.[A-Za-z]+$", os.path.basename(path)).group(1))


def pick_frames(numbers, limit):
    """At most `limit` of the save numbers, evenly spread, first and last kept."""
    numbers = sorted(numbers)
    limit = max(int(limit), 2)
    if len(numbers) <= limit:
        return numbers
    at = np.unique(np.rint(np.linspace(0, len(numbers) - 1, limit)).astype(int))
    return [numbers[i] for i in at]


# -- velocity ---------------------------------------------------------------------
def to_centres(faces, shape, axis):
    """Values on cell faces, averaged to cell centres. Centred values pass through."""
    if faces.shape == shape:
        return faces
    want = (shape[0], shape[1] + 1) if axis == 1 else (shape[0] + 1, shape[1])
    if faces.shape != want:
        raise FlowError("A flow grid is %d x %d; the depth grid is %d x %d."
                        % (faces.shape[1], faces.shape[0], shape[1], shape[0]))
    if axis == 1:
        return 0.5 * (faces[:, :-1] + faces[:, 1:])
    return 0.5 * (faces[:-1] + faces[1:])


def face_velocity(q, bed, depth, width, axis):
    """Velocity on cell faces from discharge (m3/s) through faces `width` metres wide."""
    if axis == 0:
        return face_velocity(q.T, bed.T, depth.T, width, 1).T
    if q.shape != (bed.shape[0], bed.shape[1] + 1):
        raise FlowError("A discharge grid is %d x %d; the depth grid is %d x %d."
                        % (q.shape[1], q.shape[0], bed.shape[1], bed.shape[0]))
    surface = bed + depth
    flow = np.empty(q.shape, dtype=np.float64)
    flow[:, 1:-1] = (np.maximum(surface[:, 1:], surface[:, :-1])
                     - np.maximum(bed[:, 1:], bed[:, :-1]))
    flow[:, 0], flow[:, -1] = depth[:, 0], depth[:, -1]
    out = np.zeros_like(flow)
    wet = flow > MIN_FLOW_DEPTH
    out[wet] = q[wet] / (flow[wet] * width)
    return np.clip(out, -MAX_SPEED, MAX_SPEED)


def _box(a):
    """Sum over each cell and its eight neighbours."""
    p = np.pad(a, 1)
    rows = p[:-2] + p[1:-1] + p[2:]
    return rows[:, :-2] + rows[:, 1:-1] + rows[:, 2:]


def surface_slope(bed, depth, dx, dy, wet, smooth=2):
    """Downhill slope of the water surface (east, south), from wet cells only.

    Everything is weighted by depth, and each neighbour by the depth of water joining
    the two cells. Without that, a film of water stranded on a bank would tilt the
    surface of the river beside it.
    """
    depth = np.where(wet, depth, 0.0)
    ref = float(bed[wet].mean()) if wet.any() else 0.0
    level = np.where(wet, bed - ref + depth, 0.0)
    ground = np.where(wet, bed - ref, 0.0)
    eta = level
    for _ in range(smooth):
        eta = np.where(wet, _box(eta * depth) / np.maximum(_box(depth), 1e-9), 0.0)

    def gradient(e, top, base, w, step):
        """Mean of the one-sided differences, weighted by the depth across each face."""
        joined = np.where(w[:, 1:] & w[:, :-1],
                          np.maximum(np.maximum(top[:, 1:], top[:, :-1])
                                     - np.maximum(base[:, 1:], base[:, :-1]), 0.0), 0.0)
        diff = (e[:, 1:] - e[:, :-1]) / step * joined
        total, weight = np.zeros_like(e), np.zeros_like(e)
        total[:, :-1] += diff; weight[:, :-1] += joined
        total[:, 1:] += diff; weight[:, 1:] += joined
        return total / np.maximum(weight, 1e-9)

    return (-gradient(eta, level, ground, wet, dx),
            -gradient(eta.T, level.T, ground.T, wet.T, dy).T)


def estimate_velocity(bed, depth, dx, dy, manning, min_depth=MIN_FLOW_DEPTH):
    """(u, v) from Manning's equation on the slope of the water surface.

    Depths are written to the nearest millimetre, so slopes smaller than that can
    resolve are treated as still water. Speeds stop at the critical speed.
    """
    wet = depth > min_depth
    sx, sy = surface_slope(bed, depth, dx, dy, wet)
    slope = np.hypot(sx, sy)
    usable = np.maximum(slope - 0.0005 / max(dx, dy), 0.0)
    speed = np.where(wet, np.cbrt(depth) ** 2 * np.sqrt(usable) / manning, 0.0)
    speed = np.minimum(speed, np.sqrt(GRAVITY * np.maximum(depth, 0.0)))
    scale = speed / np.maximum(slope, 1e-12)
    return sx * scale, sy * scale


def flow_sense(tally, u, v, bed, depth, dx, dy, min_depth):
    """Add one frame to the running check of the velocity signs against the slope."""
    wet = depth >= min_depth
    if not wet.any():
        return tally
    sx, sy = surface_slope(bed, depth, dx, dy, wet)
    for k, (speed, slope) in enumerate(((u, sx), (v, sy))):
        tally[k, 0] += float(np.sum(depth * speed * slope))
        tally[k, 1] += float(np.sum(depth * speed * speed))
        tally[k, 2] += float(np.sum(depth * slope * slope))
    return tally


def runs_uphill(tally):
    """For x and y: does the flow run clearly up the water surface, so its sign is wrong?"""
    size = np.sqrt(tally[:, 1] * tally[:, 2])
    return tuple(bool(s > 0 and t / s < -0.3) for t, s in zip(tally[:, 0], size))


# -- channels ---------------------------------------------------------------------
def _fill_along(chain, values):
    """Interpolate the None gaps of one cross-section property along the channel."""
    known = [(c, v) for c, v in zip(chain, values) if v is not None]
    if not known:
        return None
    return np.interp(chain, [c for c, _ in known], [v for _, v in known])


def channel_cells(segments, spec):
    """The grid cells of a 1D channel network.

    Returns a dict of arrays, one entry per cell: row, col, bed level, Manning's n and
    the unit vector downstream (east, south).
    """
    out = {}
    for points in segments:
        chain = np.concatenate([[0.0], np.cumsum(
            [math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(points, points[1:])])])
        bed = _fill_along(chain, [p.bed for p in points])
        n = _fill_along(chain, [p.n for p in points])
        if bed is None or chain[-1] <= 0:
            continue
        steps = np.linspace(0.0, chain[-1], int(chain[-1] / spec.cellsize * 4) + 2)
        xs = np.interp(steps, chain, [p.x for p in points])
        ys = np.interp(steps, chain, [p.y for p in points])
        reach = 1.5 * spec.cellsize
        ex = (np.interp(steps + reach, chain, [p.x for p in points])
              - np.interp(steps - reach, chain, [p.x for p in points]))
        ey = (np.interp(steps + reach, chain, [p.y for p in points])
              - np.interp(steps - reach, chain, [p.y for p in points]))
        size = np.maximum(np.hypot(ex, ey), 1e-9)
        beds, ns = np.interp(steps, chain, bed), np.interp(steps, chain, n)
        cols = np.floor((xs - spec.xll) / spec.cellsize).astype(int)
        rows = spec.nrows - 1 - np.floor((ys - spec.yll) / spec.cellsize).astype(int)
        for i in range(steps.size):
            if 0 <= rows[i] < spec.nrows and 0 <= cols[i] < spec.ncols:
                out.setdefault((rows[i], cols[i]),
                               (beds[i], ns[i], ex[i] / size[i], -ey[i] / size[i]))
    if not out:
        return None
    cells = np.array(list(out.keys()), dtype=int)
    data = np.array(list(out.values()), dtype=float)
    return {"row": cells[:, 0], "col": cells[:, 1], "bed": data[:, 0], "n": data[:, 1],
            "east": data[:, 2], "south": data[:, 3]}


def channel_velocity(u, v, bed, depth, channel, dx, dy):
    """Fill still channel cells with Manning velocity along the channel, in place."""
    r, c = channel["row"], channel["col"]
    h = depth[r, c]
    still = (np.hypot(u[r, c], v[r, c]) < 1e-3) & (h > MIN_FLOW_DEPTH)
    if not still.any():
        return 0
    mask = np.zeros(depth.shape, dtype=bool)
    mask[r, c] = h > MIN_FLOW_DEPTH
    sx, sy = surface_slope(bed, depth, dx, dy, mask, smooth=3)
    slope = sx[r, c] * channel["east"] + sy[r, c] * channel["south"]
    speed = np.sign(slope) * np.cbrt(h) ** 2 * np.sqrt(np.abs(slope)) / channel["n"]
    cap = np.sqrt(GRAVITY * np.maximum(h, 0.0))
    speed = np.clip(speed, -cap, cap)
    u[r[still], c[still]] = (speed * channel["east"])[still]
    v[r[still], c[still]] = (speed * channel["south"])[still]
    return int(still.sum())


# -- making it fit a browser ------------------------------------------------------
def flood_window(wet, margin=MARGIN):
    """(row0, row1, col0, col1) around the wet cells, with a margin of dry land."""
    rows, cols = np.flatnonzero(wet.any(axis=1)), np.flatnonzero(wet.any(axis=0))
    if not rows.size:
        return 0, wet.shape[0], 0, wet.shape[1]
    pad = max(int(math.ceil(margin * max(rows[-1] - rows[0], cols[-1] - cols[0]))), 4)
    return (max(rows[0] - pad, 0), min(rows[-1] + pad + 1, wet.shape[0]),
            max(cols[0] - pad, 0), min(cols[-1] + pad + 1, wet.shape[1]))


def block_size(rows, cols, max_cells):
    """Cells along the side of each averaged block; 1 when the grid already fits."""
    factor = 1
    while (rows // factor) * (cols // factor) > max_cells:
        factor += 1
    return factor


def blocks(a, factor):
    """Sums over factor x factor blocks. A remainder at the south or east is dropped."""
    if factor == 1:
        return a
    rows, cols = a.shape[0] // factor, a.shape[1] // factor
    trimmed = a[:rows * factor, :cols * factor]
    return trimmed.reshape(rows, factor, cols, factor).sum(axis=(1, 3))


def coarsen(valid, depth, u, v, factor):
    """Block means of depth, and of velocity weighted by depth."""
    if factor == 1:
        return depth, u, v
    count = np.maximum(blocks(valid.astype(np.float64), factor), 1.0)
    total = blocks(depth.astype(np.float64), factor)
    safe = np.maximum(total, 1e-9)
    return (total / count, blocks(depth * u, factor) / safe, blocks(depth * v, factor) / safe)


# -- packing ----------------------------------------------------------------------
def _squeeze(raw):
    return base64.b64encode(gzip.compress(raw, 9, mtime=0)).decode("ascii")


def _split(codes):
    """uint16 as all the low bytes, then all the high bytes; that compresses better."""
    codes = np.ascontiguousarray(codes, dtype="<u2")
    return (codes & 255).astype(np.uint8).tobytes() + (codes >> 8).astype(np.uint8).tobytes()


def pack_terrain(bed, valid):
    """(blob, lowest level, step). Row-wise differences of 16-bit levels, then the mask."""
    low, high = float(bed[valid].min()), float(bed[valid].max())
    step = max((high - low) / 65000.0, 1e-4)
    codes = np.where(valid, np.rint((np.where(valid, bed, low) - low) / step), 0)
    codes = codes.astype(np.int64)
    delta = np.diff(codes, axis=1, prepend=0) & 0xFFFF
    return (_squeeze(_split(delta.astype(np.uint16)) + np.packbits(valid).tobytes()), low, step)


def encode_speed(values, top):
    """Signed bytes on a square-root scale: code = 127 sign(v) sqrt(|v| / top)."""
    part = np.clip(np.abs(values) / top, 0.0, 1.0)
    return (np.sign(values) * np.rint(127.0 * np.sqrt(part))).astype(np.int8)


def decode_speed(codes, top):
    codes = np.asarray(codes, float)
    return np.sign(codes) * (codes / 127.0) ** 2 * top


def pack_frames(depths, us, vs, arrival=None, umax=None):
    """Pack keyframes, each a (rows, cols) array. Returns a dict for the page.

    `arrival` is the time in seconds each cell first got wet, nan where unknown.
    """
    kept = np.zeros(depths[0].shape, dtype=bool)
    dmax = 0.0
    for d in depths:
        kept |= d > 0
        dmax = max(dmax, float(d.max()))
    if not kept.any():
        raise FlowError("The run has no water in it.")
    quantum = max(0.001, dmax / 65000.0)
    if umax is None:
        umax = max(float(np.hypot(u, v).max()) for u, v in zip(us, vs))
    umax = max(umax, 0.01)
    previous = np.zeros(int(kept.sum()), dtype=np.int64)
    depth_bytes, speed_bytes = [], []
    for d, u, v in zip(depths, us, vs):
        # water that is there must not round away to nothing
        codes = np.where(d[kept] > 0, np.maximum(np.rint(d[kept] / quantum), 1), 0)
        codes = codes.astype(np.int64)
        depth_bytes.append(_split(((codes - previous) & 0xFFFF).astype(np.uint16)))
        previous = codes
        # slow a vector as a whole when it is over the top, so its direction is kept
        over = np.maximum(np.hypot(u[kept], v[kept]) / umax, 1.0)
        speed_bytes.append(encode_speed(u[kept] / over, umax).tobytes()
                           + encode_speed(v[kept] / over, umax).tobytes())
    out = {"cells": int(kept.sum()), "quantum": quantum, "umax": umax, "dmax": dmax,
           "mask": _squeeze(np.packbits(kept).tobytes()),
           "depth": _squeeze(b"".join(depth_bytes)),
           "speed": _squeeze(b"".join(speed_bytes)), "arrival": None, "arrival_top": 0.0}
    if arrival is not None:
        when = arrival[kept]
        known = np.isfinite(when) & (when > 0)
        if known.any():
            top = float(when[known].max())
            codes = np.zeros(when.size, dtype=np.uint16)      # 0 means not known
            codes[known] = np.maximum(np.rint(when[known] / top * 65535.0), 1)
            out["arrival"], out["arrival_top"] = _squeeze(_split(codes)), top
    return out


# -- reading a run ----------------------------------------------------------------
class Run(object):
    """The files of one finished run, and how to turn each save into depth and velocity."""

    def __init__(self, results_dir, resroot="res", par_path=None, dem_path=None,
                 saveint=None, geographic=None):
        self.folder, self.resroot, self.notes = results_dir, resroot, []
        found = R.discover(results_dir, resroot)
        self.series = dict((ext, dict((save_number(p), p) for p in paths))
                           for ext, paths in found["series"].items())
        self.single = found["single"]
        if len(self.series.get(".wd", {})) < 2:
            raise FlowError(
                "The flow animation needs the saved depth grids (%s-0000.wd, %s-0001.wd, "
                "...), and %s has %s. Run the model with the Depth output, and a save "
                "interval shorter than the simulation."
                % (resroot, resroot, results_dir,
                   "only one" if self.series.get(".wd") else "none"))
        self.par_path = par_path or find_par(results_dir, resroot)
        self.par, self.deck = None, None
        if self.par_path:
            try:
                self.par = ParFile.parse(self.par_path)
            except (OSError, UnicodeDecodeError) as exc:
                raise FlowError("Could not read %s: %s" % (self.par_path, exc))
            self.deck = os.path.dirname(os.path.abspath(self.par_path))
        self.dem_path = dem_path or self._deck_file("DEMfile")
        if not self.dem_path or not os.path.exists(self.dem_path):
            raise FlowError(
                "The terrain for this run was not found. Give the deck's .par file, or "
                "its DEM (dem.asc).")
        self.saveint = float(saveint or self._number("saveint") or 0.0)
        if self.saveint <= 0:
            raise FlowError("The save interval is not known. Give the deck's .par file, or "
                            "the save interval in seconds.")
        self.spec, bed = read_grid(self.dem_path)
        first = self.series[".wd"][min(self.series[".wd"])]
        try:
            depth_spec = gridio.read_header(first)
        except (OSError, gridio.GridError, UnicodeDecodeError) as exc:
            raise FlowError("Could not read %s: %s" % (first, exc))
        if not gridio.same_grid(self.spec, depth_spec, tol=1e-3):
            raise FlowError("The terrain (%s) and the depth grids (%s) are on different "
                            "grids." % (gridio.describe(self.spec), gridio.describe(depth_spec)))
        self.valid = bed != np.float32(self.spec.nodata)
        self.valid &= bed != np.float32(gridio.NODATA)
        if not self.valid.any():
            raise FlowError("The terrain has no data in it.")
        self.bed = np.where(self.valid, bed, bed[self.valid].max()).astype(np.float64)
        self.dx = self.dy = self.spec.cellsize
        if geographic or (self.par is not None and self.par.has("latlong")):
            middle = math.radians(self.spec.yll + 0.5 * self.spec.nrows * self.spec.cellsize)
            self.dx = self.spec.cellsize * 111320.0 * math.cos(middle)
            self.dy = self.spec.cellsize * 110574.0
        self._drop_leftovers()
        self.source = (VELOCITY if self._paired(".Vx", ".Vy") else
                       DISCHARGE if self._paired(".Qx", ".Qy") else ESTIMATE)
        self.manning = self._manning() if self.source == ESTIMATE else None
        self.channel = self._channel()
        self.numbers = sorted(self.series[".wd"])
        self.end = self._number("sim_time") or self.numbers[-1] * self.saveint

    def _drop_leftovers(self):
        """Ignore grids an earlier run left behind: the model never deletes any."""
        end = self._number("sim_time")
        if end:
            last = int(math.ceil(end / self.saveint - 1e-6))
            late = [n for n in self.series[".wd"] if n > last]
            for grids in self.series.values():
                for n in late:
                    grids.pop(n, None)
            if late:
                self.notes.append("%d saved grid(s) are from after this run's end, left by an "
                                  "earlier, longer run. They are not used." % len(late))
            if len(self.series[".wd"]) < 2:
                raise FlowError("This run saved fewer than two depth grids. Use a save "
                                "interval shorter than the simulation.")
        if self.par is None:
            return
        for keyword, pair in (("voutput", (".Vx", ".Vy")), ("qoutput", (".Qx", ".Qy"))):
            if not self.par.has(keyword) and any([self.series.pop(e, None) for e in pair]):
                self.notes.append("The %s and %s grids are not used: this deck does not ask "
                                  "for them, so they are from an earlier run." % pair)

    def _number(self, key):
        try:
            return float(self.par.get(key)) if self.par is not None else None
        except (TypeError, ValueError):
            return None

    def _deck_file(self, key):
        name = self.par.get(key) if self.par is not None else None
        return os.path.join(self.deck, name) if name else None

    def _paired(self, x, y):
        """Were both flow grids written at every save? The first save may lack them."""
        numbers = sorted(self.series[".wd"])[1:]
        return all(n in self.series.get(ext, {}) for ext in (x, y) for n in numbers)

    def _manning(self):
        uniform = self._number("fpfric") or 0.06
        path = self._deck_file("manningfile")
        if path and os.path.exists(path):
            _spec, grid = read_grid(path)
            if grid.shape == self.bed.shape:
                return np.where(grid > 0, grid, uniform)
        return uniform

    def _channel(self):
        path = self._deck_file("riverfile")
        if not path or not os.path.exists(path):
            return None
        try:
            cells = channel_cells(read_river(path), self.spec)
        except (OSError, RiverError) as exc:
            self.notes.append("The channel network could not be read (%s), so particles may "
                              "stop where they meet the river." % exc)
            return None
        if cells is not None:
            self.bed[cells["row"], cells["col"]] = cells["bed"]
        return cells

    def grid(self, path):
        _spec, values = read_grid(path)
        return values

    def depth(self, number):
        values = self.grid(self.series[".wd"][number])
        if values.shape != self.bed.shape:
            raise FlowError("%s is not on the terrain's grid." % self.series[".wd"][number])
        return np.where(self.valid & (values > 0), values, 0.0).astype(np.float64)

    def flow_pair(self, x, y, number):
        """The two flow grids of one save, as zeros where the first save lacks them."""
        paths = [self.series.get(ext, {}).get(number) for ext in (x, y)]
        if None in paths:
            return None
        return [np.where(np.abs(g) >= 9998.0, 0.0, g).astype(np.float64)
                for g in (self.grid(p) for p in paths)]

    def velocity(self, number, depth):
        """(u, v) in m/s at cell centres, towards the east and the south."""
        shape = depth.shape
        if self.source == VELOCITY:
            pair = self.flow_pair(".Vx", ".Vy", number)
            if pair is None:
                return np.zeros(shape), np.zeros(shape)
            u, v = (to_centres(np.clip(g, -MAX_SPEED, MAX_SPEED), shape, axis)
                    for g, axis in zip(pair, (1, 0)))
        elif self.source == DISCHARGE:
            pair = self.flow_pair(".Qx", ".Qy", number)
            if pair is None:
                return np.zeros(shape), np.zeros(shape)
            u = to_centres(face_velocity(pair[0], self.bed, depth, self.dy, 1), shape, 1)
            v = to_centres(face_velocity(pair[1], self.bed, depth, self.dx, 0), shape, 0)
        else:
            u, v = estimate_velocity(self.bed, depth, self.dx, self.dy, self.manning)
        u, v = np.array(u, dtype=np.float64), np.array(v, dtype=np.float64)
        if self.channel is not None:
            channel_velocity(u, v, self.bed, depth, self.channel, self.dx, self.dy)
        return u, v

    def arrival(self):
        """Seconds to first inundation (`.inittm`, which is in hours), or None."""
        path = self.single.get(".inittm")
        if not path:
            return None
        values = self.grid(path)
        if values.shape != self.bed.shape:
            return None
        return np.where(values > 0, values * 3600.0, np.nan)


def prepare(run, min_depth=DEFAULT_DEPTH, max_cells=MAX_CELLS, max_frames=MAX_FRAMES,
            crop=True, say=None, progress=None, cancelled=None):
    """Read a run and reduce it to what the page stores.

    Returns (meta, blobs): the page's numbers, and its packed arrays. `say(text, level)`
    gets progress (0) and warnings (1), `progress(fraction)` the share done, and
    `cancelled()` is asked between grids.
    """
    say = say or (lambda text, level=0: None)
    progress = progress or (lambda fraction: None)

    def check():
        if cancelled is not None and cancelled():
            raise FlowError("Cancelled.")

    if not min_depth > 0:
        raise FlowError("The shallowest depth to draw must be above 0 m.")
    numbers = pick_frames(run.numbers, max_frames)
    if len(numbers) < len(run.numbers):
        say("Using %d of the %d saves, evenly spread." % (len(numbers), len(run.numbers)))

    # 1. where the water goes. The .max grid may be left from an older run, so look at
    # the depths themselves
    wet = np.zeros(run.bed.shape, dtype=bool)
    for k, number in enumerate(numbers):
        check()
        wet |= run.depth(number) >= min_depth
        progress(0.35 * (k + 1) / len(numbers))
    if not wet.any():
        raise FlowError("The water never reaches %g m deep in any saved grid, so there is "
                        "nothing to animate. Lower the shallowest depth drawn." % min_depth)
    r0, r1, c0, c1 = flood_window(wet) if crop else (0, wet.shape[0], 0, wet.shape[1])
    factor = block_size(r1 - r0, c1 - c0, max(int(max_cells), 1000))
    rows, cols = (r1 - r0) // factor, (c1 - c0) // factor
    if min(rows, cols) < 2:
        raise FlowError("The grid is too narrow to draw.")
    window = (slice(r0, r0 + rows * factor), slice(c0, c0 + cols * factor))
    valid = run.valid[window]
    bed = run.bed[window]
    count = blocks(valid.astype(np.float64), factor)
    solid = count >= 0.5 * factor * factor
    ground = np.where(solid, blocks(np.where(valid, bed, 0.0), factor) / np.maximum(count, 1.0), 0.0)
    if factor > 1:
        say("The grid is averaged in blocks of %d x %d cells to keep the page quick to draw."
            % (factor, factor))
    if run.source == ESTIMATE:
        say("This run saved no velocity or discharge, so the flow is estimated from the "
            "slope of the water surface with Manning's equation. For the model's own "
            "velocities, run it again with the Velocity output.", 1)
    for note in run.notes:
        say(note, 1)

    # 2. depth and velocity at each save
    tally = np.zeros((2, 3))
    depths, us, vs = [], [], []
    area, volume, deepest = [], [], []
    cell = run.dx * run.dy
    for k, number in enumerate(numbers):
        check()
        depth = run.depth(number)
        u, v = run.velocity(number, depth)
        flow_sense(tally, u, v, run.bed, depth, run.dx, run.dy, min_depth)
        drawn = depth >= min_depth
        area.append(float(drawn.sum() * cell))
        volume.append(float(depth.sum() * cell))
        deepest.append(float(depth.max()))
        d, u, v = coarsen(valid, depth[window], u[window], v[window], factor)
        dry = (d < min_depth) | ~solid
        depths.append(np.where(dry, 0.0, d).astype(np.float32))
        us.append(np.where(dry, 0.0, u).astype(np.float32))
        vs.append(np.where(dry, 0.0, v).astype(np.float32))
        progress(0.35 + 0.55 * (k + 1) / len(numbers))
    if not any(d.any() for d in depths):
        raise FlowError("The flood is narrower than the averaged cells, so nothing would "
                        "show. Raise the most cells to draw.")
    for name, flip, parts in zip(("west-east", "north-south"), runs_uphill(tally), (us, vs)):
        if flip:
            say("The %s velocities in these results run up the slope of the water, so "
                "their sign has been reversed." % name, 1)
            for part in parts:
                np.negative(part, out=part)

    # one wild face must not flatten the scale for everything else
    speeds = np.concatenate([np.hypot(u, v)[d > 0] for d, u, v in zip(depths, us, vs)])
    umax = float(np.percentile(speeds, 99.95)) if speeds.size else 0.0
    typical = float(np.percentile(speeds, 90)) if speeds.size else 0.0

    arrival = run.arrival()
    if arrival is not None:
        known = np.isfinite(arrival[window])
        total = blocks(np.where(known, arrival[window], 0.0), factor)
        n = blocks(known.astype(np.float64), factor)
        arrival = np.where(n > 0, total / np.maximum(n, 1.0), np.nan)
    check()
    frames = pack_frames(depths, us, vs, arrival, umax)
    terrain, low, step = pack_terrain(ground, solid)
    progress(0.95)

    cs = run.spec.cellsize
    top = run.spec.yll + run.spec.nrows * cs
    bounds = [run.spec.xll + c0 * cs, top - (r0 + rows * factor) * cs,
              run.spec.xll + (c0 + cols * factor) * cs, top - r0 * cs]
    blobs = {"terrain": terrain}
    blobs.update((key, frames.pop(key)) for key in ("mask", "depth", "speed", "arrival"))
    meta = {
        "format": FORMAT,
        "grid": {"width": int(cols), "height": int(rows), "dx": run.dx * factor,
                 "dy": run.dy * factor, "bounds": [float(b) for b in bounds],
                 "block": int(factor), "model_dx": run.dx},
        "terrain": {"low": low, "step": step},
        "times": [min(float(n * run.saveint), run.end) for n in numbers],
        "area": [round(a, 1) for a in area],
        "volume": [round(a, 1) for a in volume],
        "deepest": [round(a, 3) for a in deepest],
        "min_depth": float(min_depth),
        "typical_speed": max(typical, 0.01),
        "source": run.source,
        "source_note": SOURCE_LABELS[run.source],
        "channel_estimate": run.channel is not None,
    }
    meta.update(frames)
    return meta, blobs


# -- the page ---------------------------------------------------------------------
def render_page(meta, blobs, image=None, web_dir=WEB_DIR):
    """The whole page as text. `image` is a data: URI to drape over the terrain."""
    def read(name):
        with open(os.path.join(web_dir, name), encoding="utf-8") as fh:
            text = fh.read()
        if name.endswith(".js") and "</script" in text.lower():
            raise FlowError("%s cannot be inlined: it contains '</script'." % name)
        return text

    # '<' must not appear in the JSON: a title could otherwise end the script element
    numbers = json.dumps(meta, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    data = ['<script type="application/json" id="meta">%s</script>' % numbers]
    for key, blob in sorted(blobs.items()):
        if blob:
            data.append('<script type="text/plain" id="blob-%s">%s</script>' % (key, blob))
    if image:
        data.append('<script type="text/plain" id="blob-image">%s</script>' % html.escape(image))
    parts = {"/*FLOW_CORE*/": read(CORE_JS), "/*FLOW_VIEW*/": read(VIEW_JS),
             "<!--FLOW_DATA-->": "\n".join(data),
             "{{TITLE}}": html.escape(meta.get("title") or "Flood animation")}
    page = read(TEMPLATE)
    for marker in parts:
        if marker not in page:
            raise FlowError("%s has no %s marker." % (TEMPLATE, marker))
    # one pass, so nothing that is put in can be mistaken for a marker
    pattern = "|".join(re.escape(marker) for marker in parts)
    return re.sub(pattern, lambda m: parts[m.group(0)], page)


def write_page(path, meta, blobs, image=None):
    """Write the page. Returns its size in bytes."""
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        os.makedirs(folder)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_page(meta, blobs, image))
    return os.path.getsize(path)
