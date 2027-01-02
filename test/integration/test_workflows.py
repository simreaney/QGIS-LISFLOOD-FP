"""
End-to-end workflow tests. These need a real QGIS and a built LISFLOOD-FP binary.

    GDAL_DRIVER_PATH= PROJ_LIB=/Applications/QGIS.app/Contents/Resources/proj \
    PYTHONPATH="$HOME/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins" \
    /Applications/QGIS.app/Contents/MacOS/bin/python3 test/integration/test_workflows.py

On Linux, set QGIS_PREFIX_PATH to the folder that holds QGIS's bin and share.

They exist because the unit tests cannot catch the failure mode that matters most:
LISFLOOD-FP applies wrong units and wrong timings without complaining. The only
reliable check is to ask for a known discharge and read back what the model reports.
"""

import os
import sys
import tempfile

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsFeature,
                       QgsField, QgsGeometry, QgsPointXY, QgsProcessingFeedback,
                       QgsProject, QgsRasterLayer, QgsVectorLayer)
from qgis.PyQt.QtCore import QVariant

QGIS_PREFIX = os.environ.get("QGIS_PREFIX_PATH", "/Applications/QGIS.app/Contents/MacOS")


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
    sys.path.append(os.path.join(QGIS_PREFIX, "share", "qgis", "python", "plugins"))    # Linux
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


def _layer(kind, fields, rows, epsg=27700):
    """A memory layer from rows of (WKT in EPSG:27700, value, value...)."""
    from qgis.core import QgsCoordinateTransform
    layer = QgsVectorLayer("%s?crs=EPSG:%d" % (kind, epsg), "features", "memory")
    layer.dataProvider().addAttributes([
        QgsField(f, QVariant.Double) for f in fields])
    layer.updateFields()
    for wkt, *values in rows:
        f = QgsFeature(layer.fields())
        geom = QgsGeometry.fromWkt(wkt)
        if epsg != 27700:
            geom.transform(QgsCoordinateTransform(
                QgsCoordinateReferenceSystem("EPSG:27700"), layer.crs(),
                QgsProject.instance()))
        f.setGeometry(geom)
        f.setAttributes(list(values))
        layer.dataProvider().addFeature(f)
    QgsProject.instance().addMapLayer(layer, False)
    return layer


class _Log(QgsProcessingFeedback):
    """Keeps the messages an algorithm sends."""

    def __init__(self):
        super(_Log, self).__init__()
        self.messages = []

    def pushInfo(self, info):
        self.messages.append(info)

    def pushWarning(self, warning):
        self.messages.append(warning)


def _flume(work, slope=0.0, banks=None, nx=40, ny=9, cs=10.0):
    """A flume falling to the east, at the origin of the British grid."""
    import numpy as np
    dem = _dem(work, nx, ny, cs, 0.0, 0.0, lambda xx, yy: 10.0 + (nx - 1 - xx) * cs * slope
               + (np.where(yy == ny // 2, 0.0, banks) if banks else 0.0))
    QgsProject.instance().addMapLayer(dem, False)
    return {"DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "MANNING_VALUE": 0.03, "SOLVER": 0, "OUTPUTS": [0]}


def _stage(deck):
    """The last depth recorded at each stage point."""
    with open(os.path.join(deck, "results", "res.stage")) as fh:
        rows = [line.split() for line in fh]
    return [float(v) for v in [r for r in rows if r][-1][1:]]


def _stage_points(*points):
    return _layer("Point", [], [("POINT(%g %g)" % p,) for p in points])


def _refused(why, **parameters):
    import processing
    from qgis.core import QgsProcessingException
    parameters["OUTPUT"] = tempfile.mkdtemp(prefix="lf_it_refuse_")
    try:
        processing.run("lisfloodfp:buildmodel", parameters)
    except QgsProcessingException as exc:
        check(why in str(exc), "the refusal should mention %r: %s" % (why, exc))
        return
    check(False, "a deck that should be refused (%s) was accepted" % why)


def test_wall_holds_then_overtops():
    """Nothing passes a wall below its crest; above it, the flow is the weir equation's."""
    import processing
    from lisflood_fp.core import features as F
    work = tempfile.mkdtemp(prefix="lf_it_wall_")
    base = _flume(work)
    # slightly askew, and in another CRS, so that reading the layer is tested too
    wall = _layer("LineString", ["height"], [("LINESTRING(202 -5, 198 95)", 0.5)], 4326)
    base.update({"WALLS": wall, "STAGE_POINTS": _stage_points((155, 45), (245, 45)),
                 "EDGE_BOUNDARIES": ["W", "0", "90", "QFIX", "2.0",
                                     "E", "0", "90", "FREE", ""]})
    held = os.path.join(work, "held")
    # 6000 m3 over the 18000 m2 behind a 3 m wall stands 0.33 m deep
    processing.run("lisfloodfp:simulate", dict(
        base, SIM_TIME=3000, EDGE_BOUNDARIES=["W", "0", "90", "QFIX", "2.0"], OUTPUT=held,
        WALLS=_layer("LineString", ["height"], [("LINESTRING(200 -5, 200 95)", 3.0)])))
    up, down = _stage(held)
    volume = float(_mass(held)[-1][5])
    check(down == 0.0 and up > 0.3, "the wall leaked: %g m behind, %g m beyond" % (up, down))
    check(abs(volume - 6000.0) < 10.0, "%.1f m3 held of 6000 put in" % volume)

    deck = os.path.join(work, "over")
    processing.run("lisfloodfp:simulate", dict(base, SIM_TIME=12000, OUTPUT=deck))
    rows = open(os.path.join(deck, "structures.weir")).read().splitlines()
    check(rows[0] == str(len(rows) - 1) == "9", "the wall crosses 9 rows:\n%s" % rows)
    up, down = _stage(deck)
    width = sum(float(r.split()[6]) for r in rows[1:])
    theory = 0.5 + (2.0 / (F.WEIR_COEFFICIENT * width)) ** (2 / 3.0)
    check(abs(up - theory) < 0.01, "depth behind the wall %.3f, not %.3f" % (up, theory))
    check(abs(float(_mass(deck)[-1][10])) < 1.0, "volume error")
    faces = QgsVectorLayer(os.path.join(deck, "structures.geojson"), "check", "ogr")
    check(faces.isValid() and faces.featureCount() == 9
          and faces.crs().authid() == "EPSG:27700", "the check layer does not load")
    box = faces.extent()
    check(box.xMinimum() >= 190 and box.xMaximum() <= 210 and box.height() == 90.0)
    print("  wall: held %.0f m3, then overtopped at %.3f m (theory %.3f) OK"
          % (volume, up, theory))


def test_pond_on_a_slope_keeps_its_volume():
    """A pond holds area x depth even where the ground falls 2 m across it."""
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_pond_")
    base = _flume(work, slope=0.05, ny=15)
    # 42 x 31 m, off the cells' edges; and one a twentieth of a cell
    ponds = _layer("Polygon", ["depth", "water"], [
        ("POLYGON((103 52, 145 52, 145 83, 103 83, 103 52))", 1.2, 1.2),
        ("POLYGON((301 51, 303 51, 303 53.5, 301 53.5, 301 51))", 2.0, 2.0)])
    expected = 42 * 31 * 1.2 + 5 * 2.0
    for name, extra in (("plain", {}), ("subgrid", {"EXTRA_PAR": "SGC_enable"})):
        deck = os.path.join(work, name)
        processing.run("lisfloodfp:simulate", dict(
            base, PONDS=ponds, SIM_TIME=3600, OUTPUT=deck,
            EDGE_BOUNDARIES=["E", "0", "150", "FREE", ""], **extra))
        rows = _mass(deck)
        first, last = float(rows[0][5]), float(rows[-1][5])
        check(abs(first - expected) < 2.0, "%s: starts with %.1f m3, not %.1f"
              % (name, first, expected))
        check(abs(last - expected) < 2.0, "%s: %.1f m3 left of %.1f" % (name, last, expected))
    # a bund on ground that has not been dug
    deck = os.path.join(work, "bund")
    processing.run("lisfloodfp:simulate", dict(
        base, SIM_TIME=3600, OUTPUT=deck, EDGE_BOUNDARIES=["E", "0", "150", "FREE", ""],
        PONDS=_layer("Polygon", ["depth", "bund", "water"], [
            ("POLYGON((100 50, 120 50, 120 70, 100 70, 100 50))", None, 0.8, 0.5)])))
    rows = _mass(deck)
    check(abs(float(rows[0][5]) - 100.0) < 1.0 and abs(float(rows[-1][5]) - 100.0) < 1.0,
          "0.5 m over the lower 200 m2 is 100 m3, not %s then %s" % (rows[0][5], rows[-1][5]))
    print("  pond on a 5%% slope: %.1f m3 kept (area x depth %.1f), bund holds OK"
          % (last, expected))


def test_leaky_dam_backs_the_stream_up():
    """Below its crest, a dam passes what its slot passes."""
    import processing
    from lisflood_fp.core import features as F
    work = tempfile.mkdtemp(prefix="lf_it_leaky_")
    base = _flume(work, slope=0.005, banks=3.0)
    dams = _layer("LineString", ["height", "gap", "leak"],
                  [("LINESTRING(200 22, 200 68)", 1.0, 0.1, 10.0)])
    brim = F.leaky_discharge(1.0, 0.0, 1.0, 0.1, 10.0, [0.0], [9.2])
    q = 0.6 * brim
    deck = os.path.join(work, "deck")
    processing.run("lisfloodfp:simulate", dict(
        base, LEAKY_DAMS=dams, SIM_TIME=10000, OUTPUT=deck,
        STAGE_POINTS=_stage_points((195, 45)),
        EDGE_BOUNDARIES=["W", "40", "50", "QFIX", "%.6f" % q, "E", "0", "90", "FREE", ""]))
    up = _stage(deck)[0]
    theory = (q / brim) ** (2 / 3.0)
    check(abs(up - theory) < 0.02, "upstream depth %.3f, slot equation %.3f" % (up, theory))
    last = _mass(deck)[-1]
    check(abs(float(last[8]) - q) < 0.02 * q, "the stream should flow on: %s" % last[8])
    print("  leaky dam: %.2f m3/s backs up to %.3f m (theory %.3f) OK" % (q, up, theory))


def test_areas_change_infiltration_and_roughness():
    """Only the polygon infiltrates, by area; roughness blends by share of the cell."""
    import numpy as np
    import processing
    from lisflood_fp.gis.features import read_ground
    work = tempfile.mkdtemp(prefix="lf_it_areas_")
    cs, n, depth = 10.0, 20, 0.1
    dem, start = _ponded_basin(work, cs, n, 0.0, 0.0, depth)
    areas = _layer("Polygon", ["manning", "infil"], [
        ("POLYGON((0 0, 200 0, 200 45, 0 45, 0 0))", 0.1, 20.0),
        ("POLYGON((0 100, 50 100, 50 150, 0 150, 0 100))", None, 0.0)])
    deck = os.path.join(work, "deck")
    processing.run("lisfloodfp:simulate", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "ROUGHNESS_SCALE": 2.0, "START_DEPTH": start,
        "INFILTRATION": 2.0, "AREAS": areas, "SIM_TIME": 3600, "SOLVER": 0,
        "OUTPUTS": [0], "OUTPUT": deck})
    manning = read_ground(os.path.join(deck, "manning.asc"))
    check(np.allclose(manning[-4:], 0.2) and np.allclose(manning[:-5], 0.06)
          and np.allclose(manning[-5], 0.13), "roughness: %s" % manning[:, 0])
    infil = read_ground(os.path.join(deck, "infil.asc"))
    check(np.allclose(infil[-4:], 20) and np.allclose(infil[-5], 11)
          and np.allclose(infil[5:10, :5], 0) and np.allclose(infil[:5], 2), str(infil[:, 0]))
    row = _mass(deck)[-1]
    t, lost = float(row[0]), depth * (n * cs) ** 2 - float(row[5])
    expected = infil.sum() * cs ** 2 / 3.6e6 * t
    check(abs(lost - expected) < 0.01 * expected, "lost %.1f m3, not %.1f" % (lost, expected))
    print("  areas: %.1f m3 infiltrated (expected %.1f), roughness blended OK"
          % (lost, expected))


def test_culverts_and_flap_valves():
    """A flap valve passes water one way; a flow control passes its design flow."""
    import numpy as np
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_culvert_")
    base = _flume(work, nx=20)
    base["WALLS"] = _layer("LineString", ["height"], [("LINESTRING(100 -5, 100 95)", 2.0)])
    sides = {}
    for side, wet in (("inlet", lambda xx: xx < 10), ("outlet", lambda xx: xx >= 10)):
        sides[side] = _dem(work, 20, 9, 10.0, 0.0, 0.0,
                           lambda xx, yy: np.where(wet(xx), 1.0, 0.0), name=side)
        QgsProject.instance().addMapLayer(sides[side], False)
    # 4 m long: on the grid, both ends lie next to the wall
    flap = _layer("LineString", ["width", "height", "flap"],
                  [("LINESTRING(98 45, 102 45)", 1.0, 1.0, 1)])
    for path, extra in (("plain", ""), ("subgrid", "SGC_enable")):
        for side, start in sides.items():
            deck = os.path.join(work, path + side)
            processing.run("lisfloodfp:simulate", dict(
                base, CULVERTS=flap, START_DEPTH=start, SIM_TIME=3000, EXTRA_PAR=extra,
                OUTPUT=deck, STAGE_POINTS=_stage_points((45, 45), (155, 45))))
            west, east = _stage(deck)
            if side == "inlet":
                check(east > 0.2 and west < 0.8, "%s: the valve should open: %g, %g"
                      % (path, west, east))
            else:
                check(west == 0.0 and abs(east - 1.0) < 0.002, "%s: it should stay shut: "
                      "%g, %g" % (path, west, east))
            check(abs(float(_mass(deck)[-1][5]) - 9000.0) < 1.0, "water was lost")

    _refused("Roe", **dict(base, CULVERTS=flap, SIM_TIME=100, SOLVER=4))

    # the check layer shows which way the valve opens
    from lisflood_fp.gis.loader import load_structures
    faces = load_structures(os.path.join(work, "plaininlet", "structures.geojson"))
    ways = [f["one_way"] for f in faces.getFeatures() if f["type"] == "culvert"]
    check(ways == ["E"] and faces.labelsEnabled(), str(ways))
    QgsProject.instance().removeMapLayer(faces.id())

    # a flow control, fed nine tenths of its design flow
    deck = os.path.join(work, "control")
    processing.run("lisfloodfp:simulate", dict(
        base, CULVERTS=_layer("LineString", ["flow"], [("LINESTRING(85 45, 115 45)", 1.0)]),
        SIM_TIME=120000, OUTPUT=deck, STAGE_POINTS=_stage_points((45, 45)),
        EDGE_BOUNDARIES=["W", "0", "90", "QFIX", "0.9", "E", "0", "90", "FREE", ""]))
    up, theory = _stage(deck)[0], 2.0 * 0.9 ** (2 / 3.0)
    check(abs(up - theory) < 0.02, "0.9 m3/s stands %.3f m deep, not %.3f" % (up, theory))
    print("  culverts: flap valve opens one way only; 1 m3/s control right (%.3f m, "
          "theory %.3f) OK" % (up, theory))


def test_culvert_through_a_bank_and_into_a_channel():
    import numpy as np
    import processing
    work = tempfile.mkdtemp(prefix="lf_it_bank_")
    # a bank 30 m wide and 3 m high in the terrain itself, 1 m of water behind it
    dem = _dem(work, 20, 9, 10.0, 0.0, 0.0,
               lambda xx, yy: np.where((xx >= 8) & (xx < 11), 13.0, 10.0))
    start = _dem(work, 20, 9, 10.0, 0.0, 0.0, lambda xx, yy: np.where(xx < 8, 1.0, 0.0),
                 name="start")
    for layer in (dem, start):
        QgsProject.instance().addMapLayer(layer, False)
    base = {"DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "MANNING_VALUE": 0.03, "SOLVER": 0, "OUTPUTS": [0], "START_DEPTH": start,
            "SIM_TIME": 6000}
    pipe = _layer("LineString", ["width"], [("LINESTRING(65 45, 125 45)", 1.5)])
    left = {}
    for name, extra in (("blocked", {}), ("open", {"CULVERTS": pipe})):
        deck = os.path.join(work, name)
        processing.run("lisfloodfp:simulate", dict(
            base, OUTPUT=deck, EDGE_BOUNDARIES=["E", "0", "90", "FREE", ""], **extra))
        left[name] = float(_mass(deck)[-1][5])
    check(abs(left["blocked"] - 7200.0) < 1.0 and left["open"] < 5000.0, str(left))

    # an outfall with a flap, from behind a wall into a 1D river
    rivers = QgsVectorLayer("LineString?crs=EPSG:27700&field=width:double&field=manning:double"
                            "&field=bed_up:double&field=bed_dn:double&field=bc_up:string"
                            "&field=up_value:string&field=bc_dn:string", "river", "memory")
    f = QgsFeature(rivers.fields())
    f.setGeometry(QgsGeometry.fromWkt("LINESTRING(155 85, 155 5)"))
    f.setAttributes([8.0, 0.03, 8.0, 7.9, "QFIX", "1.0", "FREE"])
    rivers.dataProvider().addFeature(f)
    QgsProject.instance().addMapLayer(rivers, False)
    flat = _dem(work, 20, 9, 10.0, 0.0, 0.0, lambda xx, yy: 10.0 + 0.0 * xx, name="flat")
    QgsProject.instance().addMapLayer(flat, False)
    river = dict(base, DEM=flat, RIVER=rivers, RIVER_BC_UP_VALUE="up_value",
                 WALLS=_layer("LineString", ["height"], [("LINESTRING(150 -5, 150 95)", 2.0)]))
    for name, extra in (("dry side", {}), ("outfall", {"CULVERTS": _layer(
            "LineString", ["width", "flap"], [("LINESTRING(145 45, 155 45)", 1.5, 1)])})):
        deck = os.path.join(work, name.replace(" ", ""))
        processing.run("lisfloodfp:simulate", dict(
            river, OUTPUT=deck, STAGE_POINTS=_stage_points((45, 45)), **extra))
        left[name] = _stage(deck)[0]
    check(left["outfall"] < 0.7 * left["dry side"], str(left))
    along = _layer("LineString", ["width"], [("LINESTRING(155 75, 155 25)", 1.0)])
    _refused("1D channel", **dict(river, CULVERTS=along, WALLS=_layer(
        "LineString", ["height"], [("LINESTRING(5 50, 195 50)", 1.0)])))
    print("  culverts: through a 30 m bank, %.0f of 7200 m3 left; outfall to a river, "
          "%.2f m left of %.2f OK" % (left["open"], left["outfall"], left["dry side"]))


def test_spillway_and_gap():
    """Water leaves over the low section, at the depth the weir equation gives."""
    import processing
    from lisflood_fp.core import features as F
    work = tempfile.mkdtemp(prefix="lf_it_spill_")
    base = _flume(work, nx=20)
    base.update({"WALLS": _layer("LineString", ["height"], [("LINESTRING(100 -5, 100 95)", 2.0)]),
                 "EDGE_BOUNDARIES": ["W", "0", "90", "QFIX", "2.0", "E", "0", "90", "FREE", ""],
                 "STAGE_POINTS": _stage_points((45, 45))})
    depths = []
    for height in (0.5, 0.0):
        # drawn 3 m off the wall
        low = _layer("LineString", ["height"], [("LINESTRING(103 30, 103 50)", height)])
        deck = os.path.join(work, "h%g" % height)
        processing.run("lisfloodfp:simulate", dict(
            base, SPILLWAYS=low, SIM_TIME=15000, OUTPUT=deck))
        depths.append(_stage(deck)[0])
    theory = 0.5 + (2.0 / (F.WEIR_COEFFICIENT * 20.0)) ** (2 / 3.0)
    check(abs(depths[0] - theory) < 0.01, "%.3f m, not %.3f" % (depths[0], theory))
    check(depths[1] < 0.4, "a gap should let the water through: %.3f m" % depths[1])
    print("  spillway: %.3f m (theory %.3f); gap lets water by OK" % (depths[0], theory))


def test_ground_changes_and_relief_channel():
    import numpy as np
    import processing
    from lisflood_fp.gis.features import read_ground
    work = tempfile.mkdtemp(prefix="lf_it_ground_")

    def land(xx, yy):
        return 20.0 - 0.02 * xx * 10.0 + 0.1 * np.abs(yy - 7)
    cases = {}

    def built(name, layer_dem, **features):
        deck = os.path.join(work, name)
        processing.run("lisfloodfp:buildmodel", {
            "DEM": layer_dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "SIM_TIME": 100, "OUTPUT": deck, "SOLVER": cases.get("solver", 0), **features})
        return read_ground(os.path.join(deck, "dem.asc"))
    dem = _dem(work, 40, 15, 10.0, 0.0, 0.0, land)
    bank = _dem(work, 40, 15, 10.0, 0.0, 0.0, lambda xx, yy: land(xx, yy) + np.where(
        (yy >= 3) & (yy <= 4), 2.0, 0.0), name="bank")
    for layer in (dem, bank):
        QgsProject.instance().addMapLayer(layer, False)
    plain = built("plain", dem)
    cases["solver"] = 5                             # FV1: ground changes suit every solver
    changed = built("changed", dem, GROUND=_layer("Polygon", ["change"], [
        ("POLYGON((103 22, 155 22, 155 61, 103 61, 103 22))", -0.8),
        ("POLYGON((203 22, 215 22, 215 31, 203 31, 203 22))", 1.5)]))
    moved = (changed - plain) * 100.0
    check(abs(moved[moved < 0].sum() + 52 * 39 * 0.8) < 2.0, "cut %g" % moved[moved < 0].sum())
    check(abs(moved[moved > 0].sum() - 12 * 9 * 1.5) < 2.0, "fill %g" % moved[moved > 0].sum())
    removed = built("removed", bank, GROUND=_layer("Polygon", ["remove"], [
        ("POLYGON((-5 101, 405 101, 405 119, -5 119, -5 101))", 1)]))
    error = np.abs(removed - plain).max()
    check(error < 0.05, "the bank should leave the slope behind: %.3f m out" % error)
    # a channel drawn across rising ground still falls all the way
    cut = built("channel", dem, CHANNELS=_layer("LineString", ["width", "depth"], [
        ("LINESTRING(55 75, 205 145, 385 75)", 25.0, 1.0)]))
    from lisflood_fp.core import features as F
    from lisflood_fp.core.gridio import GridSpec
    spec = GridSpec(40, 15, 0.0, 0.0, 10.0, -9999.0)
    bed = [cut[c] for c in F.cells_along([(55, 75), (205, 145), (385, 75)], spec)]
    check(all(b <= a + 1e-3 for a, b in zip(bed, bed[1:])), "the bed rises: %s" % bed)
    area = (cut < plain - 1e-3).sum() * 100.0
    length = (150.0 ** 2 + 70.0 ** 2) ** 0.5 + (180.0 ** 2 + 70.0 ** 2) ** 0.5
    check(0.85 < area / (25.0 * length) < 1.15, "%g m2 cut, not %g" % (area, 25.0 * length))
    print("  ground: volumes right, a bank removed to within %.0f mm, channel falls OK"
          % (error * 1000))


def test_awkward_geometries():
    """Self-crossing outlines, 3D multi-part lines, and features off the model."""
    import processing
    from lisflood_fp.core.gridio import GridSpec
    from lisflood_fp.gis.features import coverage, read_ground
    work = tempfile.mkdtemp(prefix="lf_it_awkward_")
    base = dict(_flume(work), SIM_TIME=100)
    walls = _layer("MultiLineStringZ", ["height"], [
        ("MULTILINESTRING Z((100 -5 9, 100 42 9), (100 58 9, 100 95 9))", 1.0),
        ("MULTILINESTRING Z((9000 0 1, 9000 90 1))", 1.0)])
    bow_tie = "POLYGON((200 20, 240 60, 240 20, 200 60, 200 20))"
    share = coverage(QgsGeometry.fromWkt(bow_tie), GridSpec(40, 9, 0.0, 0.0, 10.0, -9999.0))
    check(abs(share.coverage.sum() - 8.0) < 1e-6, "the bow tie is 800 m2: %g cells"
          % share.coverage.sum())
    _refused("invalid geometry", **dict(
        base, PONDS=_layer("Polygon", ["depth"], [(bow_tie, 1.0)])))
    ponds = _layer("Polygon", ["depth"], [
        ("POLYGON((200 20, 240 20, 240 40, 200 40, 200 20))", 1.0), ("POLYGON((9000 0, 9050 0, 9050 50, 9000 0))", 1.0)])
    log, deck = _Log(), os.path.join(work, "deck")
    processing.run("lisfloodfp:buildmodel", dict(
        base, WALLS=walls, PONDS=ponds, OUTPUT=deck), feedback=log)
    dug = 10.0 - read_ground(os.path.join(deck, "dem.asc"))
    check(abs(dug.sum() * 100 - 800.0) < 1.0, "800 m2, 1 m deep: %g"
          % (dug.sum() * 100))
    with open(os.path.join(deck, "structures.weir")) as fh:
        check(sum(" E " in line for line in fh) >= 7, "both parts of the wall are needed")
    text = " ".join(log.messages)
    check("Wall outside" in text and "Pond 2 is outside" in text, text)
    print("  awkward geometries: read, refused, or left out with a warning OK")


def test_features_are_refused_where_the_model_would_lose_them():
    from lisflood_fp.algs.alg_build_model import SOLVERS
    solver = {key: i for i, (key, _) in enumerate(SOLVERS)}
    work = tempfile.mkdtemp(prefix="lf_it_refused_")
    base = dict(_flume(work), SIM_TIME=100)
    line = "LINESTRING(200 -5, 200 95)"
    wall = _layer("LineString", ["height"], [(line, 1.0)])
    for key in ("fv1", "Roe", "diffusive"):
        _refused(key, **dict(base, WALLS=wall, SOLVER=solver[key]))
    _refused("weirfile", **dict(base, WALLS=wall, EXTRA_PAR="weirfile mine.weir"))
    _refused("no value", **dict(base, WALLS=_layer("LineString", ["height"], [(line, None)])))
    _refused("'tall'", **dict(base, WALLS=wall, WALL_HEIGHT="tall"))
    _refused("negative", **dict(base, PONDS=_layer(
        "Polygon", ["depth"], [("POLYGON((50 50, 80 50, 80 80, 50 50))", -1.0)])))
    _refused("gap", **dict(base, LEAKY_DAMS=_layer(
        "LineString", ["height", "gap"], [(line, 1.0, 2.0)])))

    rivers = QgsVectorLayer("LineString?crs=EPSG:27700&field=width:double&field=manning:double"
                            "&field=bed_up:double&field=bed_dn:double", "river", "memory")
    f = QgsFeature(rivers.fields())
    f.setGeometry(QgsGeometry.fromWkt("LINESTRING(5 45, 395 45)"))
    f.setAttributes([5.0, 0.03, 9.0, 8.0])
    rivers.dataProvider().addFeature(f)
    QgsProject.instance().addMapLayer(rivers, False)
    _refused("1D channel", **dict(base, RIVER=rivers, LEAKY_DAMS=_layer(
        "LineString", ["height"], [(line, 1.0)])))
    area = _layer("Polygon", ["infil"], [("POLYGON((0 0, 50 0, 50 50, 0 0))", 10.0)])
    _refused("channel network", **dict(base, RIVER=rivers, AREAS=area))
    _refused("Acceleration", **dict(base, AREAS=area, SOLVER=solver["adaptoff"]))

    # a wall across the river keeps its floodplain faces and lets the channel through
    import processing
    log, deck = _Log(), os.path.join(work, "river")
    processing.run("lisfloodfp:buildmodel", dict(base, RIVER=rivers, WALLS=wall, OUTPUT=deck),
                   feedback=log)
    rows = open(os.path.join(deck, "structures.weir")).read().splitlines()
    check(rows[0] == "8" and not any(r.split()[1] == "45.000000" for r in rows[1:]),
          "the wall should be open at the channel: %s" % rows)
    print("  flood features: refused wherever the model would drop them OK")


def test_compare_with_and_without_features():
    """Empty layers change nothing; dams slow the stream; the 'before' run has neither."""
    import csv
    import numpy as np
    import processing
    from osgeo import gdal
    work = tempfile.mkdtemp(prefix="lf_it_compare_")
    base = _flume(work, slope=0.005, banks=1.0, nx=60)
    base.pop("OUTPUTS")
    base.update({"SIM_TIME": 3000, "STAGE_POINTS": _stage_points((595, 45)),
                 "EDGE_BOUNDARIES": ["W", "40", "50", "QFIX", "1.0",
                                     "E", "0", "90", "FREE", ""]})

    def table(folder):
        with open(os.path.join(folder, "comparison.csv")) as fh:
            return {r["measure"]: r for r in csv.DictReader(fh)}

    empty = _layer("LineString", ["height"], [])
    same = os.path.join(work, "same")
    out = processing.run("lisfloodfp:comparefeatures",
                         dict(base, LEAKY_DAMS=empty, FOLDER=same))
    check(out["RUNS_COMPLETED"] == 2)
    check(all(float(r["change"] or 0) == 0 for r in table(same).values()), str(table(same)))
    change = gdal.Open(out["CHANGE"]).ReadAsArray()
    check(np.nanmax(np.abs(change)) == 0 and np.isfinite(change).any())

    dams = _layer("LineString", ["height"], [
        ("LINESTRING(%d 22, %d 68)" % (x, x), 0.8) for x in (200, 300, 400)])
    pond = _layer("Polygon", ["depth", "water"], [
        ("POLYGON((100 10, 130 10, 130 30, 100 30, 100 10))", 1.0, 1.0)])
    area = _layer("Polygon", ["infil"], [("POLYGON((0 0, 600 0, 600 90, 0 90, 0 0))", 5.0)])
    folder = os.path.join(work, "features")
    asked = dict(base, LEAKY_DAMS=dams, PONDS=pond, AREAS=area, FOLDER=folder)
    out = processing.run("lisfloodfp:comparefeatures", asked)
    rows = table(folder)
    check(float(rows["Most water in the model"]["change"]) > 500, str(rows))
    check(float(rows["Peak outflow"]["change"]) < 0, str(rows))
    without, with_ = (open(os.path.join(folder, "runs", r, "model.par")).read()
                      for r in ("without", "with"))
    check("SGC_enable" in without and "weirfile" not in without and "weirfile" in with_,
          "both runs must use the same solver")
    change = gdal.Open(out["CHANGE"]).ReadAsArray()
    check(np.isnan(change[6:8, 10:13]).all(), "pond cells should have no value")
    check(change[4, 19] > 0.1, "deeper behind a dam")

    # digging at the edge of the model must not move the automatic outflow in one run
    edge = dict(base, SIM_TIME=300, AUTO_OUTFLOW=True, FOLDER=os.path.join(work, "edge"),
                EDGE_BOUNDARIES=["W", "40", "50", "QFIX", "1.0"],
                GROUND=_layer("Polygon", ["change"], [
                    ("POLYGON((560 70, 600 70, 600 90, 560 90, 560 70))", -3.0)]))
    log = _Log()
    processing.run("lisfloodfp:comparefeatures", edge, feedback=log)
    bcs = [open(os.path.join(edge["FOLDER"], "runs", r, "bc.bci")).read()
           for r in ("without", "with")]
    check("FREE" in bcs[0] and bcs[0] == bcs[1], "boundaries differ:\n%s\n%s" % tuple(bcs))
    check(sum("lowest edge cell is now" in m for m in log.messages) == 1,
          "the user should hear that the features moved the lowest edge cell")

    log = _Log()
    processing.run("lisfloodfp:comparefeatures", asked, feedback=log)
    check(sum("Reused" in m for m in log.messages) == 2, "unchanged runs were not reused")
    print("  compare: no change for empty layers; dams and a pond hold %s m3 more OK"
          % rows["Most water in the model"]["change"])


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


def test_gem15_terrain_builds_a_model():
    """Google's GEM-15 DTM across a tile edge, gaps filled, used as the model's DEM."""
    import processing
    import numpy as np
    from osgeo import gdal
    work = tempfile.mkdtemp(prefix="lf_it_gem15_")
    tif = os.path.join(work, "gem15.tif")
    # 2 km square across 2 W, the edge between two GEM-15 tiles
    area = "399000,401000,299000,301000 [EPSG:27700]"
    try:
        res = processing.run("lisfloodfp:downloadgem15", {"EXTENT": area, "OUTPUT": tif})
    except Exception as exc:
        if "could not be reached" in str(exc) or "could not be read" in str(exc):
            print("  GEM-15: skipped, no network (%s)" % exc)
            return
        raise
    check(res["TILES"] == "wm3s52, wm2s52", "both tiles either side of 2 W: %r" % res)
    check(res["OUTPUT_CRS"] == "EPSG:27700", res)
    ds = gdal.Open(tif)
    band = ds.GetRasterBand(1)
    dem = band.ReadAsArray()
    check(ds.GetGeoTransform()[1] == 15.0 and ds.RasterXSize == 134 and ds.RasterYSize == 134,
          "15 m cells over the 2 km area, aligned outwards: %r %dx%d"
          % (ds.GetGeoTransform(), ds.RasterXSize, ds.RasterYSize))
    check(not (dem == band.GetNoDataValue()).any() and np.isfinite(dem).all(),
          "no holes left in the DEM")
    check(100 < dem.min() and dem.max() < 200, "Midlands heights: %.1f-%.1f"
          % (dem.min(), dem.max()))
    check(ds.RasterCount == 1 and "Google" in (ds.GetMetadataItem("ATTRIBUTION") or ""))
    ds = None

    # an area where GEM-15 has a gap: filled, and the gaps layer says where
    gaps = os.path.join(work, "gaps.tif")
    res2 = processing.run("lisfloodfp:downloadgem15", {
        "EXTENT": "401500,403500,299000,301000 [EPSG:27700]",
        "OUTPUT": os.path.join(work, "gap.tif"), "GAPS": gaps})
    ds = gdal.Open(res2["OUTPUT"])
    filled = ds.GetRasterBand(1).ReadAsArray()
    mask_ds = gdal.Open(gaps)
    mask = mask_ds.GetRasterBand(1).ReadAsArray()
    check(abs(100.0 * mask.mean() - res2["GAP_PERCENT"]) < 1e-6, "the gaps layer matches")
    check(res2["GAP_PERCENT"] > 0, "this window is partly a gap in GEM-15 v1")
    check(not (filled == -9999).any() and np.isfinite(filled).all(), "gaps filled")
    ds = mask_ds = None

    # the surface model has five bands; only the surface itself is kept
    res3 = processing.run("lisfloodfp:downloadgem15", {
        "EXTENT": "400000,400600,300000,300600 [EPSG:27700]", "PRODUCT": 1,
        "OUTPUT": os.path.join(work, "dsm.tif")})
    ds = gdal.Open(res3["OUTPUT"])
    check(ds.RasterCount == 1, "DSM written as one band, got %d" % ds.RasterCount)
    ds = None

    dem_layer = QgsRasterLayer(tif, "gem15")
    QgsProject.instance().addMapLayer(dem_layer, False)
    deck = os.path.join(work, "deck")
    built = processing.run("lisfloodfp:buildmodel", {
        "DEM": dem_layer, "CELLSIZE": 30.0, "MANNING_VALUE": 0.035, "AUTO_OUTFLOW": True,
        "SIM_TIME": 600, "OUTPUT": deck})
    check(os.path.exists(built["PAR_FILE"]), "deck from the GEM-15 DEM")
    print("  GEM-15: 2 km across a tile edge, %.1f%% gaps elsewhere filled, DSM one band, "
          "deck built OK" % res2["GAP_PERCENT"])


def test_era5_rainfall_drives_the_model():
    """Storm Desmond from ERA5, and from ERA5-Land given a key, written into a deck."""
    import processing
    from qgis.PyQt.QtCore import QDate, QDateTime, QTime, Qt
    from lisflood_fp.core import bc as BC
    from lisflood_fp.gis import rainfall as RF
    work = tempfile.mkdtemp(prefix="lf_it_era5_")
    dem = _valley(work, n=20)
    area = "329000,331000,514000,516000 [EPSG:27700]"          # Borrowdale, Cumbria
    utc = getattr(Qt, "UTC", None) or Qt.TimeSpec.UTC
    totals = {}
    for index, source in enumerate(("ERA5-Land", "ERA5")):
        if source == "ERA5-Land" and not RF.cds_key():
            print("  ERA5-Land rainfall: skipped, no Copernicus key")
            continue
        csv = os.path.join(work, "%s.csv" % source)
        try:
            res = processing.run("lisfloodfp:downloadrainfall", {
                "EXTENT": area, "SOURCE": index, "HOURS": 36,
                "START": QDateTime(QDate(2015, 12, 4), QTime(18, 0), utc), "OUTPUT": csv})
        except Exception as exc:
            if "Could not reach" in str(exc):
                print("  %s rainfall: skipped, no network (%s)" % (source, exc))
                continue
            raise
        check(res["START_UTC"] == "2015-12-04 18:00 UTC", res)
        check(res["HOURS_DOWNLOADED"] == 36 and res["SIM_TIME"] == 129600, res)
        series = BC.read_rain_file(csv)
        check(series.values[-1] == 0 and series.times[-1] == 129600,
              "the rain stops at the end of the download: %r" % (series.times[-3:],))
        check(abs(max(series.values) - res["PEAK_MM_HR"]) < 1e-6, res)
        # one of England's wettest days on record: wrong units or running totals would
        # put this far outside the range
        check(40 < res["TOTAL_MM"] < 400 and res["PEAK_MM_HR"] < 30, res)
        totals[source] = res["TOTAL_MM"]
        deck = os.path.join(work, "deck-" + source)
        processing.run("lisfloodfp:buildmodel", {
            "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "MANNING_VALUE": 0.03, "AUTO_OUTFLOW": True, "SIM_TIME": res["SIM_TIME"],
            "RAIN_FILE": csv, "OUTPUT": deck})
        written = BC.read_timeseries(os.path.join(deck, "rain.txt"))
        check(written.times == series.times and written.values == series.values,
              "the deck's rainfall is the download")
        print("  %s rainfall: Storm Desmond %.1f mm (peak %.1f mm/hr) into the deck OK"
              % (source, res["TOTAL_MM"], res["PEAK_MM_HR"]))
    if len(totals) == 2:
        ratio = totals["ERA5-Land"] / totals["ERA5"]
        check(0.5 < ratio < 2.0, "ERA5-Land's rain is ERA5's, on a finer grid: %r" % totals)


def test_rainfall_services_through_a_stand_in():
    """The whole download against a local server that answers as the two services do."""
    import io
    import json
    import threading
    import zipfile
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse
    from qgis.core import QgsRectangle
    from lisflood_fp.core import reanalysis as RA
    from lisflood_fp.gis import rainfall as RF
    start, seen = RA.parse_start("2015-12-05 00:00"), {"jobs": [], "looks": 0}

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body, status=200):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            inputs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["inputs"]
            key = self.headers.get("PRIVATE-TOKEN")
            if key != "good":
                return self._send(*(({"title": "required licences not accepted"}, 403)
                                    if key == "unlicensed" else
                                    ({"title": "Authentication failed"}, 401)))
            seen["jobs"].append(inputs)
            self._send({"jobID": "job%d" % (len(seen["jobs"]) - 1), "status": "accepted"}, 201)

        def do_GET(self):
            url = urlparse(self.path)
            base = "http://127.0.0.1:%d" % self.server.server_port
            if url.path == "/open-meteo":
                n = len(parse_qs(url.query)["latitude"][0].split(","))
                hours = [start + 3600 * k for k in range(49)]
                return self._send([{"latitude": 54.9, "longitude": -2.9, "hourly": {
                    "time": hours, "precipitation": [0.5 * (k % 4) for k in range(49)]}}] * n)
            if url.path.startswith("/file/"):
                packed = io.BytesIO()
                rain = 0.001 * (1 + int(url.path.rsplit("/", 1)[1]))      # m, by job
                with zipfile.ZipFile(packed, "w") as archive:
                    archive.writestr("rain.csv", "valid_time,tp,latitude,longitude\n" + "".join(
                        "2015-12-05 %02d:00:00,%g,54.9,-2.9\n" % (h, rain) for h in range(24)))
                return self._send(packed.getvalue())
            job = url.path.split("/jobs/job")[1].split("/")[0]
            if url.path.endswith("/results"):
                return self._send({"asset": {"value": {"href": "%s/file/%s" % (base, job)}}})
            seen["looks"] += 1
            self._send({"status": "successful" if seen["looks"] > 2 else "running"})

    server = HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base, saved = "http://127.0.0.1:%d" % server.server_port, (RA.CDS_URL, RA.OPEN_METEO_URL)
    RA.CDS_URL, RA.OPEN_METEO_URL = base, base + "/open-meteo"
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    try:
        box = QgsRectangle(-2.95, 54.85, -2.75, 54.95)           # two cells, equal shares
        land = RF.download(box, wgs84, "era5_land", start, 12, key="good")
        check(len(seen["jobs"]) == land["cells"] == 2, (seen["jobs"], land["cells"]))
        check(land["values"] == [1.5] * 12, "1 mm and 2 mm average 1.5: %r" % land["values"])
        era5 = RF.download(box, wgs84, "era5", start, 4)
        check(era5["values"] == [0.5, 1.0, 1.5, 0.0], "hours end at their time: %r" % era5)
        for key, words in (("bad", "did not accept the key"), ("unlicensed", "licence")):
            try:
                RF.download(box, wgs84, "era5_land", start, 12, key=key)
                check(False, "a refusal must be raised")
            except RA.RainfallError as exc:
                check(words in str(exc), str(exc))
        try:
            RF.download(box, wgs84, "era5_land", start, 12, key="good", cancelled=lambda: True)
        except RA.RainfallError as exc:
            check("Cancelled" in str(exc), str(exc))
    finally:
        RA.CDS_URL, RA.OPEN_METEO_URL = saved
        server.shutdown()
    print("  rainfall services: both answered by a stand-in, refusals explained OK")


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


def test_roughness_multiplier_scales_every_roughness():
    """The grid, the uniform value that fills its gaps, and fpfric are all scaled."""
    import processing
    import numpy as np
    from osgeo import gdal
    work = tempfile.mkdtemp(prefix="lf_it_rough_")
    n, cs, x0, y0 = 10, 10.0, 400000.0, 300000.0
    dem = _dem(work, n, n, cs, x0, y0, lambda xx, yy: 10.0 + xx * 0.0)
    manning = _dem(work, n, n, cs, x0, y0,
                   lambda xx, yy: np.where(xx < 5, 0.04, -9999.0), name="manning")
    deck = os.path.join(work, "deck")
    processing.run("lisfloodfp:buildmodel", {
        "DEM": dem, "MANNING": manning, "MANNING_VALUE": 0.05, "ROUGHNESS_SCALE": 2.0,
        "SIM_TIME": 60, "OUTPUT": deck})
    from lisflood_fp.core.par import ParFile
    fpfric = ParFile.parse(os.path.join(deck, "model.par")).get("fpfric")
    check(fpfric == "0.1", "fpfric should be 0.05 x 2, got %r" % fpfric)
    grid = gdal.Open(os.path.join(deck, "manning.asc")).ReadAsArray()
    check(np.allclose(grid[:, :5], 0.08) and np.allclose(grid[:, 5:], 0.1),
          "expected 0.04 x 2 and the filled 0.05 x 2, got %r" % np.unique(grid))
    print("  roughness multiplier: grid, fill and fpfric scaled OK")


def _outline(path, threshold, name="observed"):
    """Polygons around every cell of a depth grid at or above `threshold`."""
    from osgeo import gdal, ogr
    ds = gdal.Open(path)
    wet = (ds.GetRasterBand(1).ReadAsArray() >= threshold).astype("uint8")
    mem = gdal.GetDriverByName("MEM").Create("", ds.RasterXSize, ds.RasterYSize, 1,
                                             gdal.GDT_Byte)
    mem.SetGeoTransform(ds.GetGeoTransform())
    mem.GetRasterBand(1).WriteArray(wet)
    from lisflood_fp.gis.observed import memory_driver
    store = memory_driver().CreateDataSource("outline")
    polys = store.CreateLayer("outline", None, ogr.wkbPolygon)
    polys.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    gdal.Polygonize(mem.GetRasterBand(1), mem.GetRasterBand(1), polys, 0)
    layer = QgsVectorLayer("Polygon?crs=EPSG:27700", name, "memory")
    for f in polys:
        feature = QgsFeature()
        feature.setGeometry(QgsGeometry.fromWkt(f.GetGeometryRef().ExportToWkt()))
        layer.dataProvider().addFeature(feature)
    check(layer.featureCount() > 0, "the outline is empty")
    QgsProject.instance().addMapLayer(layer, False)
    return layer, int(wet.sum())


def test_sensitivity_and_calibration():
    """A roughness x inflow test; then an outline from one run calibrates back to it."""
    import csv
    import processing
    from osgeo import gdal
    from lisflood_fp.core import sensitivity as S
    work = tempfile.mkdtemp(prefix="lf_it_sens_")
    n, cs, x0, y0 = 40, 10.0, 400000.0, 300000.0
    dem = _valley(work, n, cs, x0, y0)
    folder = os.path.join(work, "sensitivity")
    edges = ["E", str(y0 + 15 * cs), str(y0 + 25 * cs), "QFIX", "1",
             "W", str(y0), str(y0 + n * cs), "FREE", ""]
    base = {"DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "MANNING_VALUE": 0.05, "EDGE_BOUNDARIES": edges, "SIM_TIME": 1200,
            "SOLVER": 0, "VARY": 2, "ROUGHNESS_MODE": 0,
            "ROUGHNESS_VALUES": "0.02, 0.1", "INFLOW_VALUES": "5, 20",
            "THRESHOLD": 0.05, "FOLDER": folder}
    out = processing.run("lisfloodfp:sensitivity", dict(base))
    check(out["RUNS_COMPLETED"] == 4, "expected 4 runs, got %r" % out)
    check(out["BEST"] is None, "nothing to calibrate against yet")
    from qgis.core import QgsApplication
    alg = QgsApplication.processingRegistry().algorithmById("lisfloodfp:sensitivity")
    names = [p.name() for p in alg.parameterDefinitions()]
    for hidden in ("OUTPUT", "OUTPUTS", "SAVEINT", "INFLOW_PEAK", "ROUGHNESS_SCALE"):
        check(hidden not in names, "%s is set by the loop, not the user" % hidden)
    check("MANNING_VALUE" in names and "RAIN_PEAK" in names, names)
    for key in ("FREQUENCY", "SPREAD", "TABLE"):
        check(out[key] and os.path.exists(out[key]), "%s missing: %r" % (key, out))
    from lisflood_fp.core.par import ParFile
    fpfric = ParFile.parse(os.path.join(folder, "runs", "n0.1_q20", "model.par")).get(
        "fpfric")
    check(fpfric == "0.1", "the roughness value should set fpfric, got %r" % fpfric)
    bci = open(os.path.join(folder, "runs", "n0.1_q20", "bc.bci")).read()
    check("QFIX\t0.2\n" in bci, "20 m3/s over 10 cells is 0.2 m2/s:\n%s" % bci)

    manifest = S.load_manifest(os.path.join(folder, "sensitivity.json"))
    area = dict((r["label"], r["summary"]["flooded_ha"]) for r in manifest["runs"])
    check(area["n0.02_q20"] > area["n0.02_q5"], "more inflow should flood more: %r" % area)
    check(manifest["effects"]["flooded_ha"]["inflow"]["relative"] > 0, manifest["effects"])
    freq = gdal.Open(out["FREQUENCY"]).ReadAsArray()
    check(freq.max() == 1.0 and 0 < freq[freq > 0].min() < 1.0,
          "some cells flood in every run and some in only a few")
    print("  sensitivity: 2 x 2 roughness x inflow, areas and maps OK")
    print("\n".join("    " + line for line in out["REPORT"].splitlines()))

    # an outline traced from one run must calibrate back to that run, reusing all four
    target = os.path.join(folder, "runs", "n0.1_q20", "results", "res.max")
    observed, cells = _outline(target, 0.05)
    scored = dict(base, OBSERVED=observed)
    out = processing.run("lisfloodfp:sensitivity", scored)
    manifest = S.load_manifest(os.path.join(folder, "sensitivity.json"))
    reused = [r["label"] for r in manifest["runs"] if r["message"].startswith("Reused")]
    check(len(reused) == 4, "rescoring should not rerun the model: %r" % reused)
    runs = dict((r["label"], r) for r in manifest["runs"])
    check(runs["n0.1_q20"]["scores"]["csi"] == 1.0 and
          runs["n0.1_q20"]["scores"]["hits"] == cells, runs["n0.1_q20"]["scores"])
    check(out["BEST_SCORE"] == 1.0 and out["BEST_INFLOW"] == 20.0, out)
    check(runs["n0.02_q5"]["scores"]["csi"] < 1.0, "a different run cannot match exactly")
    agreement = os.path.join(folder, runs["n0.02_q5"]["agreement"])
    codes = gdal.Open(agreement).ReadAsArray()
    check(set(codes.ravel().tolist()) <= {1, 2, 3, 4} and (codes == 4).any(),
          "the low-inflow run should miss some of the observed flood")
    rows = list(csv.DictReader(open(out["TABLE"])))
    check(len(rows) == 4 and float([r for r in rows if r["rank"] == "1"][0]["csi"]) == 1.0,
          rows)
    print("  calibration: outline from n = 0.1, 20 m3/s ranks it first, CSI 1 OK")

    # a Manning's grid cannot be varied by a single floodplain n
    try:
        processing.run("lisfloodfp:sensitivity", dict(base, MANNING=dem,
                                                      FOLDER=os.path.join(work, "x")))
        check(False, "Manning's n values with a Manning's grid must be refused")
    except Exception as exc:
        check("multipliers" in str(exc), str(exc))

    # the comparison on its own agrees, and finds the deck's DEM by itself
    res = processing.run("lisfloodfp:performance", {
        "DEPTH": os.path.join(folder, "runs", "n0.02_q5", "results", "res.max"),
        "OBSERVED": observed, "THRESHOLD": 0.05,
        "OUTPUT_MAP": os.path.join(work, "agreement.tif"),
        "OUTPUT_CSV": os.path.join(work, "stats.csv")})
    check(abs(res["CSI"] - runs["n0.02_q5"]["scores"]["csi"]) < 1e-9,
          "%r vs %r" % (res["CSI"], runs["n0.02_q5"]["scores"]))
    check(os.path.exists(res["OUTPUT_MAP"]) and os.path.exists(res["OUTPUT_CSV"]), res)
    print("  performance: the same run scored on its own agrees OK")


def test_performance_statistics_by_hand():
    """Known depth grid and outline: every count, and so every statistic, by hand."""
    import processing
    import numpy as np
    from osgeo import gdal
    work = tempfile.mkdtemp(prefix="lf_it_perf_")
    n, cs, x0, y0 = 10, 10.0, 400000.0, 300000.0
    # flooded (0.5 m) in columns 0-3, shallow (0.05 m) in column 4, dry beyond
    depth = _dem(work, n, n, cs, x0, y0,
                 lambda xx, yy: np.where(xx < 4, 0.5, np.where(xx == 4, 0.05, 0.0)),
                 name="depth")
    # observed: columns 2-5 of the top 5 rows
    observed = QgsVectorLayer("Polygon?crs=EPSG:27700", "observed", "memory")
    f = QgsFeature()
    top = y0 + n * cs
    f.setGeometry(QgsGeometry.fromWkt(
        "POLYGON((%f %f, %f %f, %f %f, %f %f, %f %f))"
        % (x0 + 2 * cs, top, x0 + 6 * cs, top, x0 + 6 * cs, top - 5 * cs,
           x0 + 2 * cs, top - 5 * cs, x0 + 2 * cs, top)))
    observed.dataProvider().addFeature(f)
    QgsProject.instance().addMapLayer(observed, False)
    res = processing.run("lisfloodfp:performance", {
        "DEPTH": depth, "OBSERVED": observed, "THRESHOLD": 0.1,
        "OUTPUT_MAP": os.path.join(work, "agreement.tif")})
    # hits: cols 2-3 x 5 rows = 10; false alarms: cols 0-3 x 10 rows - 10 = 30;
    # misses: cols 4-5 x 5 rows = 10; correct negatives: 100 - 50 = 50
    counts = [res[k] for k in ("HITS", "FALSE_ALARMS", "MISSES", "CORRECT_NEGATIVES")]
    check(counts == [10, 30, 10, 50], counts)
    check(abs(res["CSI"] - 0.2) < 1e-9 and abs(res["HIT_RATE"] - 0.5) < 1e-9 and
          abs(res["PRECISION"] - 0.25) < 1e-9 and abs(res["ERROR_BIAS"] - 3.0) < 1e-9, res)
    codes = gdal.Open(res["OUTPUT_MAP"]).ReadAsArray()
    check(codes[0, 2] == 2 and codes[9, 0] == 3 and codes[0, 5] == 4 and codes[9, 9] == 1,
          codes)
    print("  performance: counts and statistics by hand OK")


def test_flow_animation_export():
    """Velocity signs are read as the model writes them, and every source agrees.

    The y axis is the one to watch: rows run north to south, so a file that is read the
    wrong way up still looks like a flood, with the water running uphill. The storage
    cell and FV1 solvers write opposite signs.
    """
    import json
    import re
    import processing
    import numpy as np
    from lisflood_fp.algs.alg_build_model import OUTPUTS, SOLVERS
    from lisflood_fp.core import flow as F
    work = tempfile.mkdtemp(prefix="lf_it_flow_")
    n, cs, x0, y0 = 40, 10.0, 400000.0, 300000.0
    keys = [key for key, _ in OUTPUTS]
    outputs = [keys.index(k) for k in ("depth", "velocity", "discharge")]
    # the same valley, falling to the west and then to the south
    falls = {
        "west": (lambda xx, yy: 10.0 + xx * 0.05 + abs(yy - n / 2.0) * 0.08,
                 ["E", str(y0 + 15 * cs), str(y0 + 25 * cs), "QFIX", "20",
                  "W", str(y0), str(y0 + n * cs), "FREE", ""]),
        "south": (lambda xx, yy: 10.0 + (n - yy) * 0.05 + abs(xx - n / 2.0) * 0.08,
                  ["N", str(x0 + 15 * cs), str(x0 + 25 * cs), "QFIX", "20",
                   "S", str(x0), str(x0 + n * cs), "FREE", ""]),
    }
    solvers = [key for key, _ in SOLVERS]
    for way, solver in (("west", ""), ("south", ""), ("south", "fv1")):
        builder, edges = falls[way]
        dem = _dem(work, n, n, cs, x0, y0, builder, name=way + solver)
        QgsProject.instance().addMapLayer(dem, False)
        deck = os.path.join(work, "deck_" + way + solver)
        processing.run("lisfloodfp:simulate", {
            "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
            "MANNING_VALUE": 0.03, "EDGE_BOUNDARIES": edges,
            "SIM_TIME": 1200, "SAVEINT": 200, "SOLVER": solvers.index(solver),
            "OUTPUTS": outputs, "OUTPUT": deck})
        results = os.path.join(deck, "results")

        run = F.Run(results)
        check(run.source == F.VELOCITY, "the model's own velocities should be used")
        number = run.numbers[-1]
        depth = run.depth(number)
        wet = depth > 0.1
        check(wet.sum() > 50, "the valley should be flooded")
        u, v = run.velocity(number, depth)
        along = -u if way == "west" else v
        check(np.median(along[wet]) > 0.2, "water should run %s, median %.3f m/s"
              % (way, np.median(along[wet])))
        speed = np.hypot(u, v)[wet]
        for source, closeness in ((F.DISCHARGE, 0.1), (F.ESTIMATE, 0.5)):
            run.source = source
            a, b = run.velocity(number, depth)
            off = np.median(np.hypot(a - u, b - v)[wet]) / np.median(speed)
            check(off < closeness, "%s: %.0f%% away from the model" % (source, 100 * off))

        page = os.path.join(work, way + ".html")
        out = processing.run("lisfloodfp:exportflow", {
            "FOLDER": results, "TITLE": "Falls " + way, "OUTPUT": page})
        text = open(page, encoding="utf-8").read()
        meta = json.loads(re.search(r'id="meta">(.*?)</script>', text, re.S).group(1))
        check(meta["title"] == "Falls " + way and meta["times"][-1] == 1200, meta["times"])
        check(out["SIZE_MB"] > 0 and out["SOURCE"], out)
        print("  flow animation: %s water runs %s, %.1f m/s, three sources agree OK"
              % (solver or "storage cell", way, np.median(speed)))

    # 8 m3/s stays within a 10 m wide channel, and the grids hold none of it
    rivers = QgsVectorLayer("LineString?crs=EPSG:27700", "flow_channel", "memory")
    rivers.dataProvider().addAttributes(
        [QgsField(name, QVariant.Double) for name in ("width", "manning", "bed_up", "bed_dn")]
        + [QgsField(name, QVariant.String) for name in ("bc_up", "up_value", "bc_dn")])
    rivers.updateFields()
    f = QgsFeature(rivers.fields())
    f.setGeometry(QgsGeometry.fromPolylineXY([
        QgsPointXY(x0 + 200, y0 + 395), QgsPointXY(x0 + 220, y0 + 200), QgsPointXY(x0 + 200, y0 + 5)]))
    f.setAttributes([10.0, 0.035, 9.0, 7.2, "QFIX", "8.0", "FREE"])
    rivers.dataProvider().addFeature(f)
    dem = _dem(work, n, n, cs, x0, y0, falls["south"][0], name="channel")
    for layer in (rivers, dem):
        QgsProject.instance().addMapLayer(layer, False)
    deck = os.path.join(work, "deck_channel")
    processing.run("lisfloodfp:simulate", {
        "DEM": dem, "CRS": QgsCoordinateReferenceSystem("EPSG:27700"),
        "MANNING_VALUE": 0.03, "RIVER": rivers, "RIVER_WIDTH": "width",
        "RIVER_MANNING": "manning", "RIVER_BED_UP": "bed_up", "RIVER_BED_DN": "bed_dn",
        "RIVER_BC_UP": "bc_up", "RIVER_BC_UP_VALUE": "up_value", "RIVER_BC_DN": "bc_dn",
        "SIM_TIME": 1200, "SAVEINT": 200, "SOLVER": 0, "OUTPUTS": outputs, "OUTPUT": deck})
    run = F.Run(os.path.join(deck, "results"))
    depth = run.depth(run.numbers[-1])
    u, v = run.velocity(run.numbers[-1], depth)
    r, c = run.channel["row"], run.channel["col"]
    carried = np.median((10.0 * depth * np.hypot(u, v))[r, c])
    check(run.burned and abs(carried - 8.0) < 0.8 and np.median(v[r, c]) > 0,
          "the channel should carry 8 m3/s south, not %.2f" % carried)
    out = processing.run("lisfloodfp:exportflow", {
        "FOLDER": os.path.join(deck, "results"), "OUTPUT": os.path.join(work, "channel.html")})
    print("  flow animation: a channel fed 8 m3/s carries %.1f m3/s OK" % carried)


if __name__ == "__main__":
    app, _provider = _start()
    failures = 0
    for test in (test_point_inflow_hydrograph, test_channel_network_with_tributary,
                 test_infiltration_removes_the_requested_depth,
                 test_infiltration_is_refused_where_the_model_would_drop_it,
                 test_wall_holds_then_overtops, test_pond_on_a_slope_keeps_its_volume,
                 test_leaky_dam_backs_the_stream_up,
                 test_areas_change_infiltration_and_roughness,
                 test_culverts_and_flap_valves,
                 test_culvert_through_a_bank_and_into_a_channel, test_spillway_and_gap,
                 test_ground_changes_and_relief_channel, test_awkward_geometries,
                 test_features_are_refused_where_the_model_would_lose_them,
                 test_compare_with_and_without_features,
                 test_emulator_trains_and_predicts,
                 test_emulator_rainfall_without_a_profile_is_constant,
                 test_emulator_two_variables, test_forecast_page_export,
                 test_gem15_terrain_builds_a_model, test_era5_rainfall_drives_the_model,
                 test_rainfall_services_through_a_stand_in,
                 test_roughness_multiplier_scales_every_roughness,
                 test_sensitivity_and_calibration, test_performance_statistics_by_hand,
                 test_flow_animation_export):
        try:
            test()
        except AssertionError as exc:
            failures += 1
            print("  FAIL %s: %s" % (test.__name__, exc))
    print("integration: %s" % ("all passed" if not failures else "%d FAILED" % failures))
    app.exitQgis()
    sys.exit(1 if failures else 0)
