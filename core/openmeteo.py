"""
Rainfall from a weather model, via Open-Meteo, as a uniform series LISFLOOD-FP reads.

QGIS-free; standard library only. The download itself is in gis/rainfall.py.

The default model is GEM Global, the 15 km Global Environmental Multiscale model run
by Environment and Climate Change Canada. Open-Meteo serves it, and the other GEM
configurations, as JSON with no key. Recent and future periods come from its forecast
API. Older periods come from its archive of past forecasts, so an event can be re-run
with the rain that was forecast for it.

**One series for the area.** The model's `rainfall` input is uniform: one rate for the
whole domain. A GEM cell is 15 km across, larger than most flood model domains, so
little is lost. The area is covered with a lattice of sample points, each mapped to
the GEM cell it falls in. Each cell is weighted by the share of points in it, which
approximates the share of the area it covers. Spatially varying rain needs the
model's NetCDF `dynamicrainfile` and a NetCDF build of LISFLOOD-FP.

**Hours as steps.** Open-Meteo reports each hour's total at the end of the hour. The
model interpolates linearly between the rows of a rainfall file and holds the last
value for ever. So each hour is written as a step (its rate at the start of the hour
and again one second before the end), runs of equal hours are merged, and the
series closes with 0 so the rain stops when the data do.
"""

import calendar
import math
import time
from urllib.parse import urlencode

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
RECENT_DAYS = 90            # the forecast API reaches back this far; older is archive

#: GEM configurations on Open-Meteo, as (id, label); the first is the default
MODELS = (
    ("gem_global", "GEM Global 15 km (worldwide, 10 days ahead)"),
    ("gem_seamless", "GEM seamless (the finest GEM available for the place)"),
    ("gem_regional", "GEM Regional 10 km (North America, 3.5 days ahead)"),
    ("gem_hrdps_continental", "HRDPS 2.5 km (Canada, 2 days ahead)"),
)
MODEL_IDS = tuple(m for m, _ in MODELS)
LABELS = dict(MODELS)

SPACING = 0.05              # degrees between sample points: a third of a 15 km cell
MAX_POINTS = 100            # sample points per request
STEP_END = 3599.0           # an hour's rate is held to one second before the next


class OpenMeteoError(Exception):
    pass


def hour_floor(seconds):
    """The start of the UTC hour containing `seconds` (since 1970)."""
    return int(seconds // 3600) * 3600


def iso_hour(seconds):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(seconds))


def sample_points(west, south, east, north, spacing=SPACING, max_points=MAX_POINTS):
    """Points on a regular lattice over a longitude/latitude box, as (lat, lon).

    The lattice is the centres of nx by ny equal tiles, so a small area still gets one
    point in its middle. Wide areas get a coarser lattice, at most `max_points` points.
    """
    width, height = float(east) - float(west), float(north) - float(south)
    if not (width > 0 and height > 0):
        raise OpenMeteoError("The area has no extent.")
    while True:
        # less a hair, so 0.1 / 0.05 (2.0000000000000004 in floating point) is 2
        nx = max(1, int(math.ceil(width / spacing - 1e-9)))
        ny = max(1, int(math.ceil(height / spacing - 1e-9)))
        if nx * ny <= max_points:
            break
        spacing *= 1.25
    dx, dy = width / nx, height / ny
    return [(round(south + (j + 0.5) * dy, 5), round(west + (i + 0.5) * dx, 5))
            for j in range(ny) for i in range(nx)]


def request_url(points, model, start, hours, now=None):
    """The Open-Meteo query for `hours` hours of rain from `start` (UTC seconds, on the hour).

    Whole UTC days are asked for and trimmed afterwards. The value at time t is the
    hour ending at t, so the hours wanted end at start + 1 h ... start + hours h.
    """
    if model not in MODEL_IDS:
        raise OpenMeteoError("Unknown model %r." % model)
    if hours < 1:
        raise OpenMeteoError("Ask for at least one hour of rain.")
    now = time.time() if now is None else now
    end = start + int(hours) * 3600
    if start > now + 16 * 86400:
        raise OpenMeteoError("Forecasts reach at most 16 days ahead; %s is too far."
                             % iso_hour(start))
    base = ARCHIVE_URL if start < now - RECENT_DAYS * 86400 else FORECAST_URL
    params = [
        ("latitude", ",".join("%.5f" % p[0] for p in points)),
        ("longitude", ",".join("%.5f" % p[1] for p in points)),
        ("hourly", "precipitation"),
        ("models", model),
        ("timeformat", "unixtime"),
        ("timezone", "GMT"),
        ("start_date", time.strftime("%Y-%m-%d", time.gmtime(start + 3600))),
        ("end_date", time.strftime("%Y-%m-%d", time.gmtime(end))),
    ]
    return base + "?" + urlencode(params)


def area_mean(body, start, hours):
    """Area-weighted rain in each hour after `start`, from an Open-Meteo response.

    `body` is the parsed JSON: one object per sample point (a single object for one
    point). Returns (values, cells, notes): `values[k]` is the mm that fell from
    start + k h to start + (k + 1) h, `cells` the number of model cells averaged over.
    Hours past the end of the forecast are dropped, with a note.
    """
    items = body if isinstance(body, list) else [body]
    cells = {}
    for item in items:
        if not isinstance(item, dict) or item.get("error"):
            raise OpenMeteoError("Open-Meteo refused the request: %s"
                                 % (item.get("reason") if isinstance(item, dict) else item))
        hourly = item.get("hourly") or {}
        series = dict(zip(hourly.get("time") or [], hourly.get("precipitation") or []))
        key = (round(float(item.get("latitude", 0.0)), 4),
               round(float(item.get("longitude", 0.0)), 4))
        if key in cells:
            cells[key][0] += 1
        else:
            cells[key] = [1, series]

    values = []
    for k in range(int(hours)):
        t = start + (k + 1) * 3600
        total = weight = 0.0
        for w, series in cells.values():
            v = series.get(t)
            if v is None:
                continue
            total += w * float(v)
            weight += w
        values.append(round(total / weight, 4) if weight else None)

    notes = []
    while values and values[-1] is None:
        values.pop()
    if not values:
        raise OpenMeteoError(
            "There is no rainfall for this place and period. The model may not cover "
            "the area, or the period is beyond its forecast or before its archive.")
    if len(values) < hours:
        notes.append("The forecast ends after %d of the %d hours asked for, at %s."
                     % (len(values), hours, iso_hour(start + len(values) * 3600)))
    gaps = sum(1 for v in values if v is None)
    if gaps:
        notes.append("%d hour(s) had no data and are taken as dry." % gaps)
        values = [0.0 if v is None else v for v in values]
    return values, len(cells), notes


def stepped_series(values):
    """Hourly totals (mm) as (times in s, rates in mm/hr) that the model reads exactly.

    Each hour is a step from its start to one second before its end; equal hours in a
    row are one step. A final 0 at the end stops the rain, because the model holds the
    last value of a series to the end of the run.
    """
    times, rates = [], []
    for k, v in enumerate(values):
        start = k * 3600.0
        if rates and v == rates[-1]:
            times[-1] = start + STEP_END
            continue
        times += [start, start + STEP_END]
        rates += [v, v]
    times.append(len(values) * 3600.0)
    rates.append(0.0)
    return times, rates


def summary(values):
    """Total (mm), peak (mm/hr) and the hour the peak ends, counted from the start."""
    if not values:
        return 0.0, 0.0, 0
    peak = max(values)
    return float(sum(values)), float(peak), values.index(peak) + 1


def parse_start(text):
    """'YYYY-MM-DD HH[:MM]' in UTC to seconds since 1970, on the hour."""
    text = text.strip().replace("T", " ").rstrip("Z").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H", "%Y-%m-%d"):
        try:
            return hour_floor(calendar.timegm(time.strptime(text, fmt)))
        except ValueError:
            continue
    raise OpenMeteoError("%r is not a date and hour such as 2026-11-27 12:00." % text)
