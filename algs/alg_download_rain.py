"""Download a past rainfall series for the model area from ERA5-Land or ERA5."""

from qgis.core import (QgsProcessingException, QgsProcessingOutputNumber,
                       QgsProcessingOutputString, QgsProcessingParameterDateTime,
                       QgsProcessingParameterEnum, QgsProcessingParameterExtent,
                       QgsProcessingParameterFileDestination, QgsProcessingParameterNumber)

from ..core import bc as BC
from ..core import reanalysis as RA
from ..gis import rainfall as RF
from .base import LisfloodAlgorithm


class DownloadRainfallAlgorithm(LisfloodAlgorithm):
    GROUP = "Model setup"
    GROUP_ID = "setup"

    EXTENT = "EXTENT"
    SOURCE = "SOURCE"
    START = "START"
    HOURS = "HOURS"
    OUTPUT = "OUTPUT"

    def name(self):
        return "downloadrainfall"

    def displayName(self):
        return self.tr("Download ERA5 rainfall")

    def shortHelpString(self):
        return self.tr(
            "Downloads hourly rainfall for the model area from a reanalysis, ECMWF's "
            "record of past weather, to re-run an event that has happened.\n\n"
            "ERA5-Land has a 9 km grid and starts in 1950. It comes from the Copernicus "
            "Climate Data Store and needs your own free key. Save the key with the "
            "button on the panel's Model tab, or in ~/.cdsapirc, or in the CDSAPI_KEY "
            "environment variable. Accept the dataset's licence once on the website: "
            "%s\n\n"
            "ERA5 has a 25 km grid and starts in 1940. It comes from Open-Meteo and "
            "needs no key.\n\n"
            "Both run to about five days ago, and neither is a forecast. Both smooth "
            "out short, local downpours, so their peak rates are usually too low for "
            "thunderstorms.\n\n"
            "The model takes one rainfall rate for the whole domain, so the grid cells "
            "over the area are averaged, weighted by how much of the area each covers. "
            "Each hour is written as a step, and the series ends at 0 so the rain stops "
            "with the data.\n\n"
            "The output is a CSV of time (s from the start) and rain (mm/hr). Give it as "
            "the rainfall file of 'Build model deck' or 'Build and run', and set the "
            "simulation time to at least the hours downloaded. The panel's Model tab "
            "can do all of this with its Download button.") % RA.CDS_LICENCE_PAGE

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterExtent(
            self.EXTENT, self.tr("Model area")))
        self.addParameter(QgsProcessingParameterEnum(
            self.SOURCE, self.tr("Rainfall record"),
            options=[label for _, label in RA.SOURCES], defaultValue=0))
        self.addParameter(QgsProcessingParameterDateTime(
            self.START, self.tr("Start of the event (UTC)")))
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
        self.addOutput(QgsProcessingOutputNumber("CELLS", self.tr("Grid cells averaged")))

    def processAlgorithm(self, parameters, context, feedback):
        extent = self.parameterAsExtent(parameters, self.EXTENT, context)
        crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
        source = RA.SOURCE_IDS[self.parameterAsEnum(parameters, self.SOURCE, context)]
        when = self.parameterAsDateTime(parameters, self.START, context)
        if when is None or not when.isValid():
            raise QgsProcessingException(self.tr("Give the start of the event."))
        hours = self.parameterAsInt(parameters, self.HOURS, context)
        out = self.parameterAsFileOutput(parameters, self.OUTPUT, context)
        try:
            result = RF.download(extent, crs, source, when.toUTC().toSecsSinceEpoch(), hours,
                                 context.transformContext(), cancelled=feedback.isCanceled,
                                 say=feedback.pushInfo)
        except (RA.RainfallError, OSError, ValueError, KeyError) as exc:
            raise QgsProcessingException(str(exc))
        for note in result["notes"]:
            feedback.pushWarning(note)
        feedback.pushInfo(RF.describe(result))
        BC.write_rain_csv(out, result["times"], result["rates"], comments=[
            "Rainfall from %s. %s" % (RA.LABELS[source], RA.CREDITS[source]),
            "Area mean over %d grid cell(s); time 0 is %s"
            % (result["cells"], RA.iso_hour(result["start"])),
            "Each hour is a step; the series ends at 0 so the rain stops with the data",
        ])
        return {self.OUTPUT: out, "START_UTC": RA.iso_hour(result["start"]),
                "HOURS_DOWNLOADED": result["hours"], "SIM_TIME": result["hours"] * 3600.0,
                "TOTAL_MM": result["total"], "PEAK_MM_HR": result["peak"],
                "CELLS": result["cells"]}
