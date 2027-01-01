"""Headless tests for downloading ERA5 and ERA5-Land rainfall. Standard library only."""
import io, json, os, sys, tempfile, zipfile
from urllib.parse import parse_qs, urlparse
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import bc as BC
from core import reanalysis as RA

START = RA.parse_start("2026-11-27 12:00")


def check(condition, message="check failed"):
    if not condition:
        raise AssertionError(message)


def test_sample_points_cover_the_area():
    pts = RA.sample_points(-2.0, 52.6, -1.99, 52.61)
    check(pts == [(52.605, -1.995)], "a small area gets one point in its middle: %r" % pts)
    pts = RA.sample_points(-2.0, 52.5, -1.8, 52.6)
    check(len(pts) == 8, "a 0.2 x 0.1 degree box at 0.05 degrees is 4 x 2: %r" % pts)
    check(all(52.5 < p[0] < 52.6 and -2.0 < p[1] < -1.8 for p in pts))
    check(len(RA.sample_points(-10, 40, 10, 60)) <= RA.MAX_POINTS, "capped for wide areas")
    try:
        RA.sample_points(0, 0, 0, 1)
        raise AssertionError("an area with no width must be refused")
    except RA.RainfallError:
        pass


def test_land_cells_are_grid_points_weighted_by_area():
    # 0.1 x 0.1 degrees around the grid point 54.9 N, 2.9 W: all four points are its
    check(RA.land_cells(-2.945, 54.855, -2.855, 54.945) == {(54.9, -2.9): 4})
    # one that straddles two cells is shared between them
    cells = RA.land_cells(-3.0, 54.86, -2.8, 54.94)
    check(sum(cells.values()) == 8 and len(cells) > 1, cells)
    check(len(RA.land_cells(-3.5, 54.0, -1.5, 55.5)) <= RA.MAX_LAND_CELLS,
          "every cell is a job, so a wide area is capped")
    check((0.0, 0.0) in RA.land_cells(-0.01, -0.01, 0.01, 0.01), "no minus zero")


def test_period_must_be_in_the_record():
    now = START
    check(RA.check_period("era5", now - 30 * 86400, 24, now) == now - 29 * 86400)
    check(RA.check_period("era5_land", now - 7 * 86400, 72, now)
          == RA.parse_start("2026-11-21 23:00"), "never asks past the last full day")
    for source, start, hours in (("era5", now, 24), ("era5_land", now - 86400, 24),
                                 ("era5_land", RA.parse_start("1949-06-01"), 24),
                                 ("gem_global", now - 30 * 86400, 24),
                                 ("era5", now - 30 * 86400, 0)):
        try:
            RA.check_period(source, start, hours, now)
        except RA.RainfallError:
            continue
        raise AssertionError("must be refused: %s %s %s" % (source, start, hours))
    RA.check_period("era5", RA.parse_start("1949-06-01"), 24, now)


def test_open_meteo_request():
    old = RA.parse_start("2024-01-02 00:00")
    url = RA.open_meteo_url([(52.6, -2.0), (52.7, -1.9)], old, 24, now=START)
    q = parse_qs(urlparse(url).query)
    check(url.startswith(RA.OPEN_METEO_URL), url)
    check(q["models"] == ["era5"] and q["hourly"] == ["precipitation"], q)
    check(q["latitude"] == ["52.60000,52.70000"] and q["longitude"] == ["-2.00000,-1.90000"], q)
    # hours ending 01:00 on the 2nd to 00:00 on the 3rd
    check(q["start_date"] == ["2024-01-02"] and q["end_date"] == ["2024-01-03"], q)


def _point(lat, lon, values, start=START):
    times = [start + (k + 1) * 3600 for k in range(len(values))]
    return {"latitude": lat, "longitude": lon,
            "hourly": {"time": times, "precipitation": values}}


def test_open_meteo_mean_weights_cells_by_their_points():
    # three sample points fell in cell A, one in cell B
    a = [1.0, 2.0, 0.0, None]
    b = [5.0, 2.0, 4.0, None]
    body = [_point(52.65, -1.95, a)] * 3 + [_point(52.8, -1.95, b)]
    values, cells, notes = RA.area_mean(RA.open_meteo_cells(body), START, 4)
    check(cells == 2, cells)
    check(values == [2.0, 2.0, 1.0], "weighted 3:1, then the record ends: %r" % values)
    check(notes and "ends after 3 of the 4 hours" in notes[0], notes)
    one, cells, _ = RA.area_mean(
        RA.open_meteo_cells(_point(52.65, -1.95, [0.5, 0.5])), START, 2)
    check(one == [0.5, 0.5] and cells == 1, "a single point answers with one object")
    for bad in (lambda: RA.open_meteo_cells({"error": True, "reason": "Latitude"}),
                lambda: RA.area_mean(RA.open_meteo_cells(_point(0, 0, [None, None])), START, 2)):
        try:
            bad()
        except RA.RainfallError:
            continue
        raise AssertionError("an error, or no data at all, must be refused")


def test_copernicus_request_and_answer():
    old = RA.parse_start("2015-12-05 00:00")
    inputs = json.loads(RA.cds_request((54.9, -2.9), old, 24, now=START))["inputs"]
    check(inputs == {"variable": ["total_precipitation"],
                     "location": {"latitude": 54.9, "longitude": -2.9},
                     "date": ["2015-12-05/2015-12-06"], "data_format": "csv"}, inputs)
    text = ("valid_time,tp,latitude,longitude\n2015-12-05 01:00:00,0.0012,54.9,-2.9\n"
            "2015-12-05 02:00:00,-1e-12,54.9,-2.9\n2015-12-05 03:00:00,,54.9,-2.9\n")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("era5-land.csv", text)
    want = {old + 3600: 1.2, old + 7200: 0.0, old + 10800: None}
    check(RA.read_cds(packed.getvalue()) == want, RA.read_cds(packed.getvalue()))
    check(RA.read_cds(text.encode()) == want, "a plain CSV is read too")
    try:
        RA.read_cds(b"valid_time,t2m\n2015-12-05 01:00:00,280\n")
        raise AssertionError("a file with no rain must be refused")
    except RA.RainfallError:
        pass


def test_sea_cells_do_not_dilute_the_mean():
    land = {START + 3600: 2.0, START + 7200: 4.0}
    sea = {START + 3600: None, START + 7200: None}
    values, cells, notes = RA.area_mean([(1, land), (3, sea)], START, 2)
    check(values == [2.0, 4.0] and cells == 1 and not notes, (values, cells, notes))


def test_copernicus_problems_say_what_to_do():
    check("key" in RA.cds_problem(401, {"title": "Unauthorized"}))
    text = RA.cds_problem(403, {"title": "required licences not accepted", "detail": "x"})
    check(RA.CDS_LICENCE_PAGE in text, text)
    check("HTTP 500" in RA.cds_problem(500, None))
    check(RA.parse_cdsapirc("url: https://x/api\nkey: abc-123\n") == "abc-123")
    check(RA.parse_cdsapirc("url: https://x/api\n") is None)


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
    times, rates = RA.stepped_series(values)
    check(times == [0, 7199, 7200, 17999, 18000, 21599, 21600, 25199, 25200],
          "runs of equal hours are one step: %r" % times)
    check(rates == [0, 0, 2, 2, 0.5, 0.5, 0, 0, 0], rates)
    check(all(b > a for a, b in zip(times, times[1:])), "times must increase")
    check(abs(_integral(times, rates, 25200) - sum(values)) < 0.002, "the volume is kept")
    times, rates = RA.stepped_series([3.0])
    check(times == [0, 3599, 3600] and rates == [3, 3, 0], "the rain stops with the data")
    check(RA.summary(values) == (6.5, 2.0, 3), RA.summary(values))


def test_long_series_survive_the_model_file():
    # 16 days of alternating hours: times past 1e6 s must not round into each other
    values = [float(k % 2) for k in range(384)]
    times, rates = RA.stepped_series(values)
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
    check(RA.iso_hour(START) == "2026-11-27 12:00 UTC")
    check(RA.parse_start("2026-11-27T12:40Z") == START, "rounded down to the hour")
    check(RA.parse_start("2026-11-27") == START - 12 * 3600)
    try:
        RA.parse_start("yesterday")
        raise AssertionError("must be refused")
    except RA.RainfallError:
        pass
