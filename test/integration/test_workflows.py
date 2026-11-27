"""
End-to-end workflow tests. These need a real QGIS and a built LISFLOOD-FP binary.

    GDAL_DRIVER_PATH= PROJ_LIB=/Applications/QGIS.app/Contents/Resources/proj \
    PYTHONPATH="$HOME/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins" \
    /Applications/QGIS.app/Contents/MacOS/bin/python3 test/integration/test_workflows.py

They exist because the unit tests cannot catch the failure mode that matters most:
LISFLOOD-FP applies wrong units and wrong timings without complaining. The only
reliable check is to ask for a known discharge and read back what the model reports.
"""

import os
import sys
import tempfile

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsFeature,
                       QgsField, QgsGeometry, QgsPointXY, QgsProject, QgsRasterLayer,
                       QgsVectorLayer)
from qgis.PyQt.QtCore import QVariant

QGIS_PREFIX = "/Applications/QGIS.app/Contents/MacOS"


def check(condition, message="check failed"):
    # explicit raise rather than assert, which python -O strips (and the QGIS
    # plugin validator rejects)
    if not condition:
        raise AssertionError(message)


def _start():
    QgsApplication.setPrefixPath(QGIS_PREFIX, True)
    app = QgsApplication([], False)
    app.initQgis()
    sys.path.append(os.path.join(QGIS_PREFIX, "..", "Resources", "python", "plugins"))
    sys.path.append("/Applications/QGIS.app/Contents/Resources/python/plugins")
    from processing.core.Processing import Processing
    Processing.initialize()
    from lisflood_fp.provider import LisfloodProvider
    provider = LisfloodProvider()           # kept alive: the registry does not own it
    QgsApplication.processingRegistry().addProvider(provider)
    return app, provider


def _dem(work, nx, ny, cs, x0, y0, builder, epsg=27700, name="dem"):
    from osgeo import gdal, osr
    import numpy as np
    path = os.path.join(work, name + ".tif")
    ds = gdal.GetDriverByName("GTiff").Create(path, nx, ny, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((x0, cs, 0, y0 + ny * cs, 0, -cs))
    srs = osr.SpatialReference(); srs.ImportFromEPSG(epsg)
    ds.SetProjection(srs.ExportToWkt())
    xx, yy = np.meshgrid(np.arange(nx), np.arange(ny))
    ds.GetRasterBand(1).WriteArray(builder(xx, yy).astype("float32"))
    ds.GetRasterBand(1).SetNoDataValue(-9999)
    ds = None
    layer = QgsRasterLayer(path, name)
    check(layer.isValid(), "test raster %s failed to load" % name)
    return layer


def _mass(deck):
    path = os.path.join(deck, "results", "res.mass")
    with open(path) as fh:
        return [line.split() for line in fh if line.strip() and not line.startswith("Time")]


def test_point_inflow_hydrograph():
    """A 40 m3/s hydrograph must come back as 40 m3/s, not 40 x cellsize."""
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_bc_")
    cs, n, x0, y0 = 10.0, 60, 400000.0, 300000.0
    dem = _dem(work, n, n, cs, x0, y0,
               lambda xx, yy: 10.0 + xx * 0.05 + abs(yy - n / 2.0) * 0.08)

    pts = QgsVectorLayer("Point?crs=EPSG:27700", "bc", "memory")
    pts.dataProvider().addAttributes([
        QgsField("bctype", QVariant.String), QgsField("value", QVariant.Double),
        QgsField("series", QVariant.String)])
    pts.updateFields()
    f = QgsFeature(pts.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x0 + 55 * cs, y0 + 30 * cs)))
    f.setAttributes(["QVAR", None, "inflow"])
    pts.dataProvider().addFeature(f)

    ts = QgsVectorLayer("None", "hydro", "memory")
    ts.dataProvider().addAttributes([
        QgsField("name", QVariant.String), QgsField("time", QVariant.Double),
        QgsField("value", QVariant.Double)])
    ts.updateFields()
    for t, q in [(0, 0.0), (600, 0.0), (900, 40.0), (2400, 40.0), (3000, 0.0), (3600, 0.0)]:
        g = QgsFeature(ts.fields()); g.setAttributes(["inflow", float(t), float(q)])
        ts.dataProvider().addFeature(g)

    for layer in (dem, pts, ts):
        QgsProject.instance().addMapLayer(layer, False)

    deck = os.path.join(work, "deck")
    processing.run("lisfloodfp:simulate", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03,
        "BOUNDARY_POINTS": pts, "BC_TYPE_FIELD": "bctype",
        "BC_VALUE_FIELD": "value", "BC_SERIES_FIELD": "series",
        "TIMESERIES": ts, "TS_NAME_FIELD": "name", "TS_TIME_FIELD": "time",
        "TS_VALUE_FIELD": "value", "TS_UNITS": 0,
        "EDGE_BOUNDARIES": ["W", str(y0), str(y0 + n * cs), "FREE", ""],
        "SIM_TIME": 3600, "SAVEINT": 300, "SOLVER": 0, "OUTPUTS": [0],
        "OUTPUT": deck})

    rows = _mass(deck)
    peak = max(float(r[6]) for r in rows)
    check(abs(peak - 40.0) < 0.01, "asked for 40 m3/s, model reports %.3f" % peak)

    # and the deck itself must carry the per-metre value, not the raw hydrograph
    bdy = open(os.path.join(deck, "bc.bdy")).read()
    check("\t4\t" in bdy.replace("\n", "\t"), "expected 40/10 = 4 m2/s in the .bdy")

    # dry before the wave arrives, wet after
    dry = [float(r[4]) for r in rows if float(r[0]) < 600]
    check(max(dry) == 0.0, "domain wetted before the hydrograph started")
    print("  point inflow: peak Qin = %.3f m3/s (asked 40) OK" % peak)


def test_channel_network_with_tributary():
    """Channel discharge is m3/s, and junctions must be found and written both ways."""
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_river_")
    cs, nx, ny = 10.0, 100, 60
    dem = _dem(work, nx, ny, cs, 0.0, 0.0, lambda xx, yy: 12.0 - (xx * cs / 1000.0) * 6.0)

    rivers = QgsVectorLayer("LineString?crs=EPSG:27700", "channels", "memory")
    rivers.dataProvider().addAttributes([
        QgsField("width", QVariant.Double), QgsField("manning", QVariant.Double),
        QgsField("bed_up", QVariant.Double), QgsField("bed_dn", QVariant.Double),
        QgsField("bc_up", QVariant.String), QgsField("bc_up_value", QVariant.String),
        QgsField("bc_dn", QVariant.String), QgsField("bc_dn_value", QVariant.String)])
    rivers.updateFields()

    main = QgsFeature(rivers.fields())
    main.setGeometry(QgsGeometry.fromPolylineXY(
        [QgsPointXY(50, 300), QgsPointXY(500, 300), QgsPointXY(950, 300)]))
    main.setAttributes([20.0, 0.035, 10.0, 5.0, "QFIX", "30.0", "FREE", "-1"])
    trib = QgsFeature(rivers.fields())
    # deliberately 2 m off the main channel node: the junction must still be found
    trib.setGeometry(QgsGeometry.fromPolylineXY(
        [QgsPointXY(400, 560), QgsPointXY(460, 420), QgsPointXY(500, 302)]))
    trib.setAttributes([10.0, 0.035, 9.0, 7.5, "QFIX", "10.0", None, None])
    rivers.dataProvider().addFeatures([main, trib])

    for layer in (dem, rivers):
        QgsProject.instance().addMapLayer(layer, False)

    deck = os.path.join(work, "deck")
    processing.run("lisfloodfp:simulate", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.04,
        "RIVER": rivers, "RIVER_WIDTH": "width", "RIVER_MANNING": "manning",
        "RIVER_BED_UP": "bed_up", "RIVER_BED_DN": "bed_dn",
        "RIVER_BC_UP": "bc_up", "RIVER_BC_UP_VALUE": "bc_up_value",
        "RIVER_BC_DN": "bc_dn", "RIVER_BC_DN_VALUE": "bc_dn_value",
        "SIM_TIME": 3000, "SAVEINT": 1000, "SOLVER": 0, "OUTPUTS": [0],
        "OUTPUT": deck})

    river_text = open(os.path.join(deck, "channel.river")).read()
    check("Tribs 2" in river_text)
    check("QOUT\t0" in river_text, "tributary did not declare its outlet")
    check("TRIB\t1" in river_text, "main channel did not receive the tributary")
    check("500.000000\t300.000000" in river_text, "junction was not snapped to the node")

    rows = _mass(deck)
    qin = float(rows[-1][6])
    check(abs(qin - 40.0) < 0.01,
          "channel Q is m3/s and must not be rescaled; got %.3f for 30 + 10" % qin)
    print("  channel network: Qin = %.3f m3/s (30 + 10), junction snapped OK" % qin)

    # scaling the combined peak to 80 m3/s doubles both channel inflows, in m3/s
    scaled = os.path.join(work, "scaled")
    built = processing.run("lisfloodfp:buildmodel", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.04,
        "RIVER": rivers, "RIVER_WIDTH": "width", "RIVER_MANNING": "manning",
        "RIVER_BED_UP": "bed_up", "RIVER_BED_DN": "bed_dn",
        "RIVER_BC_UP": "bc_up", "RIVER_BC_UP_VALUE": "bc_up_value",
        "RIVER_BC_DN": "bc_dn", "RIVER_BC_DN_VALUE": "bc_dn_value",
        "SIM_TIME": 3000, "INFLOW_PEAK": 80.0, "OUTPUT": scaled})
    river_text = open(os.path.join(scaled, "channel.river")).read()
    check("QFIX\t60\n" in river_text and "QFIX\t20\n" in river_text,
          "expected channel inflows of 60 and 20 m3/s:\n%s" % river_text)
    check(built["INFLOW_PEAK"] == 80.0)
    print("  channel network: inflows scaled to a combined 80 m3/s OK")


def _ponded_basin(work, cs, n, x0, y0, depth):
    """A flat, closed basin holding `depth` m of standing water, so nothing flows."""
    dem = _dem(work, n, n, cs, x0, y0, lambda xx, yy: 10.0 + 0.0 * xx)
    start = _dem(work, n, n, cs, x0, y0, lambda xx, yy: depth + 0.0 * xx, name="start")
    for layer in (dem, start):
        QgsProject.instance().addMapLayer(layer, False)
    return dem, start


def test_infiltration_removes_the_requested_depth():
    """36 mm/hr must take 36 mm an hour off ponded water.

    The rate is entered in mm/hr but the `infiltration` keyword takes m/s, so a missed
    conversion is out by a factor of 3.6 million -- either draining the domain in the
    first timestep or doing nothing measurable.
    """
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_infil_")
    cs, n, x0, y0, depth, rate = 10.0, 20, 400000.0, 300000.0, 0.1, 36.0
    dem, start = _ponded_basin(work, cs, n, x0, y0, depth)

    deck = os.path.join(work, "deck")
    processing.run("lisfloodfp:simulate", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "START_DEPTH": start, "INFILTRATION": rate,
        "SIM_TIME": 3600, "SAVEINT": 1800, "SOLVER": 0, "OUTPUTS": [0],
        "OUTPUT": deck})

    par = open(os.path.join(deck, "model.par")).read().split()
    check(par[par.index("infiltration") + 1] == "1e-05",
          "36 mm/hr should be written as 1e-05 m/s")

    rows = _mass(deck)
    area = (n * cs) ** 2
    t, vol = float(rows[-1][0]), float(rows[-1][5])
    check(abs(float(rows[0][5]) - depth * area) < 1e-3 * depth * area,
          "the ponded start depth was not loaded")
    expected = (depth - rate / 3.6e6 * t) * area
    check(abs(vol - expected) < 1e-3 * depth * area,
          "after %.0f s expected %.2f m3 left, model reports %.2f" % (t, expected, vol))
    print("  infiltration: %.2f m3 left after %.0f s (expected %.2f) OK" % (vol, t, expected))


def test_infiltration_is_refused_where_the_model_would_drop_it():
    """FV1 never applies infiltration; the deck must be refused, with the reason given."""
    import processing
    from qgis.core import QgsProcessingException
    from lisflood_fp.algs.alg_build_model import SOLVERS
    work = tempfile.mkdtemp(prefix="lf_it_infil_fv1_")
    dem, start = _ponded_basin(work, 10.0, 10, 400000.0, 300000.0, 0.1)
    fv1 = [i for i, (key, _) in enumerate(SOLVERS) if key == "fv1"][0]
    try:
        processing.run("lisfloodfp:buildmodel", {
            "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "START_DEPTH": start, "INFILTRATION": 10.0, "SOLVER": fv1,
            "OUTPUT": os.path.join(work, "deck")})
    except QgsProcessingException as exc:
        check("FV1" in str(exc), "the refusal should say why: %s" % exc)
        print("  infiltration with FV1: refused with the reason given OK")
        return
    check(False, "a deck with infiltration on the FV1 solver was accepted")


def _valley(work, n=40, cs=10.0, x0=400000.0, y0=300000.0):
    """A V-shaped valley falling to the west, so water spreads as inflow rises."""
    dem = _dem(work, n, n, cs, x0, y0,
               lambda xx, yy: 10.0 + xx * 0.05 + abs(yy - n / 2.0) * 0.08)
    QgsProject.instance().addMapLayer(dem, False)
    return dem


def test_emulator_trains_and_predicts():
    """Inflow runs are scaled correctly, and predictions match the runs they came from."""
    import processing
    import numpy as np
    from osgeo import gdal
    from lisflood_fp.core import emulator as E
    work = tempfile.mkdtemp(prefix="lf_it_emu_")
    n, cs, x0, y0 = 40, 10.0, 400000.0, 300000.0
    dem = _valley(work, n, cs, x0, y0)
    folder = os.path.join(work, "emulator")
    edges = ["E", str(y0 + 15 * cs), str(y0 + 25 * cs), "QFIX", "1",
             "W", str(y0), str(y0 + n * cs), "FREE", ""]
    out = processing.run("lisfloodfp:trainemulator", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "EDGE_BOUNDARIES": edges,
        "SIM_TIME": 1200, "SOLVER": 0,
        "VARIABLES": 0, "INFLOW_VALUES": "5, 10, 20, 40", "METHOD": 0,
        "EMULATOR": folder})
    check(out["RUNS_COMPLETED"] == 4, "expected 4 completed runs, got %r" % out)
    from qgis.core import QgsApplication
    alg = QgsApplication.processingRegistry().algorithmById("lisfloodfp:trainemulator")
    names = [p.name() for p in alg.parameterDefinitions()]
    check("DEM" in names and "EMULATOR" in names, names)
    for hidden in ("OUTPUT", "OUTPUTS", "SAVEINT", "INFLOW_PEAK", "RAIN_PEAK"):
        check(hidden not in names, "%s is set by the training loop, not the user" % hidden)

    # 20 m3/s over a 10-cell edge of 10 m cells is 0.2 m2/s in the deck
    bci = open(os.path.join(folder, "runs", "q20", "bc.bci")).read()
    check("QFIX\t0.2\n" in bci, "expected a 0.2 m2/s QFIX, got:\n%s" % bci)

    def run_max(label):
        ds = gdal.Open(os.path.join(folder, "runs", label, "results", "res.max"))
        return ds.GetRasterBand(1).ReadAsArray().astype("float32")

    def predict(q, **extra):
        params = {"EMULATOR": os.path.join(folder, "emulator.json"), "INFLOW": q,
                  "OUTPUT": os.path.join(work, "pred_%g.tif" % q)}
        params.update(extra)
        res = processing.run("lisfloodfp:predictemulator", params)
        ds = gdal.Open(res["OUTPUT"])
        return ds.GetRasterBand(1).ReadAsArray(), res

    at20, _ = predict(20)
    check(np.allclose(at20, np.clip(run_max("q20"), 0, None), atol=1e-4),
          "a prediction at a training inflow must reproduce that run")
    at15, _ = predict(15)
    lo = np.minimum(run_max("q10"), run_max("q20"))
    hi = np.maximum(run_max("q10"), run_max("q20"))
    check(np.all(at15 >= lo - 1e-5) and np.all(at15 <= hi + 1e-5),
          "15 m3/s must lie between the 10 and 20 m3/s depths in every cell")
    check(float((at15 > 0.01).sum()) > float((run_max("q5") > 0.01).sum()),
          "more inflow should flood more cells")
    try:
        predict(80)
        check(False, "a prediction beyond the training runs must be refused")
    except Exception as exc:                        # QgsProcessingException
        check("outside the training range" in str(exc), str(exc))

    fitted = processing.run("lisfloodfp:fitemulator", {
        "EMULATOR": os.path.join(folder, "emulator.json"), "METHOD": 0})
    for method in E.METHODS:
        check(E.LABELS[method] in fitted["REPORT"], "%s missing:\n%s"
              % (method, fitted["REPORT"]))
    _, res = predict(30, METHOD=1 + E.METHODS.index("gp"),
                     OUTPUT_SD=os.path.join(work, "sd.tif"))
    check(res["OUTPUT_SD"] and os.path.exists(res["OUTPUT_SD"]), "no uncertainty map")
    try:
        processing.run("lisfloodfp:exportforecast", {
            "EMULATOR": os.path.join(folder, "emulator.json"),
            "OUTPUT": os.path.join(work, "page")})
        check(False, "an inflow-only emulator cannot take a rainfall forecast")
    except Exception as exc:
        check("inflow only" in str(exc), str(exc))
    print("  emulator: 4 runs, scaled inflow, exact at runs, bounded between OK")
    print("\n".join("    " + line for line in fitted["REPORT"].splitlines()))

    # training again over the same set-up, with one more value, reuses the 4 runs
    out = processing.run("lisfloodfp:trainemulator", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "EDGE_BOUNDARIES": edges,
        "SIM_TIME": 1200, "SOLVER": 0,
        "VARIABLES": 0, "INFLOW_VALUES": "5, 10, 20, 30, 40", "METHOD": 0,
        "EMULATOR": folder})
    manifest = E.load_manifest(os.path.join(folder, "emulator.json"))
    reused = [r["label"] for r in manifest["runs"] if r["message"].startswith("Reused")]
    check(reused == ["q5", "q10", "q20", "q40"] and out["RUNS_COMPLETED"] == 5,
          "expected the 4 earlier runs to be reused, got %r" % reused)
    print("  emulator: retraining reused the 4 identical runs and added 1 OK")


def test_emulator_two_variables():
    """Inflow and rainfall together: a full grid, interpolated along both."""
    import processing
    import numpy as np
    from osgeo import gdal
    work = tempfile.mkdtemp(prefix="lf_it_emu_2d_")
    n, cs, x0, y0 = 24, 10.0, 400000.0, 300000.0
    dem = _valley(work, n, cs, x0, y0)
    folder = os.path.join(work, "emulator")
    edges = ["E", str(y0 + 8 * cs), str(y0 + 16 * cs), "QFIX", "1",
             "W", str(y0), str(y0 + n * cs), "FREE", ""]
    out = processing.run("lisfloodfp:trainemulator", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "EDGE_BOUNDARIES": edges, "SIM_TIME": 900,
        "SOLVER": 0, "VARIABLES": 2, "INFLOW_VALUES": "5, 20",
        "RAIN_VALUES": "0, 50", "METHOD": 0, "EMULATOR": folder})
    check(out["RUNS_COMPLETED"] == 4, "expected a 2 x 2 grid of runs, got %r" % out)
    check(os.path.exists(os.path.join(folder, "runs", "q20_r0", "model.par")))
    check(not os.path.exists(os.path.join(folder, "runs", "q20_r0", "rain.txt")),
          "a rainfall of 0 should leave rainfall out of the deck")
    res = processing.run("lisfloodfp:predictemulator", {
        "EMULATOR": os.path.join(folder, "emulator.json"), "INFLOW": 10, "RAIN": 25,
        "OUTPUT": os.path.join(work, "pred.tif")})
    ds = gdal.Open(res["OUTPUT"])        # held: GDAL frees bands with their dataset
    depth = ds.GetRasterBand(1).ReadAsArray()
    check(np.isfinite(depth).all() and depth.max() > 0, "empty 2-D prediction")
    try:
        processing.run("lisfloodfp:predictemulator", {
            "EMULATOR": os.path.join(folder, "emulator.json"), "INFLOW": 10,
            "OUTPUT": os.path.join(work, "pred2.tif")})
        check(False, "a 2-D emulator must ask for the rainfall too")
    except Exception as exc:
        check("rainfall" in str(exc), str(exc))
    print("  emulator: 2 x 2 inflow-rainfall grid, predicted between OK")

    # a forecast page holds the river at a chosen inflow while the rain varies
    from lisflood_fp.core import forecast as F
    page = os.path.join(work, "page")
    processing.run("lisfloodfp:exportforecast", {
        "EMULATOR": os.path.join(folder, "emulator.json"), "INFLOW": 20,
        "THRESHOLD": 0.02, "OUTPUT": page})
    data = _page_data(page)
    meta = data["meta"]
    check(meta["inflow"] == 20 and meta["trained"] == [0.0, 50.0], meta)
    _, codes = F.unpack(data["data"], meta["grid"]["cells"], len(meta["levels"]))
    river = F.decode(codes[0], meta["dmax"]) >= meta["threshold"]
    check(river.any(), "with the inflow held, the river is wet with no rain")
    try:
        processing.run("lisfloodfp:exportforecast", {
            "EMULATOR": os.path.join(folder, "emulator.json"), "INFLOW": 100,
            "OUTPUT": os.path.join(work, "page2")})
        check(False, "an inflow outside the training runs must be refused")
    except Exception as exc:
        check("training range" in str(exc), str(exc))
    print("  forecast page: 2-D emulator with the inflow held at 20 m3/s OK")


def _page_data(folder):
    import json
    with open(os.path.join(folder, "flood-data.js")) as fh:
        text = fh.read()
    return json.loads(text.split("window.FLOOD_DATA = ", 1)[1].rstrip().rstrip(";"))


def test_forecast_page_export():
    """A rainfall emulator exports a forecast page whose maps match the emulator."""
    import processing
    import numpy as np
    from lisflood_fp.core import forecast as F
    from lisflood_fp.gis import emulator_io as EIO
    from lisflood_fp.gis import forecast_page as FP
    work = tempfile.mkdtemp(prefix="lf_it_page_")
    dem = _valley(work, n=30)
    folder = os.path.join(work, "emulator")
    out = processing.run("lisfloodfp:trainemulator", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "AUTO_OUTFLOW": True, "SIM_TIME": 3600, "SOLVER": 0,
        "VARIABLES": 1, "RAIN_VALUES": "0, 20, 50, 100", "METHOD": 0, "EMULATOR": folder})
    check(out["RUNS_COMPLETED"] == 4, "expected 4 completed runs, got %r" % out)
    path = os.path.join(folder, "emulator.json")
    page = os.path.join(work, "page")
    res = processing.run("lisfloodfp:exportforecast", {
        "EMULATOR": path, "TITLE": "Test <valley>", "THRESHOLD": 0.02, "ALERT_AREA": 0.05,
        "OUTPUT": page})
    with open(res["PAGE"]) as fh:
        html = fh.read()
    check("<title>Test &lt;valley&gt;</title>" in html, "title missing or not escaped")
    meta = _page_data(page)["meta"]
    check(meta["window_hours"] == 1 and abs(meta["peak_to_mean"] - 1.0) < 1e-6,
          "a constant hour of rain is matched by hourly rates: %r" % meta)
    check(all(v in meta["levels"] for v in (0.0, 20.0, 50.0, 100.0)) and not meta["tapered"],
          meta["levels"])
    lat, lon = meta["centre"]
    check(52.0 < lat < 53.5 and -2.6 < lon < -1.4, "BNG 400 km E, 300 km N is near "
          "52.6 N, 2.0 W, got %r" % meta["centre"])
    check(meta["bounds"][0][0] < lat < meta["bounds"][1][0], meta["bounds"])
    check(abs(meta["grid"]["pixel_m2"] ** 0.5 - 10.0) < 1.5,
          "web pixels about the model's 10 m: %r" % meta["grid"])

    # every stored depth is the emulator's, at the model cell under that web pixel
    data = _page_data(page)
    n, k = meta["grid"]["cells"], len(meta["levels"])
    positions, codes = F.unpack(data["data"], n, k)
    training = EIO.load(path)
    index, _ = FP.web_grid(training.spec, FP._srs(training.manifest["crs"]))
    source = index.ravel()[positions.astype(np.int64)]
    check((source >= 0).all(), "a stored pixel lies off the model grid")
    for level in (50.0, 100.0):
        depth, _, _, _ = EIO.predict(path, {"rain": level})
        want = depth.ravel()[source]
        got = F.decode(codes[meta["levels"].index(level)], meta["dmax"])
        step = 2.0 * np.sqrt(np.maximum(want, 1e-6) * meta["dmax"]) / 255.0
        check(np.all(np.abs(got - want) <= step + 1e-4),
              "level %g: worst error %.4f m" % (level, float(np.abs(got - want).max())))
    check(np.all(np.diff(codes.astype(int), axis=0) >= 0), "depth never falls as rain rises")
    print("  forecast page: %d pixel(s) at %d rainfall rates, %.2f MB, maps match OK"
          % (n, k, res["SIZE_MB"]))


def test_emulator_rainfall_without_a_profile_is_constant():
    """A rainfall value with no profile on the model is applied for the whole run."""
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_emu_rain_")
    dem = _valley(work, n=20)
    folder = os.path.join(work, "emulator")
    out = processing.run("lisfloodfp:trainemulator", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "AUTO_OUTFLOW": True, "SIM_TIME": 600, "SOLVER": 0,
        "VARIABLES": 1, "RAIN_VALUES": "10, 40", "METHOD": 0, "EMULATOR": folder})
    check(out["RUNS_COMPLETED"] == 2, "expected 2 completed runs, got %r" % out)
    rows = open(os.path.join(folder, "runs", "r40", "rain.txt")).read().split("\n")
    check(rows[2].split() == ["40", "0"] and rows[3].split() == ["40", "600"],
          "expected a constant 40 mm/hr from 0 to 600 s, got %r" % rows[:4])
    print("  emulator: rainfall-only training with a constant rate OK")


if __name__ == "__main__":
    app, _provider = _start()
    failures = 0
    for test in (test_point_inflow_hydrograph, test_channel_network_with_tributary,
                 test_infiltration_removes_the_requested_depth,
                 test_infiltration_is_refused_where_the_model_would_drop_it,
                 test_emulator_trains_and_predicts,
                 test_emulator_rainfall_without_a_profile_is_constant,
                 test_emulator_two_variables, test_forecast_page_export):
        try:
            test()
        except AssertionError as exc:
            failures += 1
            print("  FAIL %s: %s" % (test.__name__, exc))
    print("integration: %s" % ("all passed" if not failures else "%d FAILED" % failures))
    app.exitQgis()
    sys.exit(1 if failures else 0)
