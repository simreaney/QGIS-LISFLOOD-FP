"""Pieces shared by the panel's tabs."""

from qgis.core import QgsProcessingFeedback
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel,
                                 QLineEdit, QSpinBox, QVBoxLayout, QWidget)

from ..core import emulator as E


class TaskFeedback(QgsProcessingFeedback):
    """Forwards a background algorithm's log to the panel. Connect queued."""

    logged = pyqtSignal(str, int)              # message, level (0 info/1 warn/2 error)

    def pushInfo(self, info):
        super(TaskFeedback, self).pushInfo(info)
        self.logged.emit(info, 0)

    def pushWarning(self, warning):
        super(TaskFeedback, self).pushWarning(warning)
        self.logged.emit(warning, 1)

    def reportError(self, error, fatalError=False):
        super(TaskFeedback, self).reportError(error, fatalError)
        self.logged.emit(error, 2)


class RangeRow(QWidget):
    """min, max, number of runs and spacing for one variable, plus the values."""

    changed = pyqtSignal()

    def __init__(self, unit, lo, hi, n, tr, decimals=2):
        super(RangeRow, self).__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.lo = self._spin(lo, decimals)
        self.hi = self._spin(hi, decimals)
        self.n = QSpinBox()
        self.n.setRange(2, 100)
        self.n.setValue(n)
        self.n.setToolTip(tr("Number of model runs for this variable"))
        self.spacing = QComboBox()
        self.spacing.addItems([tr("even"), tr("log")])
        self.spacing.setToolTip(tr(
            "Log spacing puts more runs at low values, where flood extent changes "
            "fastest. From 0 it doubles: 0, max/8, max/4, max/2, max."))
        self.unit = QLabel(unit + ",")
        for w in (self.lo, QLabel(tr("to")), self.hi, self.unit,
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
    def _spin(value, decimals):
        w = QDoubleSpinBox()
        w.setRange(0.0, 1e6)
        w.setDecimals(decimals)
        w.setSingleStep(10.0 ** -(decimals - 1) if decimals > 2 else 1.0)
        w.setValue(value)
        return w

    def set_design(self, unit, lo, hi, n, spacing="even"):
        """Replace the range and regenerate the values."""
        self.unit.setText(unit + ",")
        for w in (self.lo, self.hi, self.n, self.spacing):
            w.blockSignals(True)
        self.lo.setValue(lo)
        self.hi.setValue(hi)
        self.n.setValue(n)
        self.spacing.setCurrentIndex(1 if spacing == "log" else 0)
        for w in (self.lo, self.hi, self.n, self.spacing):
            w.blockSignals(False)
        self._generate()

    def _generate(self):
        try:
            values = E.design_values(self.lo.value(), self.hi.value(), self.n.value(),
                                     "log" if self.spacing.currentIndex() else "even")
        except E.EmulatorError:
            return
        self.values.setText(", ".join("%g" % v for v in values))

    def parsed(self):
        return E.parse_values(self.values.text())
