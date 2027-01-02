"""Build a complete LISFLOOD-FP deck from QGIS layers."""

import os

import numpy as np
from qgis.core import (QgsCoordinateTransform, QgsProcessingException,
                       QgsProcessingParameterBoolean, QgsProcessingParameterCrs,
                       QgsProcessingParameterEnum, QgsProcessingParameterExtent,
                       QgsProcessingParameterFeatureSource, QgsProcessingParameterField,
                       QgsProcessingParameterFile, QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterMatrix, QgsProcessingParameterNumber,
                       QgsProcessingParameterRasterLayer, QgsProcessingParameterString,
                       QgsProcessing)

from ..core import bc as BC
from ..core import features as F
from ..core import gridio
from ..core.river import scale_roughness, write_river
from ..core.par import ParFile
from ..gis import features as FF
from ..gis import rasterprep
from ..gis.vectorprep import VectorPrepError, build_river
from ..qt_compat import advanced_flag, distance_unit_meters
from .base import LisfloodAlgorithm

SOLVERS = [
    ("acceleration", "Acceleration (local inertial) - recommended"),
    ("", "Adaptive storage cell (model default)"),
    ("adaptoff", "Storage cell, fixed timestep (adaptoff)"),
    ("diffusive", "Diffusive channel solver"),
    ("Roe", "Roe shallow water"),
    ("fv1", "FV1 shallow water"),
]
OUTPUTS = [
    ("depth", "Water depth (.wd)"),
    ("elev", "Water surface elevation (.elev)"),
    ("velocity", "Velocity (.Vx/.Vy)"),
    ("discharge", "Discharge (.Qx/.Qy)"),
    ("hazard", "Hazard grids"),
]
#: the flood feature layers and their fields: (parameter, label, geometry,
#: ((parameter, label, usual field name), ...)). The panel is built from this too.
FEATURE_INPUTS = (
    ("WALLS", "Flood walls and banks (lines)", "line", (
        ("WALL_HEIGHT", "Wall height field (m above ground)", "height"),)),
    ("PONDS", "Ponds and basins (polygons)", "polygon", (
        ("POND_DEPTH", "Pond depth field (m below ground)", "depth"),
        ("POND_BUND", "Pond bund height field (m, optional)", "bund"),
        ("POND_WATER", "Pond starting water depth field (m, optional)", "water"))),
    ("LEAKY_DAMS", "Leaky dams (lines across the stream)", "line", (
        ("LEAKY_HEIGHT", "Leaky dam height field (m above stream bed)", "height"),
        ("LEAKY_GAP", "Gap under the dam field (m, optional: 0)", "gap"),
        ("LEAKY_OPEN", "Open share of the dam field (%, optional: 10)", "leak"))),
    ("CULVERTS", "Culverts and outfalls (lines, inlet to outlet)", "line", (
        ("CULVERT_WIDTH", "Culvert width or pipe diameter field (m)", "width"),
        ("CULVERT_HEIGHT", "Culvert height field (m, empty: round pipe)", "height"),
        ("CULVERT_SILL", "Floor above the ground field (m, optional: 0)", "sill"),
        ("CULVERT_FLAP", "Flap valve field (yes or no, optional)", "flap"),
        ("CULVERT_FLOW", "Flow with water at the wall top field (m3/s, optional)",
         "flow"))),
    ("SPILLWAYS", "Spillways and gaps (lines along a wall)", "line", (
        ("SPILLWAY_HEIGHT", "Spillway height field (m above ground, 0: gap)", "height"),)),
    ("GROUND", "Ground changes (polygons)", "polygon", (
        ("GROUND_CHANGE", "Change field (m, + raises, - lowers)", "change"),
        ("GROUND_REMOVE", "Remove a bank field (yes or no)", "remove"))),
    ("CHANNELS", "Relief channels (lines, drawn downstream)", "line", (
        ("CHANNEL_WIDTH", "Relief channel width field (m)", "width"),
        ("CHANNEL_DEPTH", "Relief channel depth field (m)", "depth"))),
    ("AREAS", "SuDS and land-use areas (polygons)", "polygon", (
        ("AREA_MANNING", "Area Manning's n field", "manning"),
        ("AREA_INFIL", "Area infiltration field (mm/hr)", "infil"))),
)
UNITS = ["seconds", "minutes", "hours", "days"]


class BuildModelAlgorithm(LisfloodAlgorithm):
    GROUP = "Model setup"
    GROUP_ID = "setup"

    DEM = "DEM"; EXTENT = "EXTENT"; CELLSIZE = "CELLSIZE"; RESAMPLING = "RESAMPLING"
    CRS = "CRS"
    MANNING = "MANNING"; MANNING_VALUE = "MANNING_VALUE"; START_DEPTH = "START_DEPTH"
    BOUNDARY_POINTS = "BOUNDARY_POINTS"
    BC_TYPE_FIELD = "BC_TYPE_FIELD"; BC_VALUE_FIELD = "BC_VALUE_FIELD"
    BC_SERIES_FIELD = "BC_SERIES_FIELD"
    EDGE_BOUNDARIES = "EDGE_BOUNDARIES"
    AUTO_OUTFLOW = "AUTO_OUTFLOW"; AUTO_OUTFLOW_WIDTH = "AUTO_OUTFLOW_WIDTH"
    TIMESERIES = "TIMESERIES"; TS_NAME_FIELD = "TS_NAME_FIELD"
    TS_TIME_FIELD = "TS_TIME_FIELD"; TS_VALUE_FIELD = "TS_VALUE_FIELD"; TS_UNITS = "TS_UNITS"
    RAIN = "RAIN"; RAIN_UNITS = "RAIN_UNITS"; RAIN_FILE = "RAIN_FILE"
    INFILTRATION = "INFILTRATION"; INFILTRATION_GRID = "INFILTRATION_GRID"
    INFLOW_PEAK = "INFLOW_PEAK"; RAIN_PEAK = "RAIN_PEAK"
    ROUGHNESS_SCALE = "ROUGHNESS_SCALE"
    RIVER = "RIVER"
    RIVER_WIDTH = "RIVER_WIDTH"; RIVER_MANNING = "RIVER_MANNING"
    RIVER_BED_UP = "RIVER_BED_UP"; RIVER_BED_DN = "RIVER_BED_DN"
    RIVER_BC_UP = "RIVER_BC_UP"; RIVER_BC_UP_VALUE = "RIVER_BC_UP_VALUE"
    RIVER_BC_DN = "RIVER_BC_DN"; RIVER_BC_DN_VALUE = "RIVER_BC_DN_VALUE"
    RIVER_SNAP = "RIVER_SNAP"
    WALLS = "WALLS"; WALL_HEIGHT = "WALL_HEIGHT"
    PONDS = "PONDS"; POND_DEPTH = "POND_DEPTH"; POND_BUND = "POND_BUND"
    POND_WATER = "POND_WATER"
    LEAKY_DAMS = "LEAKY_DAMS"; LEAKY_HEIGHT = "LEAKY_HEIGHT"; LEAKY_GAP = "LEAKY_GAP"
    LEAKY_OPEN = "LEAKY_OPEN"
    AREAS = "AREAS"; AREA_MANNING = "AREA_MANNING"; AREA_INFIL = "AREA_INFIL"
    WITHOUT_FEATURES = "WITHOUT_FEATURES"
    CULVERTS = "CULVERTS"; CULVERT_WIDTH = "CULVERT_WIDTH"
    CULVERT_HEIGHT = "CULVERT_HEIGHT"; CULVERT_SILL = "CULVERT_SILL"
    CULVERT_FLAP = "CULVERT_FLAP"; CULVERT_FLOW = "CULVERT_FLOW"
    SPILLWAYS = "SPILLWAYS"; SPILLWAY_HEIGHT = "SPILLWAY_HEIGHT"
    GROUND = "GROUND"; GROUND_CHANGE = "GROUND_CHANGE"; GROUND_REMOVE = "GROUND_REMOVE"
    CHANNELS = "CHANNELS"; CHANNEL_WIDTH = "CHANNEL_WIDTH"
    CHANNEL_DEPTH = "CHANNEL_DEPTH"
    FEATURE_LAYERS = tuple(row[0] for row in FEATURE_INPUTS)
    WEIR_FILE = "structures.weir"; CHECK_LAYER = "structures.geojson"
    STAGE_POINTS = "STAGE_POINTS"
    SIM_TIME = "SIM_TIME"; INITIAL_TSTEP = "INITIAL_TSTEP"
    SAVEINT = "SAVEINT"; MASSINT = "MASSINT"
    SOLVER = "SOLVER"; OUTPUTS_P = "OUTPUTS"
    CHECKPOINT = "CHECKPOINT"; EXTRA_PAR = "EXTRA_PAR"; RESROOT = "RESROOT"
    OUTPUT = "OUTPUT"

    def name(self):
        return "buildmodel"

    def displayName(self):
        return self.tr("Build model deck")

    def shortHelpString(self):
        return self.tr(
            "Writes a complete, runnable LISFLOOD-FP deck from QGIS layers: the ASCII "
            "grids, the boundary and time series files, and the .par control file.\n\n"
            "Inflows are entered in m3/s. LISFLOOD-FP actually wants discharge per "
            "metre of cell width, so the conversion is applied for you -- getting this "
            "wrong scales every inflow by the cell size with no warning.\n\n"
            "Every grid is warped onto the DEM's exact grid, because the model reads "
            "ancillary grids straight onto the DEM geometry without checking their "
            "headers. A mismatch would be absorbed silently rather than reported.\n\n"
            "'Auto outflow' adds a FREE boundary at the lowest cell on the model's "
            "*edge* -- not the lowest cell in the whole DEM, since LISFLOOD-FP only "
            "applies boundary conditions along the domain perimeter. Use it alongside, "
            "not instead of, any inflow boundaries you define yourself.\n\n"
            "Infiltration is a constant loss rate in mm/hr, taken from standing water on "
            "wet floodplain cells (not 1D channel cells), with no limit on how much the "
            "ground can absorb. It is written in the m/s the model expects. The FV1 "
            "solver does not apply infiltration, so the deck is rejected rather than "
            "run without it. An infiltration grid is read only by the sub-grid model "
            "(set up through the additional keywords); its nodata cells take the "
            "uniform rate.\n\n"
            "The advanced 'combined peak inflow' and 'peak rainfall' settings rescale "
            "the forcing for a scenario without editing the layers: every discharge "
            "boundary is multiplied by one factor so that their peaks add up to the "
            "value given, and the rainfall profile is scaled so its peak matches "
            "(with no profile, a constant rate is applied for the whole run). Water "
            "level boundaries are not changed. Leave them empty to use the forcing "
            "as given.\n\n"
            "The advanced 'multiply all roughness' setting scales every Manning's n "
            "the plugin writes -- the grid, the uniform value and the channel "
            "network's -- by one factor, keeping a roughness map's pattern while "
            "changing its level. Roughness typed into the additional keywords is "
            "not changed.\n\n"
            "Flood features come from their own layers, with sizes in metres relative to "
            "the ground:\n"
            "- Walls (lines): a height field. Water passes only over the top.\n"
            "- Ponds (polygons): a depth field. Optional fields give a raised bund round "
            "the pond and the depth of water at the start.\n"
            "- Leaky dams (lines across the stream): a height field. Optional fields give "
            "the gap under the dam and the percentage of it that is open.\n"
            "- Culverts and outfalls (lines from inlet to outlet): a width field, through a "
            "wall or a bank in the DEM. Optional fields give the height, the floor level, a "
            "flap valve, and a design flow.\n"
            "- Spillways and gaps (lines along a wall): a height field, lower than the wall. "
            "0 is a gap.\n"
            "- Ground changes (polygons): a change field, or a yes to remove a bank.\n"
            "- Relief channels (lines drawn downstream): width and depth fields.\n"
            "- SuDS and land-use areas (polygons): Manning's n, infiltration in mm/hr, or "
            "both.\n"
            "The cell sides that were blocked are written to structures.geojson in the "
            "deck. Load it over your layers to check them. Area infiltration "
            "needs the Acceleration solver and cannot be used with a channel network.\n\n"
            "No executable is needed to build a deck.")

    # -- parameters ------------------------------------------------------
    def initAlgorithm(self, config=None):
        add = self.addParameter

        add(QgsProcessingParameterRasterLayer(self.DEM, self.tr("DEM")))
        add(QgsProcessingParameterExtent(self.EXTENT, self.tr("Model extent"), optional=True))
        add(QgsProcessingParameterNumber(
            self.CELLSIZE, self.tr("Cell size (0 = same as DEM)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0))

        add(QgsProcessingParameterRasterLayer(
            self.MANNING, self.tr("Manning's n grid"), optional=True))
        add(QgsProcessingParameterNumber(
            self.MANNING_VALUE, self.tr("Manning's n (uniform, or fill for nodata)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=0.06, minValue=0.0))
        add(QgsProcessingParameterRasterLayer(
            self.START_DEPTH, self.tr("Initial water depth grid"), optional=True))

        add(QgsProcessingParameterFeatureSource(
            self.BOUNDARY_POINTS, self.tr("Boundary points"),
            types=[QgsProcessing.TypeVectorPoint], optional=True))
        add(QgsProcessingParameterField(
            self.BC_TYPE_FIELD, self.tr("Boundary type field (FREE/HFIX/QFIX/HVAR/QVAR)"),
            parentLayerParameterName=self.BOUNDARY_POINTS, optional=True,
            defaultValue="bctype"))
        add(QgsProcessingParameterField(
            self.BC_VALUE_FIELD, self.tr("Value field (m for HFIX, m3/s for QFIX)"),
            parentLayerParameterName=self.BOUNDARY_POINTS, optional=True,
            defaultValue="value"))
        add(QgsProcessingParameterField(
            self.BC_SERIES_FIELD, self.tr("Series name field (for HVAR/QVAR)"),
            parentLayerParameterName=self.BOUNDARY_POINTS, optional=True,
            defaultValue="series"))

        add(QgsProcessingParameterMatrix(
            self.EDGE_BOUNDARIES, self.tr("Edge boundaries"),
            headers=["Edge (N/S/E/W)", "From", "To", "Type", "Value or series"],
            defaultValue=[], optional=True))
        add(QgsProcessingParameterBoolean(
            self.AUTO_OUTFLOW, self.tr(
                "Auto outflow: add a FREE boundary at the DEM's lowest edge cell"),
            defaultValue=False))

        add(QgsProcessingParameterFeatureSource(
            self.TIMESERIES, self.tr("Time series table (for HVAR/QVAR)"),
            optional=True))
        add(QgsProcessingParameterField(
            self.TS_NAME_FIELD, self.tr("Series name field"),
            parentLayerParameterName=self.TIMESERIES, optional=True, defaultValue="name"))
        add(QgsProcessingParameterField(
            self.TS_TIME_FIELD, self.tr("Time field"),
            parentLayerParameterName=self.TIMESERIES, optional=True, defaultValue="time"))
        add(QgsProcessingParameterField(
            self.TS_VALUE_FIELD, self.tr("Value field (m3/s or m)"),
            parentLayerParameterName=self.TIMESERIES, optional=True, defaultValue="value"))
        add(QgsProcessingParameterEnum(
            self.TS_UNITS, self.tr("Time units"), options=UNITS, defaultValue=0))

        add(QgsProcessingParameterMatrix(
            self.RAIN, self.tr("Rainfall (time, mm/hr)"),
            headers=["Time", "Rain (mm/hr)"], defaultValue=[], optional=True))
        add(QgsProcessingParameterEnum(
            self.RAIN_UNITS, self.tr("Rainfall time units"), options=UNITS, defaultValue=0))
        add(QgsProcessingParameterFile(
            self.RAIN_FILE,
            self.tr("Rainfall file, used when the table is empty (CSV of time s, mm/hr, "
                    "e.g. from 'Download ERA5 rainfall')"),
            optional=True, fileFilter="Rainfall (*.csv *.txt);;All files (*)"))
        add(QgsProcessingParameterNumber(
            self.INFILTRATION, self.tr("Infiltration rate (mm/hr, 0 = none)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0))

        add(QgsProcessingParameterFeatureSource(
            self.RIVER, self.tr("Channel network (lines)"),
            types=[QgsProcessing.TypeVectorLine], optional=True))
        add(QgsProcessingParameterField(
            self.RIVER_WIDTH, self.tr("Channel width field (m)"),
            parentLayerParameterName=self.RIVER, optional=True, defaultValue="width"))
        add(QgsProcessingParameterField(
            self.RIVER_MANNING, self.tr("Channel Manning's n field"),
            parentLayerParameterName=self.RIVER, optional=True, defaultValue="manning"))
        add(QgsProcessingParameterField(
            self.RIVER_BED_UP, self.tr("Bed elevation field, upstream end (m)"),
            parentLayerParameterName=self.RIVER, optional=True, defaultValue="bed_up"))
        add(QgsProcessingParameterField(
            self.RIVER_BED_DN, self.tr("Bed elevation field, downstream end (m)"),
            parentLayerParameterName=self.RIVER, optional=True, defaultValue="bed_dn"))

        for layer, label, kind, fields in FEATURE_INPUTS:
            kind = (QgsProcessing.TypeVectorLine if kind == "line"
                    else QgsProcessing.TypeVectorPolygon)
            add(QgsProcessingParameterFeatureSource(
                layer, self.tr(label), types=[kind], optional=True))
            for name, text, default in fields:
                add(QgsProcessingParameterField(
                    name, self.tr(text), parentLayerParameterName=layer, optional=True,
                    defaultValue=default))

        add(QgsProcessingParameterFeatureSource(
            self.STAGE_POINTS, self.tr("Stage output points"),
            types=[QgsProcessing.TypeVectorPoint], optional=True))

        add(QgsProcessingParameterNumber(
            self.SIM_TIME, self.tr("Simulation time (s)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=3600.0, minValue=0.0))
        add(QgsProcessingParameterNumber(
            self.SAVEINT, self.tr("Save interval (s, 0 = sim_time/20)"),
            type=QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0))
        add(QgsProcessingParameterEnum(
            self.SOLVER, self.tr("Solver"),
            options=[label for _, label in SOLVERS], defaultValue=0))
        add(QgsProcessingParameterEnum(
            self.OUTPUTS_P, self.tr("Outputs"),
            options=[label for _, label in OUTPUTS], allowMultiple=True,
            defaultValue=[0, 2]))
        add(QgsProcessingParameterFolderDestination(
            self.OUTPUT, self.tr("Deck folder")))

        for param in (
            QgsProcessingParameterNumber(
                self.INITIAL_TSTEP, self.tr("Initial timestep (s)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=1.0, minValue=0.0),
            QgsProcessingParameterNumber(
                self.MASSINT, self.tr("Mass balance interval (s, 0 = automatic)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0),
            QgsProcessingParameterNumber(
                self.CHECKPOINT, self.tr("Checkpoint every N hours (0 = off)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0),
            QgsProcessingParameterEnum(
                self.RESAMPLING, self.tr("Resampling"),
                options=["nearest", "bilinear", "cubic", "average"], defaultValue=1),
            QgsProcessingParameterCrs(self.CRS, self.tr("Model CRS (blank = DEM's)"),
                                      defaultValue="", optional=True),
            QgsProcessingParameterString(self.RESROOT, self.tr("Results prefix"),
                                         defaultValue="res"),
            QgsProcessingParameterField(
                self.RIVER_BC_UP, self.tr("Channel upstream boundary type field"),
                parentLayerParameterName=self.RIVER, optional=True, defaultValue="bc_up"),
            QgsProcessingParameterField(
                self.RIVER_BC_UP_VALUE, self.tr("Channel upstream boundary value field"),
                parentLayerParameterName=self.RIVER, optional=True,
                defaultValue="bc_up_value"),
            QgsProcessingParameterField(
                self.RIVER_BC_DN, self.tr("Channel downstream boundary type field"),
                parentLayerParameterName=self.RIVER, optional=True, defaultValue="bc_dn"),
            QgsProcessingParameterField(
                self.RIVER_BC_DN_VALUE, self.tr("Channel downstream boundary value field"),
                parentLayerParameterName=self.RIVER, optional=True,
                defaultValue="bc_dn_value"),
            QgsProcessingParameterNumber(
                self.RIVER_SNAP, self.tr("Junction snap distance (m, 0 = one cell)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=0.0, minValue=0.0),
            QgsProcessingParameterNumber(
                self.AUTO_OUTFLOW_WIDTH, self.tr("Auto outflow width (cells)"),
                type=QgsProcessingParameterNumber.Integer, defaultValue=1, minValue=1),
            QgsProcessingParameterRasterLayer(
                self.INFILTRATION_GRID,
                self.tr("Infiltration rate grid, mm/hr (sub-grid model only)"),
                optional=True),
            QgsProcessingParameterNumber(
                self.INFLOW_PEAK,
                self.tr("Scale inflows to a combined peak of (m3/s, empty = as given)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=None,
                minValue=0.0, optional=True),
            QgsProcessingParameterNumber(
                self.RAIN_PEAK,
                self.tr("Scale rainfall to a peak of (mm/hr, empty = as given)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=None,
                minValue=0.0, optional=True),
            QgsProcessingParameterNumber(
                self.ROUGHNESS_SCALE,
                self.tr("Multiply all roughness by (empty = as given)"),
                type=QgsProcessingParameterNumber.Double, defaultValue=None,
                minValue=0.0, optional=True),
            QgsProcessingParameterBoolean(
                self.WITHOUT_FEATURES,
                self.tr("Leave the flood features out (a 'before' model, otherwise the "
                        "same)"), defaultValue=False),
            QgsProcessingParameterString(
                self.EXTRA_PAR, self.tr("Additional .par keywords, one per line"),
                defaultValue="", optional=True, multiLine=True),
        ):
            param.setFlags(param.flags() | advanced_flag())
            add(param)

    # -- execution -------------------------------------------------------
    def processAlgorithm(self, parameters, context, feedback):
        deck = self.parameterAsString(parameters, self.OUTPUT, context)
        if not os.path.isdir(deck):
            os.makedirs(deck)
        results_dir = os.path.join(deck, "results")
        if not os.path.isdir(results_dir):
            os.makedirs(results_dir)      # avoids the model's unquoted system("mkdir")

        dem_layer = self.parameterAsRasterLayer(parameters, self.DEM, context)
        if dem_layer is None:
            raise QgsProcessingException(self.tr("A DEM is required."))

        crs = self.parameterAsCrs(parameters, self.CRS, context)
        if crs is None or not crs.isValid():
            crs = dem_layer.crs()
        self._check_crs(crs, feedback)

        cellsize = self.parameterAsDouble(parameters, self.CELLSIZE, context) or None
        extent = self.parameterAsExtent(parameters, self.EXTENT, context, crs)
        spec = rasterprep.spec_from_layer(dem_layer, cellsize, extent)
        feedback.pushInfo("Model grid: %s" % gridio.describe(spec))
        self._check_size(spec, feedback)

        resample = ["nearest", "bilinear", "cubic", "average"][
            self.parameterAsEnum(parameters, self.RESAMPLING, context)]

        par = ParFile()
        par.header_comments = [
            "LISFLOOD-FP deck generated by the QGIS plugin",
            "Grid: %s" % gridio.describe(spec),
            "CRS:  %s" % (crs.authid() or crs.description() or "unknown"),
            "Discharges below are per metre of cell width, converted from m3/s.",
        ]

        written = []
        dem_path = os.path.join(deck, "dem.asc")
        rasterprep.write_grid(dem_layer, spec, crs, dem_path, resample=resample)
        written.append(dem_path)
        par.set("DEMfile", "dem.asc")
        # Placed on the ground as it was, so that models with and without the features
        # drain through the same opening.
        outflow = None
        if self.parameterAsBoolean(parameters, self.AUTO_OUTFLOW, context):
            width = self.parameterAsInt(parameters, self.AUTO_OUTFLOW_WIDTH, context) or 1
            outflow = self._auto_outflow(dem_path, spec, width, feedback)

        planned = self._read_features(parameters, context, crs, feedback)
        # What decides the solver path comes from the layers even when the features are
        # left out, so that a 'before' model differs from the 'after' one in nothing else.
        area_manning = planned.has_area_value("manning")
        area_infil = planned.has_area_value("infil")
        self._check_area_infiltration(area_infil, parameters, context)
        if self.parameterAsBoolean(parameters, self.WITHOUT_FEATURES, context):
            planned = FF.FloodFeatures()
            feedback.pushInfo("Flood features left out, as asked.")
        pond_water, groups = None, []
        if planned.on_the_ground():
            original = FF.read_ground(dem_path)
            shaped = self._or_stop(planned.shape, original, spec, feedback)
            pond_water, groups = shaped.start, shaped.groups
            if not np.array_equal(shaped.terrain, original, equal_nan=True):
                rasterprep.write_array(FF.with_nodata(shaped.terrain), spec, crs, dem_path)
                if outflow is not None:
                    self._warn_if_lowest_moved(original, shaped.terrain, spec, feedback)

        manning = self.parameterAsRasterLayer(parameters, self.MANNING, context)
        n_value = self.parameterAsDouble(parameters, self.MANNING_VALUE, context)
        roughness = self._roughness_scale(parameters, context, feedback)
        par.set("fpfric", "%g" % (n_value * (roughness or 1.0)))
        if manning is not None:
            path = os.path.join(deck, "manning.asc")
            rasterprep.write_grid(manning, spec, crs, path, resample=resample,
                                  fill_nodata=n_value, scale=roughness,
                                  decimal_precision=6 if roughness or area_manning
                                  else 3)
            written.append(path)
            par.set("manningfile", "manning.asc")
        if area_manning and planned.areas:
            path = os.path.join(deck, "manning.asc")
            if manning is None:
                base = np.full((spec.nrows, spec.ncols), n_value)
                written.append(path)
            else:
                # blended before the multiplier is applied, so that it scales the areas too
                rasterprep.write_grid(manning, spec, crs, path, resample=resample,
                                      fill_nodata=n_value, decimal_precision=6)
                base = FF.read_ground(path)
            n = self._or_stop(planned.blend, "manning", base, spec, feedback)
            rasterprep.write_array(n * (roughness or 1.0), spec, crs, path, 6)
            par.set("manningfile", "manning.asc")

        start = self.parameterAsRasterLayer(parameters, self.START_DEPTH, context)
        if start is not None:
            path = os.path.join(deck, "start.asc")
            rasterprep.write_grid(start, spec, crs, path, resample=resample, fill_nodata=0.0)
            written.append(path)
            par.set("startfile", "start.asc")
        if pond_water is not None:
            path = os.path.join(deck, "start.asc")
            if start is not None:
                pond_water = np.maximum(pond_water, FF.read_ground(path))
            else:
                written.append(path)
            rasterprep.write_array(pond_water, spec, crs, path)
            par.set("startfile", "start.asc")

        self._infiltration(par, parameters, context, deck, spec, crs, resample,
                           written, feedback, planned if area_infil else None)

        problems = rasterprep.check_alignment(written, spec)
        for problem in problems:
            feedback.reportError(problem)
        if problems:
            raise QgsProcessingException(self.tr("Grids are not aligned with the DEM."))

        series = self._read_series(parameters, context, feedback, spec)
        points = self._read_points(parameters, context, crs, spec, feedback)
        edges = self._read_edges(parameters, context, spec, feedback)
        if outflow is not None:
            edges = [outflow] + list(edges)
        river_segments = self._read_river(parameters, context, crs, spec, series, feedback)
        if river_segments and roughness:
            river_segments = scale_roughness(river_segments, roughness)
        weirs = self._or_stop(
            planned.structures, groups, spec, river_segments, feedback)
        self._write_structures(par, deck, weirs, spec, crs)
        points, edges, series, river_segments, inflow = self._scale_inflows(
            parameters, context, points, edges, series, river_segments, spec, feedback)
        series = self._convert_series(series, points, edges, spec, feedback,
                                      river_segments)

        if points or edges:
            BC.write_bci(os.path.join(deck, "bc.bci"), points, edges)
            par.set("bcifile", "bc.bci")
            for message in BC.cross_validate(points, edges, series):
                if message.startswith("WARN "):
                    feedback.pushWarning(message[5:])
                else:
                    raise QgsProcessingException(message)
        if river_segments:
            write_river(os.path.join(deck, "channel.river"), river_segments)
            par.set("riverfile", "channel.river")
        if series:
            BC.write_bdy(os.path.join(deck, "bc.bdy"), series)
            par.set("bdyfile", "bc.bdy")

        rain = self._read_rain(parameters, context)
        rain_peak = self._optional_number(parameters, self.RAIN_PEAK, context)
        if rain_peak is not None:
            try:
                rain = BC.rain_at_peak(
                    rain, rain_peak,
                    self.parameterAsDouble(parameters, self.SIM_TIME, context))
            except BC.BCError as exc:
                raise QgsProcessingException(str(exc))
            feedback.pushInfo("Rainfall scaled to a peak of %g mm/hr." % rain_peak)
        if rain is not None:
            BC.write_timeseries(os.path.join(deck, "rain.txt"), rain)
            par.set("rainfall", "rain.txt")

        stage = self.parameterAsSource(parameters, self.STAGE_POINTS, context)
        if stage is not None:
            pts = self._points_xy(stage, crs, context)
            if pts:
                BC.write_stage(os.path.join(deck, "out.stage"), pts)
                par.set("stagefile", "out.stage")

        self._run_control(par, parameters, context)
        self._solver_and_outputs(par, parameters, context)

        par.set("resroot", self.parameterAsString(parameters, self.RESROOT, context) or "res")
        par.set("dirroot", "results")
        par.merge_text(self.parameterAsString(parameters, self.EXTRA_PAR, context))

        self._check_structures(par, weirs, area_infil)

        issues = par.validate(deck_dir=deck)
        blocking = [i for i in issues if i.blocking]
        for issue in issues:
            text = "%s: %s" % (issue.key, issue.message)
            feedback.reportError(text) if issue.blocking else feedback.pushInfo(text)
        if blocking:
            # spelled out in the exception too: the panel shows only the exception
            raise QgsProcessingException(
                self.tr("The generated deck has %d problem(s):") % len(blocking) + "\n" +
                "\n".join("%s: %s" % (i.key, i.message) for i in blocking))

        par_path = par.write(os.path.join(deck, "model.par"))
        feedback.pushInfo("Deck written to %s" % deck)
        return {"PAR_FILE": par_path, "DECK_FOLDER": deck,
                "RESULTS_FOLDER": results_dir, "INFLOW_PEAK": inflow,
                "RAIN_PEAK": max(rain.values) if rain is not None else 0.0}

    # -- flood features --------------------------------------------------
    @staticmethod
    def _or_stop(function, *args):
        try:
            return function(*args)
        except F.FeatureError as exc:
            raise QgsProcessingException(str(exc))

    def _read_features(self, parameters, context, crs, feedback):
        """The feature layers, read onto the model's CRS. Any of them may be absent."""
        def read(layer, label, roles, needed=()):
            source = self.parameterAsSource(parameters, layer, context)
            if source is None:
                return []
            names = {role: self.parameterAsString(parameters, field, context)
                     for role, field in roles.items()}
            have = set(source.fields().names())
            if needed and not any(names[role] in have for role in needed):
                raise F.FeatureError(
                    "The %s layer needs a field for its %s, and none was found (looked "
                    "for %s)." % (label.lower(), " or ".join(needed),
                                  ", ".join(repr(names[role]) for role in needed)))
            items = FF.read_items(source, crs, context, names, label)
            if not items:
                feedback.pushWarning("The %s layer has no features in it." % label.lower())
            return items

        return self._or_stop(lambda: FF.FloodFeatures(
            read(self.WALLS, "Wall", {"height": self.WALL_HEIGHT}, ("height",)),
            read(self.PONDS, "Pond", {"depth": self.POND_DEPTH, "bund": self.POND_BUND,
                                      "water": self.POND_WATER}, ("depth", "bund")),
            read(self.LEAKY_DAMS, "Leaky dam", {
                "height": self.LEAKY_HEIGHT, "gap": self.LEAKY_GAP,
                "leak": self.LEAKY_OPEN}, ("height",)),
            read(self.AREAS, "Area", {"manning": self.AREA_MANNING,
                                      "infil": self.AREA_INFIL}, ("manning", "infil")),
            read(self.CULVERTS, "Culvert", {
                "width": self.CULVERT_WIDTH, "height": self.CULVERT_HEIGHT,
                "sill": self.CULVERT_SILL, "flap": self.CULVERT_FLAP,
                "flow": self.CULVERT_FLOW}, ("width", "flow")),
            read(self.SPILLWAYS, "Spillway", {"height": self.SPILLWAY_HEIGHT}, ("height",)),
            read(self.GROUND, "Ground change", {
                "change": self.GROUND_CHANGE, "remove": self.GROUND_REMOVE},
                 ("change", "remove")),
            read(self.CHANNELS, "Relief channel", {
                "width": self.CHANNEL_WIDTH, "depth": self.CHANNEL_DEPTH}, ("width",))))

    def _check_area_infiltration(self, used, parameters, context):
        if not used:
            return
        solver = SOLVERS[self.parameterAsEnum(parameters, self.SOLVER, context)][0]
        if solver != "acceleration":
            raise QgsProcessingException(self.tr(
                "Infiltration that differs between areas needs the Acceleration solver. "
                "The others apply one rate everywhere, or none. Change the solver, or "
                "leave the area infiltration field empty."))
        if self.parameterAsSource(parameters, self.RIVER, context) is not None:
            raise QgsProcessingException(self.tr(
                "Infiltration that differs between areas cannot be used with a 1D channel "
                "network: LISFLOOD-FP would leave out the channel and its inflow without "
                "saying so. Use one infiltration rate for the whole model, or put the "
                "channel in the DEM instead."))

    def _write_structures(self, par, deck, weirs, spec, crs):
        check_layer = os.path.join(deck, self.CHECK_LAYER)
        if not weirs:
            if os.path.exists(check_layer):     # left by an earlier build of this deck
                os.remove(check_layer)
            return
        F.write_weirs(os.path.join(deck, self.WEIR_FILE), weirs, spec)
        F.write_geojson(check_layer, weirs, spec, crs.authid())
        par.set("weirfile", self.WEIR_FILE)

    def _check_structures(self, par, weirs, area_infil):
        """Refuse keywords that would undo the features, wherever they were set."""
        effective = par.effective()
        if weirs and effective.get("weirfile") != self.WEIR_FILE:
            raise QgsProcessingException(self.tr(
                "The additional keywords set their own `weirfile`, which would replace the "
                "walls, culverts and other structures from your layers. The model reads only "
                "one. Remove the keyword, or the layers."))
        if weirs and "diffusive" in effective:
            raise QgsProcessingException(self.tr(
                "Walls, culverts and other structures have not been shown to work with "
                "the diffusive solver. Use the Acceleration solver."))
        if area_infil and effective.get("infilfile") != "infil.asc":
            raise QgsProcessingException(self.tr(
                "The additional keywords set their own `infilfile`, which would replace "
                "the infiltration of your areas. Remove the keyword, or the area "
                "infiltration field."))

    # -- pieces ----------------------------------------------------------
    def _check_crs(self, crs, feedback):
        if not crs.isValid():
            raise QgsProcessingException(self.tr(
                "The DEM has no CRS. LISFLOOD-FP is CRS-blind, so the plugin cannot "
                "georeference the results or confirm the cell size is in metres."))
        if crs.isGeographic():
            raise QgsProcessingException(self.tr(
                "The DEM is in a geographic CRS (%s), so its cell size is in degrees. "
                "LISFLOOD-FP would treat that as metres and every depth, discharge and "
                "roughness would be meaningless. Reproject to a projected CRS in metres."
                % crs.authid()))
        try:
            if crs.mapUnits() != distance_unit_meters():
                feedback.pushWarning(
                    "The CRS's map units are not metres. LISFLOOD-FP assumes SI "
                    "throughout, including gravity and Manning's equation.")
        except (AttributeError, TypeError):
            pass

    def _check_size(self, spec, feedback):
        cells = spec.ncols * spec.nrows
        if cells > 50e6:
            raise QgsProcessingException(self.tr(
                "The model grid is %d cells, which needs roughly %.1f GB of memory. "
                "Coarsen the cell size or clip the extent."
                % (cells, cells * 420 / 1e9)))
        if cells > 5e6:
            feedback.pushWarning(
                "The model grid is %d cells (about %.1f GB of memory, and large ASCII "
                "output). Consider a coarser cell size."
                % (cells, cells * 420 / 1e9))

    def _read_series(self, parameters, context, feedback, spec):
        source = self.parameterAsSource(parameters, self.TIMESERIES, context)
        if source is None:
            return []
        name_f = self.parameterAsString(parameters, self.TS_NAME_FIELD, context) or "name"
        time_f = self.parameterAsString(parameters, self.TS_TIME_FIELD, context) or "time"
        value_f = self.parameterAsString(parameters, self.TS_VALUE_FIELD, context) or "value"
        units = UNITS[self.parameterAsEnum(parameters, self.TS_UNITS, context)]

        gathered = {}
        for feature in source.getFeatures():
            try:
                name = str(feature[name_f])
                t = float(feature[time_f])
                v = float(feature[value_f])
            except (KeyError, TypeError, ValueError):
                continue
            gathered.setdefault(name, []).append((t, v))

        out = []
        for name, rows in gathered.items():
            rows.sort()
            times = [t for t, _ in rows]
            values = [v for _, v in rows]
            out.append(BC.Series(name, units, times, values))
        if out:
            feedback.pushInfo("Read %d time series: %s"
                              % (len(out), ", ".join(s.name for s in out)))
        return out

    def _read_river(self, parameters, context, crs, spec, series, feedback):
        source = self.parameterAsSource(parameters, self.RIVER, context)
        if source is None:
            return None
        fields = {
            "width": self.parameterAsString(parameters, self.RIVER_WIDTH, context),
            "manning": self.parameterAsString(parameters, self.RIVER_MANNING, context),
            "bed_up": self.parameterAsString(parameters, self.RIVER_BED_UP, context),
            "bed_dn": self.parameterAsString(parameters, self.RIVER_BED_DN, context),
            "bc_up": self.parameterAsString(parameters, self.RIVER_BC_UP, context),
            "bc_up_value": self.parameterAsString(
                parameters, self.RIVER_BC_UP_VALUE, context),
            "bc_dn": self.parameterAsString(parameters, self.RIVER_BC_DN, context),
            "bc_dn_value": self.parameterAsString(
                parameters, self.RIVER_BC_DN_VALUE, context),
        }
        snap = self.parameterAsDouble(parameters, self.RIVER_SNAP, context) or None
        try:
            return build_river(source, crs, context, fields, spec,
                               series_names=set(s.name for s in series),
                               tolerance=snap, feedback=feedback)
        except VectorPrepError as exc:
            raise QgsProcessingException(str(exc))

    @staticmethod
    def _river_series_names(river_segments):
        """Series referenced by the channel network, which are already in m3/s."""
        names = set()
        for points in river_segments or ():
            for p in points:
                if p.bctype in ("QVAR", "HVAR", "RATE") and p.bcvalue:
                    names.add(str(p.bcvalue))
        return names

    def _convert_series(self, series, points, edges, spec, feedback,
                        river_segments=None):
        """Convert QVAR series from m3/s to the model's per-metre convention.

        A series carries its values in the .bdy, so the conversion cannot be done when
        the boundary is written -- it depends on which boundary refers to the series and
        how many cells that boundary spans. HVAR series are water elevations and must
        not be touched.
        """
        channel_names = self._river_series_names(river_segments)
        usage = {}
        for bcs, n_cells in ((points, 1), (edges, None)):
            for item in bcs:
                if item.type.upper() not in BC.VARYING or not item.series:
                    continue
                cells = n_cells
                if cells is None:
                    cells = BC.edge_cell_count(item.edge, item.start, item.finish, spec)
                usage.setdefault(item.series, []).append((item.type.upper(), cells))

        out = []
        for s in series:
            uses = usage.get(s.name, [])
            kinds = set(k for k, _ in uses)
            if s.name in channel_names:
                # channel discharge really is m3/s, unlike .bci -- see core/river.py
                if uses:
                    raise QgsProcessingException(self.tr(
                        "Series %r is used by both the channel network and a .bci "
                        "boundary. Those take different units -- m3/s in the channel, "
                        "per metre of cell width at a .bci boundary -- so give each "
                        "one its own series." % s.name))
                out.append(s)
                continue
            if not uses:
                out.append(s)
                continue
            if kinds == {"HVAR"}:
                out.append(s)                      # water elevations, no conversion
                continue
            if len(kinds) > 1:
                raise QgsProcessingException(self.tr(
                    "Series %r is used as both a discharge and a water level boundary. "
                    "Those need different units, so give each one its own series."
                    % s.name))
            widths = set(c for _, c in uses)
            if len(widths) > 1:
                raise QgsProcessingException(self.tr(
                    "Series %r is shared by boundaries spanning different numbers of "
                    "cells (%s). LISFLOOD-FP applies discharge per metre of cell width, "
                    "so one series cannot serve both. Duplicate it under a second name."
                    % (s.name, ", ".join(str(w) for w in sorted(widths)))))
            cells = widths.pop()
            if cells < 1:
                raise QgsProcessingException(self.tr(
                    "Series %r is used by a boundary that covers no cells." % s.name))
            values = [BC.to_model_discharge(v, spec.cellsize, cells) for v in s.values]
            feedback.pushInfo(
                "Series %r: discharge converted from m3/s to m2/s over %d cell(s) "
                "(peak %.6g -> %.6g)."
                % (s.name, cells, max(s.values) if s.values else 0.0,
                   max(values) if values else 0.0))
            out.append(BC.Series(s.name, s.units, s.times, values))
        return out

    def _read_points(self, parameters, context, crs, spec, feedback):
        source = self.parameterAsSource(parameters, self.BOUNDARY_POINTS, context)
        if source is None:
            return []
        type_f = self.parameterAsString(parameters, self.BC_TYPE_FIELD, context) or "bctype"
        value_f = self.parameterAsString(parameters, self.BC_VALUE_FIELD, context) or "value"
        series_f = self.parameterAsString(parameters, self.BC_SERIES_FIELD, context) or "series"

        transform = None
        if source.sourceCrs() != crs:
            transform = QgsCoordinateTransform(source.sourceCrs(), crs, context.project())

        xmax = spec.xll + spec.ncols * spec.cellsize
        ymax = spec.yll + spec.nrows * spec.cellsize
        out = []
        for feature in source.getFeatures():
            geom = feature.geometry()
            if geom.isEmpty():
                continue
            if transform is not None:
                geom.transform(transform)
            pt = geom.asPoint()
            if not (spec.xll <= pt.x() <= xmax and spec.yll <= pt.y() <= ymax):
                raise QgsProcessingException(self.tr(
                    "Boundary point at (%g, %g) lies outside the model domain. "
                    "LISFLOOD-FP indexes point sources with no bounds check and writes "
                    "straight into the depth array, so this would crash the run."
                    % (pt.x(), pt.y())))
            bctype = str(feature[type_f]).strip().upper() if type_f in source.fields().names() else "FREE"
            value = self._field(feature, value_f)
            name = self._field(feature, series_f, as_str=True)
            if bctype == "QFIX" and value is not None:
                value = BC.to_model_discharge(float(value), spec.cellsize)
                feedback.pushInfo(
                    "Point QFIX converted to %.6g m2/s (per metre of cell width)." % value)
            out.append(BC.PointBC(pt.x(), pt.y(), bctype, value, name))
        return out

    def _read_edges(self, parameters, context, spec, feedback):
        rows = self.parameterAsMatrix(parameters, self.EDGE_BOUNDARIES, context) or []
        out = []
        for i in range(0, len(rows) - 4, 5):
            edge, start, finish, bctype, tail = rows[i:i + 5]
            if not str(edge).strip():
                continue
            bctype = str(bctype).strip().upper()
            start, finish = float(start), float(finish)
            n_cells = BC.edge_cell_count(str(edge), start, finish, spec)
            if n_cells == 0:
                raise QgsProcessingException(self.tr(
                    "Edge boundary %s %g to %g covers no cells on a %g m grid. "
                    "LISFLOOD-FP would silently drop it."
                    % (edge, start, finish, spec.cellsize)))
            value, name = None, None
            if bctype in BC.VARYING:
                name = str(tail).strip()
            elif str(tail).strip():
                value = float(tail)
                if bctype == "QFIX":
                    value = BC.to_model_discharge(value, spec.cellsize, n_cells)
                    feedback.pushInfo(
                        "Edge QFIX over %d cells converted to %.6g m2/s." % (n_cells, value))
            out.append(BC.EdgeBC(str(edge), start, finish, bctype, value, name))
        return out

    def _auto_outflow(self, dem_path, spec, width, feedback):
        """A FREE EdgeBC at the model grid's lowest perimeter cell.

        Deliberately restricted to the perimeter: LISFLOOD-FP only ever applies
        boundary conditions along the N/S/E/W edges, so the lowest point in the
        DEM overall would be meaningless here unless it also happens to sit on
        the boundary -- an interior low point is just a sink the model ponds into.
        """
        elev, nodata = rasterprep.read_grid_values(dem_path)
        found = BC.lowest_edge_cell(spec, elev, nodata)
        if found is None:
            feedback.pushWarning(
                "Auto outflow: every edge cell of the model grid is NODATA; "
                "no outflow boundary was added.")
            return None
        edge, row, col = found
        feedback.pushInfo(
            "Auto outflow: FREE boundary added on the %s edge at elevation %.3g m "
            "(the lowest point on the model boundary)." % (edge, elev[row][col]))
        outflow = BC.outflow_edge_bc(spec, edge, row, col, elev, nodata, width=width)
        actual = BC.edge_cell_count(edge, outflow.start, outflow.finish, spec)
        if actual < width:
            feedback.pushWarning(
                "Auto outflow: asked for %d cells wide, but only %d cells of real "
                "DEM data were available next to the lowest edge cell before hitting "
                "NODATA (which LISFLOOD-FP treats as a wall); the opening was narrowed "
                "to fit." % (width, actual))
        return outflow

    @staticmethod
    def _warn_if_lowest_moved(before, after, spec, feedback):
        found = BC.lowest_edge_cell(spec, after, gridio.NODATA)
        if found is None or found == BC.lowest_edge_cell(spec, before, gridio.NODATA):
            return
        edge, row, col = found
        feedback.pushWarning(
            "Auto outflow: the features changed the ground at the edge of the model, and the "
            "lowest edge cell is now on the %s edge, %s %d. The outflow stays where the "
            "ground was lowest before, so that models with and without the features match. "
            "Add an edge boundary there if water should leave by it."
            % (edge, "column" if edge in "NS" else "row",
               (col if edge in "NS" else row) + 1))

    def _infiltration(self, par, parameters, context, deck, spec, crs, resample,
                      written, feedback, areas=None):
        """Write the infiltration grid or the uniform rate, whichever applies.

        The two are not alternatives the model weighs up: the sub-grid model reads only
        the grid and the other solvers apply only the uniform rate. So a grid is written
        on its own, with the uniform rate filling its nodata cells, and the deck
        validator rejects it if the deck is not a sub-grid one.

        Areas with their own rate need a grid, so they bring in the sub-grid model. With
        no channels set up it gives the same flows as the acceleration solver.
        """
        rate = self.parameterAsDouble(parameters, self.INFILTRATION, context)
        grid = self.parameterAsRasterLayer(parameters, self.INFILTRATION_GRID, context)
        if grid is not None:
            path = os.path.join(deck, "infil.asc")
            rasterprep.write_grid(grid, spec, crs, path, resample=resample,
                                  fill_nodata=rate)
            written.append(path)
            par.set("infilfile", "infil.asc")
            feedback.pushInfo("Infiltration grid written in mm/hr; nodata cells take "
                              "the uniform rate of %g mm/hr." % rate)
        if areas is not None:
            path = os.path.join(deck, "infil.asc")
            if grid is not None:
                base = FF.read_ground(path)
            else:
                base = np.full((spec.nrows, spec.ncols), rate)
                written.append(path)
            values = self._or_stop(areas.blend, "infil", base, spec, feedback) \
                if areas.areas else base
            rasterprep.write_array(values, spec, crs, path)
            par.set("infilfile", "infil.asc")
            par.set("SGC_enable")
        elif grid is None and rate > 0:
            par.set("infiltration", "%g" % BC.infiltration_to_model(rate))
            feedback.pushInfo("Infiltration of %g mm/hr written as %g m/s."
                              % (rate, BC.infiltration_to_model(rate)))

    def _optional_number(self, parameters, name, context):
        """A number the caller may leave unset, where 0 is a real value, not 'unset'."""
        value = parameters.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return self.parameterAsDouble(parameters, name, context)

    def _roughness_scale(self, parameters, context, feedback):
        """The roughness multiplier, or None to leave roughness as given."""
        factor = self._optional_number(parameters, self.ROUGHNESS_SCALE, context)
        if factor is None or factor == 1.0:
            return None
        if factor <= 0:
            raise QgsProcessingException(self.tr(
                "Roughness can only be multiplied by a number above 0 (got %g): "
                "Manning's n of 0 is frictionless flow, which the model cannot run."
                % factor))
        feedback.pushInfo("Roughness multiplied by %g: the Manning's n grid, the "
                          "uniform value and channel n." % factor)
        return factor

    def _scale_inflows(self, parameters, context, points, edges, series,
                       river_segments, spec, feedback):
        """Rescale every discharge boundary so their peaks add up to INFLOW_PEAK.

        Done before the per-metre conversion of the series, while they are still in
        m3/s. Returns the (possibly scaled) boundaries and the combined peak in m3/s.
        """
        nominal = BC.inflow_peak(points, edges, series, river_segments, spec)
        target = self._optional_number(parameters, self.INFLOW_PEAK, context)
        if target is None:
            return points, edges, series, river_segments, nominal
        if nominal <= 0:
            if target == 0:
                return points, edges, series, river_segments, 0.0
            raise QgsProcessingException(self.tr(
                "A combined peak inflow of %g m3/s was asked for, but the model has no "
                "discharge boundary (QFIX or QVAR) to scale. Add an inflow boundary "
                "first: its location and hydrograph shape are kept, and only its "
                "size is changed." % target))
        factor = target / nominal
        feedback.pushInfo(
            "Inflows scaled by %.6g, from a combined peak of %g m3/s to %g m3/s."
            % (factor, nominal, target))
        points, edges, series, river_segments = BC.scale_inflows(
            points, edges, series, river_segments, factor)
        return points, edges, series, river_segments, target

    def _read_rain(self, parameters, context):
        rows = self.parameterAsMatrix(parameters, self.RAIN, context) or []
        units = UNITS[self.parameterAsEnum(parameters, self.RAIN_UNITS, context)]
        times, values = [], []
        for i in range(0, len(rows) - 1, 2):
            try:
                times.append(float(rows[i]))
                values.append(float(rows[i + 1]))
            except (TypeError, ValueError):
                continue
        if times:
            return BC.Series("rain", units, times, values)
        path = self.parameterAsFile(parameters, self.RAIN_FILE, context)
        if not path:
            return None
        try:
            return BC.read_rain_file(path)
        except BC.BCError as exc:
            raise QgsProcessingException(str(exc))

    def _run_control(self, par, parameters, context):
        sim = self.parameterAsDouble(parameters, self.SIM_TIME, context)
        save = self.parameterAsDouble(parameters, self.SAVEINT, context) or sim / 20.0
        mass = (self.parameterAsDouble(parameters, self.MASSINT, context)
                or min(sim / 500.0, 300.0) or 1.0)
        par.set("sim_time", "%g" % sim)
        par.set("initial_tstep",
                "%g" % self.parameterAsDouble(parameters, self.INITIAL_TSTEP, context))
        par.set("saveint", "%g" % save)
        par.set("massint", "%g" % mass)
        par.set("comp_out")
        checkpoint = self.parameterAsDouble(parameters, self.CHECKPOINT, context)
        if checkpoint > 0:
            par.set("checkpoint", "%g" % checkpoint)

    def _solver_and_outputs(self, par, parameters, context):
        keyword = SOLVERS[self.parameterAsEnum(parameters, self.SOLVER, context)][0]
        if keyword:
            par.set(keyword)
        chosen = set(OUTPUTS[i][0]
                     for i in self.parameterAsEnums(parameters, self.OUTPUTS_P, context))
        if "depth" not in chosen:
            par.set("depthoff")
        if "elev" not in chosen:
            par.set("elevoff")
        if "velocity" in chosen:
            par.set("voutput")
        if "discharge" in chosen:
            par.set("qoutput")
        if "hazard" in chosen:
            par.set("hazard")

    @staticmethod
    def _field(feature, name, as_str=False):
        try:
            value = feature[name]
        except KeyError:
            return None
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.upper() == "NULL":
            return None
        return text if as_str else float(text)

    @staticmethod
    def _points_xy(source, crs, context):
        transform = None
        if source.sourceCrs() != crs:
            transform = QgsCoordinateTransform(source.sourceCrs(), crs, context.project())
        out = []
        for feature in source.getFeatures():
            geom = feature.geometry()
            if geom.isEmpty():
                continue
            if transform is not None:
                geom.transform(transform)
            pt = geom.asPoint()
            out.append((pt.x(), pt.y()))
        return out
