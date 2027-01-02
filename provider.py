"""The LISFLOOD-FP Processing provider."""

import os

from qgis.core import QgsProcessingProvider
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QIcon

from .algs.alg_build_binary import BuildBinaryAlgorithm
from .algs.alg_build_model import BuildModelAlgorithm
from .algs.alg_compare import CompareFeaturesAlgorithm
from .algs.alg_download_gem15 import DownloadGem15Algorithm
from .algs.alg_download_rain import DownloadRainfallAlgorithm
from .algs.alg_emulator_fit import FitEmulatorAlgorithm
from .algs.alg_emulator_predict import PredictEmulatorAlgorithm
from .algs.alg_emulator_train import TrainEmulatorAlgorithm
from .algs.alg_emulator_webpage import ExportForecastPageAlgorithm
from .algs.alg_flow_animation import ExportFlowAnimationAlgorithm
from .algs.alg_load_results import LoadResultsAlgorithm
from .algs.alg_performance import PerformanceAlgorithm
from .algs.alg_run import RunModelAlgorithm
from .algs.alg_sensitivity import SensitivityAlgorithm
from .algs.alg_simulate import SimulateAlgorithm


class LisfloodProvider(QgsProcessingProvider):
    def id(self):
        return "lisfloodfp"

    def name(self):
        return self.tr("LISFLOOD-FP")

    def longName(self):
        return self.tr("LISFLOOD-FP flood inundation model")

    def icon(self):
        path = os.path.join(os.path.dirname(__file__), "icons", "lisflood.svg")
        return QIcon(path) if os.path.exists(path) else QgsProcessingProvider.icon(self)

    def loadAlgorithms(self):
        for cls in (BuildModelAlgorithm, DownloadGem15Algorithm, DownloadRainfallAlgorithm,
                    RunModelAlgorithm,
                    SimulateAlgorithm, CompareFeaturesAlgorithm,
                    LoadResultsAlgorithm, ExportFlowAnimationAlgorithm,
                    BuildBinaryAlgorithm, TrainEmulatorAlgorithm,
                    FitEmulatorAlgorithm, PredictEmulatorAlgorithm,
                    ExportForecastPageAlgorithm, SensitivityAlgorithm,
                    PerformanceAlgorithm):
            self.addAlgorithm(cls())

    def tr(self, text):
        return QCoreApplication.translate("LisfloodProvider", text)
