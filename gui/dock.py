"""The guided LISFLOOD-FP panel.

Wraps exactly the same core calls the Processing algorithms use -- it builds the deck
by running `lisfloodfp:buildmodel`, so the two paths cannot drift apart. What it adds
is a single screen for setting a scenario up, and a live view of a running model:
wetted area and Qin/Qout answer "is anything actually happening?" long before the
depth grids do.
"""

import os

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsMapLayerProxyModel,
                       QgsProcessingAlgRunnerTask, QgsProcessingContext, QgsProject,
                       QgsRasterLayer, QgsTask, Qgis)
from qgis.gui import (QgsExtentGroupBox, QgsFieldComboBox, QgsFileWidget,
                      QgsMapLayerComboBox)
from qgis.PyQt.QtCore import Qt, QCoreApplication, QDateTime, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDockWidget,
                                 QDoubleSpinBox, QFileDialog,
                                 QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                                 QLineEdit, QMessageBox,
                                 QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                                 QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)

from ..algs.alg_build_model import FEATURE_INPUTS, OUTPUTS, SOLVERS
from ..core import reanalysis as RA
from ..core.runner import RunnerError, probe
from ..gis import flow_page as FP
from ..gis import gem15 as G15
from ..gis import rainfall as RF
from ..gis import settings
from ..gis.loader import load_results, load_structures, style_change, style_elevation
from ..qt_compat import enum_value, monospace_font
from .calibration_tab import CalibrationTab
from .emulator_tab import EmulatorTab
from .task import RunTask
from .widgets import TaskFeedback


class LisfloodDock(QDockWidget):
    def __init__(self, iface, parent=None):
        super(LisfloodDock, self).__init__(self.tr("LISFLOOD-FP"), parent)
        self.iface = iface
        self.setObjectName("LisfloodFpDock")
        self.task = None
        self._deck = None
        self._build_ui()
        self._refresh_binary()

    # -- construction ----------------------------------------------------
    def _build_ui(self):
        tabs = QTabWidget()
        tabs.addTab(self._scroll(self._setup_tab()), self.tr("Model"))
        tabs.addTab(self._run_tab(), self.tr("Run"))
        self.emulator = EmulatorTab(self)
        tabs.addTab(self._scroll(self.emulator), self.tr("Emulator"))
        self.calibration = CalibrationTab(self)
        tabs.addTab(self._scroll(self.calibration), self.tr("Calibration"))
        self.tabs = tabs

        outer = QWidget()
        layout = QVBoxLayout(outer)
        layout.setContentsMargins(6, 6, 6, 6)
        self.binary_label = QLabel()
        self.binary_label.setWordWrap(True)
        layout.addWidget(self.binary_label)
        layout.addWidget(tabs)
        self.setWidget(outer)

    @staticmethod
    def _scroll(widget):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(widget)
        return area

    def _setup_tab(self):
        page = QWidget()
        outer = QVBoxLayout(page)

        # domain
        box = QGroupBox(self.tr("Domain"))
        form = QFormLayout(box)
        self.dem_combo = QgsMapLayerComboBox()
        self.dem_combo.setFilters(QgsMapLayerProxyModel.RasterLayer)
        form.addRow(self.tr("DEM"), self.dem_combo)
        row = QHBoxLayout()
        self.gem15_button = QPushButton(self.tr("Download GEM-15 terrain..."))
        self.gem15_button.setToolTip(self.tr(
            "Google's 15 m bare-earth terrain model, for the extent below if it is set, "
            "otherwise for the map view. Gaps (water, failed matches) are filled, and "
            "the result becomes the DEM."))
        self.gem15_button.clicked.connect(self._download_gem15)
        row.addWidget(self.gem15_button); row.addStretch()
        form.addRow(row)
        self.gem15_status = QLabel()
        self.gem15_status.setWordWrap(True)
        self.gem15_status.setVisible(False)
        form.addRow(self.gem15_status)
        self._gem15_task = None
        self.extent_box = QgsExtentGroupBox()
        self.extent_box.setTitle(self.tr("Extent (optional)"))
        self.extent_box.setCheckable(True)
        self.extent_box.setChecked(False)
        form.addRow(self.extent_box)
        self.cellsize = self._spin(0.0, 0.0, 1e6, 2, self.tr("0 = same as DEM"))
        form.addRow(self.tr("Cell size (m)"), self.cellsize)
        outer.addWidget(box)

        # roughness and initial state
        box = QGroupBox(self.tr("Roughness and initial condition"))
        form = QFormLayout(box)
        self.manning_combo = QgsMapLayerComboBox()
        self.manning_combo.setFilters(QgsMapLayerProxyModel.RasterLayer)
        self.manning_combo.setAllowEmptyLayer(True)
        self.manning_combo.setCurrentIndex(0)
        form.addRow(self.tr("Manning's n grid"), self.manning_combo)
        self.manning_value = self._spin(0.06, 0.0, 1.0, 3)
        form.addRow(self.tr("Manning's n"), self.manning_value)
        self.start_combo = QgsMapLayerComboBox()
        self.start_combo.setFilters(QgsMapLayerProxyModel.RasterLayer)
        self.start_combo.setAllowEmptyLayer(True)
        self.start_combo.setCurrentIndex(0)
        form.addRow(self.tr("Initial depth"), self.start_combo)
        outer.addWidget(box)

        # boundaries
        box = QGroupBox(self.tr("Boundaries"))
        vbox = QVBoxLayout(box)
        form = QFormLayout()
        self.bc_points = QgsMapLayerComboBox()
        self.bc_points.setFilters(QgsMapLayerProxyModel.PointLayer)
        self.bc_points.setAllowEmptyLayer(True)
        self.bc_points.setCurrentIndex(0)
        form.addRow(self.tr("Point boundaries"), self.bc_points)
        self.ts_table = QgsMapLayerComboBox()
        self.ts_table.setFilters(QgsMapLayerProxyModel.VectorLayer |
                                 QgsMapLayerProxyModel.NoGeometry)
        self.ts_table.setAllowEmptyLayer(True)
        self.ts_table.setCurrentIndex(0)
        form.addRow(self.tr("Time series table"), self.ts_table)
        vbox.addLayout(form)
        vbox.addWidget(QLabel(self.tr(
            "Discharges are entered in m³/s and converted automatically.")))
        vbox.addWidget(QLabel(self.tr("Edge boundaries:")))
        self.edges = QTableWidget(0, 5)
        self.edges.setHorizontalHeaderLabels(
            [self.tr("Edge"), self.tr("From"), self.tr("To"),
             self.tr("Type"), self.tr("Value / series")])
        self.edges.setMaximumHeight(140)
        vbox.addWidget(self.edges)
        row = QHBoxLayout()
        add = QPushButton(self.tr("Add edge"))
        add.clicked.connect(lambda: self.edges.insertRow(self.edges.rowCount()))
        remove = QPushButton(self.tr("Remove"))
        remove.clicked.connect(self._remove_edge)
        row.addWidget(add); row.addWidget(remove); row.addStretch()
        vbox.addLayout(row)

        self.auto_outflow = QCheckBox(self.tr(
            "Auto outflow: add a FREE boundary at the DEM's lowest edge cell"))
        vbox.addWidget(self.auto_outflow)
        outflow_row = QHBoxLayout()
        outflow_row.addWidget(QLabel(self.tr("Width (cells)")))
        self.auto_outflow_width = QSpinBox()
        self.auto_outflow_width.setRange(1, 1000)
        self.auto_outflow_width.setValue(1)
        self.auto_outflow_width.setEnabled(False)
        self.auto_outflow.toggled.connect(self.auto_outflow_width.setEnabled)
        outflow_row.addWidget(self.auto_outflow_width)
        outflow_row.addStretch()
        vbox.addLayout(outflow_row)
        outer.addWidget(box)

        # channel network
        box = QGroupBox(self.tr("Channel network (optional)"))
        form = QFormLayout(box)
        self.river_layer = QgsMapLayerComboBox()
        self.river_layer.setFilters(QgsMapLayerProxyModel.LineLayer)
        self.river_layer.setAllowEmptyLayer(True)
        self.river_layer.setCurrentIndex(0)
        form.addRow(self.tr("Channel lines"), self.river_layer)
        self.river_fields = {}
        for key, label, default in (
                ("RIVER_WIDTH", self.tr("Width field"), "width"),
                ("RIVER_MANNING", self.tr("Manning's n field"), "manning"),
                ("RIVER_BED_UP", self.tr("Bed elevation, upstream"), "bed_up"),
                ("RIVER_BED_DN", self.tr("Bed elevation, downstream"), "bed_dn"),
                ("RIVER_BC_UP", self.tr("Upstream boundary type"), "bc_up"),
                ("RIVER_BC_UP_VALUE", self.tr("Upstream boundary value"), "bc_up_value"),
                ("RIVER_BC_DN", self.tr("Downstream boundary type"), "bc_dn"),
                ("RIVER_BC_DN_VALUE", self.tr("Downstream boundary value"), "bc_dn_value")):
            combo = QgsFieldComboBox()
            combo.setAllowEmptyFieldName(True)
            self.river_fields[key] = (combo, default)
            form.addRow(label, combo)
        self.river_layer.layerChanged.connect(
            lambda layer: self._preselect(self.river_fields, layer))
        note = QLabel(self.tr(
            "Each line is one channel segment. Junctions are found automatically: a "
            "segment ending on another is snapped to it and both sides written. "
            "Channel discharge is m³/s and is not rescaled."))
        note.setWordWrap(True)
        form.addRow(note)
        outer.addWidget(box)

        outer.addWidget(self._features_box())

        # rainfall
        box = QGroupBox(self.tr("Rainfall"))
        vbox = QVBoxLayout(box)
        self.rain = QTableWidget(0, 2)
        self.rain.setHorizontalHeaderLabels([self.tr("Time (s)"), self.tr("mm/hr")])
        self.rain.setMaximumHeight(120)
        vbox.addWidget(self.rain)
        row = QHBoxLayout()
        add = QPushButton(self.tr("Add row"))
        add.clicked.connect(lambda: self.rain.insertRow(self.rain.rowCount()))
        remove = QPushButton(self.tr("Remove"))
        remove.clicked.connect(lambda: self.rain.removeRow(self.rain.currentRow())
                               if self.rain.currentRow() >= 0 else None)
        row.addWidget(add); row.addWidget(remove); row.addStretch()
        vbox.addLayout(row)
        form = QFormLayout()
        self.rain_source = QComboBox()
        for source, label in RA.SOURCES:
            self.rain_source.addItem(label, source)
        self.rain_source.setToolTip(self.tr(
            "ERA5 is ECMWF's hourly record of past weather, worldwide. ERA5-Land is its "
            "finer land version, from 1950. Both run to about five days ago."))
        form.addRow(self.tr("Past rainfall"), self.rain_source)
        self.cds_key_button = QPushButton()
        self.cds_key_button.setToolTip(self.tr(
            "ERA5-Land comes from the Copernicus Climate Data Store, which needs your "
            "own free key. It is kept in your QGIS profile."))
        self.cds_key_button.clicked.connect(self._ask_cds_key)
        form.addRow(self.tr("Copernicus key"), self.cds_key_button)
        self._rain_form = form
        when = QHBoxLayout()
        newest = QDateTime.fromSecsSinceEpoch(RA.latest()).toUTC()
        self.rain_start = QDateTimeEdit()
        self.rain_start.setTimeSpec(enum_value(Qt, "TimeSpec.UTC", "UTC"))
        self.rain_start.setDisplayFormat("yyyy-MM-dd HH:00 'UTC'")
        self.rain_start.setCalendarPopup(True)
        self.rain_start.setMaximumDateTime(newest)
        self.rain_start.setDateTime(newest.addDays(-2))
        self.rain_hours = QSpinBox()
        self.rain_hours.setRange(1, 384)
        self.rain_hours.setValue(48)
        self.rain_hours.setSuffix(" h")
        when.addWidget(self.rain_start); when.addWidget(self.rain_hours)
        form.addRow(self.tr("Start"), when)
        vbox.addLayout(form)
        row = QHBoxLayout()
        self.rain_button = QPushButton(self.tr("Download rainfall"))
        self.rain_button.setToolTip(self.tr(
            "Fills the table with the area's rainfall, averaged over the grid cells that "
            "cover the DEM (or the extent, if set), and sets the simulation time to match."))
        self.rain_button.clicked.connect(self._download_rain)
        row.addWidget(self.rain_button); row.addStretch()
        vbox.addLayout(row)
        self.rain_status = QLabel()
        self.rain_status.setWordWrap(True)
        vbox.addWidget(self.rain_status)
        self.rain_source.currentIndexChanged.connect(self._rain_source_changed)
        self._rain_source_changed()
        self._rain_task = None
        outer.addWidget(box)

        # infiltration -- uniform only: a grid needs the sub-grid model, which the
        # panel does not set up (the Processing algorithm offers both)
        box = QGroupBox(self.tr("Infiltration"))
        form = QFormLayout(box)
        self.infiltration = self._spin(0.0, 0.0, 1000.0, 2, self.tr("0 = none"))
        form.addRow(self.tr("Rate (mm/hr)"), self.infiltration)
        note = QLabel(self.tr(
            "A constant loss from wet floodplain cells, with no limit on how much the "
            "ground can absorb. Not applied in channel cells or by the FV1 solver."))
        note.setWordWrap(True)
        form.addRow(note)
        outer.addWidget(box)

        # run control
        box = QGroupBox(self.tr("Run control"))
        form = QFormLayout(box)
        self.sim_time = self._spin(3600.0, 0.0, 1e9, 1)
        form.addRow(self.tr("Simulation time (s)"), self.sim_time)
        self.saveint = self._spin(0.0, 0.0, 1e9, 1, self.tr("0 = sim_time / 20"))
        form.addRow(self.tr("Save interval (s)"), self.saveint)
        self.solver = QComboBox()
        for _, label in SOLVERS:
            self.solver.addItem(label)
        form.addRow(self.tr("Solver"), self.solver)
        self.outputs = QComboBox()
        self.outputs.addItems([self.tr("Depth only"),
                               self.tr("Depth + elevation"),
                               self.tr("Depth + velocity + discharge")])
        form.addRow(self.tr("Outputs"), self.outputs)
        self.threads = QSpinBox()
        self.threads.setRange(0, 256)
        self.threads.setSpecialValueText(self.tr("automatic"))
        form.addRow(self.tr("Threads"), self.threads)
        self.deck_widget = QgsFileWidget()
        self.deck_widget.setStorageMode(QgsFileWidget.GetDirectory)
        form.addRow(self.tr("Deck folder"), self.deck_widget)
        outer.addWidget(box)

        row = QHBoxLayout()
        self.build_button = QPushButton(self.tr("Build deck"))
        self.build_button.clicked.connect(lambda: self._go(run=False))
        self.run_button = QPushButton(self.tr("Build and run"))
        self.run_button.setDefault(True)
        self.run_button.clicked.connect(lambda: self._go(run=True))
        row.addWidget(self.build_button); row.addWidget(self.run_button)
        outer.addLayout(row)
        outer.addStretch()
        return page

    def _features_box(self):
        """Walls, ponds, leaky dams and areas. A layer's fields show once it is chosen."""
        box = QGroupBox(self.tr("Flood features (optional)"))
        vbox = QVBoxLayout(box)
        note = QLabel(self.tr(
            "Heights and depths are in metres, measured from the ground. Build the deck, "
            "then show the blocked cell sides to check them against your lines."))
        note.setWordWrap(True)
        vbox.addWidget(note)
        self.feature_layers = {}
        for name, label, kind, fields in FEATURE_INPUTS:
            picker = QgsMapLayerComboBox()
            picker.setFilters(QgsMapLayerProxyModel.LineLayer if kind == "line"
                              else QgsMapLayerProxyModel.PolygonLayer)
            picker.setAllowEmptyLayer(True)
            picker.setCurrentIndex(0)
            vbox.addWidget(QLabel(self.tr(label)))
            vbox.addWidget(picker)
            holder = QWidget()
            form = QFormLayout(holder)
            form.setContentsMargins(16, 0, 0, 6)
            form.setRowWrapPolicy(enum_value(QFormLayout, "RowWrapPolicy.WrapLongRows",
                                             "WrapLongRows"))
            combos = {}
            for field, text, default in fields:
                combo = QgsFieldComboBox()
                combo.setAllowEmptyFieldName(True)
                combos[field] = (combo, default)
                form.addRow(self.tr(text), combo)
            holder.setVisible(False)
            vbox.addWidget(holder)
            self.feature_layers[name] = (picker, combos)

            def changed(layer, combos=combos, holder=holder):
                self._preselect(combos, layer)
                holder.setVisible(layer is not None)
            picker.layerChanged.connect(changed)
        row = QHBoxLayout()
        self.faces_button = QPushButton(self.tr("Show blocked cell sides"))
        self.faces_button.setEnabled(False)
        self.faces_button.clicked.connect(self._show_faces)
        self.compare_button = QPushButton(self.tr("Compare with and without"))
        self.compare_button.setToolTip(self.tr(
            "Runs the model twice, without and then with these features, and maps the "
            "change in depth. Saved in the 'comparison' folder of the deck folder."))
        self.compare_button.clicked.connect(self._compare_features)
        row.addWidget(self.faces_button); row.addWidget(self.compare_button)
        vbox.addLayout(row)
        self._comparison = None
        return box

    def _run_tab(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        self.progress = QProgressBar()
        outer.addWidget(self.progress)
        self.status = QLabel(self.tr("Idle."))
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        box = QGroupBox(self.tr("Live mass balance"))
        form = QFormLayout(box)
        self.live = {}
        for key, label in (("area", self.tr("Wetted area (m²)")),
                           ("volume", self.tr("Volume (m³)")),
                           ("q", self.tr("Qin / Qout (m³/s)")),
                           ("tstep", self.tr("Min timestep (s)"))):
            widget = QLabel("-")
            self.live[key] = widget
            form.addRow(label, widget)
        outer.addWidget(box)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setFont(monospace_font(10))
        outer.addWidget(self.log, 1)

        row = QHBoxLayout()
        self.cancel_button = QPushButton(self.tr("Cancel"))
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)
        self.load_button = QPushButton(self.tr("Load results"))
        self.load_button.setEnabled(False)
        self.load_button.clicked.connect(self._load)
        row.addWidget(self.cancel_button); row.addWidget(self.load_button); row.addStretch()
        outer.addLayout(row)

        box = QGroupBox(self.tr("Flow animation"))
        vbox = QVBoxLayout(box)
        note = QLabel(self.tr(
            "A 3D web page of the finished run, with particles drifting on the water. For "
            "the model's own velocities, run with Outputs set to Depth + velocity + "
            "discharge; otherwise they are estimated."))
        note.setWordWrap(True)
        vbox.addWidget(note)
        form = QFormLayout()
        self.flow_drape = QgsMapLayerComboBox()
        self.flow_drape.setFilters(QgsMapLayerProxyModel.RasterLayer)
        self.flow_drape.setAllowEmptyLayer(True, self.tr("Shaded terrain only"))
        self.flow_drape.setCurrentIndex(0)
        self.flow_drape.setToolTip(self.tr(
            "An aerial photo or street map to lay over the terrain. It becomes part of the "
            "page, so check that its licence lets you share it."))
        form.addRow(self.tr("Map to drape"), self.flow_drape)
        vbox.addLayout(form)
        row = QHBoxLayout()
        self.flow_button = QPushButton(self.tr("Export flow animation..."))
        self.flow_button.clicked.connect(self._export_flow)
        self.flow_open = QPushButton(self.tr("Open animation"))
        self.flow_open.setEnabled(False)
        self.flow_open.clicked.connect(self._open_flow)
        row.addWidget(self.flow_button); row.addWidget(self.flow_open); row.addStretch()
        vbox.addLayout(row)
        self._flow = None
        self._flow_page = ""
        outer.addWidget(box)
        return page

    # -- terrain download ----------------------------------------------------
    def _download_area(self):
        """(extent, crs) to download for: the extent box if set, else the map view."""
        if self.extent_box.isChecked():
            return self.extent_box.outputExtent(), self.extent_box.outputCrs()
        canvas = self.iface.mapCanvas() if hasattr(self.iface, "mapCanvas") else None
        if canvas is None:
            return None, None
        return canvas.extent(), canvas.mapSettings().destinationCrs()

    def _download_gem15(self, checked=False, path=None):
        extent, crs = self._download_area()
        if extent is None or extent.isEmpty():
            self.iface.messageBar().pushMessage(
                "LISFLOOD-FP", self.tr("Set the extent, or zoom the map to the area."),
                level=Qgis.Warning, duration=6)
            return
        if path is None:
            start = self.deck_widget.filePath() or QgsProject.instance().homePath() or ""
            path, _filter = QFileDialog.getSaveFileName(
                self, self.tr("Save GEM-15 terrain"),
                os.path.join(os.path.dirname(start) if start else "", "gem15_dtm.tif"),
                self.tr("GeoTIFF (*.tif)"))
            if not path:
                return
        if not path.lower().endswith((".tif", ".tiff")):
            path += ".tif"
        context = QgsProject.instance().transformContext()

        def work(_task):
            return G15.download(extent, crs, path, context=context)

        self._gem15_task = QgsTask.fromFunction(
            self.tr("Downloading GEM-15 terrain"), work, on_finished=self._gem15_downloaded)
        self.gem15_button.setEnabled(False)
        self.gem15_status.setVisible(True)
        self.gem15_status.setText(self.tr("Downloading GEM-15 terrain..."))
        QgsApplication.taskManager().addTask(self._gem15_task)

    def _gem15_downloaded(self, exception, result=None):
        self._gem15_task = None
        self.gem15_button.setEnabled(True)
        if exception is not None or not result:
            text = str(exception) if exception is not None else self.tr("Nothing came back.")
            self.gem15_status.setText(text)
            self.iface.messageBar().pushMessage("LISFLOOD-FP", text, level=Qgis.Warning,
                                                duration=8)
            return
        layer = QgsRasterLayer(result["path"], self.tr("GEM-15 terrain"), "gdal")
        if not layer.isValid():
            self.gem15_status.setText(self.tr("Could not open %s.") % result["path"])
            return
        style_elevation(layer)
        QgsProject.instance().addMapLayer(layer)
        self.dem_combo.setLayer(layer)
        self.gem15_status.setText(" ".join([
            G15.describe(result),
            self.tr("It is now the DEM."),
            self.tr("GEM-15 (c) Google, CC BY 4.0; experimental, heights above EGM96.")]))

    # -- rainfall download ---------------------------------------------------
    def _download_rain(self):
        """Fetch the area's rainfall on a worker thread, then fill the table."""
        if self.extent_box.isChecked():
            extent, crs = self.extent_box.outputExtent(), self.extent_box.outputCrs()
        else:
            dem = self.dem_combo.currentLayer()
            if dem is None:
                self.iface.messageBar().pushMessage(
                    "LISFLOOD-FP", self.tr("Choose a DEM first: the rainfall is for its area."),
                    level=Qgis.Warning, duration=6)
                return
            extent, crs = dem.extent(), dem.crs()
        source, hours = self.rain_source.currentData(), self.rain_hours.value()
        if source in RA.NEEDS_KEY and not RF.cds_key() and not self._ask_cds_key():
            return
        start = self.rain_start.dateTime().toUTC().toSecsSinceEpoch()
        context = QgsProject.instance().transformContext()

        def work(task):
            return RF.download(extent, crs, source, start, hours, context,
                               cancelled=task.isCanceled)

        self._rain_task = QgsTask.fromFunction(
            self.tr("Downloading rainfall"), work, on_finished=self._rain_downloaded)
        self.rain_button.setEnabled(False)
        self.rain_status.setText(self.tr("Downloading %s...") % RA.LABELS[source])
        QgsApplication.taskManager().addTask(self._rain_task)

    def _rain_source_changed(self, _index=0):
        """Show the key only for the source that needs it."""
        needed = self.rain_source.currentData() in RA.NEEDS_KEY
        self.cds_key_button.setVisible(needed)
        label = self._rain_form.labelForField(self.cds_key_button)
        if label is not None:
            label.setVisible(needed)
        self.cds_key_button.setText(
            self.tr("Change key...") if RF.cds_key() else self.tr("Add free key..."))

    def _ask_cds_key(self, _checked=False):
        """Ask for the user's Copernicus key. Returns whether there is one now."""
        key, ok = QInputDialog.getText(
            self, self.tr("Copernicus key"), self.tr(
                "ERA5-Land needs a free key from the Copernicus Climate Data Store.\n\n"
                "1. Register and log in at cds.climate.copernicus.eu\n"
                "2. Accept the licence on the ERA5-Land time-series page\n"
                "3. Copy the key from your profile page and paste it here\n\n"
                "It is kept, unencrypted, in your QGIS profile."),
            enum_value(QLineEdit, "EchoMode.Password", "Password"))
        if ok:
            RF.set_cds_key(key)
        self._rain_source_changed()
        return bool(ok and RF.cds_key())

    def _rain_downloaded(self, exception, result=None):
        self._rain_task = None
        self.rain_button.setEnabled(True)
        if exception is not None or not result:
            text = str(exception) if exception is not None else self.tr("No rainfall came back.")
            self.rain_status.setText(text)
            self.iface.messageBar().pushMessage("LISFLOOD-FP", text, level=Qgis.Warning,
                                                duration=8)
            return
        self.fill_rain(result["times"], result["rates"])
        self.sim_time.setValue(result["hours"] * 3600.0)
        self.rain_status.setText(" ".join(
            [RF.describe(result)] + result["notes"] +
            [self.tr("The table now holds it, with time 0 at the start; the simulation "
                     "time is set to %g s.") % (result["hours"] * 3600.0),
             RA.CREDITS[result["source"]] + "."]))

    def fill_rain(self, times, rates):
        """Replace the rainfall table's rows."""
        self.rain.setRowCount(len(times))
        for row, (t, v) in enumerate(zip(times, rates)):
            self.rain.setItem(row, 0, QTableWidgetItem("%.10g" % t))
            self.rain.setItem(row, 1, QTableWidgetItem("%g" % v))

    @staticmethod
    def _spin(value, lo, hi, decimals, tip=None):
        widget = QDoubleSpinBox()
        widget.setRange(lo, hi)
        widget.setDecimals(decimals)
        widget.setValue(value)
        if tip:
            widget.setToolTip(tip)
            widget.setSpecialValueText(tip)
        return widget

    @staticmethod
    def _preselect(fields, layer):
        """Point the field pickers at the chosen layer and preselect the usual names."""
        for combo, default in fields.values():
            combo.setLayer(layer)
            if layer is None:
                continue
            names = [f.name() for f in layer.fields()]
            match = next((n for n in names if n.lower() == default), None)
            combo.setField(match if match else "")

    def _remove_edge(self):
        if self.edges.currentRow() >= 0:
            self.edges.removeRow(self.edges.currentRow())

    # -- state -----------------------------------------------------------
    def _refresh_binary(self):
        path = settings.binary_path()
        if not path:
            self.binary_label.setText(self.tr(
                "<b>No executable configured.</b> Building a deck works without one; "
                "running needs it. Use Processing ▸ LISFLOOD-FP ▸ Setup."))
            return
        try:
            caps = probe(path)
            self.binary_label.setText(self.tr("Using %s") % caps.describe())
        except RunnerError as exc:
            self.binary_label.setText(self.tr("<b>Executable problem:</b> %s") % exc)

    # -- actions ---------------------------------------------------------
    def _collect(self, require_deck=True):
        """The Model tab as buildmodel parameters.

        The emulator builds one deck per scenario in its own folder, so it asks for
        the set-up without the deck folder.
        """
        dem = self.dem_combo.currentLayer()
        if dem is None:
            raise ValueError(self.tr("Choose a DEM on the Model tab."))
        deck = self.deck_widget.filePath()
        if require_deck and not deck:
            raise ValueError(self.tr("Choose a deck folder."))

        edges = []
        for r in range(self.edges.rowCount()):
            cells = [self.edges.item(r, c) for c in range(5)]
            if not cells[0] or not cells[0].text().strip():
                continue
            edges.extend([(c.text().strip() if c else "") for c in cells])

        rain = []
        for r in range(self.rain.rowCount()):
            t = self.rain.item(r, 0)
            v = self.rain.item(r, 1)
            if t and v and t.text().strip() and v.text().strip():
                rain.extend([t.text().strip(), v.text().strip()])

        outputs = {0: [0], 1: [0, 1], 2: [0, 2, 3]}[self.outputs.currentIndex()]

        river = self.river_layer.currentLayer()
        river_params = {}
        if river is not None:
            river_params["RIVER"] = river
            for key, (combo, _default) in self.river_fields.items():
                if combo.currentField():
                    river_params[key] = combo.currentField()

        params = {
            "DEM": dem,
            "CELLSIZE": self.cellsize.value(),
            "MANNING_VALUE": self.manning_value.value(),
            "SIM_TIME": self.sim_time.value(),
            "SAVEINT": self.saveint.value(),
            "SOLVER": self.solver.currentIndex(),
            "OUTPUTS": outputs,
            "EDGE_BOUNDARIES": edges,
            "AUTO_OUTFLOW": self.auto_outflow.isChecked(),
            "AUTO_OUTFLOW_WIDTH": self.auto_outflow_width.value(),
            "RAIN": rain,
            "INFILTRATION": self.infiltration.value(),
        }
        if require_deck:
            params["OUTPUT"] = deck
        params.update(river_params)
        for name, (picker, combos) in self.feature_layers.items():
            if picker.currentLayer() is not None:
                params[name] = picker.currentLayer()
                # a field left blank is passed on as blank: the algorithm would otherwise
                # fall back on a field that has the usual name
                params.update((field, combo.currentField())
                              for field, (combo, _default) in combos.items())
        if self.extent_box.isChecked():
            params["EXTENT"] = self.extent_box.outputExtent()
        for key, combo in (("MANNING", self.manning_combo),
                           ("START_DEPTH", self.start_combo),
                           ("BOUNDARY_POINTS", self.bc_points),
                           ("TIMESERIES", self.ts_table)):
            layer = combo.currentLayer()
            if layer is not None:
                params[key] = layer
        return params

    def _go(self, run):
        import processing
        try:
            params = self._collect()
        except ValueError as exc:
            self.iface.messageBar().pushMessage("LISFLOOD-FP", str(exc),
                                                level=Qgis.Warning, duration=6)
            return
        self.log.clear()
        self.tabs.setCurrentIndex(1)
        self._append(self.tr("Building deck..."), 0)
        try:
            built = processing.run("lisfloodfp:buildmodel", params)
        except Exception as exc:
            self._append(str(exc), 2)
            self.status.setText(self.tr("Deck could not be built."))
            return
        self._deck = built
        self._append(self.tr("Deck written to %s") % built["DECK_FOLDER"], 0)
        self.load_button.setEnabled(True)
        self.faces_button.setEnabled(os.path.exists(self._faces_path()))
        if run:
            self._start(built)

    def _start(self, built):
        path = settings.binary_path()
        if not path:
            self._append(self.tr(
                "No executable configured, so the deck was built but not run."), 1)
            return
        from ..core.par import ParFile
        par = ParFile.parse(built["PAR_FILE"])
        task = RunTask(path, built["PAR_FILE"],
                       float(par.get("sim_time") or 3600.0),
                       par.get("resroot") or "res",
                       built["RESULTS_FOLDER"],
                       self.threads.value() or settings.threads())
        queued = enum_value(Qt, "ConnectionType.QueuedConnection", "QueuedConnection")
        task.logged.connect(self._append, queued)
        task.stats.connect(self._live, queued)
        task.taskCompleted.connect(self._finished)
        task.taskTerminated.connect(self._finished)
        self.task = task
        self.progress.setValue(0)
        self.cancel_button.setEnabled(True)
        self.run_button.setEnabled(False)
        self.compare_button.setEnabled(False)
        self.status.setText(self.tr("Running..."))
        QgsApplication.taskManager().addTask(task)

    def _cancel(self):
        task = self.task or (self._comparison and self._comparison[1])
        if task:
            task.cancel()
            self.status.setText(self.tr("Cancelling..."))

    def _finished(self):
        self.cancel_button.setEnabled(False)
        self.run_button.setEnabled(True)
        self.compare_button.setEnabled(True)
        result = getattr(self.task, "result", None)
        if result is None:
            self.status.setText(self.tr("Run did not finish."))
        else:
            outcome = result.outcome
            self.status.setText(outcome.message)
            for warning in outcome.warnings:
                self._append(warning, 1)
            if outcome.ok:
                self.progress.setValue(100)
                self._load()
        self.task = None

    def _load(self):
        if not self._deck:
            return
        from ..core.par import ParFile
        par = ParFile.parse(self._deck["PAR_FILE"])
        dem = self.dem_combo.currentLayer()
        crs = dem.crs() if dem is not None else QgsCoordinateReferenceSystem()
        layers = load_results(
            self._deck["RESULTS_FOLDER"], par.get("resroot") or "res", crs,
            saveint=float(par.get("saveint") or 1.0),
            project=QgsProject.instance(),
            group_name="LISFLOOD-FP: %s" % (par.get("resroot") or "res"))
        self._append(self.tr("Loaded %d layer(s).") % len(layers), 0)

    # -- flood features --------------------------------------------------
    def _faces_path(self):
        return os.path.join(self._deck["DECK_FOLDER"], "structures.geojson")

    def _show_faces(self):
        if load_structures(self._faces_path()) is None:
            self._append(self.tr("Could not open %s.") % self._faces_path(), 2)

    def _compare_features(self):
        """Run the model without and with the features, as a background task."""
        try:
            params = self._collect()
            if not any(name in params for name in self.feature_layers):
                raise ValueError(self.tr("Choose at least one layer of flood features."))
        except ValueError as exc:
            self.iface.messageBar().pushMessage("LISFLOOD-FP", str(exc),
                                                level=Qgis.Warning, duration=6)
            return
        params["FOLDER"] = os.path.join(params.pop("OUTPUT"), "comparison")
        for key in ("OUTPUTS", "SAVEINT"):          # the comparison sets its own
            params.pop(key)
        params["THREADS"] = self.threads.value()
        alg = QgsApplication.processingRegistry().createAlgorithmById(
            "lisfloodfp:comparefeatures")
        if alg is None:
            self._append(self.tr("The comparison algorithm is not available."), 2)
            return
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        feedback = TaskFeedback()
        queued = enum_value(Qt, "ConnectionType.QueuedConnection", "QueuedConnection")
        feedback.logged.connect(self._append, queued)
        feedback.progressChanged.connect(self._compare_progress, queued)
        task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)
        task.executed.connect(self._compared)
        # the task, its context and feedback must outlive this call
        self._comparison = (alg, task, context, feedback)
        self.compare_button.setEnabled(False)
        self.run_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.log.clear()
        self.progress.setValue(0)
        self.tabs.setCurrentIndex(1)
        self.status.setText(self.tr("Comparing: two runs, without and with the features."))
        QgsApplication.taskManager().addTask(task)

    def _compare_progress(self, value):
        self.progress.setValue(int(value))

    def _compared(self, ok, results):
        self._comparison = None
        self.compare_button.setEnabled(True)
        self.run_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        path = (results or {}).get("CHANGE")
        if not ok or not path:
            self.status.setText(self.tr("The comparison did not finish; see the messages."))
            return
        self.progress.setValue(100)
        self.status.setText(self.tr("Comparison finished. The table is in the log and in %s")
                            % results["TABLE"])
        layer = QgsRasterLayer(path, self.tr("Change in maximum depth (m)"), "gdal")
        if layer.isValid():
            QgsProject.instance().addMapLayer(style_change(layer))

    # -- flow animation --------------------------------------------------
    def _flow_results(self):
        """(results folder, .par) of this session's run, or of the deck folder chosen."""
        from ..core.par import ParFile
        if self._deck:
            return self._deck["RESULTS_FOLDER"], self._deck["PAR_FILE"]
        par_path = os.path.join(self.deck_widget.filePath() or "", "model.par")
        if not os.path.isfile(par_path):
            return None, None
        dirroot = ParFile.parse(par_path).get("dirroot") or ""
        return os.path.join(os.path.dirname(par_path), dirroot), par_path

    def _export_flow(self, checked=False, path=None):
        from ..core.par import ParFile
        results, par_path = self._flow_results()
        if not results or not os.path.isdir(results):
            self.iface.messageBar().pushMessage(
                "LISFLOOD-FP", self.tr("Run a model first, or choose the deck folder of a "
                                       "finished run on the Model tab."),
                level=Qgis.Warning, duration=6)
            return
        if path is None:
            path, _filter = QFileDialog.getSaveFileName(
                self, self.tr("Save flow animation"),
                os.path.join(os.path.dirname(par_path), FP.DEFAULT_NAME),
                self.tr("Web page (*.html)"))
            if not path:
                return
        if not path.lower().endswith((".html", ".htm")):
            path += ".html"
        params = {"FOLDER": results, "PAR_FILE": par_path, "OUTPUT": path,
                  "RESROOT": ParFile.parse(par_path).get("resroot") or "res"}
        if self.flow_drape.currentLayer() is not None:
            params["DRAPE"] = [self.flow_drape.currentLayer()]
        alg = QgsApplication.processingRegistry().createAlgorithmById("lisfloodfp:exportflow")
        if alg is None:
            self._append(self.tr("The flow animation algorithm is not available."), 2)
            return
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        feedback = TaskFeedback()
        queued = enum_value(Qt, "ConnectionType.QueuedConnection", "QueuedConnection")
        feedback.logged.connect(self._append, queued)
        feedback.progressChanged.connect(self._flow_progress, queued)
        task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)
        task.executed.connect(self._flow_exported)
        # the task, its context and feedback must outlive this call
        self._flow = (alg, task, context, feedback)
        self.flow_button.setEnabled(False)
        self._append(self.tr("Making the flow animation..."), 0)
        QgsApplication.taskManager().addTask(task)

    def _flow_progress(self, value):
        self.flow_button.setText(self.tr("Exporting... %d%%") % int(value))

    def _flow_exported(self, ok, results):
        self._flow = None
        self.flow_button.setEnabled(True)
        self.flow_button.setText(self.tr("Export flow animation..."))
        if not ok or not (results or {}).get("OUTPUT"):
            self._append(self.tr("The flow animation was not written; see the messages "
                                 "above."), 2)
            return
        self._flow_page = results["OUTPUT"]
        self.flow_open.setEnabled(True)
        self._append(self.tr("Flow animation ready (%.1f MB): %s")
                     % (results.get("SIZE_MB") or 0.0, self._flow_page), 0)

    def _open_flow(self):
        if self._flow_page and os.path.exists(self._flow_page):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._flow_page))

    # -- display ---------------------------------------------------------
    def _append(self, text, level):
        prefix = {0: "", 1: "WARNING: ", 2: "ERROR: "}.get(level, "")
        self.log.appendPlainText(prefix + text)

    def _live(self, fraction, tracker):
        self.progress.setValue(int(100 * fraction))
        def fmt(value, spec="%.1f"):
            return "-" if value is None else spec % value
        self.live["area"].setText(fmt(tracker.wetted_area, "%.0f"))
        self.live["volume"].setText(fmt(tracker.volume, "%.0f"))
        self.live["q"].setText("%s / %s" % (fmt(tracker.qin, "%.3f"),
                                            fmt(tracker.qout, "%.3f")))
        self.live["tstep"].setText(fmt(tracker.min_tstep, "%.4f"))
        if tracker.last_time is not None:
            self.status.setText(self.tr("Running: model time %.0f s (%.0f%%)")
                                % (tracker.last_time, 100 * fraction))

    def tr(self, text):
        return QCoreApplication.translate("LisfloodDock", text)
