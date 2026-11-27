"""
Statistical emulators of LISFLOOD-FP maximum depth, one per grid cell.

The model is run at a set of inflows and/or rainfall rates; each cell's maximum depth
is then treated as a function of that forcing, and a cheap curve is fitted to it so
that any other forcing can be predicted in a fraction of a second. QGIS-free; numpy
only, because scipy and scikit-learn are not shipped with QGIS on every platform.

Three facts shape every method here.

**The model is deterministic.** Running the same deck twice gives the same grid, so
there is no noise to smooth out: anything a curve fails to pass through is emulator
error. That favours interpolation over regression (Sacks et al., 1989).

**Every cell shares one training design.** All cells see the same N forcing values,
so the fitting is vectorised across cells rather than looped. For interpolation and
the Gaussian process, a prediction is a weighted sum of the N training maps, with
weights that do not depend on the cell.

**Depth has a known shape.** A cell stays dry until an onset flow, then deepens
along a concave curve -- Manning's equation gives h ~ Q^0.6 in a wide channel -- and
more forcing never makes it shallower. Methods that respect the onset and the
monotone rise do better than ones that do not.

Methods:

  interp  monotone cubic (PCHIP) between runs; along each axis on a 2-D grid
  rating  depth = a * (x - x0)^b above an onset x0, dry below; one variable only
  gp      Gaussian process, one Matern-5/2 kernel shared by all cells, linear mean
  poly    the floodEm.py polynomial: cubic/quadratic/linear by wet-run count

Arrays: the training design X is (N, d) with d = 1 or 2 (inflow, then rainfall);
depths are (N, M) over the M "active" cells -- those wet in at least one run. Cells
never wet are dry in every prediction and are left out of all the arithmetic.
"""

import json
import math

import numpy as np

METHODS = ("interp", "rating", "gp", "poly")
LABELS = {
    "interp": "Monotone interpolation",
    "rating": "Rating curve (power law)",
    "gp": "Gaussian process",
    "poly": "Polynomial (floodEm.py)",
}
#: for layer names, where the full label would nest brackets
SHORT = {"interp": "interpolation", "rating": "rating curve", "gp": "Gaussian process",
         "poly": "polynomial"}
ONE_D_ONLY = ("rating", "poly")
VARIABLES = ("inflow", "rain")
UNITS = {"inflow": "m3/s", "rain": "mm/hr"}
NAMES = {"inflow": "Inflow", "rain": "Rainfall"}

FORMAT = 1
DEFAULT_WET = 0.01      # m; the plugin's default display threshold
HYDRAULIC_EXPONENT = 0.6  # Manning, wide channel: h ~ Q^(3/5)
_CHUNK = 65536          # cells per block, to bound memory on large grids


class EmulatorError(Exception):
    pass


# -- design -------------------------------------------------------------------
def design_values(lo, hi, n, spacing="even"):
    """`n` forcing values from `lo` to `hi`, evenly or geometrically spaced.

    Geometric ("log") spacing puts more runs at low forcing, where flood extent
    changes fastest. With `lo` = 0 it gives 0 followed by a doubling sequence up to
    `hi` (0, hi/8, hi/4, hi/2, hi for n = 5).
    """
    lo, hi, n = float(lo), float(hi), int(n)
    if n < 2:
        raise EmulatorError("An emulator needs at least 2 values of each variable.")
    if hi <= lo:
        raise EmulatorError("The maximum (%g) must be above the minimum (%g)." % (hi, lo))
    if lo < 0:
        raise EmulatorError("Inflow and rainfall cannot be negative (got %g)." % lo)
    if spacing == "log":
        if lo > 0:
            values = np.geomspace(lo, hi, n)
        else:
            values = np.concatenate([[0.0], hi / 2.0 ** np.arange(n - 2, -1, -1)])
    else:
        values = np.linspace(lo, hi, n)
    return [_tidy(v) for v in values]


def _tidy(v):
    """Round to 4 significant figures so values make readable labels."""
    if v == 0:
        return 0.0
    digits = 3 - int(math.floor(math.log10(abs(v))))
    return float(round(v, max(digits, 0)))


def parse_values(text):
    """Parse '25, 50, 75' into a sorted list of distinct non-negative floats."""
    values = []
    for token in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            v = float(token)
        except ValueError:
            raise EmulatorError("%r is not a number." % token)
        if v < 0 or v != v:
            raise EmulatorError("Inflow and rainfall cannot be negative (got %s)." % token)
        values.append(v)
    values = sorted(set(values))
    if len(values) < 2:
        raise EmulatorError(
            "An emulator needs at least 2 different values of each variable it varies; "
            "got %d." % len(values))
    return values


def full_grid(inflows=None, rains=None):
    """Scenarios as a list of (inflow, rain); None marks a variable left as given."""
    qs = list(inflows) if inflows else [None]
    rs = list(rains) if rains else [None]
    return [(q, r) for q in qs for r in rs]


def scenario_label(inflow, rain):
    """A short, space-free folder name for one training run.

    Made from the forcing alone, so the same scenario keeps its folder -- and its
    completed run can be reused -- when values are added to or removed from a design.
    """
    parts = []
    if inflow is not None:
        parts.append("q%g" % inflow)
    if rain is not None:
        parts.append("r%g" % rain)
    return "_".join(parts) or "as_given"


# -- active cells --------------------------------------------------------------
def compress(stack, wet=DEFAULT_WET):
    """(N, nrows, ncols) depths -> (flat indices of active cells, (N, M) depths)."""
    stack = np.asarray(stack, dtype=np.float32)
    flat = stack.reshape(stack.shape[0], -1)
    flat = np.where(np.isfinite(flat) & (flat > 0), flat, 0.0).astype(np.float32)
    active = np.nonzero(flat.max(axis=0) >= wet)[0]
    return active, flat[:, active]


def expand(values, active, shape, fill=0.0):
    """Scatter (M,) active-cell values back onto a full (nrows, ncols) grid."""
    out = np.full(int(shape[0]) * int(shape[1]), fill, dtype=np.float32)
    out[active] = values
    return out.reshape(shape)


def _chunks(m, size=_CHUNK):
    for start in range(0, m, size):
        yield slice(start, min(start + size, m))


# -- the fits ------------------------------------------------------------------
class Fit(object):
    """A fitted emulator over the active cells. Subclasses implement predict()."""

    method = None

    def __init__(self, X, Y):
        self.X = np.asarray(X, dtype=float)
        self.Y = np.asarray(Y, dtype=np.float32)
        self.lo = self.X.min(axis=0)
        self.hi = self.X.max(axis=0)
        self.notes = []

    @property
    def dims(self):
        return self.X.shape[1]

    def check_range(self, x, allow_extrapolation=False):
        x = np.atleast_1d(np.asarray(x, dtype=float))
        if x.shape[0] != self.dims:
            raise EmulatorError("Expected %d value(s), got %d." % (self.dims, x.shape[0]))
        outside = [(i, v) for i, v in enumerate(x)
                   if v < self.lo[i] - 1e-9 or v > self.hi[i] + 1e-9]
        if outside and not allow_extrapolation:
            i, v = outside[0]
            raise EmulatorError(
                "%g lies outside the training range %g to %g. The emulator only knows "
                "what the model did between the runs it was trained on; allow "
                "extrapolation to predict beyond them anyway."
                % (v, self.lo[i], self.hi[i]))
        return x, bool(outside)

    def predict(self, x, allow_extrapolation=False):
        """Return (depth (M,), standard deviation (M,) or None)."""
        raise NotImplementedError

    def arrays(self):
        """Per-cell parameters worth saving as maps: {name: (M,) array}."""
        return {}

    def meta(self):
        """JSON-serialisable settings needed to rebuild the fit."""
        return {}


# monotone cubic interpolation -------------------------------------------------
def pchip_slopes(x, Y):
    """Fritsch-Carlson slopes for every column of Y (N, M) at nodes x (N,).

    The same rule scipy's PchipInterpolator uses: zero where the data turn, a
    weighted harmonic mean of the neighbouring secants elsewhere, and a shape-
    preserving three-point estimate at the ends. Flat runs of zeros stay flat, so a
    dry cell is never given a negative depth on the way to its onset.
    """
    x = np.asarray(x, dtype=float)
    Y = np.asarray(Y, dtype=float)
    n = x.shape[0]
    h = np.diff(x)
    delta = np.diff(Y, axis=0) / h[:, None]
    if n == 2:
        return np.vstack([delta, delta])
    d = np.zeros_like(Y)
    h1, h2 = h[:-1, None], h[1:, None]
    d1, d2 = delta[:-1], delta[1:]
    w1, w2 = 2 * h2 + h1, h2 + 2 * h1
    same = (d1 * d2) > 0
    with np.errstate(divide="ignore", invalid="ignore"):
        hm = (w1 + w2) / (w1 / d1 + w2 / d2)
    d[1:-1] = np.where(same, hm, 0.0)
    d[0] = _edge_slope(h[0], h[1], delta[0], delta[1])
    d[-1] = _edge_slope(h[-1], h[-2], delta[-1], delta[-2])
    return d


def _edge_slope(h0, h1, m0, m1):
    d = ((2 * h0 + h1) * m0 - h0 * m1) / (h0 + h1)
    d = np.where(np.sign(d) != np.sign(m0), 0.0, d)
    flip = (np.sign(m0) != np.sign(m1)) & (np.abs(d) > np.abs(3 * m0))
    return np.where(flip, 3 * m0, d)


def pchip_eval(x, Y, D, xq):
    """Evaluate the PCHIP through (x, Y) with slopes D at one point xq, every column.

    Outside the nodes the curve continues as a straight line along the end slope.
    """
    n = x.shape[0]
    if xq <= x[0]:
        return Y[0] + D[0] * (xq - x[0])
    if xq >= x[-1]:
        return Y[-1] + D[-1] * (xq - x[-1])
    k = int(np.clip(np.searchsorted(x, xq) - 1, 0, n - 2))
    h = x[k + 1] - x[k]
    t = (xq - x[k]) / h
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * Y[k] + (t3 - 2 * t2 + t) * h * D[k]
            + (-2 * t3 + 3 * t2) * Y[k + 1] + (t3 - t2) * h * D[k + 1])


def grid_axes(X):
    """The levels of a full-grid design, and each run's position in it.

    Returns (levels per axis, index array (N, d)), or raises if X is not a complete
    grid with exactly one run per node.
    """
    X = np.asarray(X, dtype=float)
    levels = [np.unique(X[:, j]) for j in range(X.shape[1])]
    index = np.stack([np.searchsorted(levels[j], X[:, j]) for j in range(X.shape[1])],
                     axis=1)
    expected = int(np.prod([len(lv) for lv in levels]))
    seen = set(map(tuple, index.tolist()))
    if len(seen) != X.shape[0] or len(seen) != expected:
        missing = []
        if X.shape[1] == 2:
            for a in levels[0]:
                for b in levels[1]:
                    if not np.any((X[:, 0] == a) & (X[:, 1] == b)):
                        missing.append("%g m3/s with %g mm/hr" % (a, b))
        raise EmulatorError(
            "Interpolation needs a run at every combination of the values, but %s. "
            "Re-run the missing scenario(s), or use the Gaussian process, which can "
            "work with an incomplete grid."
            % ("these are missing: " + "; ".join(missing[:6]) if missing
               else "the runs do not form a complete grid"))
    return levels, index


class InterpFit(Fit):
    """Monotone cubic interpolation, along rainfall then along inflow on a 2-D grid."""

    method = "interp"

    def __init__(self, X, Y):
        Fit.__init__(self, X, Y)
        self.levels, index = grid_axes(self.X)
        if self.dims == 1:
            order = np.argsort(self.X[:, 0])
            self.x = self.levels[0]
            self.Yg = self.Y[order].astype(float)
            self.D = pchip_slopes(self.x, self.Yg)
        else:
            nq, nr = len(self.levels[0]), len(self.levels[1])
            grid = np.zeros((nq, nr, self.Y.shape[1]), dtype=float)
            grid[index[:, 0], index[:, 1]] = self.Y
            self.Yg = grid
            # slopes along rainfall at each inflow level do not depend on the query
            self.D = np.stack([pchip_slopes(self.levels[1], grid[i]) for i in range(nq)])

    def predict(self, x, allow_extrapolation=False):
        x, _ = self.check_range(x, allow_extrapolation)
        if self.dims == 1:
            out = pchip_eval(self.x, self.Yg, self.D, x[0])
        else:
            q, r = self.levels
            along_r = np.stack([pchip_eval(r, self.Yg[i], self.D[i], x[1])
                                for i in range(len(q))])
            out = pchip_eval(q, along_r, pchip_slopes(q, along_r), x[0])
        return np.maximum(out, 0.0).astype(np.float32), None


# rating curve -----------------------------------------------------------------
class RatingFit(Fit):
    """depth = a * (x - x0)^b for x > x0, else dry. One variable only.

    Fitted to the running maximum of each cell's depths, so a cell that dries out
    again at higher flow (rare: a flow path switching) does not break the fit. x0 is
    searched between the last dry run and the first wet one -- or below the lowest
    run for cells wet throughout, such as the channel itself -- and for each
    candidate the closed-form log-space fit gives a and b. The candidate with the
    smallest error in depth wins.
    """

    method = "rating"
    CANDIDATES = np.linspace(0.0, 0.97, 16)

    def __init__(self, X, Y, wet=DEFAULT_WET, arrays=None):
        Fit.__init__(self, X, Y)
        if self.dims != 1:
            raise EmulatorError("The rating curve emulates one variable at a time.")
        self.wet = float(wet)
        if arrays is not None:
            self.x0 = np.asarray(arrays["onset"], dtype=float)
            self.a = np.asarray(arrays["coefficient"], dtype=float)
            self.b = np.asarray(arrays["exponent"], dtype=float)
            return
        m = self.Y.shape[1]
        self.x0 = np.full(m, np.nan)
        self.a = np.full(m, np.nan)
        self.b = np.full(m, np.nan)
        order = np.argsort(self.X[:, 0])
        x = self.X[order, 0]
        for sl in _chunks(m):
            self._fit_block(x, self.Y[order, sl].astype(float), sl)
        bounded = np.sum(np.isfinite(self.b) & ((self.b <= 0.1 + 1e-9) | (self.b >= 3 - 1e-9)))
        if bounded:
            self.notes.append("%d cell(s) hit the exponent bounds 0.1 or 3." % bounded)

    def _fit_block(self, x, Y, sl):
        n = x.shape[0]
        Ym = np.maximum.accumulate(Y, axis=0)
        W = Ym >= self.wet
        n_wet = W.sum(axis=0)
        ok = n_wet > 0
        first = n - n_wet
        span = x[-1] - x[0]
        lo = np.where(first > 0, x[np.maximum(first - 1, 0)], x[0] - span)
        hi = x[np.minimum(first, n - 1)]
        logd = np.log(np.where(W, Ym, 1.0))

        best = np.full(Y.shape[1], np.inf)
        best_x0 = np.full(Y.shape[1], np.nan)
        best_a = np.full(Y.shape[1], np.nan)
        best_b = np.full(Y.shape[1], np.nan)

        def consider(x0):
            dx = x[:, None] - x0[None, :]
            use = W & (dx > 0)
            u = np.log(np.where(use, dx, 1.0))
            s0 = use.sum(axis=0).astype(float)
            su = (u * use).sum(axis=0)
            suu = (u * u * use).sum(axis=0)
            sv = (logd * use).sum(axis=0)
            suv = (u * logd * use).sum(axis=0)
            with np.errstate(divide="ignore", invalid="ignore"):
                den = s0 * suu - su * su
                b = np.where((s0 >= 2) & (np.abs(den) > 1e-12),
                             (s0 * suv - su * sv) / den, HYDRAULIC_EXPONENT)
                b = np.clip(b, 0.1, 3.0)
                loga = np.where(s0 > 0, (sv - b * su) / s0, -np.inf)
            pred = np.where(dx > 0, np.exp(loga[None, :]) * np.where(dx > 0, dx, 0.0) ** b,
                            0.0)
            sse = ((Ym - pred) ** 2).sum(axis=0)
            better = ok & (s0 > 0) & (sse < best - 1e-12)
            best[:] = np.where(better, sse, best)
            best_x0[:] = np.where(better, x0, best_x0)
            best_a[:] = np.where(better, np.exp(loga), best_a)
            best_b[:] = np.where(better, b, best_b)

        # a coarse search over the whole interval, then a finer one around the best
        for f in self.CANDIDATES:
            consider(lo + f * (hi - lo))
        step = (hi - lo) * (self.CANDIDATES[1] - self.CANDIDATES[0])
        top = lo + 0.999 * (hi - lo)
        centre = np.where(np.isfinite(best_x0), best_x0, lo)
        for g in np.linspace(-1.0, 1.0, 9):
            consider(np.clip(centre + g * step, lo, top))

        # one wet run says nothing about where between the runs the onset lies, so
        # take the midpoint and the hydraulic exponent rather than an arbitrary edge
        single = ok & (n_wet == 1)
        if np.any(single):
            x0 = 0.5 * (lo + hi)
            top = Ym[-1]
            a = top / np.maximum(x[-1] - x0, 1e-12) ** HYDRAULIC_EXPONENT
            best_x0 = np.where(single, x0, best_x0)
            best_a = np.where(single, a, best_a)
            best_b = np.where(single, HYDRAULIC_EXPONENT, best_b)

        self.x0[sl], self.a[sl], self.b[sl] = best_x0, best_a, best_b

    def predict(self, x, allow_extrapolation=False):
        x, _ = self.check_range(x, allow_extrapolation)
        dx = x[0] - self.x0
        with np.errstate(invalid="ignore"):
            out = np.where(np.isfinite(self.a) & (dx > 0),
                           self.a * np.where(dx > 0, dx, 0.0) ** self.b, 0.0)
        return np.maximum(np.nan_to_num(out), 0.0).astype(np.float32), None

    def arrays(self):
        return {"onset": self.x0, "coefficient": self.a, "exponent": self.b}

    def meta(self):
        return {"wet": self.wet}


# polynomial (floodEm.py) ----------------------------------------------------
class PolyFit(Fit):
    """The per-cell polynomial of floodEm.py.

    Leading dry runs are dropped except the last one, which anchors the curve at
    the onset; then a cubic is fitted to 6 or more points, a quadratic to 4 or 5,
    and a straight line otherwise. Below the anchor the cell is dry. Unlike
    floodEm.py, x is rescaled to 0..1 before fitting: raw x^3 terms of a few hundred
    m3/s make the least-squares problem badly conditioned.
    """

    method = "poly"

    def __init__(self, X, Y, wet=DEFAULT_WET, arrays=None):
        Fit.__init__(self, X, Y)
        if self.dims != 1:
            raise EmulatorError("The polynomial emulates one variable at a time.")
        self.wet = float(wet)
        self.span = max(self.hi[0] - self.lo[0], 1e-12)
        if arrays is not None:
            self.coef = np.stack([np.asarray(arrays["c%d" % k], dtype=float)
                                  for k in range(4)], axis=1)
            self.onset = np.asarray(arrays["onset"], dtype=float)
            return
        m = self.Y.shape[1]
        self.coef = np.zeros((m, 4))
        self.onset = np.full(m, np.nan)
        order = np.argsort(self.X[:, 0])
        x = self.X[order, 0]
        s = (x - self.lo[0]) / self.span
        for sl in _chunks(m):
            self._fit_block(x, s, self.Y[order, sl].astype(float), sl)
        falling = self._count_falling()
        if falling:
            self.notes.append(
                "%d cell(s) have a fitted curve that falls as the forcing rises "
                "somewhere in the training range." % falling)

    def _fit_block(self, x, s, Y, sl):
        n = x.shape[0]
        W = Y >= self.wet
        anywet = W.any(axis=0)
        first = np.where(anywet, np.argmax(W, axis=0), n)
        start = np.maximum(first - 1, 0)
        npts = n - start
        degree = np.where(npts > 5, 3, np.where(npts >= 4, 2, 1))
        keep = np.arange(n)[:, None] >= start[None, :]
        V = np.vander(s, 4, increasing=True)                   # (n, 4)
        coef = np.zeros((Y.shape[1], 4))
        for deg in (1, 2, 3):
            cols = np.nonzero(anywet & (degree == deg))[0]
            if cols.size == 0:
                continue
            p = deg + 1
            w = keep[:, cols].astype(float)                    # (n, c)
            Vp = V[:, :p]
            A = np.einsum("kc,ki,kj->cij", w, Vp, Vp)
            rhs = np.einsum("kc,ki,kc->ci", w, Vp, Y[:, cols])
            A += np.eye(p)[None] * 1e-12
            coef[cols, :p] = np.linalg.solve(A, rhs[..., None])[..., 0]
        self.coef[sl] = coef
        self.onset[sl] = np.where(anywet, x[np.minimum(start, n - 1)], np.nan)

    def _count_falling(self):
        s = np.linspace(0.0, 1.0, 41)
        ds = np.vander(s, 3, increasing=True) * np.array([1.0, 2.0, 3.0])
        falling = 0
        for sl in _chunks(self.coef.shape[0]):
            slope = self.coef[sl, 1:] @ ds.T                   # (c, 41)
            inside = s[None, :] >= ((self.onset[sl, None] - self.lo[0]) / self.span)
            falling += int(np.sum(np.any((slope < -1e-9) & inside, axis=1)))
        return falling

    def predict(self, x, allow_extrapolation=False):
        x, _ = self.check_range(x, allow_extrapolation)
        s = (x[0] - self.lo[0]) / self.span
        out = self.coef @ np.array([1.0, s, s * s, s ** 3])
        out = np.where(np.isfinite(self.onset) & (x[0] >= self.onset), out, 0.0)
        return np.maximum(out, 0.0).astype(np.float32), None

    def arrays(self):
        out = {"onset": self.onset}
        for k in range(4):
            out["c%d" % k] = self.coef[:, k]
        return out

    def meta(self):
        return {"wet": self.wet, "x_lo": float(self.lo[0]), "x_span": float(self.span),
                "basis": "c0 + c1*s + c2*s^2 + c3*s^3 with s = (x - x_lo) / x_span"}


# Gaussian process ---------------------------------------------------------------
def matern52(A, B, lengths):
    """Matern 5/2 correlation between the rows of A and B, one length per column."""
    diff = (A[:, None, :] - B[None, :, :]) / np.asarray(lengths)[None, None, :]
    r = np.sqrt(np.sum(diff * diff, axis=2))
    s5r = math.sqrt(5.0) * r
    return (1.0 + s5r + 5.0 * r * r / 3.0) * np.exp(-s5r)


class GPFit(Fit):
    """Universal kriging with one Matern-5/2 kernel shared by every cell.

    Inputs are scaled to 0..1 and the mean is linear in them. The length scales are
    chosen by maximising the concentrated log likelihood pooled over a sample of
    cells; each cell keeps its own variance. Because the kernel is shared, the
    prediction at any forcing is a weighted sum of the training maps with weights
    computed once per query, and the standard deviation is that cell's sigma times
    one shared factor.
    """

    method = "gp"
    # Kept tiny so the fit interpolates the runs. A larger nugget acts as noise, and
    # the likelihood then prefers a long, smooth kernel that misses the training runs
    # by decimetres -- wrong for a deterministic model.
    NUGGET = 1e-8
    GRID = np.geomspace(0.05, 2.0, 12)
    MAX_CONDITION = 1e10
    SAMPLE = 20000

    def __init__(self, X, Y, lengths=None):
        Fit.__init__(self, X, Y)
        self.scale = np.where(self.hi > self.lo, self.hi - self.lo, 1.0)
        self.Z = (self.X - self.lo) / self.scale
        self.F = np.hstack([np.ones((self.Z.shape[0], 1)), self.Z])
        if self.Z.shape[0] <= self.F.shape[1]:
            raise EmulatorError(
                "The Gaussian process needs more runs than %d to fit a linear trend "
                "plus a kernel." % self.F.shape[1])
        if lengths is None:
            lengths = self._choose_lengths()
        self.lengths = np.asarray(lengths, dtype=float)
        self._factorise()
        self.sigma = np.sqrt(np.maximum(self._sigma2(self.Y.astype(float)), 0.0))

    def _factorise(self):
        n = self.Z.shape[0]
        R = matern52(self.Z, self.Z, self.lengths) + self.NUGGET * np.eye(n)
        self.Rinv = np.linalg.inv(R)
        FtRi = self.F.T @ self.Rinv
        self.G = np.linalg.inv(FtRi @ self.F)                 # (p, p)
        self.A = self.G @ FtRi                                  # (p, n): GLS beta = A y
        self.P = self.Rinv @ (np.eye(n) - self.F @ self.A)    # residual weights
        self.logdet = np.linalg.slogdet(R)[1]

    def _sigma2(self, Y):
        n, p = self.F.shape
        out = np.empty(Y.shape[1])
        for sl in _chunks(Y.shape[1]):
            block = Y[:, sl]
            out[sl] = np.sum(block * (self.P @ block), axis=0) / (n - p)
        return out

    def _choose_lengths(self):
        rng = np.random.RandomState(0)
        Y = self.Y.astype(float)
        if Y.shape[1] > self.SAMPLE:
            Y = Y[:, rng.choice(Y.shape[1], self.SAMPLE, replace=False)]
        n, p = self.F.shape
        d = self.Z.shape[1]
        grids = [self.GRID] * d
        best, best_ll = None, -np.inf
        for combo in np.array(np.meshgrid(*grids, indexing="ij")).reshape(d, -1).T:
            self.lengths = combo
            R = matern52(self.Z, self.Z, combo) + self.NUGGET * np.eye(n)
            if np.linalg.cond(R) > self.MAX_CONDITION:
                continue                  # too smooth to invert reliably
            try:
                self._factorise()
            except np.linalg.LinAlgError:
                continue
            s2 = np.maximum(self._sigma2(Y), 1e-12)
            ll = -0.5 * ((n - p) * np.sum(np.log(s2)) + Y.shape[1] * self.logdet)
            if np.isfinite(ll) and ll > best_ll:
                best, best_ll = combo.copy(), ll
        if best is None:
            raise EmulatorError("The Gaussian process could not be fitted: every "
                                "kernel length scale gave a singular matrix.")
        return best

    def weights(self, x):
        """(prediction weights (N,), shared variance factor) at forcing x."""
        z = ((np.asarray(x, dtype=float) - self.lo) / self.scale)[None, :]
        r = matern52(z, self.Z, self.lengths)[0]                # (n,)
        f = np.concatenate([[1.0], z[0]])
        lam = f @ self.A + r @ self.P
        u = f - self.F.T @ (self.Rinv @ r)
        factor = 1.0 + self.NUGGET - r @ self.Rinv @ r + u @ self.G @ u
        return lam, max(float(factor), 0.0)

    def predict(self, x, allow_extrapolation=False):
        x, _ = self.check_range(x, allow_extrapolation)
        lam, factor = self.weights(x)
        out = np.zeros(self.Y.shape[1], dtype=np.float32)
        for sl in _chunks(self.Y.shape[1]):
            out[sl] = lam @ self.Y[:, sl]
        sd = (self.sigma * math.sqrt(factor)).astype(np.float32)
        return np.maximum(out, 0.0), sd

    def meta(self):
        return {"lengths": [float(v) for v in self.lengths], "nugget": self.NUGGET}


def fit(method, X, Y, wet=DEFAULT_WET, meta=None, arrays=None):
    """Fit (or, given saved `meta`/`arrays`, restore) one method."""
    X = np.asarray(X, dtype=float)
    if X.ndim == 1:
        X = X[:, None]
    if method in ONE_D_ONLY and X.shape[1] != 1:
        raise EmulatorError(
            "The %s emulates one variable at a time; use monotone interpolation or "
            "the Gaussian process when both inflow and rainfall vary."
            % LABELS[method].lower())
    meta = meta or {}
    if method == "interp":
        return InterpFit(X, Y)
    if method == "rating":
        return RatingFit(X, Y, meta.get("wet", wet), arrays=arrays)
    if method == "poly":
        return PolyFit(X, Y, meta.get("wet", wet), arrays=arrays)
    if method == "gp":
        return GPFit(X, Y, lengths=meta.get("lengths"))
    raise EmulatorError("Unknown method %r." % method)


def applicable(dims):
    return [m for m in METHODS if dims == 1 or m not in ONE_D_ONLY]


# -- validation -------------------------------------------------------------------
def metrics(pred, obs, wet=DEFAULT_WET):
    """RMSE and mean error over cells wet in either map, and the CSI of wet extent.

    CSI (critical success index) = hits / (hits + misses + false alarms): 1 is a
    perfect match of the flooded area, 0 no overlap at all.
    """
    pred = np.asarray(pred, dtype=float)
    obs = np.asarray(obs, dtype=float)
    wp, wo = pred >= wet, obs >= wet
    either = wp | wo
    hits = int(np.sum(wp & wo))
    misses = int(np.sum(wo & ~wp))
    false = int(np.sum(wp & ~wo))
    if either.any():
        err = (pred - obs)[either]
        rmse, bias = float(np.sqrt(np.mean(err * err))), float(np.mean(err))
    else:
        rmse = bias = 0.0
    denom = hits + misses + false
    return {"rmse": rmse, "bias": bias, "csi": 1.0 if denom == 0 else hits / float(denom),
            "hits": hits, "misses": misses, "false_alarms": false}


def _folds(X, variables=None):
    """Held-out sets: (description, held-out run indices, edge?) for cross-validation.

    One variable: leave one run out; the lowest and highest runs are flagged as
    edges because predicting them is extrapolation. Two variables on a grid: leave
    one whole interior level of a variable out -- removing a single run would break
    the grid -- so every method is tested the same way.
    """
    X = np.asarray(X, dtype=float)
    folds = []
    if X.shape[1] == 1:
        unit = " " + UNITS[variables[0]] if variables else ""
        order = np.argsort(X[:, 0])
        for rank, k in enumerate(order):
            edge = rank == 0 or rank == len(order) - 1
            folds.append(("%g%s" % (X[k, 0], unit), [int(k)], edge))
        return folds
    for j, (name, unit) in enumerate((("inflow", "m3/s"), ("rainfall", "mm/hr"))):
        levels = np.unique(X[:, j])
        for i, level in enumerate(levels):
            edge = i == 0 or i == len(levels) - 1
            held = [int(k) for k in np.nonzero(X[:, j] == level)[0]]
            folds.append(("%s %g %s" % (name, level, unit), held, edge))
    return folds


def cross_validate(method, X, Y, wet=DEFAULT_WET, progress=None, variables=None):
    """Hold out runs, predict them from the rest, and score the predictions.

    Both schemes double the gap between runs at the held-out point, so the scores
    are pessimistic: the emulator built from all the runs does better than this.
    Returns {"folds": [...], "summary": {...}} where the summary covers interior
    folds only.
    """
    X = np.asarray(X, dtype=float)
    if X.ndim == 1:
        X = X[:, None]
    Y = np.asarray(Y, dtype=np.float32)
    results = []
    folds = _folds(X, variables)
    for i, (label, held, edge) in enumerate(folds):
        if progress is not None:
            progress(i, len(folds))
        if edge:
            continue
        keep = np.setdiff1d(np.arange(X.shape[0]), held)
        try:
            model = fit(method, X[keep], Y[keep], wet)
        except EmulatorError as exc:
            results.append({"label": label, "error": str(exc)})
            continue
        scores = []
        for k in held:
            pred, _ = model.predict(X[k], allow_extrapolation=True)
            scores.append(metrics(pred, Y[k], wet))
        results.append({
            "label": label,
            "runs": len(held),
            "rmse": float(np.sqrt(np.mean([s["rmse"] ** 2 for s in scores]))),
            "bias": float(np.mean([s["bias"] for s in scores])),
            "csi": float(np.mean([s["csi"] for s in scores])),
        })
    scored = [r for r in results if "rmse" in r]
    summary = {"folds": len(scored)}
    if scored:
        worst = max(scored, key=lambda r: r["rmse"])
        summary.update({
            "rmse": float(np.mean([r["rmse"] for r in scored])),
            "bias": float(np.mean([r["bias"] for r in scored])),
            "csi": float(np.mean([r["csi"] for r in scored])),
            "worst": worst["label"],
            "worst_rmse": worst["rmse"],
            "worst_csi": float(min(r["csi"] for r in scored)),
        })
    else:
        summary["note"] = ("Needs at least 3 values of a variable: the lowest and "
                           "highest runs cannot be held out without extrapolating.")
    return {"folds": results, "summary": summary}


# -- the manifest ----------------------------------------------------------------
def save_manifest(path, manifest):
    with open(path, "w") as fh:
        json.dump(manifest, fh, indent=1, sort_keys=False)
    return path


def load_manifest(path):
    with open(path) as fh:
        manifest = json.load(fh)
    if manifest.get("format") != FORMAT:
        raise EmulatorError("%s is not an emulator this version of the plugin can "
                            "read (format %r)." % (path, manifest.get("format")))
    return manifest


def design_matrix(manifest, runs=None):
    """The training design (N, d) of the given runs, in the manifest's variable order."""
    runs = manifest["runs"] if runs is None else runs
    return np.array([[run[v] for v in manifest["variables"]] for run in runs], dtype=float)


def completed_runs(manifest):
    """Runs with a band in the training stack, in band order."""
    done = [r for r in manifest["runs"] if r.get("status") == "completed" and r.get("band")]
    return sorted(done, key=lambda r: r["band"])


def describe(manifest):
    """One line summarising an emulator, for logs and the panel."""
    runs = manifest.get("runs", [])
    done = [r for r in runs if r.get("status") == "completed"]
    parts = []
    for v in manifest["variables"]:
        vals = [r[v] for r in done]
        if vals:
            parts.append("%s %g to %g %s" % (NAMES[v].lower(), min(vals), max(vals),
                                             UNITS[v]))
    count = ("%d run(s)" % len(done) if len(done) == len(runs)
             else "%d of %d run(s) completed" % (len(done), len(runs)))
    text = "%s: %s" % (count, ", ".join(parts) or "none yet")
    active = manifest.get("active")
    if not manifest.get("stack"):
        text += "; not fitted yet (train again to carry on)"
    elif active in LABELS:
        text += "; method: %s" % LABELS[active]
    return text
