"""
Past rainfall from ERA5 and ERA5-Land, as a uniform series LISFLOOD-FP reads.

QGIS-free; standard library only. The download itself is in gis/rainfall.py.

ERA5 is ECMWF's global reanalysis: a weather model run over the past, held to the
observations. ERA5-Land is its land surface re-run on a finer grid. Two services are
used, because no one service offers both:

- **ERA5-Land**, 0.1 degree (9 km), from 1950, from the Copernicus Climate Data Store.
  It needs the user's own free key. Each grid cell's series is one small job: submit,
  wait, fetch a zipped CSV. Its rain is already split into hours ("de-accumulated"),
  unlike that of the full ERA5-Land archive, which holds running totals.
- **ERA5**, 0.25 degree (about 25 km), from 1940, from Open-Meteo's archive, with no key.
  Open-Meteo has no ERA5-Land rainfall, and answers a request for it with nulls.

Both run to about five days ago. Neither is a forecast.

**One series for the area.** The model's `rainfall` input is uniform: one rate for the
whole domain. The area is covered with a lattice of sample points, each mapped to the
grid cell it falls in. Each cell is weighted by the share of points in it, which
approximates the share of the area it covers. Spatially varying rain needs the
model's NetCDF `dynamicrainfile` and a NetCDF build of LISFLOOD-FP.

**Hours as steps.** Both services report each hour's total at the end of the hour. The
model interpolates linearly between the rows of a rainfall file and holds the last
value for ever. So each hour is written as a step (its rate at the start of the hour
and again one second before the end), runs of equal hours are merged, and the
series closes with 0 so the rain stops when the data do.
"""

import calendar
import csv
import io
import json
import math
import time
import zipfile
from urllib.parse import urlencode

OPEN_METEO_URL = "https://archive-api.open-meteo.com/v1/archive"
CDS_URL = "https://cds.climate.copernicus.eu/api/retrieve/v1"
CDS_DATASET = "reanalysis-era5-land-timeseries"
CDS_KEY_PAGE = "https://cds.climate.copernicus.eu/profile"
CDS_LICENCE_PAGE = ("https://cds.climate.copernicus.eu/datasets/%s?tab=download"
                    "#manage-licences" % CDS_DATASET)

#: reanalyses, as (id, label); the first is the default
SOURCES = (
    ("era5_land", "ERA5-Land, 9 km (Copernicus, free key needed)"),
    ("era5", "ERA5, 25 km (Open-Meteo, no key)"),
)
SOURCE_IDS = tuple(s for s, _ in SOURCES)
LABELS = {"era5_land": "ERA5-Land (9 km)", "era5": "ERA5 (25 km)"}
CREDITS = {
    "era5_land": "Generated using Copernicus Climate Change Service information (ERA5-Land)",
    "era5": "ERA5 from the Copernicus Climate Change Service, via Open-Meteo.com (CC BY 4.0)",
}
FIRST_DAY = {"era5_land": "1950-01-02", "era5": "1940-01-01"}
NEEDS_KEY = ("era5_land",)

DELAY_DAYS = 5              # whole days both reanalyses leave out before today
SPACING = 0.05              # degrees between sample points: half an ERA5-Land cell
MAX_POINTS = 100            # sample points per request
LAND_GRID = 0.1             # degrees between ERA5-Land grid points
MAX_LAND_CELLS = 16         # Copernicus jobs for one download
STEP_END = 3599.0           # an hour's rate is held to one second before the next


class RainfallError(Exception):
    pass


def hour_floor(seconds):
    """The start of the UTC hour containing `seconds` (since 1970)."""
    return int(seconds // 3600) * 3600


def iso_hour(seconds):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(seconds))


def _iso_day(seconds):
    return time.strftime("%Y-%m-%d", time.gmtime(seconds))


def latest(now=None):
    """The last hour both reanalyses can be expected to have (seconds since 1970)."""
    now = time.time() if now is None else now
    # 23:00 on the last full day: the hour ending at midnight belongs to the next one
    return int(now // 86400) * 86400 - DELAY_DAYS * 86400 - 3600


# -- where to ask ----------------------------------------------------------------
def sample_points(west, south, east, north, spacing=SPACING, max_points=MAX_POINTS):
    """Points on a regular lattice over a longitude/latitude box, as (lat, lon).

    The lattice is the centres of nx by ny equal tiles, so a small area still gets one
    point in its middle. Wide areas get a coarser lattice, at most `max_points` points.
    """
    width, height = float(east) - float(west), float(north) - float(south)
    if not (width > 0 and height > 0):
        raise RainfallError("The area has no extent.")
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


def land_cells(west, south, east, north, max_cells=MAX_LAND_CELLS):
    """ERA5-Land grid points over a box, as {(lat, lon): weight}.

    Each sample point belongs to its nearest grid point. Every cell is a job at
    Copernicus, so a wide area is sampled more coarsely, at most `max_cells` cells.
    """
    limit = MAX_POINTS
    while True:
        cells = {}
        for lat, lon in sample_points(west, south, east, north, max_points=limit):
            key = (round(round(lat / LAND_GRID) * LAND_GRID, 1) + 0.0,
                   round(round(lon / LAND_GRID) * LAND_GRID, 1) + 0.0)
            cells[key] = cells.get(key, 0) + 1
        if len(cells) <= max_cells:
            return cells
        limit = int(limit * 0.8)


def check_period(source, start, hours, now=None):
    """The last second to ask for, or an explanation of why there is nothing to ask."""
    if source not in SOURCE_IDS:
        raise RainfallError("Unknown rainfall source %r." % source)
    if hours < 1:
        raise RainfallError("Ask for at least one hour of rain.")
    last = latest(now)
    if start >= last:
        raise RainfallError(
            "%s is a record of the past and runs about %d days behind, so it has no "
            "rain yet from %s. Choose a start before %s."
            % (LABELS[source], DELAY_DAYS, iso_hour(start), iso_hour(last)))
    if start < parse_start(FIRST_DAY[source]):
        raise RainfallError("%s starts on %s." % (LABELS[source], FIRST_DAY[source]))
    return min(start + int(hours) * 3600, last)


# -- ERA5 from Open-Meteo --------------------------------------------------------
def open_meteo_url(points, start, hours, now=None):
    """The Open-Meteo query for `hours` hours of ERA5 rain from `start` (UTC seconds).

    Whole UTC days are asked for and trimmed afterwards. The value at time t is the
    hour ending at t, so the hours wanted end at start + 1 h ... start + hours h.
    """
    end = check_period("era5", start, hours, now)
    return OPEN_METEO_URL + "?" + urlencode([
        ("latitude", ",".join("%.5f" % p[0] for p in points)),
        ("longitude", ",".join("%.5f" % p[1] for p in points)),
        ("hourly", "precipitation"),
        ("models", "era5"),
        ("timeformat", "unixtime"),
        ("timezone", "GMT"),
        ("start_date", _iso_day(start + 3600)),
        ("end_date", _iso_day(end)),
    ])


def open_meteo_cells(body):
    """[(weight, {time: mm})] from a parsed Open-Meteo answer.

    The answer has one object per sample point (a single object for one point), each
    giving the centre of the grid cell it fell in.
    """
    cells = {}
    for item in body if isinstance(body, list) else [body]:
        if not isinstance(item, dict) or item.get("error"):
            raise RainfallError("Open-Meteo refused the request: %s"
                                % (item.get("reason") if isinstance(item, dict) else item))
        hourly = item.get("hourly") or {}
        key = (round(float(item.get("latitude", 0.0)), 4),
               round(float(item.get("longitude", 0.0)), 4))
        if key in cells:
            cells[key][0] += 1
        else:
            cells[key] = [1, dict(zip(hourly.get("time") or [],
                                      hourly.get("precipitation") or []))]
    return [(w, s) for w, s in cells.values()]


# -- ERA5-Land from Copernicus ---------------------------------------------------
def parse_cdsapirc(text):
    """The key in a ~/.cdsapirc file, where Copernicus's own client keeps it, or None."""
    for line in text.splitlines():
        name, _, value = line.partition(":")
        if name.strip() == "key" and value.strip():
            return value.strip().strip("'\"")
    return None


def cds_request(cell, start, hours, now=None):
    """The job for one grid point's hourly rain, as the JSON Copernicus expects."""
    end = check_period("era5_land", start, hours, now)
    return json.dumps({"inputs": {
        "variable": ["total_precipitation"],
        "location": {"latitude": cell[0], "longitude": cell[1]},
        "date": ["%s/%s" % (_iso_day(start + 3600), _iso_day(end))],
        "data_format": "csv",
    }})


def cds_problem(status, body):
    """What to tell the user about an answer Copernicus gave instead of data."""
    body = body if isinstance(body, dict) else {}
    detail = " ".join(str(body[k]) for k in ("title", "detail") if body.get(k))
    if status == 401:
        return ("Copernicus did not accept the key. Copy it again from %s."
                % CDS_KEY_PAGE)
    if status == 403 and "licen" in detail.lower():
        return ("Accept the ERA5-Land licence once, while logged in to Copernicus, then "
                "try again: %s" % CDS_LICENCE_PAGE)
    return "Copernicus refused the request%s: %s" % (
        " (HTTP %s)" % status if status else "", detail or "no reason was given")


def read_cds(content):
    """{time: mm} from the zipped CSV (or plain CSV) Copernicus returns for one cell.

    Rain is in metres in the hour ending at `valid_time`. Sea cells are empty.
    """
    texts = []
    if content[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                texts = [archive.read(n).decode("utf-8") for n in archive.namelist()
                         if n.lower().endswith(".csv")]
        except zipfile.BadZipFile:
            pass
    else:
        texts = [content.decode("utf-8", "replace")]
    for text in texts:
        rows = csv.DictReader(io.StringIO(text))
        names = rows.fieldnames or []
        rain = next((n for n in ("tp", "total_precipitation") if n in names), None)
        if rain is None or "valid_time" not in names:
            continue
        series = {}
        for row in rows:
            stamp = row["valid_time"].strip().replace("T", " ")[:19]
            t = calendar.timegm(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
            try:
                value = float(row[rain])
            except ValueError:
                value = float("nan")
            # packing can leave a dry hour a hair below zero
            series[t] = None if math.isnan(value) else round(max(value, 0.0) * 1000.0, 4)
        return series
    raise RainfallError("Copernicus sent a file with no rainfall in it.")


# -- one series for the area -----------------------------------------------------
def area_mean(cells, start, hours):
    """Area-weighted rain in each hour after `start`.

    `cells` is [(weight, {time: mm in the hour ending then})]. Returns (values, cells
    used, notes): `values[k]` is the mm that fell from start + k h to start + (k + 1) h.
    Cells with no data at all, such as sea, are left out of the mean. Hours past the
    end of the record are dropped, with a note.
    """
    used = [(w, s) for w, s in cells if any(v is not None for v in s.values())]
    values = []
    for k in range(int(hours)):
        t = start + (k + 1) * 3600
        total = weight = 0.0
        for w, series in used:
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
        raise RainfallError(
            "There is no rainfall for this place and period. The period may be too "
            "recent, or the area may be sea, which ERA5-Land leaves out.")
    if len(values) < hours:
        notes.append("The record ends after %d of the %d hours asked for, at %s."
                     % (len(values), hours, iso_hour(start + len(values) * 3600)))
    gaps = sum(1 for v in values if v is None)
    if gaps:
        notes.append("%d hour(s) had no data and are taken as dry." % gaps)
        values = [0.0 if v is None else v for v in values]
    return values, len(used), notes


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
    raise RainfallError("%r is not a date and hour such as 2015-12-05 12:00." % text)
