"""The panel's Emulator tab: train, compare and predict with a flood emulator.

Training and fitting run the Processing algorithms `lisfloodfp:trainemulator` and
`lisfloodfp:fitemulator` as background tasks, so the panel and the toolbox share one
code path. The model set-up comes from the Model tab; this tab adds only the range of
inflow and rainfall to train on.
"""

import os

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem,
                       QgsProcessingAlgRunnerTask, QgsProcessingContext,
                       QgsProcessingFeedback, QgsProject, QgsRasterLayer)
from qgis.gui import QgsFileWidget
from qgis.PyQt.QtCore import QCoreApplication, Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                                 QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                                 QLineEdit, QPlainTextEdit, QProgressBar, QPushButton,
                                 QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
                                 QWidget)

from ..algs.alg_emulator_train import VARIABLE_CHOICES, VARIABLE_LABELS
from ..core import emulator as E
from ..core import forecast as F
from ..gis import emulator_io as EIO
from ..gis import settings
from ..gis.forecast_page import DEFAULT_FOLDER as PAGE_FOLDER
from ..gis.loader import ONSET_RAMP, UNCERTAINTY_RAMP, load_raster, style_ramp
from ..qt_compat import enum_value, monospace_font

GROUP = "LISFLOOD-FP emulator"


class _TaskFeedback(QgsProcessingFeedback):
    """Forwards a background algorithm's log to the panel. Connect queued."""

    logged = pyqtSignal(str, int)              # message, level (0 info/1 warn/2 error)

    def pushInfo(self, info):
        super(_TaskFeedback, self).pushInfo(info)
        self.logged.emit(info, 0)

    def pushWarning(self, warning):
        super(_TaskFeedback, self).pushWarning(warning)
        self.logged.emit(warning, 1)

    def reportError(self, error, fatalError=False):
        super(_TaskFeedback, self).reportError(error, fatalError)
        self.logged.emit(error, 2)


class _RangeRow(QWidget):
    """min, max, number of runs and spacing for one variable, plus the values."""

    changed = pyqtSignal()

    def __init__(self, unit, lo, hi, n, tr):
        super(_RangeRow, self).__init__()
        self.unit = unit
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.lo = self._spin(lo)
        self.hi = self._spin(hi)
        self.n = QSpinBox()
        self.n.setRange(2, 100)
        self.n.setValue(n)
        self.n.setToolTip(tr("Number of model runs for this variable"))
        self.spacing = QComboBox()
        self.spacing.addItems([tr("even"), tr("log")])
        self.spacing.setToolTip(tr(
            "Log spacing puts more runs at low values, where flood extent changes "
            "fastest. From 0 it doubles: 0, max/8, max/4, max/2, max."))
        for w in (self.lo, QLabel(tr("to")), self.hi, QLabel(unit + ","),
                  self.n, QLabel(tr("runs,")), self.spacing):
            row.addWidget(w)
        row.addStretch()
        layout.addLayout(row)
        self.values = QLineEdit()
        self.values.setToolTip(tr("The values to run, comma-separated. Edit freely."))
        layout.addWidget(self.values)
        for w in (self.lo, self.hi):
            w.valueChanged.connect(self._generate)
        self.n.valueChanged.connect(self._generate)
        self.spacing.currentIndexChanged.connect(self._generate)
        self.values.textChanged.connect(self.changed.emit)
        self._generate()

    @staticmethod
    def _spin(value):
        w = QDoubleSpinBox()
        w.setRange(0.0, 1e6)
        w.setDecimals(2)
        w.setValue(value)
        return w

    def _generate(self):
        try:
            values = E.design_values(self.lo.value(), self.hi.value(), self.n.value(),
                                     "log" if self.spacing.currentIndex() else "even")
        except E.EmulatorError:
            return
        self.values.setText(", ".join("%g" % v for v in values))

    def parsed(self):
        return E.parse_values(self.values.text())


class EmulatorTab(QWidget):
    def __init__(self, dock):
        super(EmulatorTab, self).__init__()
        self.dock = dock
        self.iface = dock.iface
        self.task = self.context = self.feedback = None
        self.path = None                 # the open emulator.json
        self.manifest = None
        self._predicted = []             # ids of the last prediction's layers
        self._build_ui()
        self._variables_changed()
        self._show_emulator()

    # -- construction ----------------------------------------------------
    def _build_ui(self):
        outer = QVBoxLayout(self)

        box = QGroupBox(self.tr("Training runs"))
        form = QFormLayout(box)
        self.variables = QComboBox()
        self.variables.addItems([self.tr(label) for label in VARIABLE_LABELS])
        self.variables.currentIndexChanged.connect(self._variables_changed)
        form.addRow(self.tr("Vary"), self.variables)
        self.inflow = _RangeRow("m³/s", 25.0, 300.0, 10, self.tr)
        form.addRow(self.tr("Inflow"), self.inflow)
        self.rain = _RangeRow("mm/hr", 0.0, 50.0, 5, self.tr)
        form.addRow(self.tr("Rainfall"), self.rain)
        for row in (self.inflow, self.rain):
            row.changed.connect(self._count_runs)
        note = QLabel(self.tr(
            "Uses everything on the Model tab. Each inflow value sets the combined peak "
            "of its discharge boundaries, keeping their hydrograph shapes; each rainfall "
            "value sets the peak of its rainfall profile, or a constant rate if there is "
            "none. With both, every inflow is run with every rainfall value. The "
            "emulator predicts the maximum depth of the run."))
        note.setWordWrap(True)
        form.addRow(note)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Train"))
        form = QFormLayout(box)
        self.folder = QgsFileWidget()
        self.folder.setStorageMode(QgsFileWidget.GetDirectory)
        self.folder.fileChanged.connect(self._folder_changed)
        form.addRow(self.tr("Emulator folder"), self.folder)
        self.method = QComboBox()
        for m in E.METHODS:
            self.method.addItem(self.tr(E.LABELS[m]), m)
        self.method.setToolTip(self.tr(
            "Monotone interpolation is the recommended default. The rating curve and "
            "polynomial need a single varied variable. Try them all afterwards with "
            "'Compare methods' -- no new model runs are needed."))
        form.addRow(self.tr("Method"), self.method)
        self.reuse = QCheckBox(self.tr("Reuse completed runs (resume)"))
        self.reuse.setChecked(True)
        self.reuse.setToolTip(self.tr(
            "Skip any run whose deck is identical to one that already completed in this "
            "folder, so a cancelled training run carries on where it stopped."))
        form.addRow(self.reuse)
        row = QHBoxLayout()
        self.train_button = QPushButton(self.tr("Train"))
        self.train_button.clicked.connect(self._train)
        self.cancel_button = QPushButton(self.tr("Cancel"))
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)
        row.addWidget(self.train_button); row.addWidget(self.cancel_button); row.addStretch()
        form.addRow(row)
        self.progress = QProgressBar()
        form.addRow(self.progress)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Compare methods"))
        vbox = QVBoxLayout(box)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            [self.tr("Method"), self.tr("RMSE (m)"), self.tr("Bias (m)"),
             self.tr("CSI"), self.tr("Worst")])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(enum_value(
            QAbstractItemView, "EditTrigger.NoEditTriggers", "NoEditTriggers"))
        self.table.setSelectionBehavior(enum_value(
            QAbstractItemView, "SelectionBehavior.SelectRows", "SelectRows"))
        self.table.horizontalHeader().setSectionResizeMode(0, enum_value(
            QHeaderView, "ResizeMode.Stretch", "Stretch"))
        self.table.setMaximumHeight(150)
        vbox.addWidget(self.table)
        row = QHBoxLayout()
        self.compare_button = QPushButton(self.tr("Compare methods"))
        self.compare_button.clicked.connect(self._compare)
        self.use_button = QPushButton(self.tr("Use selected"))
        self.use_button.clicked.connect(self._use_selected)
        row.addWidget(self.compare_button); row.addWidget(self.use_button); row.addStretch()
        vbox.addLayout(row)
        note = QLabel(self.tr(
            "Each method predicts held-out runs from the others. RMSE and bias are over "
            "cells wet in either map; CSI is the overlap of the flooded areas (1 = "
            "perfect). Holding a run out doubles the gap between runs, so these scores "
            "are pessimistic."))
        note.setWordWrap(True)
        vbox.addWidget(note)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Predict"))
        form = QFormLayout(box)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        form.addRow(self.summary)
        self.q_value = self._value_spin()
        form.addRow(self.tr("Inflow (m³/s)"), self.q_value)
        self.r_value = self._value_spin()
        form.addRow(self.tr("Rainfall (mm/hr)"), self.r_value)
        self.extrapolate = QCheckBox(self.tr("Allow extrapolation beyond the runs"))
        self.extrapolate.toggled.connect(self._set_ranges)
        form.addRow(self.extrapolate)
        self.uncertainty = QCheckBox(self.tr("Also map uncertainty (Gaussian process)"))
        form.addRow(self.uncertainty)
        self.replace = QCheckBox(self.tr("Replace the previous prediction"))
        self.replace.setChecked(True)
        form.addRow(self.replace)
        row = QHBoxLayout()
        self.predict_button = QPushButton(self.tr("Predict depth"))
        self.predict_button.clicked.connect(self._predict)
        self.maps_button = QPushButton(self.tr("Load onset map"))
        self.maps_button.setToolTip(self.tr(
            "The forcing at which each cell first floods, from the rating curve or "
            "polynomial fit."))
        self.maps_button.clicked.connect(self._load_onset)
        row.addWidget(self.predict_button); row.addWidget(self.maps_button); row.addStretch()
        form.addRow(row)
        outer.addWidget(box)

        box = QGroupBox(self.tr("Forecast webpage"))
        form = QFormLayout(box)
        note = QLabel(self.tr(
            "A web page that fetches the latest rainfall forecast from Open-Meteo whenever "
            "it is opened and maps the surface-water flooding it would cause, as ManyFEWS "
            "does for river flooding. It needs an emulator trained on rainfall, and no "
            "server: open index.html, or put the folder on any web host."))
        note.setWordWrap(True)
        form.addRow(note)
        self.page_title = QLineEdit()
        self.page_title.setPlaceholderText(self.tr("Empty: named after the emulator folder"))
        form.addRow(self.tr("Title"), self.page_title)
        self.page_folder = QgsFileWidget()
        self.page_folder.setStorageMode(QgsFileWidget.GetDirectory)
        self.page_folder.fileChanged.connect(lambda _path: self._show_emulator())
        form.addRow(self.tr("Page folder"), self.page_folder)
        self.page_model = QComboBox()
        for model, label in F.MODELS:
            self.page_model.addItem(label, model)
        self.page_model.setToolTip(self.tr(
            "The forecast the page shows first; viewers can switch. Ensembles give a "
            "chance of flooding. The 2 km models (ICON-D2, MOGREPS-UK) show heavy showers "
            "best but cover only their region and a few days."))
        form.addRow(self.tr("Forecast"), self.page_model)
        self.page_depth = QDoubleSpinBox()
        self.page_depth.setRange(0.01, 5.0)
        self.page_depth.setDecimals(2)
        self.page_depth.setSingleStep(0.05)
        self.page_depth.setValue(F.DEFAULT_DEPTH)
        self.page_depth.setSuffix(" m")
        self.page_depth.setToolTip(self.tr("Shallower water is not shown as flooding."))
        form.addRow(self.tr("Flood depth"), self.page_depth)
        self.page_alert = QDoubleSpinBox()
        self.page_alert.setRange(0.0, 1e6)
        self.page_alert.setDecimals(2)
        self.page_alert.setValue(F.DEFAULT_ALERT_HA)
        self.page_alert.setSuffix(" ha")
        self.page_alert.setToolTip(self.tr(
            "The page flags flooding when more than this area is deeper than the flood "
            "depth. With rain falling everywhere, some hollow floods in almost any shower."))
        form.addRow(self.tr("Flag flooding over"), self.page_alert)
        self.page_inflow = self._value_spin()
        self.page_inflow.setSuffix(" m³/s")
        self.page_inflow.setToolTip(self.tr(
            "For an emulator trained on inflow and rainfall: the river inflow the page "
            "assumes while the rain falls."))
        form.addRow(self.tr("Hold inflow at"), self.page_inflow)
        row = QHBoxLayout()
        self.export_button = QPushButton(self.tr("Export webpage"))
        self.export_button.clicked.connect(self._export_page)
        self.open_page_button = QPushButton(self.tr("Open in browser"))
        self.open_page_button.clicked.connect(self._open_page)
        row.addWidget(self.export_button); row.addWidget(self.open_page_button); row.addStretch()
        form.addRow(row)
        outer.addWidget(box)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setFont(monospace_font(10))
        self.log.setMinimumHeight(140)
        outer.addWidget(self.log, 1)

    @staticmethod
    def _value_spin():
        w = QDoubleSpinBox()
        w.setRange(0.0, 1e6)
        w.setDecimals(2)
        return w

    # -- design ----------------------------------------------------------
    def _chosen_variables(self):
        return VARIABLE_CHOICES[self.variables.currentIndex()]

    def _variables_changed(self):
        chosen = self._chosen_variables()
        self.inflow.setEnabled("inflow" in chosen)
        self.rain.setEnabled("rain" in chosen)
        model = self.method.model()
        for i, m in enumerate(E.METHODS):
            item = model.item(i) if hasattr(model, "item") else None
            if item is not None:
                item.setEnabled(len(chosen) == 1 or m not in E.ONE_D_ONLY)
        if len(chosen) > 1 and self.method.currentData() in E.ONE_D_ONLY:
            self.method.setCurrentIndex(0)
        self._count_runs()

    def _design(self):
        chosen = self._chosen_variables()
        inflows = self.inflow.parsed() if "inflow" in chosen else None
        rains = self.rain.parsed() if "rain" in chosen else None
        return chosen, inflows, rains

    def _count_runs(self):
        try:
            _, inflows, rains = self._design()
        except E.EmulatorError:
            self.train_button.setText(self.tr("Train"))
            return
        n = len(E.full_grid(inflows, rains))
        self.train_button.setText(self.tr("Train (%d runs)") % n)

    # -- emulator on disk ------------------------------------------------
    def _folder_changed(self, folder):
        path = EIO.manifest_path(folder) if folder else None
        self._open(path if path and os.path.exists(path) else None)

    def _open(self, path):
        self.path, self.manifest = None, None
        if path:
            try:
                self.manifest = E.load_manifest(path)
                self.path = path
            except (E.EmulatorError, ValueError, OSError) as exc:
                self._append(str(exc), 2)
        self._show_emulator()

    def _show_emulator(self):
        m = self.manifest
        idle = self.task is None
        # a stack of runs is enough to compare methods -- which is how to recover
        # when the method chosen for training could not be fitted
        trained = bool(m and m.get("stack") and len(E.completed_runs(m)) >= 2)
        usable = trained and bool(m.get("active"))
        self.compare_button.setEnabled(trained and idle)
        self.predict_button.setEnabled(usable and idle)
        self.use_button.setEnabled(trained and idle)
        self.maps_button.setEnabled(usable)
        rainy = usable and "rain" in m.get("variables", [])
        self.export_button.setEnabled(rainy and idle)
        self.export_button.setToolTip("" if rainy or not usable else self.tr(
            "This emulator was trained on inflow only; a rainfall forecast needs one "
            "trained on rainfall."))
        self.open_page_button.setEnabled(bool(self._page_path()))
        if not m:
            self.summary.setText(self.tr(
                "No emulator open. Train one, or choose a folder that holds one."))
            self.q_value.setEnabled(False)
            self.r_value.setEnabled(False)
            self.page_inflow.setEnabled(False)
            self.table.setRowCount(0)
            return
        self.summary.setText(E.describe(m))
        self.q_value.setEnabled("inflow" in m["variables"])
        self.r_value.setEnabled("rain" in m["variables"])
        self.uncertainty.setEnabled(m.get("active") == "gp")
        self.maps_button.setEnabled(usable and m.get("active") in EIO.PARAMETER_BANDS)
        self._set_ranges()
        self._fill_table()

    def _set_ranges(self):
        m = self.manifest
        if not m:
            return
        done = E.completed_runs(m)
        both = len(m["variables"]) > 1
        self.page_inflow.setEnabled(both)
        if both and done:
            # clamps an out-of-range value, so a new emulator starts at its lowest inflow
            flows = [r["inflow"] for r in done]
            self.page_inflow.setRange(min(flows), max(flows))
        for name, spin in (("inflow", self.q_value), ("rain", self.r_value)):
            if name not in m["variables"] or not done:
                continue
            vals = [r[name] for r in done]
            lo, hi = min(vals), max(vals)
            current = spin.value()
            if self.extrapolate.isChecked():
                spin.setRange(0.0, 1e6)
            else:
                spin.setRange(lo, hi)
            spin.setToolTip(self.tr("Trained from %g to %g") % (lo, hi))
            if not lo <= current <= hi and not self.extrapolate.isChecked():
                spin.setValue(0.5 * (lo + hi))

    def _fill_table(self):
        fits = self.manifest.get("fits", {})
        methods = [m for m in E.METHODS if m in fits]
        self.table.setRowCount(len(methods))
        for row, method in enumerate(methods):
            s = fits[method].get("cv", {}).get("summary", {})
            name = E.LABELS[method] + (" *" if self.manifest.get("active") == method else "")
            cells = [name]
            if "rmse" in s:
                cells += ["%.3f" % s["rmse"], "%+.3f" % s["bias"], "%.3f" % s["csi"],
                          s.get("worst", "")]
            else:
                cells += ["-", "-", "-", s.get("note", "")]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(enum_value(Qt, "ItemDataRole.UserRole", "UserRole"), method)
                if col == 0 and len(cells) > 4 and "note" in s:
                    item.setToolTip(s["note"])
                self.table.setItem(row, col, item)

    # -- background tasks ------------------------------------------------
    def _start(self, alg_id, params, done):
        alg = QgsApplication.processingRegistry().createAlgorithmById(alg_id)
        if alg is None:
            self._append("Algorithm %s is not available." % alg_id, 2)
            return
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        feedback = _TaskFeedback()
        queued = enum_value(Qt, "ConnectionType.QueuedConnection", "QueuedConnection")
        feedback.logged.connect(self._append, queued)
        feedback.progressChanged.connect(
            lambda value: self.progress.setValue(int(value)), queued)
        task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)

        def finished(ok, results):
            self.task = self.context = self.feedback = self._alg = None
            self._busy(False)
            done(ok, results or {})

        task.executed.connect(finished)
        # the task, its context and feedback must outlive this call
        self._alg, self.task, self.context, self.feedback = alg, task, context, feedback
        self._busy(True)
        self.progress.setValue(0)
        QgsApplication.taskManager().addTask(task)

    def _busy(self, busy):
        self.train_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self._show_emulator()

    def _cancel(self):
        if self.feedback is not None:
            self.feedback.cancel()
        if self.task is not None:
            self.task.cancel()
        self._append(self.tr("Cancelling after the current step..."), 1)

    # -- actions ---------------------------------------------------------
    def _train(self):
        if not settings.binary_path():
            self._warn(self.tr("No LISFLOOD-FP executable is configured, so the training "
                               "runs cannot start. Use Processing > LISFLOOD-FP > Setup."))
            return
        folder = self.folder.filePath()
        if not folder:
            self._warn(self.tr("Choose an emulator folder."))
            return
        try:
            params = self.dock._collect(require_deck=False)
            chosen, inflows, rains = self._design()
        except (ValueError, E.EmulatorError) as exc:
            self._warn(str(exc))
            return
        params.update({
            "VARIABLES": VARIABLE_CHOICES.index(chosen),
            "INFLOW_VALUES": ", ".join("%g" % v for v in inflows or []),
            "RAIN_VALUES": ", ".join("%g" % v for v in rains or []),
            "METHOD": E.METHODS.index(self.method.currentData()),
            "REUSE_RUNS": self.reuse.isChecked(),
            "THREADS": self.dock.threads.value(),
            "EMULATOR": folder,
        })
        self.log.clear()
        n = len(E.full_grid(inflows, rains))
        self._append(self.tr("Training: %d model run(s), then fitting.") % n, 0)
        self._start("lisfloodfp:trainemulator", params, self._trained)

    def _trained(self, ok, results):
        self._open(results.get("MANIFEST") or self._existing_manifest())
        if not ok:
            self._append(self.tr("Training stopped; see the messages above."), 2)
            return
        if results.get("METHOD"):
            self.progress.setValue(100)
            self._append(self.tr("Emulator ready: %s") % E.describe(self.manifest), 0)

    def _existing_manifest(self):
        folder = self.folder.filePath()
        path = EIO.manifest_path(folder) if folder else None
        return path if path and os.path.exists(path) else None

    def _compare(self):
        if not self.path:
            return
        self._append(self.tr("Fitting and cross-validating every applicable method..."), 0)
        self._start("lisfloodfp:fitemulator", {"EMULATOR": self.path, "METHOD": 0},
                    lambda ok, results: self._open(self.path))

    def _use_selected(self):
        row = self.table.currentRow()
        if row < 0 or not self.path:
            return
        method = self.table.item(row, 0).data(
            enum_value(Qt, "ItemDataRole.UserRole", "UserRole"))
        try:
            EIO.set_active(self.path, method)
        except E.EmulatorError as exc:
            self._warn(str(exc))
            return
        self._open(self.path)
        self._append(self.tr("Predictions now use: %s") % E.LABELS[method], 0)

    def _predict(self):
        import processing
        if not self.path:
            return
        m = self.manifest
        params = {"EMULATOR": self.path,
                  "ALLOW_EXTRAPOLATION": self.extrapolate.isChecked()}
        values = {}
        if "inflow" in m["variables"]:
            params["INFLOW"] = values["inflow"] = self.q_value.value()
        if "rain" in m["variables"]:
            params["RAIN"] = values["rain"] = self.r_value.value()
        folder = os.path.join(os.path.dirname(self.path), EIO.PREDICTIONS)
        if not os.path.isdir(folder):
            os.makedirs(folder)
        method = m.get("active")
        training = EIO.load(self.path)
        params["OUTPUT"] = os.path.join(
            folder, EIO.prediction_filename(training, values, method))
        want_sd = self.uncertainty.isChecked() and method == "gp"
        if want_sd:
            params["OUTPUT_SD"] = os.path.join(
                folder, EIO.prediction_filename(training, values, method, "_sd"))
        try:
            result = processing.run("lisfloodfp:predictemulator", params)
        except Exception as exc:                   # QgsProcessingException
            self._warn(str(exc))
            return

        if self.replace.isChecked():
            for layer_id in self._predicted:
                if QgsProject.instance().mapLayer(layer_id) is not None:
                    QgsProject.instance().removeMapLayer(layer_id)
            self._predicted = []
        crs = self._crs()
        name = EIO.prediction_name(training, values, method)
        layer = load_raster(result["OUTPUT"], name, crs, kind="depth", write_prj=False)
        self._add(layer)
        if want_sd and result.get("OUTPUT_SD"):
            sd = QgsRasterLayer(result["OUTPUT_SD"], name.replace(
                "Emulated max depth", "Emulator standard deviation"), "gdal")
            if sd.isValid():
                sd.setCrs(crs)
                style_ramp(sd, UNCERTAINTY_RAMP, transparent_below=1e-4)
                self._add(sd)
        self._append(self.tr("Predicted %s") % name, 0)

    def _load_onset(self):
        method = (self.manifest or {}).get("active")
        info = (self.manifest or {}).get("fits", {}).get(method, {})
        if method not in EIO.PARAMETER_BANDS or not info.get("file"):
            return
        path = os.path.join(os.path.dirname(self.path), info["file"])
        variable = self.manifest["variables"][0]
        layer = QgsRasterLayer(path, "Onset of flooding: %s in %s (%s)"
                               % (E.NAMES[variable].lower(), E.UNITS[variable],
                                  E.SHORT[method]), "gdal")
        if not layer.isValid():
            self._warn(self.tr("Could not open %s.") % path)
            return
        layer.setCrs(self._crs())
        style_ramp(layer, ONSET_RAMP, band=1)
        self._add(layer, track=False)

    def _page_folder(self):
        folder = self.page_folder.filePath()
        if folder:
            return folder
        return os.path.join(os.path.dirname(self.path), PAGE_FOLDER) if self.path else ""

    def _page_path(self):
        folder = self._page_folder()
        page = os.path.join(folder, F.PAGE) if folder else ""
        return page if page and os.path.exists(page) else ""

    def _export_page(self):
        if not self.path:
            return
        params = {"EMULATOR": self.path, "TITLE": self.page_title.text().strip(),
                  "MODEL": self.page_model.currentIndex(),
                  "THRESHOLD": self.page_depth.value(), "ALERT_AREA": self.page_alert.value(),
                  "OUTPUT": self._page_folder()}
        if len(self.manifest["variables"]) > 1:
            params["INFLOW"] = self.page_inflow.value()
        self._append(self.tr("Building the forecast web page in %s...") % params["OUTPUT"], 0)
        self._start("lisfloodfp:exportforecast", params, self._exported)

    def _exported(self, ok, results):
        self._show_emulator()
        if not ok or not results.get("PAGE"):
            self._append(self.tr("The web page was not written; see the messages above."), 2)
            return
        self.progress.setValue(100)
        self._append(self.tr("Web page ready (%.1f MB): %s")
                     % (results.get("SIZE_MB") or 0.0, results["PAGE"]), 0)

    def _open_page(self):
        page = self._page_path()
        if page:
            QDesktopServices.openUrl(QUrl.fromLocalFile(page))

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

    def _add(self, layer, track=True):
        if layer is None:
            return
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        group = root.findGroup(GROUP) or root.insertGroup(0, GROUP)
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer)
        if track:
            self._predicted.append(layer.id())

    def _append(self, text, level):
        prefix = {0: "", 1: "WARNING: ", 2: "ERROR: "}.get(level, "")
        self.log.appendPlainText(prefix + text)

    def _warn(self, text):
        self.iface.messageBar().pushMessage("LISFLOOD-FP emulator", text,
                                            level=Qgis.Warning, duration=8)
        self._append(text, 1)

    def tr(self, text):
        return QCoreApplication.translate("EmulatorTab", text)
