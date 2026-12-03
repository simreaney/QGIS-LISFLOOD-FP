"""The panel's Calibration tab: sensitivity tests, calibration and performance statistics.

The test runs the Processing algorithm `lisfloodfp:sensitivity` as a background task,
and the single comparison runs `lisfloodfp:performance`, so the panel and the toolbox
share one code path. The model set-up comes from the Model tab; this tab adds the
ranges of roughness and inflow, and the observed flood extent.
"""

import os

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem,
                       QgsMapLayerProxyModel, QgsProcessingAlgRunnerTask,
                       QgsProcessingContext, QgsProject, QgsRasterLayer)
from qgis.gui import QgsFileWidget, QgsMapLayerComboBox
from qgis.PyQt.QtCore import QCoreApplication, Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                                 QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                                 QPlainTextEdit, QProgressBar, QPushButton, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout, QWidget)

from ..algs import alg_sensitivity as AS
from ..core import performance as P
from ..core import sensitivity as S
from ..gis import settings
from ..gis.loader import (SPREAD_RAMP, load_raster, style_contingency, style_fraction,
                          style_ramp)
from ..qt_compat import enum_value, monospace_font
from .widgets import RangeRow, TaskFeedback

GROUP = "LISFLOOD-FP calibration"
#: starting ranges for each way of giving roughness: (unit, lo, hi, runs, spacing)
ROUGHNESS_DESIGNS = {"manning": ("n", 0.02, 0.10, 5, "even"),
                     "scale": ("x", 0.5, 2.0, 5, "log")}


class CalibrationTab(QWidget):
    def __init__(self, dock):
        super(CalibrationTab, self).__init__()
        self.dock = dock
        self.iface = dock.iface
        self.task = self.context = self.feedback = self._alg = None
        self.path = None                 # the open sensitivity.json
        self.manifest = None
        self._build_ui()
        self._vary_changed()
        self._show_results()

    # -- construction ----------------------------------------------------
    def _build_ui(self):
        outer = QVBoxLayout(self)

        box = QGroupBox(self.tr("Parameters to test"))
        form = QFormLayout(box)
        self.vary = QComboBox()
        self.vary.addItems([self.tr(label) for label in AS.VARY_LABELS])
        self.vary.currentIndexChanged.connect(self._vary_changed)
        form.addRow(self.tr("Vary"), self.vary)
        self.mode = QComboBox()
        self.mode.addItem(self.tr("Floodplain Manning's n"), "manning")
        self.mode.addItem(self.tr("Multiplier of all roughness"), "scale")
        self.mode.setToolTip(self.tr(
            "Manning's n replaces the uniform floodplain value; channel n is unchanged. "
            "A multiplier scales all roughness -- the Manning's n grid, the uniform "
            "value and channel n -- keeping a roughness map's pattern. With a Manning's "
            "n grid on the Model tab, use the multiplier."))
        self.mode.currentIndexChanged.connect(self._mode_changed)
        form.addRow(self.tr("Roughness as"), self.mode)
        unit, lo, hi, n, spacing = ROUGHNESS_DESIGNS["manning"]
        self.roughness = RangeRow(unit, lo, hi, n, self.tr, decimals=3)
        self.roughness.set_design(unit, lo, hi, n, spacing)
        form.addRow(self.tr("Roughness"), self.roughness)
        self.inflow = RangeRow("m³/s", 50.0, 250.0, 5, self.tr)
        form.addRow(self.tr("Inflow"), self.inflow)
        for row in (self.roughness, self.inflow):
            row.changed.connect(self._count_runs)
        note = QLabel(self.tr(
            "Uses everything on the Model tab. Every roughness value is run with every "
            "inflow. Each inflow sets the combined peak of the discharge boundaries, "
            "keeping their hydrograph shapes."))
        note.setWordWrap(True)
        form.addRow(note)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Observed flood extent"))
        form = QFormLayout(box)
        self.observed = self._polygon_combo()
        self.observed.setToolTip(self.tr(
            "Polygons of the maximum flood extent seen, e.g. from aerial or satellite "
            "images or wrack marks. Optional for the sensitivity test; needed to "
            "calibrate and to compute performance statistics."))
        form.addRow(self.tr("Observed extent"), self.observed)
        self.area = self._polygon_combo()
        self.area.setToolTip(self.tr(
            "Optional: compare only inside these polygons, e.g. the area an image "
            "covered, or the floodplain without the permanent river channel."))
        form.addRow(self.tr("Evaluate within"), self.area)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.0, 10.0)
        self.threshold.setDecimals(2)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(P.DEFAULT_THRESHOLD)
        self.threshold.setSuffix(" m")
        self.threshold.setToolTip(self.tr(
            "A cell counts as flooded when its maximum depth reaches this."))
        form.addRow(self.tr("Flood depth"), self.threshold)
        self.measure = QComboBox()
        for key, label in P.MEASURES:
            self.measure.addItem(self.tr(label), key)
        self.measure.setToolTip(self.tr(
            "CSI ignores the dry land both agree on, so it does not reward a large dry "
            "domain; it is the usual measure for calibrating flood models."))
        form.addRow(self.tr("Rank runs by"), self.measure)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Sensitivity test and calibration"))
        form = QFormLayout(box)
        self.folder = QgsFileWidget()
        self.folder.setStorageMode(QgsFileWidget.GetDirectory)
        self.folder.fileChanged.connect(self._folder_changed)
        form.addRow(self.tr("Folder"), self.folder)
        self.reuse = QCheckBox(self.tr("Reuse completed runs (resume, or rescore)"))
        self.reuse.setChecked(True)
        self.reuse.setToolTip(self.tr(
            "Skip any run whose deck is identical to one that already completed in this "
            "folder. A cancelled test carries on where it stopped, and a new observed "
            "extent or flood depth rescores the runs without running the model."))
        form.addRow(self.reuse)
        row = QHBoxLayout()
        self.run_button = QPushButton(self.tr("Run"))
        self.run_button.clicked.connect(self._run)
        self.cancel_button = QPushButton(self.tr("Cancel"))
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)
        row.addWidget(self.run_button); row.addWidget(self.cancel_button); row.addStretch()
        form.addRow(row)
        self.progress = QProgressBar()
        form.addRow(self.progress)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Results"))
        vbox = QVBoxLayout(box)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        vbox.addWidget(self.summary)
        self.table = QTableWidget(0, 0)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(enum_value(
            QAbstractItemView, "EditTrigger.NoEditTriggers", "NoEditTriggers"))
        self.table.setSelectionBehavior(enum_value(
            QAbstractItemView, "SelectionBehavior.SelectRows", "SelectRows"))
        self.table.setSelectionMode(enum_value(
            QAbstractItemView, "SelectionMode.SingleSelection", "SingleSelection"))
        self.table.setMaximumHeight(200)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        vbox.addWidget(self.table)
        row = QHBoxLayout()
        self.maps_button = QPushButton(self.tr("Load sensitivity maps"))
        self.maps_button.setToolTip(self.tr(
            "The fraction of runs that flood each cell, and the range of its maximum "
            "depth across the runs."))
        self.maps_button.clicked.connect(self._load_maps)
        self.load_run_button = QPushButton(self.tr("Load selected run"))
        self.load_run_button.setToolTip(self.tr(
            "Its maximum depth and, when scored, its agreement with the observed "
            "extent: hits, false alarms and misses."))
        self.load_run_button.clicked.connect(self._load_selected)
        self.csv_button = QPushButton(self.tr("Open table"))
        self.csv_button.setToolTip(self.tr("Every run's statistics, as CSV."))
        self.csv_button.clicked.connect(self._open_csv)
        for w in (self.maps_button, self.load_run_button, self.csv_button):
            row.addWidget(w)
        row.addStretch()
        vbox.addLayout(row)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Performance of one result"))
        form = QFormLayout(box)
        self.depth = QgsMapLayerComboBox()
        self.depth.setFilters(QgsMapLayerProxyModel.RasterLayer)
        self.depth.setAllowEmptyLayer(True)
        self.depth.setCurrentIndex(0)
        self.depth.setToolTip(self.tr(
            "A maximum depth grid, such as a run's 'Maximum depth' layer or an emulator "
            "prediction."))
        form.addRow(self.tr("Modelled depth"), self.depth)
        row = QHBoxLayout()
        self.compare_button = QPushButton(self.tr("Compare with observed extent"))
        self.compare_button.clicked.connect(self._compare)
        row.addWidget(self.compare_button); row.addStretch()
        form.addRow(row)
        note = QLabel(self.tr(
            "Accuracy: CSI, hit rate, F1, overall accuracy and kappa. Precision: the "
            "share of the modelled flood that was observed, and the false alarm ratio. "
            "Bias: whether the model over- or under-predicts. The statistics appear "
            "below, and an agreement map is added to the map."))
        note.setWordWrap(True)
        form.addRow(note)
        outer.addWidget(box)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setFont(monospace_font(10))
        self.log.setMinimumHeight(160)
        outer.addWidget(self.log, 1)

    @staticmethod
    def _polygon_combo():
        combo = QgsMapLayerComboBox()
        combo.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        combo.setAllowEmptyLayer(True)
        combo.setCurrentIndex(0)
        return combo

    # -- design ----------------------------------------------------------
    def _chosen(self):
        return AS.VARY_CHOICES[self.vary.currentIndex()]

    def _vary_changed(self):
        chosen = self._chosen()
        self.roughness.setEnabled("roughness" in chosen)
        self.mode.setEnabled("roughness" in chosen)
        self.inflow.setEnabled("inflow" in chosen)
        self._count_runs()

    def _mode_changed(self):
        self.roughness.set_design(*ROUGHNESS_DESIGNS[self.mode.currentData()])
        self._count_runs()

    def _design(self):
        chosen = self._chosen()
        mode = self.mode.currentData()
        roughness = (S.parse_values(
            self.roughness.values.text(),
            "Manning's n" if mode == "manning" else "A roughness multiplier",
            positive=True) if "roughness" in chosen else None)
        inflows = (S.parse_values(self.inflow.values.text(), "Inflow")
                   if "inflow" in chosen else None)
        return chosen, mode, roughness, inflows

    def _count_runs(self):
        try:
            _, _, roughness, inflows = self._design()
        except S.SensitivityError:
            self.run_button.setText(self.tr("Run"))
            return
        self.run_button.setText(self.tr("Run (%d runs)")
                                % len(S.scenarios(roughness, inflows)))

    # -- results on disk -------------------------------------------------
    def _folder_changed(self, folder):
        path = AS.manifest_path(folder) if folder else None
        self._open(path if path and os.path.exists(path) else None)

    def _open(self, path):
        self.path, self.manifest = None, None
        if path:
            try:
                self.manifest = S.load_manifest(path)
                self.path = path
            except (S.SensitivityError, ValueError, OSError) as exc:
                self._append(str(exc), 2)
        self._show_results()

    def _show_results(self):
        m = self.manifest
        idle = self.task is None
        done = bool(m and m.get("maps"))
        self.maps_button.setEnabled(done)
        self.csv_button.setEnabled(bool(self.path and os.path.exists(
            os.path.join(os.path.dirname(self.path), AS.TABLE))))
        self.run_button.setEnabled(idle)
        self.cancel_button.setEnabled(not idle)
        self.compare_button.setEnabled(idle)
        if not m:
            self.summary.setText(self.tr(
                "No results open. Run a test, or choose a folder that holds one."))
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            self._selection_changed()
            return
        runs = S.completed(m)
        text = self.tr("%d of %d run(s) completed.") % (len(runs), len(m["runs"]))
        if not done:
            text += " " + self.tr("Not summarised yet: run again to carry on.")
        elif m.get("observed"):
            best = next((r for r in runs if r["label"] == m.get("best")), None)
            if best is not None:
                text += " " + self.tr("Best: %s, %s %s.") % (
                    self._parameters(best), P.SHORT[m.get("measure", "csi")],
                    P.fmt(best["scores"][m.get("measure", "csi")]))
        self.summary.setText(text)
        self._fill_table()

    def _parameters(self, run):
        mode = self.manifest.get("roughness_mode", "manning")
        return ", ".join(S.describe_value(v, run.get(v), mode)
                         for v in self.manifest["variables"])

    def _fill_table(self):
        m = self.manifest
        scored = bool(m.get("observed"))
        measure = m.get("measure", "csi")
        mode = m.get("roughness_mode", "manning")
        runs = S.ranked(m["runs"], measure) if scored else S.completed(m)
        columns = []
        if scored:
            columns.append((self.tr("Rank"), None))
        if "roughness" in m["variables"]:
            columns.append((self.tr("n") if mode == "manning" else self.tr("Roughness x"),
                            lambda r: "%g" % r["roughness"]))
        if "inflow" in m["variables"]:
            columns.append((self.tr("Inflow (m³/s)"), lambda r: "%g" % r["inflow"]))
        columns.append((self.tr("Flooded (ha)"),
                        lambda r: "%.2f" % r["summary"]["flooded_ha"]))
        if scored:
            for key, digits in (("csi", 3), ("hit_rate", 3), ("precision", 3),
                                ("error_bias", 2), ("kappa", 3)):
                columns.append((P.SHORT[key],
                                lambda r, k=key, d=digits: P.fmt(r["scores"][k], d)))
        else:
            columns.append((self.tr("Mean depth (m)"),
                            lambda r: "%.3f" % r["summary"]["mean_depth"]))
            columns.append((self.tr("Max depth (m)"),
                            lambda r: "%.3f" % r["summary"]["max_depth"]))
        runs = [r for r in runs if r.get("summary")]
        self.table.clear()
        self.table.setColumnCount(len(columns))
        self.table.setHorizontalHeaderLabels([title for title, _ in columns])
        self.table.setRowCount(len(runs))
        role = enum_value(Qt, "ItemDataRole.UserRole", "UserRole")
        for row, run in enumerate(runs):
            for col, (_, cell) in enumerate(columns):
                text = str(row + 1) if cell is None else cell(run)
                item = QTableWidgetItem(text)
                item.setData(role, run["label"])
                self.table.setItem(row, col, item)
        self.table.horizontalHeader().setSectionResizeMode(enum_value(
            QHeaderView, "ResizeMode.ResizeToContents", "ResizeToContents"))
        if runs:
            self.table.selectRow(0)
        self._selection_changed()

    def _selected_run(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() \
            else []
        if not rows or not self.manifest:
            return None
        item = self.table.item(rows[0].row(), 0)
        if item is None:
            return None
        label = item.data(enum_value(Qt, "ItemDataRole.UserRole", "UserRole"))
        return next((r for r in self.manifest["runs"] if r["label"] == label), None)

    def _selection_changed(self):
        self.load_run_button.setEnabled(self._selected_run() is not None)

    # -- background task --------------------------------------------------
    def _start(self, alg_id, params, done):
        alg = QgsApplication.processingRegistry().createAlgorithmById(alg_id)
        if alg is None:
            self._append("Algorithm %s is not available." % alg_id, 2)
            return
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        feedback = TaskFeedback()
        queued = enum_value(Qt, "ConnectionType.QueuedConnection", "QueuedConnection")
        feedback.logged.connect(self._append, queued)
        feedback.progressChanged.connect(
            lambda value: self.progress.setValue(int(value)), queued)
        task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)

        def finished(ok, results):
            self.task = self.context = self.feedback = self._alg = None
            self._show_results()
            done(ok, results or {})

        task.executed.connect(finished)
        # the task, its context and feedback must outlive this call
        self._alg, self.task, self.context, self.feedback = alg, task, context, feedback
        self.progress.setValue(0)
        self._show_results()
        QgsApplication.taskManager().addTask(task)

    def _cancel(self):
        if self.feedback is not None:
            self.feedback.cancel()
        if self.task is not None:
            self.task.cancel()
        self._append(self.tr("Cancelling after the current step..."), 1)

    # -- actions ---------------------------------------------------------
    def _run(self):
        if not settings.binary_path():
            self._warn(self.tr("No LISFLOOD-FP executable is configured, so the runs "
                               "cannot start. Use Processing > LISFLOOD-FP > Setup."))
            return
        folder = self.folder.filePath()
        if not folder:
            self._warn(self.tr("Choose a folder for the results."))
            return
        try:
            params = self.dock._collect(require_deck=False)
            chosen, mode, roughness, inflows = self._design()
        except (ValueError, S.SensitivityError) as exc:
            self._warn(str(exc))
            return
        params.update({
            "VARY": AS.VARY_CHOICES.index(chosen),
            "ROUGHNESS_MODE": S.MODES.index(mode),
            "ROUGHNESS_VALUES": ", ".join("%g" % v for v in roughness or []),
            "INFLOW_VALUES": ", ".join("%g" % v for v in inflows or []),
            "THRESHOLD": self.threshold.value(),
            "MEASURE": self.measure.currentIndex(),
            "REUSE_RUNS": self.reuse.isChecked(),
            "THREADS": self.dock.threads.value(),
            "FOLDER": folder,
        })
        for key, combo in (("OBSERVED", self.observed), ("AREA", self.area)):
            if combo.currentLayer() is not None:
                params[key] = combo.currentLayer()
        self.log.clear()
        n = len(S.scenarios(roughness, inflows))
        self._append(self.tr("Sensitivity test: %d model run(s).") % n, 0)
        self._start("lisfloodfp:sensitivity", params, self._finished)

    def _finished(self, ok, results):
        self._open(results.get("MANIFEST") or self._existing())
        if not ok:
            self._append(self.tr("The test stopped; see the messages above."), 2)
            return
        if not results.get("FREQUENCY"):
            return
        self.progress.setValue(100)
        best = self._run_by_label(results.get("BEST"))
        if best is not None:
            self._load_run(best)
        else:
            self._load_maps(spread=False)

    def _existing(self):
        folder = self.folder.filePath()
        path = AS.manifest_path(folder) if folder else None
        return path if path and os.path.exists(path) else None

    def _run_by_label(self, label):
        if not label or not self.manifest:
            return None
        return next((r for r in self.manifest["runs"] if r["label"] == label), None)

    def _load_maps(self, checked=False, spread=True):
        if not self.manifest or not self.manifest.get("maps"):
            return
        folder = os.path.dirname(self.path)
        crs = self._crs()
        maps = self.manifest["maps"]
        n = len(S.completed(self.manifest))
        if spread:
            layer = QgsRasterLayer(os.path.join(folder, maps["spread"]),
                                   self.tr("Range of maximum depth over %d runs (m)") % n,
                                   "gdal")
            if layer.isValid():
                layer.setCrs(crs)
                style_ramp(layer, SPREAD_RAMP, transparent_below=1e-3)
                self._add(layer)
        layer = QgsRasterLayer(os.path.join(folder, maps["frequency"]),
                               self.tr("Fraction of %d runs flooded") % n, "gdal")
        if layer.isValid():
            layer.setCrs(crs)
            style_fraction(layer)
            self._add(layer)

    def _load_selected(self):
        run = self._selected_run()
        if run is not None:
            self._load_run(run)

    def _load_run(self, run):
        folder = os.path.dirname(self.path)
        crs = self._crs()
        name = self._parameters(run)
        depth = os.path.join(folder, run["deck"], "results", "res.max")
        if os.path.exists(depth):
            layer = load_raster(depth, self.tr("Maximum depth: %s") % name, crs,
                                kind="depth",
                                min_depth=self.manifest.get("threshold", 0.01))
            self._add(layer)
            if layer is not None:
                self.depth.setLayer(layer)
        if run.get("agreement"):
            layer = QgsRasterLayer(os.path.join(folder, run["agreement"]),
                                   self.tr("Agreement with observed: %s") % name, "gdal")
            if layer.isValid():
                layer.setCrs(crs)
                style_contingency(layer)
                self._add(layer)
                measure = self.manifest.get("measure", "csi")
                self._append(self.tr("%s: %s %s, hit rate %s, precision %s.")
                             % (name, P.SHORT[measure], P.fmt(run["scores"][measure]),
                                P.fmt(run["scores"]["hit_rate"]),
                                P.fmt(run["scores"]["precision"])), 0)

    def _open_csv(self):
        if self.path:
            path = os.path.join(os.path.dirname(self.path), AS.TABLE)
            if os.path.exists(path):
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _compare(self):
        import processing
        depth = self.depth.currentLayer()
        observed = self.observed.currentLayer()
        if depth is None or observed is None:
            self._warn(self.tr("Choose a modelled depth layer and an observed extent."))
            return
        params = {"DEPTH": depth, "BAND": 1, "OBSERVED": observed,
                  "THRESHOLD": self.threshold.value(), "OUTPUT_MAP": "TEMPORARY_OUTPUT"}
        if self.area.currentLayer() is not None:
            params["AREA"] = self.area.currentLayer()
        feedback = TaskFeedback()
        feedback.logged.connect(lambda text, level: level and self._append(text, level))
        try:
            result = processing.run("lisfloodfp:performance", params, feedback=feedback)
        except Exception as exc:                   # QgsProcessingException
            self._warn(str(exc))
            return
        self._append("", 0)
        self._append(result["REPORT"], 0)
        layer = QgsRasterLayer(result["OUTPUT_MAP"],
                               self.tr("Agreement with observed: %s") % depth.name(),
                               "gdal")
        if layer.isValid():
            style_contingency(layer)
            self._add(layer)
        self.iface.messageBar().pushMessage(
            "LISFLOOD-FP", self.tr("%s: CSI %s, hit rate %s, precision %s.")
            % (depth.name(), P.fmt(result["CSI"]), P.fmt(result["HIT_RATE"]),
               P.fmt(result["PRECISION"])), level=Qgis.Info, duration=8)

    # -- helpers ---------------------------------------------------------
    def _crs(self):
        info = (self.manifest or {}).get("crs") or {}
        if info.get("authid"):
            crs = QgsCoordinateReferenceSystem(info["authid"])
            if crs.isValid():
                return crs
        if info.get("wkt"):
            return QgsCoordinateReferenceSystem.fromWkt(info["wkt"])
        return QgsCoordinateReferenceSystem()

    def _add(self, layer):
        if layer is None:
            return
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        group = root.findGroup(GROUP) or root.insertGroup(0, GROUP)
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer)

    def _append(self, text, level):
        prefix = {0: "", 1: "WARNING: ", 2: "ERROR: "}.get(level, "")
        self.log.appendPlainText(prefix + text)

    def _warn(self, text):
        self.iface.messageBar().pushMessage("LISFLOOD-FP calibration", text,
                                            level=Qgis.Warning, duration=8)
        self._append(text, 1)

    def tr(self, text):
        return QCoreApplication.translate("CalibrationTab", text)
