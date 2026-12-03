"""Score a modelled flood against an observed flood outline."""

import csv

from qgis.core import (QgsProcessing, QgsProcessingException,
                       QgsProcessingLayerPostProcessorInterface, QgsProcessingOutputNumber,
                       QgsProcessingOutputString, QgsProcessingParameterBand,
                       QgsProcessingParameterFeatureSource,
                       QgsProcessingParameterFileDestination, QgsProcessingParameterNumber,
                       QgsProcessingParameterRasterDestination,
                       QgsProcessingParameterRasterLayer)

from ..core import performance as P
from ..gis import observed as OBS
from ..gis.loader import style_contingency
from .base import LisfloodAlgorithm


class ContingencyStyler(QgsProcessingLayerPostProcessorInterface):
    """Gives an agreement map its categories and colours when Processing loads it."""

    instance = None

    def postProcessLayer(self, layer, context, feedback):
        style_contingency(layer)

    @staticmethod
    def create():
        # Processing does not take ownership, so the styler must outlive the run
        ContingencyStyler.instance = ContingencyStyler()
        return ContingencyStyler.instance


def observed_and_domain(observed, area, crs, gt, shape, context, feedback,
                        dem_path=None):
    """Rasterise the outline (and evaluation area) onto a grid; also the cells to count.

    Returns (observed mask, domain mask or None, outline area in map units^2).
    """
    try:
        mask, outline_area = OBS.rasterize(observed, crs, gt, shape[1], shape[0], context)
    except OBS.ObservedError as exc:
        raise QgsProcessingException(str(exc))
    domain = None
    if dem_path:
        domain = OBS.dem_domain(dem_path, shape)
        if domain is not None and not domain.all():
            feedback.pushInfo("Left out %d cell(s) that are nodata in the model's DEM."
                              % int((~domain).sum()))
    if area is not None:
        try:
            inside, _ = OBS.rasterize(area, crs, gt, shape[1], shape[0], context)
        except OBS.ObservedError as exc:
            raise QgsProcessingException("Evaluation area: %s" % exc)
        domain = inside if domain is None else domain & inside
        feedback.pushInfo("Evaluated within the area given: %d cell(s)."
                          % int(domain.sum()))
    return mask, domain, outline_area


def warn_outside(feedback, result, outline_area):
    """Say when much of the observed outline lies outside the cells evaluated."""
    if outline_area <= 0:
        return
    counted = result["observed_ha"] * 1e4
    share = counted / outline_area
    if share < 0.95:
        feedback.pushWarning(
            "Only %.0f%% of the observed flood outline's area falls on cells that were "
            "evaluated; the rest is outside the model domain or the evaluation area and "
            "is not counted." % (100.0 * min(share, 1.0)))


class PerformanceAlgorithm(LisfloodAlgorithm):
    GROUP = "Calibration"
    GROUP_ID = "calibration"

    DEPTH = "DEPTH"
    BAND = "BAND"
    OBSERVED = "OBSERVED"
    AREA = "AREA"
    THRESHOLD = "THRESHOLD"
    OUTPUT_MAP = "OUTPUT_MAP"
    OUTPUT_CSV = "OUTPUT_CSV"

    def name(self):
        return "performance"

    def displayName(self):
        return self.tr("Compare with observed flood extent")

    def shortHelpString(self):
        return self.tr(
            "Scores a modelled maximum depth grid against an observed maximum flood "
            "extent, such as an outline mapped from aerial or satellite images or "
            "wrack marks.\n\n"
            "A cell is modelled as flooded when its depth reaches the threshold, and "
            "observed as flooded when its centre lies inside the outline. Each cell "
            "is then a hit (A, flooded in both), a false alarm (B, modelled only), a "
            "miss (C, observed only) or a correct negative (D, dry in both).\n\n"
            "Accuracy\n"
            "- Critical success index, CSI = A / (A + B + C): the usual calibration "
            "measure; 1 is a perfect match. It ignores D, so it does not reward a large "
            "dry domain.\n"
            "- Hit rate (recall, producer's accuracy) = A / (A + C): the share of the "
            "observed flood the model reproduces.\n"
            "- F1 score = 2A / (2A + B + C).\n"
            "- Overall accuracy = (A + D) / all cells, and Cohen's kappa, which "
            "discounts chance agreement. Both depend on how much dry land is in the "
            "domain.\n\n"
            "Precision\n"
            "- Precision (user's accuracy) = A / (A + B): the share of the modelled "
            "flood that was observed.\n"
            "- False alarm ratio = B / (A + B).\n\n"
            "Bias\n"
            "- Error bias = B / C: above 1 the model tends to over-predict, below 1 "
            "to under-predict.\n"
            "- Modelled / observed flooded area = (A + B) / (A + C).\n\n"
            "The comparison is made on the depth grid's own cells. When the grid is a "
            "model result in a deck's results folder, cells that are nodata in the "
            "deck's DEM are left out. An evaluation area limits the comparison "
            "further, for example to the area an image covered or to leave out the "
            "permanent river channel.\n\n"
            "The agreement map shows where each kind of cell lies.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(
            self.DEPTH, self.tr("Modelled maximum depth (e.g. res.max)")))
        self.addParameter(QgsProcessingParameterBand(
            self.BAND, self.tr("Band"), defaultValue=1, parentLayerParameterName=self.DEPTH))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.OBSERVED, self.tr("Observed flood extent (polygons)"),
            types=[QgsProcessing.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.AREA, self.tr("Evaluate only within (polygons, optional)"),
            types=[QgsProcessing.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.THRESHOLD, self.tr("Flood depth threshold (m)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=P.DEFAULT_THRESHOLD,
            minValue=0.0))
        self.addParameter(QgsProcessingParameterRasterDestination(
            self.OUTPUT_MAP, self.tr("Agreement map (hits, false alarms, misses)"),
            optional=True))
        self.addParameter(QgsProcessingParameterFileDestination(
            self.OUTPUT_CSV, self.tr("Statistics table"), fileFilter="CSV (*.csv)",
            optional=True, createByDefault=False))
        for key, label, _, _ in P.METRICS:
            self.addOutput(QgsProcessingOutputNumber(key.upper(), self.tr(label)))
        for key in ("hits", "false_alarms", "misses", "correct_negatives"):
            self.addOutput(QgsProcessingOutputNumber(
                key.upper(), self.tr(key.replace("_", " ").capitalize())))
        self.addOutput(QgsProcessingOutputString("REPORT", self.tr("Report")))

    def processAlgorithm(self, parameters, context, feedback):
        layer = self.parameterAsRasterLayer(parameters, self.DEPTH, context)
        if layer is None:
            raise QgsProcessingException(self.tr("A depth raster is required."))
        band = self.parameterAsInt(parameters, self.BAND, context) or 1
        observed = self.parameterAsSource(parameters, self.OBSERVED, context)
        if observed is None:
            raise QgsProcessingException(self.tr("An observed flood extent is required."))
        area = self.parameterAsSource(parameters, self.AREA, context)
        threshold = self.parameterAsDouble(parameters, self.THRESHOLD, context)

        path = layer.source()
        try:
            depth, gt, wkt = OBS.read_depth(path, band)
        except OBS.ObservedError as exc:
            raise QgsProcessingException(str(exc))
        crs = layer.crs()
        if not crs.isValid():
            crs = observed.sourceCrs()
            feedback.pushWarning(
                "The depth grid has no CRS, so it is taken to be in the outline's CRS "
                "(%s). LISFLOOD-FP writes no CRS; load results through the plugin, or "
                "set the layer's CRS, to avoid this." % crs.authid())

        dem = OBS.deck_dem(path)
        mask, domain, outline_area = observed_and_domain(
            observed, area, crs, gt, depth.shape, context, feedback, dem)
        try:
            result = P.compare(depth, mask, threshold, domain, OBS.cell_area(gt))
        except P.PerformanceError as exc:
            raise QgsProcessingException(str(exc))
        warn_outside(feedback, result, outline_area)

        text = P.report(result, "%s against the observed extent" % layer.name())
        for line in text.splitlines():
            feedback.pushInfo(line)
        out = {"REPORT": text, self.OUTPUT_MAP: None, self.OUTPUT_CSV: None}
        for key, _, _, _ in P.METRICS:
            out[key.upper()] = result[key]
        for key in ("hits", "false_alarms", "misses", "correct_negatives"):
            out[key.upper()] = result[key]

        map_path = self.parameterAsOutputLayer(parameters, self.OUTPUT_MAP, context)
        if map_path:
            codes = P.contingency_map(P.flooded(depth, threshold), mask,
                                      P.evaluated(depth.shape, domain, depth))
            OBS.write_classes(map_path, codes, gt, crs, wkt or None)
            out[self.OUTPUT_MAP] = map_path
            if context.willLoadLayerOnCompletion(map_path):
                context.layerToLoadOnCompletionDetails(map_path).setPostProcessor(
                    ContingencyStyler.create())

        csv_path = self.parameterAsFileOutput(parameters, self.OUTPUT_CSV, context)
        if csv_path:
            with open(csv_path, "w", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["statistic", "value"])
                for key, value in P.csv_rows(result):
                    writer.writerow([key, "" if value is None else value])
            out[self.OUTPUT_CSV] = csv_path
        return out
