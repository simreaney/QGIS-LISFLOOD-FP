"""
A surface-water flood forecast web page, built from a rainfall emulator.

QGIS-free; numpy only. The GDAL half (reprojecting to the web map and reading the
emulator) is in gis/forecast_page.py; the page itself is web/forecast.html with its
arithmetic in web/forecast-core.js.

The page follows ManyFEWS: nothing runs on a server. When someone opens it, their
browser fetches an ensemble rainfall forecast from Open-Meteo (which allows
cross-origin requests and needs no key), reduces each member to its heaviest spell
of rain, and maps the flooding that spell would cause from depth maps the emulator
predicted in advance. The export is two files, `index.html` and `flood-data.js`, which
work opened straight from disk or put on any static host such as GitHub Pages.

**How forecast rain is matched to the emulator.** The emulator's rainfall value is the
peak of the training storm: a constant rate for the whole run when the Model tab had no
rainfall profile, otherwise the peak of the profile. The page reduces the forecast to
the same kind of number. For each member it takes the heaviest mean rate over a
window as long as the training storm (whole hours, as the forecast is hourly). The
emulator's values are divided by the profile's peak-to-mean ratio (1 for a constant
rate), so the page can work in mean rates throughout. Rain before and after that
window is ignored, as it was in training.

**What is stored.** Depth maps at a ladder of rainfall rates ('levels'): the
training rates, 0, and midpoints that fill the widest gaps. The browser
interpolates linearly between them. Depths are made non-decreasing up the
ladder, so a cell's flooding is fixed by the rate at which it first floods (its
onset). That makes the percentile maps and the chance of flooding exact rather than
approximate. Each depth is one byte on a square-root scale: 0 to `dmax` metres in
255 steps, which are a few millimetres apart near the flood depth and coarser
deep down. Only cells that reach the flood depth at some level are kept.
"""

import base64
import gzip
import html
import json
import math
import os

import numpy as np

FORMAT = 1
PAGE = "index.html"
DATA = "flood-data.js"
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
TEMPLATE = "forecast.html"
CORE_JS = "forecast-core.js"
CORE_MARKER = "/*FORECAST_CORE*/"

DEFAULT_LEVELS = 16
DEFAULT_DEPTH = 0.10        # m; shallower water is not shown as flooding
DEFAULT_ALERT_HA = 1.0      # flooding is flagged when more than this floods
MAX_PIXELS = 2000000        # web-map pixels; larger grids are sampled more coarsely

#: Open-Meteo models the page offers, as (id, label). "best_match" is the single
#: highest-resolution forecast from the forecast API; the rest are ensembles. Member
#: counts and horizons as served in November 2026.
MODELS = (
    ("ecmwf_ifs025", "ECMWF ensemble (51 members, 15 days, global)"),
    ("icon_seamless", "DWD ICON ensemble (40 members, 7 days, 13 km over Europe)"),
    ("icon_d2", "DWD ICON-D2 ensemble (20 members, 2 days, 2 km, central Europe)"),
    ("ukmo_uk_ensemble_2km", "Met Office MOGREPS-UK (3 members, 5 days, 2 km, UK)"),
    ("ukmo_global_ensemble_20km", "Met Office global ensemble (18 members, 10 days)"),
    ("gfs_seamless", "NOAA GFS ensemble (31 members, 16 days, global)"),
    ("gem_global", "ECCC GEM ensemble (21 members, 16 days, global)"),
    ("best_match", "Best single forecast (no ensemble)"),
)
MODEL_IDS = tuple(m for m, _ in MODELS)

#: chance of flooding, as (lowest chance, colour): one hue, light to dark
CHANCE_CLASSES = ((0.1, "#fdd0a2"), (0.3, "#fdae6b"), (0.5, "#fd8d3c"),
                  (0.7, "#e6550d"), (0.9, "#a63603"))


class ForecastError(Exception):
    pass


# -- matching rainfall -----------------------------------------------------------
def storm_profile(times_s, values, sim_time):
    """Duration and shape of a training storm, from its rainfall series.

    `times_s` in seconds, `values` in mm/hr. The model interpolates linearly between
    rows and holds the last value to the end of the run. Returns a dict:

      hours         time from the first to the last rain, in hours
      window_hours  the same in whole hours, at least 1: the forecast is hourly
      peak_to_mean  peak rate over the mean rate across that time (1 if constant)
    """
    sim_time = float(sim_time)
    if sim_time <= 0:
        raise ForecastError("The training runs have no simulation time.")
    t = np.linspace(0.0, sim_time, 4001)
    rate = np.interp(t, np.asarray(times_s, float), np.asarray(values, float))
    peak = float(rate.max()) if rate.size else 0.0
    if peak <= 0:
        raise ForecastError("The training storm has no rain in it.")
    wet = np.flatnonzero(rate > peak * 1e-9)
    first, last = int(wet[0]), int(wet[-1])
    span = float(t[last] - t[first])
    if span <= 0:                        # a single spike: one sample wide
        span = float(t[1] - t[0])
        mean = peak
    else:
        seg = rate[first:last + 1]
        # trapezoid rule; np.trapz was renamed in numpy 2
        mean = float(((seg[1:] + seg[:-1]) * np.diff(t[first:last + 1])).sum() / 2.0 / span)
    hours = span / 3600.0
    return {"hours": hours, "window_hours": max(1, int(round(hours))),
            "peak_to_mean": peak / mean if mean > 0 else 1.0}


def page_levels(trained, n=DEFAULT_LEVELS):
    """The rainfall rates the page stores maps at, ascending.

    Every training rate, plus 0, plus midpoints that split the widest gaps between
    training rates until there are `n`. The gap below the lowest training rate is not
    split: with no run there, depth is taken to fall linearly to nothing at 0.
    """
    trained = sorted(set(float(v) for v in trained))
    if not trained or trained[-1] <= 0:
        raise ForecastError("The emulator has no training run with rain.")
    values = sorted(set([0.0] + trained))
    low = trained[0]
    while len(values) < n:
        gaps = [(values[i + 1] - values[i], i) for i in range(len(values) - 1)
                if values[i] >= low]
        if not gaps:
            break
        width, i = max(gaps)
        if width <= 1e-9 * max(values[-1], 1.0):
            break
        values.insert(i + 1, 0.5 * (values[i] + values[i + 1]))
    return values


def depth_classes(classes, threshold):
    """The plugin's depth classes, starting at the page's flood depth.

    `classes` is gis.loader.DEPTH_CLASSES: (lower bound in m, colour) pairs. The class
    containing `threshold` is cut to start there.
    """
    threshold = float(threshold)
    below = [c for v, c in classes if v <= threshold]
    out = [[threshold, below[-1] if below else classes[0][1]]]
    out += [[float(v), c] for v, c in classes if v > threshold]
    return out


# -- packing --------------------------------------------------------------------
def make_monotone(levels):
    """Make each column non-decreasing down the rows, in place. Returns the count of
    cells that had to change (a method that let depth fall as rain rose)."""
    before = levels.copy()
    np.maximum.accumulate(levels, axis=0, out=levels)
    return int(np.any(levels != before, axis=0).sum())


def encode(levels, dmax):
    """Depths in metres to bytes on a square-root scale: code = 255 * sqrt(d / dmax)."""
    scaled = np.clip(np.asarray(levels, float), 0.0, dmax) / float(dmax)
    return np.rint(np.sqrt(scaled) * 255.0).astype(np.uint8)


def decode(codes, dmax):
    return (np.asarray(codes, float) / 255.0) ** 2 * float(dmax)


def pack(positions, codes):
    """Positions (uint32) then the levels, level by level, gzipped, as base64 text."""
    positions = np.ascontiguousarray(positions, dtype="<u4")
    codes = np.ascontiguousarray(codes, dtype=np.uint8)
    if codes.ndim != 2 or codes.shape[1] != positions.size:
        raise ForecastError("Expected one code per kept pixel at every level.")
    payload = positions.tobytes() + codes.tobytes()
    return base64.b64encode(gzip.compress(payload, 9, mtime=0)).decode("ascii")


def unpack(blob, n, k):
    """Inverse of pack, for tests."""
    raw = gzip.decompress(base64.b64decode(blob))
    positions = np.frombuffer(raw[:4 * n], dtype="<u4")
    codes = np.frombuffer(raw[4 * n:], dtype=np.uint8).reshape(k, n)
    return positions, codes


# -- the files -------------------------------------------------------------------
def mercator_to_lonlat(x, y):
    r = 6378137.0
    lon = math.degrees(x / r)
    lat = math.degrees(2.0 * math.atan(math.exp(y / r)) - math.pi / 2.0)
    return lon, lat


def render_page(title, description, web_dir=WEB_DIR):
    """index.html: the template with its title filled in and the core script inlined."""
    with open(os.path.join(web_dir, TEMPLATE), encoding="utf-8") as fh:
        page = fh.read()
    with open(os.path.join(web_dir, CORE_JS), encoding="utf-8") as fh:
        core = fh.read()
    if "</script" in core.lower():
        raise ForecastError("%s cannot be inlined: it contains '</script'." % CORE_JS)
    if CORE_MARKER not in page:
        raise ForecastError("%s has no %s marker." % (TEMPLATE, CORE_MARKER))
    page = page.replace(CORE_MARKER, core)
    page = page.replace("{{TITLE}}", html.escape(title))
    return page.replace("{{DESCRIPTION}}", html.escape(description))


def data_script(meta, blob):
    """flood-data.js. A script rather than a fetched file, because browsers refuse to
    fetch files from a page opened from disk but will run its scripts."""
    body = json.dumps({"meta": meta, "data": blob}, separators=(",", ":"), allow_nan=False)
    return ("// Flood maps for %s. Written by the LISFLOOD-FP plugin for QGIS; "
            "read by index.html.\nwindow.FLOOD_DATA = %s;\n"
            % (meta.get("title", "the forecast page").replace("\n", " "), body))


def write_page(folder, meta, blob, description):
    if not os.path.isdir(folder):
        os.makedirs(folder)
    page = os.path.join(folder, PAGE)
    with open(page, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_page(meta["title"], description))
    with open(os.path.join(folder, DATA), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(data_script(meta, blob))
    return page
