"""
Emulator storage: the training stack, fitted parameter maps and predictions on disk.

An emulator is a folder:

    emulator.json        the manifest: design, run statuses, fits and their validation
    training_depth.tif   band k = maximum depth of completed run k
    runs/<label>/        one LISFLOOD-FP deck per training scenario
    fits/<method>.tif    per-cell parameters, for methods that have them
    predictions/         depth maps written by the panel

The numerical work is in core/emulator.py; this module only moves arrays between it
and GeoTIFFs. Interpolation and the Gaussian process need nothing beyond the stack and
the manifest, so their fits are rebuilt on load; the rating curve and polynomial are
restored from their parameter maps, which double as maps worth looking at (the onset
band is the flow at which each cell first floods).
"""

import hashlib
import os
import time

import numpy as np
from osgeo import gdal, osr

from ..core import emulator as E
from ..core import gridio
from . import rasterprep

MANIFEST = "emulator.json"
STACK = "training_depth.tif"
FITS = "fits"
PREDICTIONS = "predictions"
CV_SAMPLE = 250000         # cells; scores from a random sample are unbiased and fast

#: per-cell parameter bands, with descriptions, for the methods that have them
PARAMETER_BANDS = {
    "rating": [("onset", "Onset: forcing at which the cell first floods"),
               ("coefficient", "Coefficient a"),
               ("exponent", "Exponent b")],
    "poly": [("onset", "Onset: last dry run, below which the cell is dry"),
             ("c0", "c0"), ("c1", "c1"), ("c2", "c2"), ("c3", "c3")],
}


class EmulatorIOError(Exception):
    pass


def manifest_path(folder):
    if folder.lower().endswith(".json"):
        return folder
    return os.path.join(folder, MANIFEST)


def folder_of(path):
    return os.path.dirname(path) if path.lower().endswith(".json") else path


# -- grids ---------------------------------------------------------------------
def spec_to_dict(spec):
    return {"ncols": spec.ncols, "nrows": spec.nrows, "xll": spec.xll,
            "yll": spec.yll, "cellsize": spec.cellsize}


def spec_from_dict(d):
    return gridio.GridSpec(int(d["ncols"]), int(d["nrows"]), float(d["xll"]),
                           float(d["yll"]), float(d["cellsize"]), gridio.NODATA)


def crs_to_dict(crs):
    if crs is None or not crs.isValid():
        return {"authid": "", "wkt": ""}
    return {"authid": crs.authid(), "wkt": crs.toWkt()}


def _projection(crs_info):
    text = (crs_info or {}).get("authid") or (crs_info or {}).get("wkt")
    if not text:
        return ""
    srs = osr.SpatialReference()
    if srs.SetFromUserInput(text) != 0:
        return ""
    return srs.ExportToWkt()


def read_max(results_dir, resroot="res"):
    """A run's maximum-depth grid as float32, with nodata and negatives as dry."""
    path = os.path.join(results_dir, resroot + ".max")
    if not os.path.exists(path):
        raise EmulatorIOError("%s has no maximum-depth grid." % results_dir)
    spec = gridio.read_header(path)
    arr, nodata = rasterprep.read_grid_values(path)
    arr = np.asarray(arr, dtype=np.float32)
    bad = ~np.isfinite(arr) | (arr < 0)
    if nodata is not None:
        bad |= arr == nodata
    arr[bad] = 0.0
    return arr, spec


def write_bands(path, bands, spec, crs_info, names=None, nodata=None):
    """Write 2-D arrays as the bands of one float32 GeoTIFF on the model grid."""
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    if os.path.exists(path):
        os.remove(path)
    driver = gdal.GetDriverByName("GTiff")
    ds = driver.Create(path, spec.ncols, spec.nrows, len(bands), gdal.GDT_Float32,
                       options=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"])
    if ds is None:
        raise EmulatorIOError("Could not create %s." % path)
    ds.SetGeoTransform(gridio.geotransform(spec))
    projection = _projection(crs_info)
    if projection:
        ds.SetProjection(projection)
    for i, data in enumerate(bands):
        band = ds.GetRasterBand(i + 1)
        band.WriteArray(np.asarray(data, dtype=np.float32))
        if nodata is not None:
            band.SetNoDataValue(float(nodata))
        if names:
            band.SetDescription(names[i])
    ds.FlushCache()
    ds = None
    return path


def read_bands(path, bands=None):
    """Read bands (1-based; all by default) as a (B, nrows, ncols) float32 array."""
    ds = gdal.Open(path)
    if ds is None:
        raise EmulatorIOError("Could not open %s." % path)
    bands = bands or list(range(1, ds.RasterCount + 1))
    out = np.stack([ds.GetRasterBand(b).ReadAsArray().astype(np.float32) for b in bands])
    ds = None
    return out


# -- decks ---------------------------------------------------------------------
def deck_fingerprint(deck):
    """A hash of every input file in a deck, so a reused run is known to match it.

    The results folder is left out. Two decks with the same fingerprint are the same
    model, so a completed run of one stands for the other.
    """
    digest = hashlib.sha1()
    for root, dirs, files in os.walk(deck):
        dirs[:] = sorted(d for d in dirs if d != "results")
        for name in sorted(files):
            path = os.path.join(root, name)
            digest.update(os.path.relpath(path, deck).encode("utf-8"))
            with open(path, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(block)
    return digest.hexdigest()


# -- the stack --------------------------------------------------------------------
def build_stack(folder, manifest):
    """Gather every completed run's maximum depth into training_depth.tif.

    Assigns each completed run its band and records the grid. Runs whose output
    cannot be read are marked failed rather than silently dropped.
    """
    arrays, spec, names, band = [], None, [], 0
    for run in manifest["runs"]:
        run["band"] = None
        if run.get("status") != "completed":
            continue
        results = os.path.join(folder, run["deck"], "results")
        try:
            arr, this = read_max(results)
        except (EmulatorIOError, gridio.GridError, rasterprep.RasterPrepError) as exc:
            run["status"], run["message"] = "failed", str(exc)
            continue
        if spec is None:
            spec = this
        elif not gridio.same_grid(spec, this):
            run["status"] = "failed"
            run["message"] = ("Its grid (%s) differs from the other runs' (%s)."
                              % (gridio.describe(this), gridio.describe(spec)))
            continue
        band += 1
        run["band"] = band
        arrays.append(arr)
        names.append(run["label"])
    if spec is None:
        raise EmulatorIOError("No training run completed, so there is nothing to fit.")
    manifest["grid"] = spec_to_dict(spec)
    manifest["stack"] = STACK
    write_bands(os.path.join(folder, STACK), arrays, spec, manifest.get("crs"), names)
    return len(arrays)


class Training(object):
    """An emulator's completed runs, loaded and reduced to the active cells."""

    def __init__(self, path):
        self.path = manifest_path(path)
        self.folder = folder_of(self.path)
        if not os.path.exists(self.path):
            raise EmulatorIOError("%s is not an emulator: it has no %s."
                                  % (self.folder, MANIFEST))
        self.manifest = E.load_manifest(self.path)
        self.runs = E.completed_runs(self.manifest)
        if len(self.runs) < 2:
            raise EmulatorIOError(
                "The emulator has %d completed run(s); it needs at least 2."
                % len(self.runs))
        self.spec = spec_from_dict(self.manifest["grid"])
        self.shape = (self.spec.nrows, self.spec.ncols)
        self.wet = float(self.manifest.get("wet_threshold", E.DEFAULT_WET))
        stack = read_bands(os.path.join(self.folder, self.manifest.get("stack", STACK)),
                           [r["band"] for r in self.runs])
        self.active, self.Y = E.compress(stack, self.wet)
        self.X = E.design_matrix(self.manifest, self.runs)
        self.variables = list(self.manifest["variables"])

    def save(self):
        E.save_manifest(self.path, self.manifest)

    def ranges(self):
        return dict((v, (float(self.X[:, i].min()), float(self.X[:, i].max())))
                    for i, v in enumerate(self.variables))

    def vector(self, values):
        """The forcing as the fit expects it: one value per varied variable, in order."""
        out = []
        for v in self.variables:
            value = values.get(v)
            if value is None:
                raise EmulatorIOError("This emulator varies %s, so a value for it (%s) "
                                      "is needed." % (E.NAMES[v].lower(), E.UNITS[v]))
            out.append(float(value))
        return out


_CACHE = {}


def _cached(key, build):
    """Keep the last couple of fits in memory: the panel predicts many times."""
    if key not in _CACHE:
        if len(_CACHE) >= 3:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = build()
    return _CACHE[key]


def _stamp(path):
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


def load(path):
    path = manifest_path(path)
    return _cached((path, _stamp(path), None), lambda: Training(path))


def get_fit(training, method):
    """The fitted model for `method`, restored from disk when it was saved."""
    def build():
        info = training.manifest.get("fits", {}).get(method)
        arrays = None
        if info and info.get("file") and method in PARAMETER_BANDS:
            file = os.path.join(training.folder, info["file"])
            if os.path.exists(file):
                maps = read_bands(file).reshape(len(PARAMETER_BANDS[method]), -1)
                arrays = dict((name, maps[i][training.active])
                              for i, (name, _) in enumerate(PARAMETER_BANDS[method]))
        return E.fit(method, training.X, training.Y, training.wet,
                     meta=(info or {}).get("meta"), arrays=arrays)
    return _cached((training.path, _stamp(training.path), method), build)


# -- fitting -----------------------------------------------------------------------
def fit_method(path, method, wet=None, make_active=True, feedback=None):
    """Fit one method, cross-validate it, save its parameters and record it.

    Returns the cross-validation summary.
    """
    training = Training(manifest_path(path))
    if wet is not None and float(wet) != training.wet:
        # the wet threshold decides which cells are fitted at all, so every earlier
        # fit is out of date
        training.manifest["wet_threshold"] = float(wet)
        training.manifest["fits"] = {}
        training.manifest["active"] = None
        training.save()
        training = Training(training.path)
    if method not in E.applicable(len(training.variables)):
        raise E.EmulatorError(
            "The %s emulates one variable at a time; this emulator varies both inflow "
            "and rainfall." % E.LABELS[method].lower())

    def say(text):
        if feedback is not None:
            feedback.pushInfo(text)

    started = time.time()
    model = E.fit(method, training.X, training.Y, training.wet)
    say("%s fitted to %d run(s) over %d wet cell(s) in %.1f s."
        % (E.LABELS[method], training.X.shape[0], training.Y.shape[1],
           time.time() - started))
    for note in model.notes:
        if feedback is not None:
            feedback.pushWarning(note)

    record = {"meta": model.meta(), "notes": model.notes, "file": None,
              "fitted": time.strftime("%Y-%m-%d %H:%M:%S")}
    if method in PARAMETER_BANDS:
        arrays = model.arrays()
        names = [name for name, _ in PARAMETER_BANDS[method]]
        maps = [E.expand(arrays[name], training.active, training.shape, np.nan)
                for name in names]
        rel = os.path.join(FITS, method + ".tif")
        write_bands(os.path.join(training.folder, rel), maps, training.spec,
                    training.manifest.get("crs"),
                    [label for _, label in PARAMETER_BANDS[method]], nodata=np.nan)
        record["file"] = rel

    Y = training.Y
    if Y.shape[1] > CV_SAMPLE:
        pick = np.random.RandomState(0).choice(Y.shape[1], CV_SAMPLE, replace=False)
        Y = Y[:, np.sort(pick)]
        say("Cross-validating on a random sample of %d of the %d wet cells."
            % (CV_SAMPLE, training.Y.shape[1]))

    def progress(i, n):
        if feedback is not None:
            feedback.setProgress(100.0 * i / max(n, 1))
            if feedback.isCanceled():
                raise E.EmulatorError("Cancelled.")

    record["cv"] = E.cross_validate(method, training.X, Y, training.wet, progress,
                                    training.variables)
    summary = record["cv"]["summary"]
    if "rmse" in summary:
        say("Cross-validation: RMSE %.3f m, bias %+.3f m, CSI %.3f (worst: %s)."
            % (summary["rmse"], summary["bias"], summary["csi"], summary["worst"]))
    else:
        say(summary.get("note", "No cross-validation was possible."))

    training.manifest.setdefault("fits", {})[method] = record
    if make_active or not training.manifest.get("active"):
        training.manifest["active"] = method
    training.save()
    return summary


def set_active(path, method):
    path = manifest_path(path)
    manifest = E.load_manifest(path)
    if method not in manifest.get("fits", {}):
        raise E.EmulatorError("%s has not been fitted yet." % E.LABELS[method])
    manifest["active"] = method
    E.save_manifest(path, manifest)


# -- prediction --------------------------------------------------------------------
def predict(path, values, method=None, allow_extrapolation=False):
    """Predict maximum depth for `values` = {"inflow": m3/s, "rain": mm/hr}.

    Returns (depth grid, standard deviation grid or None, method, training).
    """
    training = load(path)
    method = method or training.manifest.get("active") or "interp"
    model = get_fit(training, method)
    depth, sd = model.predict(training.vector(values), allow_extrapolation)
    depth = E.expand(depth, training.active, training.shape)
    if sd is not None:
        sd = E.expand(sd, training.active, training.shape)
    return depth, sd, method, training


def write_prediction(path, grid, training, name):
    return write_bands(path, [grid], training.spec, training.manifest.get("crs"), [name])


def prediction_name(training, values, method):
    parts = []
    for v in training.variables:
        parts.append("%g %s" % (values[v], E.UNITS[v]))
    return "Emulated max depth: %s (%s)" % (", ".join(parts), E.SHORT.get(method, method))


def prediction_filename(training, values, method, suffix=""):
    parts = ["q%g" % values[v] if v == "inflow" else "r%g" % values[v]
             for v in training.variables]
    return "depth_%s_%s%s.tif" % ("_".join(parts), method, suffix)
