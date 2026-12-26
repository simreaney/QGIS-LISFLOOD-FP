"""
A made-up flood in LISFLOOD-FP's own file layout, for testing the flow animation.

    python3 test/flow_example.py <deck folder> [columns] [rows]

The flood is computed here, by the inertial scheme of Bates et al. (2010) that
LISFLOOD-FP's acceleration solver uses, so depths, discharges and velocities are
consistent with one another and no LISFLOOD-FP executable is needed. It is a test
fixture, not a substitute for the model.

Rows run north to south, so a positive `.Vy` or `.Qy` is towards the south, as in the
model.
"""

import os
import sys

import numpy as np

G = 9.81
NODATA = -9999.0


def write_grid(path, values, xll, yll, cellsize, decimals=3):
    values = np.asarray(values)
    with open(path, "w", newline="\n") as fh:
        fh.write("ncols         %d\nnrows         %d\nxllcorner     %.6f\nyllcorner     %.6f\n"
                 "cellsize      %.6f\nNODATA_value  %g\n"
                 % (values.shape[1], values.shape[0], xll, yll, cellsize, NODATA))
        np.savetxt(fh, values, fmt="%%.%df" % decimals, delimiter="\t")
    return path


def _noise(rows, cols, waves, rng):
    """Smooth random relief: a few octaves of interpolated random values."""
    yy, xx = np.mgrid[0:rows, 0:cols].astype(float)
    out = np.zeros((rows, cols))
    for wave, height in waves:
        gy, gx = int(rows / wave) + 3, int(cols / wave) + 3
        grid = rng.normal(size=(gy, gx))
        fy, fx = yy / wave, xx / wave
        iy, ix = fy.astype(int), fx.astype(int)
        ty, tx = fy - iy, fx - ix
        ty, tx = ty * ty * (3 - 2 * ty), tx * tx * (3 - 2 * tx)
        out += height * ((1 - ty) * ((1 - tx) * grid[iy, ix] + tx * grid[iy, ix + 1])
                         + ty * ((1 - tx) * grid[iy + 1, ix] + tx * grid[iy + 1, ix + 1]))
    return out


def valley(rows, cols, cellsize, seed=4):
    """A meandering river falling to the east through a floodplain between hills.

    Returns (bed, row of the river in each column).
    """
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:rows, 0:cols].astype(float)
    x = xx[0] / cols
    centre = rows * (0.5 + 0.13 * np.sin(2 * np.pi * 1.6 * x + 0.4)
                     + 0.05 * np.sin(2 * np.pi * 4.3 * x))
    # distance in cells from every cell to the river line
    away = np.sqrt(np.min([(yy - centre[k]) ** 2 + (xx - k) ** 2 for k in range(cols)], axis=0))
    half = rows * 0.17 * (1 + 0.35 * np.sin(2 * np.pi * 2.2 * x + 1.0))
    bed = 40.0 - xx * cellsize * 0.0022
    bed += 0.35 * (away / half)                               # floodplain, just off flat
    wave = max(rows, cols)
    rise = np.clip((away - half) / (0.33 * rows), 0, 1.3)
    rise = rise * rise * (3 - 2 * np.minimum(rise, 1.0))
    relief = _noise(rows, cols, [(wave / 5.0, 0.30), (wave / 11.0, 0.16), (wave / 26.0, 0.07),
                                 (wave / 60.0, 0.03)], rng)
    bed += rows * cellsize * 0.05 * rise * np.maximum(1.0 + relief * 1.6, 0.25)
    bed += _noise(rows, cols, [(wave / 25.0, 0.16), (wave / 60.0, 0.05)], rng)
    width = max(rows * 0.012, 1.1)
    bed -= 2.4 * np.exp(-(away / width) ** 2)                 # the channel
    return bed, centre


def simulate(bed, cellsize, inflow, hours, saves, manning=0.035, inflow_rows=None):
    """Yield (time, depth, qx, qy, vx, vy) at each save. `inflow(t)` is in m3/s.

    Water enters at the west edge and leaves freely at the east. qx is (rows, cols+1)
    and qy (rows+1, cols), in m2/s on the cell faces.
    """
    rows, cols = bed.shape
    h = np.zeros_like(bed)
    qx = np.zeros((rows, cols + 1))
    qy = np.zeros((rows + 1, cols))
    if inflow_rows is None:
        lowest = int(np.argmin(bed[:, 0]))
        inflow_rows = np.arange(max(lowest - 1, 0), min(lowest + 2, rows))
    end, t, dt_max = hours * 3600.0, 0.0, 10.0
    marks = np.linspace(0.0, end, saves)
    out_slope = 0.002

    def faces():
        eta = bed + h
        hx = np.maximum(eta[:, 1:], eta[:, :-1]) - np.maximum(bed[:, 1:], bed[:, :-1])
        hy = np.maximum(eta[1:], eta[:-1]) - np.maximum(bed[1:], bed[:-1])
        return eta, hx, hy

    def velocities():
        _eta, hx, hy = faces()
        vx, vy = np.zeros_like(qx), np.zeros_like(qy)
        vx[:, 1:-1] = np.where(hx > 1e-3, qx[:, 1:-1] / np.maximum(hx, 1e-3), 0.0)
        vy[1:-1] = np.where(hy > 1e-3, qy[1:-1] / np.maximum(hy, 1e-3), 0.0)
        vx[:, 0] = np.where(h[:, 0] > 1e-3, qx[:, 0] / np.maximum(h[:, 0], 1e-3), 0.0)
        vx[:, -1] = np.where(h[:, -1] > 1e-3, qx[:, -1] / np.maximum(h[:, -1], 1e-3), 0.0)
        return vx, vy

    for mark in marks:
        while t < mark - 1e-9:
            dt = min(0.6 * cellsize / np.sqrt(G * max(h.max(), 0.02)), dt_max, mark - t)
            eta, hx, hy = faces()
            wx, wy = hx > 1e-3, hy > 1e-3
            hx, hy = np.maximum(hx, 1e-3), np.maximum(hy, 1e-3)
            sx, sy = (eta[:, 1:] - eta[:, :-1]) / cellsize, (eta[1:] - eta[:-1]) / cellsize
            ix, iy = qx[:, 1:-1], qy[1:-1]
            qx[:, 1:-1] = np.where(wx, (ix - G * hx * dt * sx) /
                                   (1 + G * dt * manning ** 2 * np.abs(ix) / hx ** (7 / 3.)), 0)
            qy[1:-1] = np.where(wy, (iy - G * hy * dt * sy) /
                                (1 + G * dt * manning ** 2 * np.abs(iy) / hy ** (7 / 3.)), 0)
            qx[:, 0] = 0.0
            qx[inflow_rows, 0] = inflow(t) / (len(inflow_rows) * cellsize)
            qx[:, -1] = np.where(h[:, -1] > 1e-3,
                                 h[:, -1] ** (5 / 3.) * np.sqrt(out_slope) / manning, 0.0)
            # never take more out of a cell than it holds
            out = dt / cellsize * (np.maximum(qx[:, 1:], 0) - np.minimum(qx[:, :-1], 0)
                                   + np.maximum(qy[1:], 0) - np.minimum(qy[:-1], 0))
            keep = np.where(out > h, h / np.maximum(out, 1e-12), 1.0)
            west = np.concatenate([np.ones((rows, 1)), keep], axis=1)
            east = np.concatenate([keep, np.ones((rows, 1))], axis=1)
            north = np.concatenate([np.ones((1, cols)), keep], axis=0)
            south = np.concatenate([keep, np.ones((1, cols))], axis=0)
            qx *= np.where(qx > 0, west, east)
            qy *= np.where(qy > 0, north, south)
            h += dt / cellsize * (qx[:, :-1] - qx[:, 1:] + qy[:-1] - qy[1:])
            np.maximum(h, 0.0, out=h)
            t += dt
        vx, vy = velocities()
        yield mark, h.copy(), qx * cellsize, qy * cellsize, vx, vy


def write_deck(folder, rows=60, cols=90, cellsize=20.0, hours=2.0, saves=9, peak=None,
               velocity=True, discharge=True, elevation=False, xll=400000.0, yll=300000.0):
    """Write a deck with finished results. Returns the results folder."""
    results = os.path.join(folder, "results")
    os.makedirs(results, exist_ok=True)
    bed, _centre = valley(rows, cols, cellsize)
    bed = np.round(bed, 3)
    write_grid(os.path.join(folder, "dem.asc"), bed, xll, yll, cellsize)
    peak = peak or rows * cellsize * 0.11
    end = hours * 3600.0

    def inflow(t):
        return peak * (0.12 + 0.88 * np.interp(t / end, [0, 0.1, 0.38, 0.8, 1], [0, 0.1, 1, 0.12, 0.05]))

    top = np.zeros_like(bed)
    half = cellsize / 2.0
    for n, (_t, h, qx, qy, vx, vy) in enumerate(
            simulate(bed, cellsize, inflow, hours, saves)):
        stem = os.path.join(results, "res-%04d" % n)
        write_grid(stem + ".wd", h, xll, yll, cellsize)
        if elevation:
            write_grid(stem + ".elev", np.where(h > 0, bed + h, NODATA), xll, yll, cellsize)
        if velocity:
            write_grid(stem + ".Vx", vx, xll - half, yll, cellsize)
            write_grid(stem + ".Vy", vy, xll, yll - half, cellsize)
        if discharge:
            write_grid(stem + ".Qx", qx, xll - half, yll, cellsize)
            write_grid(stem + ".Qy", qy, xll, yll - half, cellsize)
        np.maximum(top, h, out=top)
    write_grid(os.path.join(results, "res.max"), top, xll, yll, cellsize)
    with open(os.path.join(folder, "model.par"), "w", newline="\n") as fh:
        fh.write("DEMfile dem.asc\nresroot res\ndirroot results\nsim_time %g\nsaveint %g\n"
                 "fpfric 0.035\nacceleration\n%s%s"
                 % (end, end / (saves - 1), "voutput\n" if velocity else "",
                    "qoutput\n" if discharge else ""))
    return results


if __name__ == "__main__":
    target = sys.argv[1]
    n_cols = int(sys.argv[2]) if len(sys.argv) > 2 else 320
    n_rows = int(sys.argv[3]) if len(sys.argv) > 3 else 220
    print(write_deck(target, n_rows, n_cols, 10.0, hours=5.0, saves=41, peak=260.0))
