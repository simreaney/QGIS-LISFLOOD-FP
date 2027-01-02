"""
Flood walls, ponds and leaky dams as LISFLOOD-FP represents them.

Barriers are written as *weirs*, which LISFLOOD-FP puts on the face between two cells.
Flow through such a face is the weir equation alone, and nothing passes below the crest,
so a weir is a barrier of no thickness: it takes no storage from the cells beside it and
works at any cell size, unlike a wall burnt into the DEM.

**The direction tags are not what the manual says.** The manual has the tag naming the
cell's own face, so that "10 42 W is the same as 10 41 E". In the code (input.cpp:187-211
and fp_flow.cpp:33-47) the tag names the direction the water *travels* to enter the cell:
`W` is the cell's east face, `E` its west face, `N` its south face and `S` its north face.
Runs of LISFLOOD-FP 8.2 agree with the code. TAGS below is the tested mapping.

**One face holds one structure.** A later line for the same face silently replaces an
earlier one. A leaky dam therefore cannot have its gap and its crest on one face: the gap
becomes a narrow slot on the lowest face the dam crosses, and the others get the crest.

**A crest below the ground is only corrected in verbose mode** (input.cpp:287). Without
`-v` the model uses it as given and drains the cell, so crests are kept at or above the
ground here.

Rows count from the north, as in the grids LISFLOOD-FP reads.
"""

import json
import math
from collections import namedtuple

import numpy as np

GRAVITY = 9.81
#: weir coefficient in Q = C w h^1.5 (SI), the value in the model's own Buscot example
WEIR_COEFFICIENT = 1.7
#: downstream/upstream head ratio above which the weir is drowned (the manual's value)
MODULAR_LIMIT = 0.9
#: discharge coefficient of the openings in a leaky dam
ORIFICE_COEFFICIENT = 0.6
#: share of a leaky dam's body that is open, in percent, when the layer does not say
DEFAULT_LEAK = 10.0

#: face axis -> (row offset, column offset, tag) of the cell a .weir line names
TAGS = {"x": (0, 1, "E"), "y": (0, 0, "N")}

WALL, RIM, LEAKY = "wall", "pond rim", "leaky dam"

#: the face between (row, col) and its east ("x") or south ("y") neighbour
Face = namedtuple("Face", "axis row col")
Weir = namedtuple("Weir", "face crest width kind feature")

#: shifts applied to a line, in cells, so that it never runs exactly through a cell
#: centre. There it would be on neither side, and a diagonal wall would leak.
_NUDGE = (1.1e-6, 2.7e-6)


class FeatureError(Exception):
    pass


# -- faces ------------------------------------------------------------------------
def other_cell(face):
    """The second of the two cells a face separates; the first is (row, col)."""
    if face.axis == "x":
        return face.row, face.col + 1
    return face.row + 1, face.col


def in_grid(face, spec):
    row, col = other_cell(face)
    return face.row >= 0 and face.col >= 0 and row < spec.nrows and col < spec.ncols


def _to_cells(x, y, spec):
    """Map coordinates in units of cells, whole numbers being cell centres."""
    u = (x - spec.xll) / spec.cellsize - 0.5
    v = (spec.yll + spec.nrows * spec.cellsize - y) / spec.cellsize - 0.5
    return u, v


def faces_crossed(lines, spec):
    """The faces a set of polylines blocks, sorted.

    Water moves only between the centres of cells that share an edge, so a face is
    blocked when the line crosses the link between its two centres. Any route from one
    side of the line to the other must use such a link, so no gaps are left, whatever
    the line's angle.
    """
    found = set()
    for line in lines:
        cells = [_to_cells(x, y, spec) for x, y in line]
        cells = [(u + _NUDGE[0], v + _NUDGE[1]) for u, v in cells]
        for (u0, v0), (u1, v1) in zip(cells, cells[1:]):
            for row in _whole_between(v0, v1, spec.nrows):
                u = u0 + (u1 - u0) * (row - v0) / (v1 - v0)
                found.add(Face("x", row, int(math.floor(u))))
            for col in _whole_between(u0, u1, spec.ncols):
                v = v0 + (v1 - v0) * (col - u0) / (u1 - u0)
                found.add(Face("y", int(math.floor(v)), col))
    return sorted(f for f in found if in_grid(f, spec))


def _whole_between(a, b, limit):
    """Whole numbers in (min, max], so a shared vertex is counted once."""
    low, high = min(a, b), max(a, b)
    return range(max(0, int(math.floor(low)) + 1), min(limit - 1, int(math.floor(high))) + 1)


def nearest_face(lines, spec):
    """The face a line too short to cross any link stands on, or None outside the grid."""
    points = [p for line in lines for p in line]
    (x0, y0), (x1, y1) = points[0], points[-1]
    u, v = _to_cells((x0 + x1) / 2.0, (y0 + y1) / 2.0, spec)
    if abs(x1 - x0) >= abs(y1 - y0):        # runs east-west, so it blocks north-south flow
        face = Face("y", int(math.floor(v)), int(round(u)))
    else:
        face = Face("x", int(round(v)), int(math.floor(u)))
    return face if in_grid(face, spec) else None


def line_faces(lines, spec):
    """(faces, True when the line was too short and was moved to the nearest face)."""
    faces = faces_crossed(lines, spec)
    if faces:
        return faces, False
    face = nearest_face(lines, spec)
    return ([face] if face else []), True


def perimeter_faces(mask):
    """Faces between a cell in the mask and one outside it, sorted."""
    rows, cols = np.nonzero(mask[:, 1:] != mask[:, :-1])
    faces = [Face("x", int(r), int(c)) for r, c in zip(rows, cols)]
    rows, cols = np.nonzero(mask[1:, :] != mask[:-1, :])
    return sorted(faces + [Face("y", int(r), int(c)) for r, c in zip(rows, cols)])


def face_ground(face, ground):
    """The higher ground of the face's two cells, or None where either has no data."""
    a, b = ground[face.row, face.col], ground[other_cell(face)]
    return None if math.isnan(a) or math.isnan(b) else float(max(a, b))


def face_width(length, count, cellsize):
    """Width of each face's weir, so that the widths add up to the line's length.

    A diagonal line becomes a staircase of faces up to 1.4 times as long as itself;
    at full width they would pass that much too much water.
    """
    return min(cellsize, length / count) if length > 0 else cellsize


# -- walls --------------------------------------------------------------------------
def wall_weirs(faces, height, length, ground, cellsize, feature=None):
    """A wall `height` m above the higher ground beside it, along `faces`."""
    if height is None or not height > 0:
        raise FeatureError("the height must be a number above 0 (got %s)" % _given(height))
    levels = [(f, face_ground(f, ground)) for f in faces]
    levels = [(f, z) for f, z in levels if z is not None]
    if not levels:
        return []
    width = face_width(length, len(levels), cellsize)
    return [Weir(f, z + height, width, WALL, feature) for f, z in levels]


# -- ponds --------------------------------------------------------------------------
Pond = namedtuple("Pond", "mask datum bed rim volume scale")


def pond_mask(coverage):
    """The cells a polygon takes, from the fraction of each cell that it covers.

    Cells at least half covered, or the most covered cell for a pond smaller than that.
    """
    if not coverage.size or not coverage.max() > 0:
        return np.zeros(coverage.shape, dtype=bool)
    mask = coverage >= 0.5
    if not mask.any():
        mask[np.unravel_index(int(np.argmax(coverage)), coverage.shape)] = True
    return mask


def pond(coverage, depth, bund, ground, cellsize):
    """Work out one pond: its cells, bed level, rim level and volume below the ground.

    The bed is *level*, `depth` below the lowest ground in the polygon. Lowering every
    cell by the same depth would leave a pond on a slope still sloping, and it would
    drain. The depth is rescaled so that the volume is the polygon's area times the
    depth even though the grid only approximates its outline.
    """
    depth, bund = depth or 0.0, bund or 0.0
    if depth < 0 or bund < 0:
        raise FeatureError("depth and bund height cannot be negative")
    if not (depth > 0 or bund > 0):
        raise FeatureError("the depth must be a number above 0, unless the pond has a "
                           "bund")
    mask = pond_mask(coverage) & ~np.isnan(ground)
    if not mask.any():
        return None
    area = float(coverage.sum())
    scale = area / int(mask.sum())
    datum = float(ground[mask].min())
    return Pond(mask, datum, datum - depth * scale if depth > 0 else None, datum + bund,
                area * cellsize ** 2 * depth, scale)


def rim_weirs(mask, rim, terrain, cellsize, feature=None):
    """Weirs holding a pond's water up to its rim level, where the ground does not.

    `terrain` is the ground after every pond has been dug. Faces where it already stands
    at or above the rim are left open, so that runoff can enter from uphill.
    """
    out = []
    for face in perimeter_faces(mask):
        z = face_ground(face, terrain)
        if z is not None and z < rim - 1e-6:
            out.append(Weir(face, rim, cellsize, RIM, feature))
    return out


# -- leaky dams ------------------------------------------------------------------------
def leaky_discharge(level, bed, height, gap, leak, sills, widths):
    """Flow (m3/s) through a leaky dam's openings with the water at `level`.

    The openings are the `gap` under the dam, an orifice, and the `leak` percent of its
    body that is open. `sills` is the ground at each face: where it stands above the
    stream bed, it closes off the lower part of the openings.
    """
    top = bed + height
    total = 0.0
    for sill, width in zip(sills, widths):
        if sill >= min(level, top):
            continue
        under = max(0.0, min(level, bed + gap) - sill)
        if under > 0:
            total += (ORIFICE_COEFFICIENT * width * under
                      * math.sqrt(2 * GRAVITY * max(0.0, level - sill - under / 2.0)))
        low = max(sill, bed + gap)
        if level > low:
            # the integral of sqrt(2 g (level - z)) over the wetted body
            high = min(level, top)
            total += (leak / 100.0 * ORIFICE_COEFFICIENT * width * 2.0 / 3.0
                      * math.sqrt(2 * GRAVITY)
                      * ((level - low) ** 1.5 - (level - high) ** 1.5))
    return total


def leaky_weirs(faces, height, gap, leak, length, ground, cellsize, feature=None):
    """A leaky dam: slots at the stream bed, and its crest on the other faces.

    The slot is as wide as it must be to pass, with the water level with the top of the
    dam, what the real openings would. So the flow is right at the brim; below it the
    slot passes less than the openings would.
    """
    gap = 0.0 if gap is None else gap
    leak = DEFAULT_LEAK if leak is None else leak
    if height is None or not height > 0:
        raise FeatureError("the height must be a number above 0 (got %s)" % _given(height))
    if not 0 <= gap < height:
        raise FeatureError("the gap under the dam must be from 0 to less than its height "
                           "(%g m), not %g" % (height, gap))
    if not 0 <= leak <= 100:
        raise FeatureError("the open share must be from 0 to 100 percent, not %g" % leak)
    levels = [(face_ground(f, ground), f) for f in faces]
    levels = sorted((z, f) for z, f in levels if z is not None)
    if not levels:
        return []
    width = face_width(length, len(levels), cellsize)
    bed = levels[0][0]
    top = bed + height
    # where the bank stands above the dam, it is the bank that holds the water
    levels = [(z, f) for z, f in levels if z < top]
    flow = leaky_discharge(top, bed, height, gap, leak, [z for z, _ in levels],
                           [width] * len(levels))
    out = []
    for z, face in levels:
        unit = WEIR_COEFFICIENT * (top - z) ** 1.5
        slot = min(width, flow / unit)
        if slot > 1e-4:
            out.append(Weir(face, z, slot, LEAKY, feature))
            flow -= slot * unit
        else:
            out.append(Weir(face, top, width, LEAKY, feature))
    return out


def lacks_crest(weirs, ground):
    """True when a leaky dam is all slot, with no face left to carry its crest.

    Water above the dam then still has only the slot to pass through, which is too
    narrow: with the water a quarter of the dam's height over the top, it carries
    between half and four fifths of the flow it should.
    """
    return bool(weirs) and all(
        w.crest <= face_ground(w.face, ground) + 1e-6 for w in weirs)


# -- one structure per face ---------------------------------------------------------------
def merge(groups):
    """Resolve faces claimed twice. Returns (sorted weirs, number of clashes).

    The higher of two walls wins, as the real water would have to top both. A leaky dam
    replaces a wall, since the dam is there to let water through.
    """
    chosen, clashes = {}, 0
    for weir in (w for group in groups for w in group):
        held = chosen.get(weir.face)
        if held is None:
            chosen[weir.face] = weir
            continue
        if {held.kind, weir.kind} != {RIM}:       # neighbouring ponds share rims
            clashes += 1
        if (weir.kind == LEAKY, weir.crest) > (held.kind == LEAKY, held.crest):
            chosen[weir.face] = weir
    return [chosen[f] for f in sorted(chosen)], clashes


def channel_cells(segments, spec):
    """The cells a 1D channel network runs through, as a set of (row, col)."""
    cells = set()
    for points in segments or ():
        for a, b in zip(points, points[1:]):
            (u0, v0), (u1, v1) = _to_cells(a.x, a.y, spec), _to_cells(b.x, b.y, spec)
            steps = max(1, int(math.ceil(max(abs(u1 - u0), abs(v1 - v0)) * 8)))
            for i in range(steps + 1):
                t = i / float(steps)
                row = int(math.floor(v0 + (v1 - v0) * t + 0.5))
                col = int(math.floor(u0 + (u1 - u0) * t + 0.5))
                if 0 <= row < spec.nrows and 0 <= col < spec.ncols:
                    cells.add((row, col))
    return cells


def split_by_channel(weirs, cells):
    """(weirs to keep, weirs whose two cells are both 1D channel).

    The 1D solver carries the flow between channel cells, so a weir there would pass
    floodplain flow beside it rather than hold the channel back.
    """
    keep, on_channel = [], []
    for w in weirs:
        both = (w.face.row, w.face.col) in cells and other_cell(w.face) in cells
        (on_channel if both else keep).append(w)
    return keep, on_channel


# -- files ---------------------------------------------------------------------------------
def weir_line(weir, spec):
    drow, dcol, tag = TAGS[weir.face.axis]
    x = spec.xll + (weir.face.col + dcol + 0.5) * spec.cellsize
    y = spec.yll + (spec.nrows - (weir.face.row + drow) - 0.5) * spec.cellsize
    crest = math.ceil(weir.crest * 1e4 - 1e-3) / 1e4       # never below the ground
    return "%.6f %.6f %s %g %.4f %g %.4f" % (
        x, y, tag, WEIR_COEFFICIENT, crest, MODULAR_LIMIT, weir.width)


def write_weirs(path, weirs, spec):
    """Write the .weir file. The width is always given: the model would use a cell."""
    with open(path, "w", newline="\n") as fh:
        fh.write("%d\n" % len(weirs))
        for weir in weirs:
            fh.write(weir_line(weir, spec) + "\n")
    return path


def face_ends(face, spec):
    """The two ends of the edge the face's cells share, in map coordinates."""
    top = spec.yll + spec.nrows * spec.cellsize
    if face.axis == "x":
        x = spec.xll + (face.col + 1) * spec.cellsize
        y = top - face.row * spec.cellsize
        return (x, y), (x, y - spec.cellsize)
    x = spec.xll + face.col * spec.cellsize
    y = top - (face.row + 1) * spec.cellsize
    return (x, y), (x + spec.cellsize, y)


def write_geojson(path, weirs, spec, authid=""):
    """The blocked faces as lines, to check against the drawn features.

    Nothing that changes between builds goes in (no dates, no ids made up on the way):
    a deck's files are hashed to tell whether a finished run can be reused.
    """
    features = []
    for w in weirs:
        ends = [[round(x, 4), round(y, 4)] for x, y in face_ends(w.face, spec)]
        features.append({
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": ends},
            "properties": {"type": w.kind, "feature": w.feature,
                           "crest": round(w.crest, 4), "width": round(w.width, 4)}})
    doc = {"type": "FeatureCollection", "name": "structures", "features": features}
    if authid and ":" in authid:
        doc["crs"] = {"type": "name", "properties": {
            "name": "urn:ogc:def:crs:%s::%s" % tuple(authid.split(":", 1))}}
    with open(path, "w", newline="\n") as fh:
        json.dump(doc, fh, sort_keys=True, indent=0)
        fh.write("\n")
    return path


def _given(value):
    return "no value" if value is None else "%g" % value
