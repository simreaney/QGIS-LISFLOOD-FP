"""Download Google's GEM-15 terrain (or surface) model for the model area."""

from qgis.core import (QgsProcessingException, QgsProcessingLayerPostProcessorInterface,
                       QgsProcessingOutputNumber, QgsProcessingOutputString,
                       QgsProcessingParameterBoolean, QgsProcessingParameterCrs,
                       QgsProcessingParameterEnum, QgsProcessingParameterExtent,
                       QgsProcessingParameterNumber,
                       QgsProcessingParameterRasterDestination)

from ..core import gem15 as G
from ..gis import gem15 as G15
from ..gis.loader import style_elevation
from .base import LisfloodAlgorithm


class _ElevationStyler(QgsProcessingLayerPostProcessorInterface):
    instance = None

    def postProcessLayer(self, layer, context, feedback):
        style_elevation(layer)

    @staticmethod
    def create():
        # Processing does not take ownership, so the styler must outlive the run
        _ElevationStyler.instance = _ElevationStyler()
        return _ElevationStyler.instance


class DownloadGem15Algorithm(LisfloodAlgorithm):
    GROUP = "Model setup"
    GROUP_ID = "setup"

    EXTENT = "EXTENT"
    PRODUCT = "PRODUCT"
    CELLSIZE = "CELLSIZE"
    CRS = "CRS"
    FILL = "FILL"
    OUTPUT = "OUTPUT"
    GAPS = "GAPS"

    def name(self):
        return "downloadgem15"

    def displayName(self):
        return self.tr("Download GEM-15 terrain")

    def shortHelpString(self):
        return self.tr(
            "Downloads Google's GEM-15 elevation model for an area, ready to use as the "
            "model's DEM. GEM-15 is a near-global 15 m model made from sub-metre stereo "
            "satellite imagery. The terrain model (DTM) is bare earth, which is what a "
            "flood model needs; the surface model (DSM) keeps buildings and trees.\n\n"
            "Only the part of each one-degree tile under the area is read, so a few "
            "square kilometres take seconds. Tiles are mosaicked and reprojected to the "
            "chosen CRS (empty: the area's own if it is in metres, otherwise its UTM "
            "zone).\n\n"
            "GEM-15 has no data over water, snow and ice, and where its stereo matching "
            "failed. The flood model treats a no-data cell as a wall, so gaps are filled "
            "by interpolation by default; the optional gaps layer shows where. A river "
            "filled this way has no channel, so give it one with the channel network or "
            "a burned-in bed.\n\n"
            "Coverage: 60 S to 84 N, except Russia, China, Mongolia, Greenland and "
            "Antarctica. Heights are metres above the EGM96 geoid, which can differ from "
            "a national datum by tens of centimetres or more, and Google reports regional "
            "offsets of several metres against lidar: check against local levels before "
            "using fixed water levels. Google marks GEM-15 experimental.\n\n"
            "GEM-15 (c) Google, CC BY 4.0. Batchu et al. (2026), doi:10.31223/X55N75.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterExtent(
            self.EXTENT, self.tr("Area")))
        self.addParameter(QgsProcessingParameterEnum(
            self.PRODUCT, self.tr("Model"), options=[G.LABELS[p] for p in G.PRODUCTS],
            defaultValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            self.CELLSIZE, self.tr("Cell size (m)"), type=QgsProcessingParameterNumber.Double,
            defaultValue=G.NATIVE, minValue=1.0))
        self.addParameter(QgsProcessingParameterCrs(
            self.CRS, self.tr("Output CRS (empty = the area's, or its UTM zone)"),
            optional=True))
        self.addParameter(QgsProcessingParameterBoolean(
            self.FILL, self.tr("Fill gaps (water, failed matches) by interpolation"),
            defaultValue=True))
        self.addParameter(QgsProcessingParameterRasterDestination(
            self.OUTPUT, self.tr("GEM-15 elevation")))
        self.addParameter(QgsProcessingParameterRasterDestination(
            self.GAPS, self.tr("Where GEM-15 had no data"), optional=True,
            createByDefault=False))
        self.addOutput(QgsProcessingOutputNumber("GAP_PERCENT",
                                                 self.tr("Cells with no data (%)")))
        self.addOutput(QgsProcessingOutputString("TILES", self.tr("GEM-15 tiles used")))
        self.addOutput(QgsProcessingOutputString("OUTPUT_CRS", self.tr("Output CRS")))

    def processAlgorithm(self, parameters, context, feedback):
        extent = self.parameterAsExtent(parameters, self.EXTENT, context)
        crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
        target = self.parameterAsCrs(parameters, self.CRS, context)
        product = G.PRODUCTS[self.parameterAsEnum(parameters, self.PRODUCT, context)]
        out = self.parameterAsOutputLayer(parameters, self.OUTPUT, context)
        gaps = self.parameterAsOutputLayer(parameters, self.GAPS, context) or None
        try:
            result = G15.download(
                extent, crs, out, product=product,
                cellsize=self.parameterAsDouble(parameters, self.CELLSIZE, context),
                target=target if target is not None and target.isValid() else None,
                fill=self.parameterAsBoolean(parameters, self.FILL, context),
                gaps_path=gaps, context=context.transformContext(), feedback=feedback)
        except (G.Gem15Error, OSError, ValueError) as exc:
            raise QgsProcessingException(str(exc))
        if result["missing"]:
            feedback.pushWarning("No GEM-15 data in tile(s) %s (sea, or outside its "
                                 "coverage)." % ", ".join(result["missing"]))
        if result["gap_share"] > 0.2:
            feedback.pushWarning(
                "%.0f%% of the area had no data. Filled gaps that large are smooth guesses, "
                "not terrain." % (100 * result["gap_share"]))
        feedback.pushInfo(G15.describe(result))
        feedback.pushInfo("GEM-15 (c) Google, CC BY 4.0.")
        if context.willLoadLayerOnCompletion(out):
            context.layerToLoadOnCompletionDetails(out).setPostProcessor(
                _ElevationStyler.create())
        return {self.OUTPUT: out, self.GAPS: gaps, "GAP_PERCENT": 100.0 * result["gap_share"],
                "TILES": ", ".join(result["tiles"]), "OUTPUT_CRS": result["crs"]}
