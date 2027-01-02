"""The Reel, in the real QGIS application, run by run_app.py.

Sets up Carlisle on its terrain (reel_prep.py), shows where rainfall comes from, runs a
made-up flood down the Eden for real, steps through it, exports the 3D flow animation,
compares it with and without a made-up flood scheme, calibrates roughness against a made-up outline, trains a rainfall emulator, predicts a
storm with it and exports the forecast web page. pages.js then films the two web pages.
"""
import json
import os
import shutil
import sys
import time

HERE = os.environ["FILM_SCRIPTS"]  # QGIS runs --code scripts without a __file__
sys.path.insert(0, HERE)

import qgis.utils  # noqa: E402
from qgis.core import QgsProject, QgsRectangle  # noqa: E402
from qgis.PyQt.QtCore import QDateTime, Qt  # noqa: E402
from qgis.PyQt.QtWidgets import QTableWidgetItem  # noqa: E402
from qgis.utils import iface  # noqa: E402

import style  # noqa: E402
from capture import (OUT, W, H, build_and_run, canvas, dock, grab_frames, main, map_rect, note,  # noqa: E402
                     open_temporal, plugin_button, popup, rect, run, runs, scroll_to, scroll_to_top,
                     settle, snap, toolbox)

DECK = style.DECKS + "/carlisle"
CELL, HOURS, SAVEINT = 10, 18, 900
CITY = QgsRectangle(338750, 555540, 340650, 557480)  # the full height, so no white shows
with open(os.path.join(style.CARLISLE, "info.json")) as handle:
    INFO = json.load(handle)
LIDAR = INFO["cell"] < 5
DEM_NAME = "EA LiDAR terrain (%g m)" % INFO["cell"] if LIDAR else "GEM-15 terrain (15 m)"


def edges(panel, rows):
    panel.edges.setRowCount(0)
    for r, row in enumerate(rows):
        panel.edges.insertRow(r)
        for c, text in enumerate(row):
            panel.edges.setItem(r, c, QTableWidgetItem(str(text)))


INFLOW = ("E", *INFO["inflow"], "QVAR", "eden")
OUTFLOW = ("W", *INFO["outflow"], "FREE", "")


def made_up_outline(dem, table):
    """An outline to calibrate against: the same flood with a roughness the test does not
    try and a little less water, its edge smoothed as a hand-drawn one would be."""
    import processing
    path = os.path.join(style.CARLISLE, "outline.gpkg")
    if os.path.exists(path):
        return
    folder = os.path.join(style.CARLISLE, "outline-run")
    params = {"DEM": dem, "CELLSIZE": CELL, "MANNING_VALUE": 0.047, "TIMESERIES": table,
              "EDGE_BOUNDARIES": [str(v) for v in INFLOW + OUTFLOW], "SIM_TIME": HOURS * 3600,
              "SAVEINT": 3600, "OUTPUTS": [0], "INFLOW_PEAK": 0.94 * INFO["peak"], "OUTPUT": folder}
    processing.run("lisfloodfp:simulate", params)
    root = QgsProject.instance().layerTreeRoot()
    for group in root.findGroups():  # simulate loads its results: this run's are not for show
        QgsProject.instance().removeMapLayers([n.layerId() for n in group.findLayers()])
        root.removeChildNode(group)
    wet = processing.run("gdal:rastercalculator", {
        "INPUT_A": os.path.join(folder, "results", "res.max"), "BAND_A": 1, "FORMULA": "A>0.15",
        "NO_DATA": 0, "RTYPE": 0, "OUTPUT": "TEMPORARY_OUTPUT"})["OUTPUT"]
    shapes = processing.run("gdal:polygonize", {"INPUT": wet, "BAND": 1, "FIELD": "DN",
                                                "OUTPUT": "TEMPORARY_OUTPUT"})["OUTPUT"]
    steps = [("native:assignprojection", {"CRS": "EPSG:27700"}), ("native:fixgeometries", {}),
             ("native:extractbyexpression", {"EXPRESSION": "DN = 1 and $area > 20000"}),
             ("native:deleteholes", {"MIN_AREA": 5000}),
             ("native:simplifygeometries", {"METHOD": 0, "TOLERANCE": 12}),
             ("native:smoothgeometry", {"ITERATIONS": 2, "OFFSET": 0.25, "MAX_ANGLE": 180}),
             ("native:fixgeometries", {}), ("native:dissolve", {})]
    for i, (name, extra) in enumerate(steps):
        target = path if i == len(steps) - 1 else "TEMPORARY_OUTPUT"
        shapes = processing.run(name, dict(extra, INPUT=shapes, OUTPUT=target))["OUTPUT"]


def wait_for(tab, limit=1500):
    started = time.time()
    while tab.task is not None and time.time() - started < limit:
        yield 0.5


def only(group_name, prefixes):
    """Show just the layers of a group whose names start with one of *prefixes*."""
    group = QgsProject.instance().layerTreeRoot().findGroup(group_name)
    for node in group.findLayers():
        node.setItemVisibilityChecked(node.layer().name().startswith(tuple(prefixes)))
        node.setExpanded(False)
    return group


def hide(group_name):
    group = QgsProject.instance().layerTreeRoot().findGroup(group_name)
    if group is not None:
        group.setItemVisibilityCheckedRecursive(False)
        group.setExpanded(False)


def for_the_docs(panel):
    """What only the docs show: a GEM-15 download, the toolbox and the build tool."""
    hide("LISFLOOD-FP emulator")
    panel.tabs.setCurrentIndex(0)
    scroll_to(panel, panel.dem_combo)
    canvas.setExtent(CITY)
    yield 1.0
    panel._download_gem15(path=style.DECKS + "/gem15_dtm.tif")  # the button, less its file dialog
    started = time.time()
    while not panel.gem15_button.isEnabled() and time.time() - started < 240:
        yield 0.5
    yield 2.0
    note("gem15", panel.gem15_status.text())
    iface.messageBar().clearWidgets()
    rect("gem15_canvas", canvas)
    snap("50_gem15")
    panel.hide()
    box, _view = toolbox("lisflood")
    yield 0.5
    rect("toolbox", box)
    snap("51_toolbox")
    import processing
    dialog = processing.createAlgorithmDialog("lisfloodfp:buildbinary", {"SOURCE_DIR": "/home/me/LISFLOOD-FP"})
    dialog.resize(900, 560)
    dialog.show()
    yield 1.0
    dialog.grab().save(os.path.join(OUT, "build-tool.png"))
    dialog.close()
    yield 0.2


def script():
    shutil.rmtree(style.DECKS, ignore_errors=True)
    main.resize(W, H)
    dock("Browser").hide()
    layers = style.load_carlisle(DEM_NAME)
    dem, table = layers[DEM_NAME], layers["Hydrograph (made up)"]
    made_up_outline(dem, table)
    observed = style.outline()
    assert observed.isValid(), "outline"
    for node in QgsProject.instance().layerTreeRoot().findLayers():
        node.setExpanded(False)
    main.resizeDocks([dock("Layers")], [300], Qt.Orientation.Horizontal)
    full = dem.extent()
    canvas.setExtent(full)
    canvas.refresh()
    yield 2.5
    iface.messageBar().clearWidgets()
    plugin = qgis.utils.plugins["lisflood_fp"]
    plugin_button(plugin)
    rect("canvas", canvas)
    map_rect("city", CITY)
    map_rect("dem_map", full)
    snap("00_project")

    plugin.action.trigger()
    yield 1.0
    panel = plugin.dock
    main.resizeDocks([panel], [600], Qt.Orientation.Horizontal)
    canvas.setExtent(CITY)
    canvas.refresh()
    yield 1.5
    iface.messageBar().clearWidgets()
    rect("panel", panel)
    panel.dem_combo.setLayer(dem)
    panel.cellsize.setValue(CELL)
    panel.manning_value.setValue(0.05)
    rect("dem", panel.dem_combo)
    rect("gem15", panel.gem15_button)
    rect("cellsize", panel.cellsize)
    rect("tabs", panel.tabs.tabBar())
    snap("05_panel")

    # Boundaries: the Eden in at one edge, out at the other.
    panel.ts_table.setLayer(table)
    edges(panel, [INFLOW, OUTFLOW])
    panel.edges.resizeColumnsToContents()
    scroll_to_top(panel, panel.bc_points.parentWidget(), 60)
    rect("boundaries", panel.bc_points.parentWidget())
    rect("edges", panel.edges)
    snap("08_edges")

    # Rainfall: where it comes from, and when.
    box = panel.rain.parentWidget()
    scroll_to_top(panel, box, 60)
    panel.rain_start.setDateTime(QDateTime.fromString("2015-12-04T12:00:00Z", Qt.DateFormat.ISODate))
    panel.rain_hours.setValue(48)
    settle()
    rect("rain_box", box)
    rect("rain_source", panel.rain_source)
    rect("rain_start", panel.rain_start)
    rect("cds_key", panel.cds_key_button)
    rect("rain_button", panel.rain_button)
    snap("09_rain")
    snap("09_rain_open", overlays=[popup(panel.rain_source)])
    panel.rain_source.hidePopup()
    panel.rain_source.setCurrentIndex(1)
    settle()
    snap("09_rain_era5")
    panel.rain_source.setCurrentIndex(0)

    # Run control, then the run itself.
    scroll_to(panel, panel.run_button, 20)
    panel.sim_time.setValue(HOURS * 3600)
    panel.saveint.setValue(SAVEINT)
    panel.outputs.setCurrentIndex(2)
    panel.deck_widget.setFilePath(DECK)
    settle()
    bar = panel.tabs.widget(0).verticalScrollBar()
    bar.setValue(bar.maximum())
    settle()
    rect("run_control", panel.sim_time.parentWidget())
    rect("outputs", panel.outputs)
    rect("run_button", panel.run_button)
    snap("13_deck")
    yield from build_and_run(panel, every=3.0, limit=900, panel_only=True)
    yield 1.5
    group = only("LISFLOOD-FP: res", ["Maximum depth"])
    group.setExpanded(True)
    canvas.refresh()
    yield 1.5
    snap("20_done", status=panel.status.text())

    # Through time.
    only("LISFLOOD-FP: res", ["Water depth"])
    panel.hide()
    dock("Layers").hide()
    yield from open_temporal(SAVEINT // 60)
    canvas.setExtent(full)
    canvas.temporalController().setCurrentFrameNumber(0)
    yield 1.5
    rect("canvas_wide", canvas)
    map_rect("full_wide", full)
    map_rect("city_wide", CITY)
    yield from grab_frames(HOURS * 3600 // SAVEINT + 1)
    dock("Temporal Controller").hide()
    dock("Layers").show()
    panel.show()
    canvas.setExtent(CITY)
    only("LISFLOOD-FP: res", ["Maximum depth"])

    # The flow animation, from the Run tab.
    panel.tabs.setCurrentIndex(1)
    yield 0.5
    rect("flow_box", panel.flow_button.parentWidget())
    rect("flow_button", panel.flow_button)
    snap("25_flow_before")
    panel._export_flow(path=DECK + "/flow-animation.html")  # the button, less its file dialog
    while panel._flow is not None:
        yield 0.5
    shutil.copy(DECK + "/flow-animation.html", os.path.join(OUT, "flow.html"))
    snap("26_flow_done")
    hide("LISFLOOD-FP: res")

    # A made-up flood scheme: the model with it and without it.
    scheme = style.scheme()
    for layer in reversed(list(scheme.values())):
        QgsProject.instance().addMapLayer(layer, False)
        QgsProject.instance().layerTreeRoot().insertLayer(0, layer).setExpanded(False)
    panel.tabs.setCurrentIndex(0)
    for name, layer in scheme.items():
        panel.feature_layers[name][0].setLayer(layer)
    yield 1.0
    box = panel.compare_button.parentWidget()
    scroll_to_top(panel, box, 30)
    rect("features_box", box)
    for name in scheme:
        picker, fields = panel.feature_layers[name]
        rect("feature_" + name.lower(), picker)
        rect("fields_" + name.lower(), next(iter(fields.values()))[0].parentWidget())
    snap("27_scheme")
    scroll_to(panel, panel.compare_button, 60)
    rect("compare_button", panel.compare_button)
    snap("27_compare")
    panel.compare_button.click()
    yield 1.0
    rect("compare_status", panel.status)
    snap("28_comparing")
    while panel._comparison is not None:
        yield 0.5
    yield 1.5
    bar = panel.log.verticalScrollBar()
    bar.setValue(bar.maximum())
    change = QgsProject.instance().mapLayersByName("Change in maximum depth (m)")[0]
    root = QgsProject.instance().layerTreeRoot()
    root.findLayer(change.id()).setExpanded(False)
    for layer in scheme.values():  # the scheme stays on top of the map of what it does
        node = root.findLayer(layer.id())
        root.insertChildNode(0, node.clone())
        root.removeChildNode(node)
    canvas.refresh()
    yield 1.5
    rect("compare_log", panel.log)
    map_rect("city_change", CITY)
    snap("29_compared", status=panel.status.text())
    shutil.copy(DECK + "/comparison/comparison.csv", os.path.join(OUT, "comparison.csv"))
    for name, layer in scheme.items():
        panel.feature_layers[name][0].setLayer(None)
    for layer in [change, *scheme.values()]:
        root.findLayer(layer.id()).setItemVisibilityChecked(False)

    # Calibration: five roughness values against the outline.
    QgsProject.instance().addMapLayer(observed, False)
    QgsProject.instance().layerTreeRoot().insertLayer(0, observed)
    tab = panel.calibration
    panel.tabs.setCurrentIndex(3)
    panel.outputs.setCurrentIndex(0)
    panel.saveint.setValue(3600)
    tab.vary.setCurrentIndex(0)
    tab.roughness.set_design("n", 0.03, 0.07, 5)
    tab.observed.setLayer(observed)
    tab.folder.setFilePath(style.DECKS + "/calibration")
    yield 1.0
    rect("cal_params", tab.vary.parentWidget())
    rect("cal_roughness", tab.roughness)
    rect("cal_observed", tab.observed.parentWidget())
    snap("30_cal")
    tab.run_button.click()
    yield 1.0
    yield from wait_for(tab)
    yield 1.5
    scroll_to_top(panel, tab.summary.parentWidget(), 30, tab=3)
    tab.table.resizeColumnsToContents()
    rect("cal_results", tab.summary.parentWidget())
    rect("cal_table", tab.table)
    note("calibration", tab.summary.text())
    runs["calibration"] = tab.summary.text()
    name = "LISFLOOD-FP calibration"
    only(name, ["Agreement"])
    map_rect("city_panel", CITY)
    rect("canvas_panel", canvas)
    canvas.refresh()
    yield 1.5
    snap("32_cal_done")
    tab._load_maps()
    only(name, ["Fraction"])
    yield 1.5
    snap("33_fraction")
    hide(name)
    shutil.copy(style.DECKS + "/calibration/results.csv", os.path.join(OUT, "calibration.csv"))

    # The emulator: rain on every cell for three hours, no river. Some of it soaks in, or the
    # forecast page would flag a flood in the real Carlisle for any wet afternoon.
    QgsProject.instance().layerTreeRoot().findLayer(observed.id()).setItemVisibilityChecked(False)
    tab = panel.emulator
    panel.tabs.setCurrentIndex(0)
    edges(panel, [OUTFLOW])
    panel.ts_table.setLayer(None)
    panel.sim_time.setValue(3 * 3600)
    panel.infiltration.setValue(5)
    panel.tabs.setCurrentIndex(2)
    tab.variables.setCurrentIndex([i for i in range(tab.variables.count())
                                   if "ainfall" in tab.variables.itemText(i)
                                   and "nflow" not in tab.variables.itemText(i)][0])
    tab.rain.set_design("mm/hr", 0, 40, 5, "log")
    tab.folder.setFilePath(style.DECKS + "/emulator")
    yield 1.0
    rect("emu_params", tab.variables.parentWidget())
    rect("emu_rain", tab.rain)
    rect("emu_train", tab.train_button)
    snap("40_emu")
    tab.train_button.click()
    yield 1.0
    yield from wait_for(tab)
    tab.compare_button.click()
    yield 1.0
    yield from wait_for(tab)
    note("emulator", tab.summary.text())
    scroll_to_top(panel, tab.table.parentWidget(), 30, tab=2)
    rect("emu_table", tab.table)
    snap("42_emu_table")
    box = tab.predict_button.parentWidget()
    scroll_to_top(panel, box, 30, tab=2)
    rect("emu_predict", box)
    rect("emu_value", tab.r_value)
    rect("emu_button", tab.predict_button)
    for rate in (12, 25, 35):
        tab.r_value.setValue(rate)
        started = time.time()
        tab.predict_button.click()
        runs["predict_%d" % rate] = time.time() - started
        for node in QgsProject.instance().layerTreeRoot().findGroup("LISFLOOD-FP emulator").findLayers():
            node.setExpanded(False)
        yield 1.0
        snap("43_predict_%d" % rate)
    box = tab.export_button.parentWidget()
    tab.page_title.setText("Carlisle surface water (demonstration)")
    tab.page_alert.setValue(25)
    tab.page_folder.setFilePath(style.DECKS + "/forecast")
    scroll_to_top(panel, box, 30, tab=2)
    rect("page_box", box)
    rect("page_button", tab.export_button)
    snap("45_page")
    tab.export_button.click()
    yield 1.0
    yield from wait_for(tab)
    yield 0.5
    snap("46_page_done")
    shutil.copytree(style.DECKS + "/forecast", os.path.join(OUT, "page"), dirs_exist_ok=True)

    shutil.copy(os.path.join(DECK, "results", "res.max"), os.path.join(OUT, "res.max"))
    yield from for_the_docs(panel)
    runs["info"] = dict(INFO, cell_model=CELL, hours=HOURS, saveint=SAVEINT, lidar=LIDAR)
    # so a capture that stops early is not mistaken for a whole one
    runs["finished"] = True


run(script(), timeout=3400)
