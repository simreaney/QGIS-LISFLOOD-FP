"""Download a rainfall series for the model area from the GEM weather model."""

from qgis.core import (QgsProcessingException, QgsProcessingOutputNumber,
                       QgsProcessingOutputString, QgsProcessingParameterDateTime,
                       QgsProcessingParameterEnum, QgsProcessingParameterExtent,
                       QgsProcessingParameterFileDestination, QgsProcessingParameterNumber)

from ..core import bc as BC
from ..core import openmeteo as OM
from ..gis import rainfall as RF
from .base import LisfloodAlgorithm


class DownloadRainfallAlgorithm(LisfloodAlgorithm):
    GROUP = "Model setup"
    GROUP_ID = "setup"

    EXTENT = "EXTENT"
    MODEL = "MODEL"
    START = "START"
    HOURS = "HOURS"
    OUTPUT = "OUTPUT"

    def name(self):
        return "downloadrainfall"

    def displayName(self):
        return self.tr("Download GEM rainfall")

    def shortHelpString(self):
        return self.tr(
            "Downloads hourly rainfall for the model area from GEM, the Global "
            "Environmental Multiscale model of Environment and Climate Change Canada "
            "(15 km worldwide), through Open-Meteo. No account or key is needed.\n\n"
            "Give a start in the future or recent past for the forecast, or an older "
            "date to re-run an event with the rain GEM forecast for it (from "
            "Open-Meteo's archive of past forecasts). Times are UTC; empty means the "
            "current hour.\n\n"
            "The model takes one rainfall rate for the whole domain, so the GEM cells "
            "over the area are averaged, weighted by how much of the area each covers. "
            "Each hour is written as a step, and the series ends at 0 so the rain stops "
            "with the data.\n\n"
            "The output is a CSV of time (s from the start) and rain (mm/hr). Give it as "
            "the rainfall file of 'Build model deck' or 'Build and run', and set the "
            "simulation time to at least the hours downloaded. The panel's Model tab "
            "can do all of this with its Download button.\n\n"
            "Rainfall data: Open-Meteo.com (CC BY 4.0), from ECCC's GEM model.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterExtent(
            self.EXTENT, self.tr("Model area")))
        self.addParameter(QgsProcessingParameterEnum(
            self.MODEL, self.tr("Weather model"), options=[label for _, label in OM.MODELS],
            defaultValue=0))
        self.addParameter(QgsProcessingParameterDateTime(
            self.START, self.tr("Start (UTC; empty = the current hour)"), optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.HOURS, self.tr("Hours"), type=QgsProcessingParameterNumber.Integer,
            defaultValue=48, minValue=1, maxValue=384))
        self.addParameter(QgsProcessingParameterFileDestination(
            self.OUTPUT, self.tr("Rainfall series"), fileFilter="CSV (*.csv)"))
        self.addOutput(QgsProcessingOutputString("START_UTC", self.tr("Start (UTC)")))
        self.addOutput(QgsProcessingOutputNumber("HOURS_DOWNLOADED", self.tr("Hours downloaded")))
        self.addOutput(QgsProcessingOutputNumber("SIM_TIME", self.tr("Simulation time to use (s)")))
        self.addOutput(QgsProcessingOutputNumber("TOTAL_MM", self.tr("Total rainfall (mm)")))
        self.addOutput(QgsProcessingOutputNumber("PEAK_MM_HR", self.tr("Peak rate (mm/hr)")))
        self.addOutput(QgsProcessingOutputNumber("CELLS", self.tr("Model cells averaged")))

    def processAlgorithm(self, parameters, context, feedback):
        extent = self.parameterAsExtent(parameters, self.EXTENT, context)
        crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
        model = OM.MODEL_IDS[self.parameterAsEnum(parameters, self.MODEL, context)]
        start = None
        if parameters.get(self.START) not in (None, ""):
            when = self.parameterAsDateTime(parameters, self.START, context)
            if when is not None and when.isValid():
                start = when.toUTC().toSecsSinceEpoch()
        hours = self.parameterAsInt(parameters, self.HOURS, context)
        out = self.parameterAsFileOutput(parameters, self.OUTPUT, context)
        try:
            result = RF.download(extent, crs, model, start, hours,
                                 context.transformContext())
        except (OM.OpenMeteoError, OSError, ValueError) as exc:
            raise QgsProcessingException(str(exc))
        for note in result["notes"]:
            feedback.pushWarning(note)
        feedback.pushInfo(RF.describe(result))
        BC.write_rain_csv(out, result["times"], result["rates"], comments=[
            "Rainfall from %s via Open-Meteo.com (CC BY 4.0)" % OM.LABELS[model],
            "Area mean over %d model cell(s); time 0 is %s"
            % (result["cells"], OM.iso_hour(result["start"])),
            "Each hour is a step; the series ends at 0 so the rain stops with the data",
        ])
        return {self.OUTPUT: out, "START_UTC": OM.iso_hour(result["start"]),
                "HOURS_DOWNLOADED": result["hours"], "SIM_TIME": result["hours"] * 3600.0,
                "TOTAL_MM": result["total"], "PEAK_MM_HR": result["peak"],
                "CELLS": result["cells"]}
