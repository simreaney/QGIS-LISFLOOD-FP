"""Headless tests for downloading rainfall from Open-Meteo. Standard library only."""
import os, sys, tempfile
from urllib.parse import parse_qs, urlparse
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import bc as BC
from core import openmeteo as OM

START = OM.parse_start("2026-11-27 12:00")


def check(condition, message="check failed"):
    if not condition:
        raise AssertionError(message)


def test_sample_points_cover_the_area():
    pts = OM.sample_points(-2.0, 52.6, -1.99, 52.61)
    check(pts == [(52.605, -1.995)], "a small area gets one point in its middle: %r" % pts)
    pts = OM.sample_points(-2.0, 52.5, -1.8, 52.6)
    check(len(pts) == 8, "a 0.2 x 0.1 degree box at 0.05 degrees is 4 x 2: %r" % pts)
    check(all(52.5 < p[0] < 52.6 and -2.0 < p[1] < -1.8 for p in pts))
    check(len(OM.sample_points(-10, 40, 10, 60)) <= OM.MAX_POINTS, "capped for wide areas")
    try:
        OM.sample_points(0, 0, 0, 1)
        raise AssertionError("an area with no width must be refused")
    except OM.OpenMeteoError:
        pass


def test_request_uses_the_forecast_or_the_archive():
    now = START + 3600
    url = OM.request_url([(52.6, -2.0), (52.7, -1.9)], "gem_global", START, 48, now=now)
    q = parse_qs(urlparse(url).query)
    check(url.startswith(OM.FORECAST_URL), url)
    check(q["models"] == ["gem_global"] and q["hourly"] == ["precipitation"], q)
    check(q["latitude"] == ["52.60000,52.70000"] and q["longitude"] == ["-2.00000,-1.90000"], q)
    # hours ending 13:00 on the 27th to 12:00 on the 29th
    check(q["start_date"] == ["2026-11-27"] and q["end_date"] == ["2026-11-29"], q)
    old = OM.parse_start("2024-01-02 00:00")
    url = OM.request_url([(52.6, -2.0)], "gem_global", old, 24, now=now)
    q = parse_qs(urlparse(url).query)
    check(url.startswith(OM.ARCHIVE_URL), "an old event comes from the archive: %s" % url)
    check(q["start_date"] == ["2024-01-02"] and q["end_date"] == ["2024-01-03"], q)
    for bad in (lambda: OM.request_url([(0, 0)], "ecmwf", START, 4, now=now),
                lambda: OM.request_url([(0, 0)], "gem_global", START + 30 * 86400, 4, now=now)):
        try:
            bad()
            raise AssertionError("must be refused")
        except OM.OpenMeteoError:
            pass


def _cell(lat, lon, values, start=START):
    times = [start + (k + 1) * 3600 for k in range(len(values))]
    return {"latitude": lat, "longitude": lon,
            "hourly": {"time": times, "precipitation": values}}


def test_area_mean_weights_cells_by_their_points():
    # three sample points fell in cell A, one in cell B
    a = [1.0, 2.0, 0.0, None]
    b = [5.0, 2.0, 4.0, None]
    body = [_cell(52.65, -1.95, a)] * 3 + [_cell(52.8, -1.95, b)]
    values, cells, notes = OM.area_mean(body, START, 4)
    check(cells == 2, cells)
    check(values == [2.0, 2.0, 1.0], "weighted 3:1, then the forecast ends: %r" % values)
    check(notes and "ends after 3 of the 4 hours" in notes[0], notes)
    one, cells, _ = OM.area_mean(_cell(52.65, -1.95, [0.5, 0.5]), START, 2)
    check(one == [0.5, 0.5] and cells == 1, "a single point answers with one object")
    try:
        OM.area_mean({"error": True, "reason": "Latitude must be in range"}, START, 2)
        raise AssertionError("an error must be raised")
    except OM.OpenMeteoError as exc:
        check("Latitude must be in range" in str(exc), str(exc))
    try:
        OM.area_mean(_cell(0, 0, [None, None]), START, 2)
        raise AssertionError("no data at all must be refused")
    except OM.OpenMeteoError:
        pass


def _integral(times, rates, end):
    """mm over [0, end] of the series as the model reads it: linear between rows."""
    total = 0.0
    for i in range(1, len(times)):
        t0, t1 = times[i - 1], min(times[i], end)
        if t1 > t0:
            total += 0.5 * (rates[i - 1] + rates[i]) * (t1 - t0) / 3600.0
    return total


def test_stepped_series_reproduces_the_hourly_totals():
    values = [0.0, 0.0, 2.0, 2.0, 2.0, 0.5, 0.0]
    times, rates = OM.stepped_series(values)
    check(times == [0, 7199, 7200, 17999, 18000, 21599, 21600, 25199, 25200],
          "runs of equal hours are one step: %r" % times)
    check(rates == [0, 0, 2, 2, 0.5, 0.5, 0, 0, 0], rates)
    check(all(b > a for a, b in zip(times, times[1:])), "times must increase")
    check(abs(_integral(times, rates, 25200) - sum(values)) < 0.002, "the volume is kept")
    times, rates = OM.stepped_series([3.0])
    check(times == [0, 3599, 3600] and rates == [3, 3, 0], "the rain stops with the data")
    check(OM.summary(values) == (6.5, 2.0, 3), OM.summary(values))


def test_long_series_survive_the_model_file():
    # 16 days of alternating hours: times past 1e6 s must not round into each other
    values = [float(k % 2) for k in range(384)]
    times, rates = OM.stepped_series(values)
    folder = tempfile.mkdtemp()
    BC.write_timeseries(os.path.join(folder, "rain.txt"), BC.Series("rain", "seconds",
                                                                     times, rates))
    back = BC.read_timeseries(os.path.join(folder, "rain.txt"))
    check(back.times == times, "times written exactly")
    check(not any(b <= a for a, b in zip(back.times, back.times[1:])))


def test_rain_csv_round_trip():
    folder = tempfile.mkdtemp()
    path = BC.write_rain_csv(os.path.join(folder, "rain.csv"), [0, 3599, 3600], [1.5, 1.5, 0],
                             comments=["from a test"])
    s = BC.read_rain_file(path)
    check(s.units == "seconds" and s.times == [0, 3599, 3600] and s.values == [1.5, 1.5, 0], s)
    # a model rainfall file is read too
    BC.write_timeseries(os.path.join(folder, "rain.txt"),
                        BC.Series("rain", "hours", [0, 2], [4, 4]))
    s = BC.read_rain_file(os.path.join(folder, "rain.txt"))
    check(s.units == "hours" and s.values == [4, 4], s)


def test_parse_start():
    check(OM.iso_hour(START) == "2026-11-27 12:00 UTC")
    check(OM.parse_start("2026-11-27T12:40Z") == START, "rounded down to the hour")
    check(OM.parse_start("2026-11-27") == START - 12 * 3600)
    try:
        OM.parse_start("yesterday")
        raise AssertionError("must be refused")
    except OM.OpenMeteoError:
        pass
