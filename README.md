# LISFLOOD-FP for QGIS

Drives the [LISFLOOD-FP](https://www.seamlesswave.com/) 2D hydraulic flood model from
QGIS: builds the model deck from your layers, runs it with live progress, and loads the
results as styled, georeferenced layers.

Verified against LISFLOOD-FP **8.1.0** (SEAMLESS-WAVE fork) on macOS 26 / Apple Silicon,
under both **QGIS 3.42 (Qt 5)** and **QGIS 4.0.1 (Qt 6)**.

## Installing

The plugin does **not** ship LISFLOOD-FP. You need a source checkout; the plugin builds
it for you. 

1. You need to get the source code for LISFLOOD-FP 8.2 from the public repositery at [Zenodo](https://zenodo.org/records/13121102). Download and unzip the folder. 

2. Downlaod this repo as a zip and use the 'Install from Zip' option in the plugins
3. Enable **LISFLOOD-FP** in Plugins → Manage and Install Plugins.
4. Install the build prerequisites for your platform (below).
5. Run **LISFLOOD-FP ▸ Setup ▸ Build or locate LISFLOOD-FP executable**, pointing it at
   your source checkout.

Step 4 does the whole build of LISFLOOD-FP for you and registers the result. The per-platform notes below say what it does and how to reproduce it by hand if you would rather.

---

## Algorithms

| Algorithm | Purpose |
|---|---|
| `lisfloodfp:buildmodel` | QGIS layers → a complete, runnable deck. No executable needed. |
| `lisfloodfp:runmodel` | Run an existing `.par`, with progress and cancellation. |
| `lisfloodfp:simulate` | Build and run in one step. |
| `lisfloodfp:loadresults` | Load output grids as styled layers. |
| `lisfloodfp:buildbinary` | Compile or locate the executable. |
| `lisfloodfp:trainemulator` | Run the model over a range of inflows and/or rainfall, then fit an emulator. |
| `lisfloodfp:fitemulator` | Refit an emulator with another method, and compare methods. No model runs. |
| `lisfloodfp:predictemulator` | Predict a maximum-depth map for any inflow and/or rainfall, in a second. |
| `lisfloodfp:exportforecast` | Export a rainfall emulator as a surface-water flood forecast web page, fed live by Open-Meteo. |

They also work headlessly:

```bash
qgis_process run lisfloodfp:runmodel -- PAR_FILE=model.par THREADS=4
```

## Notes:

**Discharge is entered in m³/s.** LISFLOOD-FP wants it per metre of cell width, and the
plugin converts — including hydrographs in a time series, where the divisor depends on
how many cells the referencing boundary spans. A series shared by boundaries of
different widths is rejected rather than guessed at.

**Decks use relative filenames and run with the working directory set to the deck.**
The model reads filenames with `sscanf("%255s")`, so any path containing a space is
truncated. Keeping filenames relative means a deck inside `~/Documents/My Project/`
works anyway — the model only ever sees `dem.asc`.

**The results folder is pre-created.** The model otherwise shells out to an unquoted
`system("mkdir ...")`, which breaks on spaces and is not `mkdir -p`.

**Progress comes from the mass balance file, not stdout.** The model's progress line is
never flushed, so through a pipe it arrives in lumps; the mass file is explicitly
flushed after every write. This also makes progress update every mass interval rather
than every save interval.

**`log` and `gzip` are refused.** `log` redirects stdout to a file, hiding progress and
errors; `gzip` is applied through an unquoted shell call.

**Depth grids get an explicit transparency range.** The model writes dry land as a
literal `0.000`, not as nodata, so without it the whole domain renders as solid blue.
`.elev` and `.mxe` are masked with `-9999` and are styled differently.

**Flux grids are edge-centred and already offset.** `.Qx` has one extra column and an
origin shifted half a cell; the model applies that when writing, so the file is correct
as delivered. They are not co-registered with `.wd` — do not mix them in the raster
calculator.

## Channel networks

Each line feature in the channel layer becomes one segment, in feature order. Width,
Manning's n and bed elevation come from attributes and are attached to the segment's two
ends; the model interpolates between them, so a `bed_up`/`bed_dn` pair gives a uniformly
graded bed.

**Junctions are detected, not declared.** This is the fiddliest part of writing a
`.river` by hand: the tributary's downstream end must carry `QOUT <target>` while the
receiving segment carries `TRIB <source>` at *identical* coordinates, both 0-based, and
a mismatch silently drops the inflow. Here, a segment ending within one cell of another
is snapped to that segment's nearest vertex and both halves are written together.

**Channel discharge really is m³/s** and is passed through unchanged — the per-metre
conversion applies only to `.bci` boundaries. A time series used by both a channel and a
`.bci` boundary is rejected rather than silently given the wrong units for one of them.

## Infiltration

**Infiltration is entered in mm/hr**, like rainfall. The model's `infiltration` keyword
takes m/s (its `infilfile` grid, confusingly, takes mm/hr), and the plugin converts. It
is a constant loss from standing water on wet floodplain cells, not 1D channel cells,
with no limit on how much the ground can absorb.

**Which solver you use decides which form is honoured:**

| Solver | Uniform rate | Grid (`infilfile`) |
|---|---|---|
| Acceleration, storage cell, diffusive, Roe | applied | ignored |
| Sub-grid model | ignored | applied |
| FV1, DG2 | ignored | ignored |

In each "ignored" case the model runs to completion with no infiltration and no
warning, so the plugin refuses the deck instead. The panel offers the uniform rate. The
grid is an advanced parameter of `lisfloodfp:buildmodel`, because it needs the sub-grid
model, which is set up through the additional keywords; its nodata cells take the
uniform rate.

## Emulator

A model run takes minutes to hours. The **Emulator** tab of the panel (or the
`trainemulator` / `predictemulator` algorithms) runs the model at a set of inflows,
rainfall rates or both, fits a curve to every cell's maximum depth, and then predicts
the maximum depth for any other inflow or rainfall in about a second.

**How the training values are applied.** Everything else comes from the Model tab.
An inflow value sets the *combined peak* of the discharge boundaries: each QFIX and
QVAR boundary, at a point, an edge or a channel end, is multiplied by one factor, so
locations and hydrograph shapes are kept. A rainfall value sets the peak of the
rainfall profile; with no profile, it is a constant rate for the whole run. Water level
boundaries are never changed. When both vary, every inflow is run with every rainfall
value. The same scaling is available on its own, for single scenarios, as the advanced
*combined peak inflow* and *peak rainfall* parameters of `buildmodel`.

**Methods.** Because the model is deterministic, its output contains no noise to smooth
away, and anything a curve misses is emulator error; methods that pass through the runs
do best. Every cell shares the same training runs, so fitting is done for all cells at
once, and only cells that are wet in at least one run are fitted.

| Method | Use it when | Limits |
|---|---|---|
| Monotone interpolation (default) | Almost always. Passes through every run and never lets depth fall as flow rises. One or two variables. | No extrapolation. Between two runs, it can place a cell's onset of flooding only to within the run spacing. |
| Rating curve, depth = a·(x − x₀)^b | You want a smooth, hydraulically shaped curve, or a map of the flow at which each cell first floods (x₀). | One variable only. Its fixed shape misses breaks of slope, such as water spilling over a bank or levee. |
| Gaussian process | You want an uncertainty (standard deviation) map, or both variables vary. | Can ring slightly near the wet/dry edge; depths are clipped at zero. |
| Polynomial | Comparing with an existing `floodEm.py` workflow. | One variable only. Cubics can wiggle (depth falling as flow rises) and extrapolate badly. |

**Choosing a method.** *Compare methods* holds out runs, predicts them from the others,
and reports:

- **RMSE and bias**, over cells wet in either map;
- **CSI** (critical success index) of the flooded area: 1 is a perfect match, 0 no
  overlap.

With one variable, each interior run is held out in turn. With two, a whole interior
level of a variable is held out, because removing a single run would break the grid.
Either way the gap between runs doubles at the held-out point, so the scores are
pessimistic. The best method varies by site, which is why the comparison is built in.

**Designing the runs.** Log spacing puts more runs at low flows, where flood extent
changes fastest. Predictions outside the trained range are refused unless extrapolation
is allowed. *Reuse completed runs* skips any run whose deck is identical to one that
already completed in the emulator folder. So a cancelled training run resumes where it
stopped, and adding a value to the design runs only the new scenario.

**On disk.** The emulator folder holds:

- `emulator.json`: the design, the status of each run, and each fitted method with its
  scores;
- `training_depth.tif`: one band per completed run;
- `runs/`: one deck per scenario;
- `fits/`: parameter maps for the rating curve and polynomial.

Fitting and prediction need numpy only.

## Forecast web page

An emulator trained on rainfall can be exported as a web page that forecasts
surface-water flooding for its area, as [ManyFEWS](https://github.com/DurhamARC/ManyFEWS)
does for river flooding. Use *Export webpage* on the Emulator tab, or
`lisfloodfp:exportforecast`. The page needs no server. Open `index.html` from the
folder, or put the folder on any static host, such as GitHub Pages. Keep
`flood-data.js` beside it.

**What happens when the page opens.**

1. The browser fetches the hourly rainfall forecast for the middle of the area from
   [Open-Meteo](https://open-meteo.com). Open-Meteo needs no key and allows requests
   straight from a web page.
2. For each ensemble member, the page finds the heaviest spell of rain each day. A
   spell is the mean rate over as many hours as the training storm lasted.
3. It maps the flooding that spell would cause, using depth maps the emulator predicted
   at a ladder of rainfall rates when the page was exported.

**What the page shows.**

- Flood depth at the median or the 90th percentile of the forecasts.
- The chance of flooding at each spot: the share of forecasts that flood it.
- A day-by-day outlook, and the rainfall forecast with its spread.
- An *Explore by rainfall* slider.
- A *test storm* option, to see how a flood looks when the real forecast is dry.

The page flags flooding when more than the alert area (default 1 ha) is deeper than
the flood depth (default 0.1 m). Water that is there with no rain, such as a river held
at a fixed inflow, is not counted as flooding. Viewers can switch between ensembles.
The 2 km models (ICON-D2 over central Europe, MOGREPS-UK over the UK) show heavy
showers best, but reach only two to five days ahead.

**Matching the forecast to the training.** Train with a constant rainfall rate (no
profile on the Model tab) over a storm of an hour or more, and include 0 mm/hr. The
page then compares the forecast's heaviest *n*-hour mean directly with the training
rates. A rainfall profile works too: the forecast mean is scaled by the profile's
peak-to-mean ratio, which assumes its shape. Above the heaviest training rate, the page
shows that rate's flooding and says the real flooding would be worse. Below the lowest
rate, depths are scaled down to nothing at 0 mm/hr.

**How the maps are stored.**

- The model grid is reprojected to the web map's Web Mercator by nearest neighbour, so
  each pixel holds a real model cell.
- Depths are one byte per pixel per rainfall rate, on a square-root scale (a few
  millimetres apart near the flood depth). Only pixels that ever flood are kept.
- A 1000 × 1000 grid that floods in a quarter of its cells comes to about 5 MB.
  Grids over 2 million cells are sampled onto a coarser web grid (an advanced setting).

Rainfall forecasts are from Open-Meteo.com (CC BY 4.0), which is free for non-commercial
use. Basemaps are from OpenStreetMap, OpenTopoMap and Esri.

## Not supported

**GPU solvers.** `cuda`, `fv2`, `acc_nugrid`, `mwdg2` and `hwfv1` need a CUDA build.
That is not possible on macOS, but is possible on Linux and Windows — see those
sections. Where the binary reports `CUDA supported`, the plugin stops disabling the GPU
options. `mwdg2` and `hwfv1` additionally use a separate `.par` dialect that the deck
builder does not generate; run those from a hand-written deck.

**`dg2`** needs a slope-coefficient preprocessing pass (`generateDG2DEM` /
`generateDG2start`) that is not yet wired up.

**Sub-grid channels** (`SGCwidth` and friends) and **weirs** can be supplied through the
advanced keyword field, but have no dedicated UI. The one sub-grid input that does is
the infiltration grid; see [Infiltration](#infiltration).


## Licensing and References

This plugin does not distribute the source code or the binaries for LISFLOOD-FP. The repo on Zenodo uses a GNU General Public License v2.0 only.  
References:
LISFLOOD-FP developers. (2024). LISFLOOD-FP v8.2 hydrodynamic model (Version 8.2) [Computer software]. Zenodo. https://doi.org/10.5281/zenodo.13121102.  
Bates, P. D., & de Roo, A. P. J. (2000). A simple raster-based model for flood inundation simulation. Journal of Hydrology, 236(1-2), 54-77
