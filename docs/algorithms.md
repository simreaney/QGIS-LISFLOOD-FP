# Processing algorithms

![The LISFLOOD-FP algorithms in the Processing Toolbox](images/toolbox.png)

Everything the panel does is also in the **Processing Toolbox**, under *LISFLOOD-FP*. Use the algorithms in
models, in batch, in Python or from a terminal.

| Algorithm | What it does |
|---|---|
| **Set up** | |
| `lisfloodfp:buildbinary` | Builds LISFLOOD-FP from source, or finds a copy you built. |
| `lisfloodfp:downloadgem15` | Downloads [GEM-15 terrain](terrain.md#download-gem-15) for an area. |
| `lisfloodfp:downloadrainfall` | Downloads past [rainfall](rainfall.md) from ERA5-Land or ERA5. |
| `lisfloodfp:buildmodel` | Turns your layers into a deck. Needs no executable. |
| **Run** | |
| `lisfloodfp:runmodel` | Runs an existing `.par` file. |
| `lisfloodfp:simulate` | Builds and runs in one step. |
| `lisfloodfp:comparefeatures` | Runs a model [with and without its flood features](features.md#compare-with-and-without). |
| `lisfloodfp:loadresults` | Loads output grids as styled layers. |
| `lisfloodfp:exportflow` | Exports a run as a [3D animation](flow-animation.md). |
| **Calibrate** | |
| `lisfloodfp:sensitivity` | Runs a range of roughness and inflow, and [ranks the runs](calibration.md). |
| `lisfloodfp:performance` | [Scores one depth map](calibration.md#score-one-result) against an observed flood. |
| **Emulate** | |
| `lisfloodfp:trainemulator` | Runs the model over a range, then fits an [emulator](emulator.md). |
| `lisfloodfp:fitemulator` | Fits another method, or compares them all. Runs no models. |
| `lisfloodfp:predictemulator` | Predicts the maximum depth for any inflow or rainfall. |
| `lisfloodfp:exportforecast` | Exports a [forecast web page](forecast-page.md). |

## From a terminal

Run a deck:

```bash
qgis_process run lisfloodfp:runmodel -- PAR_FILE=model.par THREADS=4
```

List an algorithm's settings:

```bash
qgis_process help lisfloodfp:simulate
```

## From Python

In the QGIS Python console:

```python
import processing

processing.run("lisfloodfp:simulate", {
    "DEM": "carlisle.tif",
    "CELLSIZE": 10,
    "EDGE_BOUNDARIES": ["E", "556860", "557010", "QFIX", "900",
                        "W", "556500", "557030", "FREE", ""],
    "SIM_TIME": 6 * 3600,
    "OUTPUT": "carlisle-deck",
})
```
