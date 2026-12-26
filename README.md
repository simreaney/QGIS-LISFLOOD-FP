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
| `lisfloodfp:downloadgem15` | Google's GEM-15 15 m terrain model for an area, gaps filled, ready as the DEM. |
| `lisfloodfp:downloadrainfall` | Hourly rainfall for the model area from the GEM 15 km weather model, forecast or past. |
| `lisfloodfp:runmodel` | Run an existing `.par`, with progress and cancellation. |
| `lisfloodfp:simulate` | Build and run in one step. |
| `lisfloodfp:loadresults` | Load output grids as styled layers. |
| `lisfloodfp:exportflow` | Export a finished run as a 3D animation, with particles drifting on the water. |
| `lisfloodfp:buildbinary` | Compile or locate the executable. |
| `lisfloodfp:trainemulator` | Run the model over a range of inflows and/or rainfall, then fit an emulator. |
| `lisfloodfp:fitemulator` | Refit an emulator with another method, and compare methods. No model runs. |
| `lisfloodfp:predictemulator` | Predict a maximum-depth map for any inflow and/or rainfall, in a second. |
| `lisfloodfp:exportforecast` | Export a rainfall emulator as a surface-water flood forecast web page, fed live by Open-Meteo. |
| `lisfloodfp:sensitivity` | Run the model over a range of roughness and/or inflow; with an observed flood extent, rank the runs to calibrate. |
| `lisfloodfp:performance` | Score a modelled maximum depth against an observed flood extent: accuracy, precision and bias statistics, and an agreement map. |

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

## Terrain from GEM-15

The Model tab's **Download GEM-15 terrain** button, or `lisfloodfp:downloadgem15`,
fetches [GEM-15](https://developers.google.com/earth-engine/datasets/catalog/projects_climate-and-sustainability_assets_gem-15_v1),
Google's near-global 15 m elevation model, made from sub-metre stereo satellite imagery.
In the panel, the area is the extent if one is set, otherwise the map view, and the
result becomes the DEM.

- **Terrain or surface.** The default is the bare-earth terrain model (DTM), which is
  what a flood model needs. The surface model (DSM) keeps buildings and trees.
- **Only what is needed.** GEM-15 is stored as one-degree Cloud-Optimized GeoTIFFs in a
  public Google Cloud bucket, so only the part under the area is read, and a few square
  kilometres take seconds. No account or key is needed.
- **Mosaicked and reprojected.** An area across a tile edge gets every tile it touches.
  The output is in the area's CRS, or its UTM zone if that is not in metres, at 15 m or
  any cell size you choose.
- **Gaps filled.** GEM-15 has no data over water, snow and ice, and where its stereo
  matching failed. The model treats a no-data cell as a wall, so gaps are filled by
  interpolation, and an optional gaps layer shows where. A river filled this way has no
  channel; give it one with the channel network. Large filled gaps are smooth guesses,
  and the tool warns when more than a fifth of the area was filled.

**Caveats.**

- Google marks GEM-15 *experimental*.
- Heights are metres above the EGM96 geoid, which can differ from a national datum.
  Google reports regional offsets of several metres against lidar, so check against
  local levels before using fixed water levels.
- The DTM is weaker under dense forest.
- Coverage is 60°S to 84°N, except Russia, China, Mongolia, Greenland and Antarctica.

GEM-15 © Google, CC BY 4.0. Batchu et al. (2026), [doi:10.31223/X55N75](https://doi.org/10.31223/X55N75).

## Rainfall from GEM

Not to be confused with GEM-15: this GEM is Canada's weather model. The Model tab's **Download rainfall** button, or `lisfloodfp:downloadrainfall`, fetches
hourly rainfall for the model area from GEM. GEM is the Global Environmental Multiscale
model of Environment and Climate Change Canada, and it covers the world at 15 km. The
data come through [Open-Meteo](https://open-meteo.com), which needs no account or key.
The regional 10 km GEM and the 2.5 km HRDPS (over North America and Canada) are offered
too.

- **Forecast or past event.** *From now* downloads the forecast, up to 10 days ahead.
  An earlier start re-runs an event with the rain GEM forecast for it, from
  Open-Meteo's archive of past forecasts. Times are UTC.
- **One rate for the area.** The model's `rainfall` input is uniform across the domain.
  The GEM cells over the DEM (or the extent, if set) are averaged, each weighted by how
  much of the area it covers. At 15 km a GEM cell is larger than most flood model
  domains, so this usually means a single cell. Rain that varies across the domain
  would need the model's NetCDF `dynamicrainfile` and a LISFLOOD-FP built with NetCDF.
- **Read exactly.** The model interpolates linearly between rows and holds the last
  value, so each hour is written as a step, and the series ends at 0 so the rain stops
  with the data. The panel fills the rainfall table and sets the simulation time to
  the hours downloaded.

In Processing, the algorithm writes a CSV of time (s) and mm/hr. Give it to `buildmodel`
or `simulate` as the *rainfall file*, which is used when the rainfall table is empty.

Rainfall data: Open-Meteo.com (CC BY 4.0), from ECCC's GEM model.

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

## Flow animation

A finished run can be exported as a 3D animation of the water flowing. The flood rises
and falls over the terrain. Particles drift on its surface, with trails behind them.

**To make one.**

1. On the Run tab, set *Outputs* to **Depth + velocity + discharge**.
2. Choose a save interval that shows the flood changing: 20 to 100 saves is plenty.
3. Run the model.
4. Click *Export flow animation* on the Run tab, or use `lisfloodfp:exportflow`.

The result is one HTML file. It needs no server and no internet connection, so it can
be opened from disk, emailed or put on any web host. The browser must support WebGL 2,
as all current ones do.

**What the page does.**

- Drag to turn the view, scroll to zoom, and right-drag to move.
- Colour the water naturally, by depth or by speed.
- Click a point to follow its depth and speed through the run.
- Change the number of particles, their trails and drift, and the height stretch.
- Save an image, or record a video of the whole run.

**Draping a map.** Choose an aerial photo or street map to lay over the terrain. It
becomes part of the page. Check that its licence lets you share it.

**Where the velocity comes from.** The page says which of these it used.

| Results saved | Velocity |
|---|---|
| `.Vx` and `.Vy` | The model's own. |
| `.Qx` and `.Qy` only | Discharge divided by the depth of flow between cells. |
| Depth only | Estimated from the slope of the water with Manning's equation. |

With sub-grid channels, the model writes zeros to `.Vx` and `.Vy`. The discharge grids
are used instead, so choose an output that includes them.

An estimate shows roughly where the water goes. Do not quote its speeds.

**What is real and what is drawn.**

- Depth and velocity are the model's at every save. In between, they are interpolated,
  and the edge of the water is moved smoothly from one save to the next.
- Particles show direction and *relative* speed. They drift slower or faster than the
  clock, so that they are easy to watch. *Drift in step with the clock* turns that off.
- Each cell has one velocity, averaged over its depth. The model has no waves, eddies
  smaller than a cell, or faster water at the surface.
- The model saves no velocity for 1D channels, so theirs is estimated with Manning's
  equation along the channel. In tests with the river in its banks, that estimate
  carried the discharge the model was given.
- Height is stretched on flat ground. *Height stretch* on the *Display* menu says by
  how much.

**Large grids.** Above 250,000 cells, cells are averaged in square blocks that keep the
volume and the discharge. Above 120 saves, evenly spaced ones are used. Both limits are
advanced settings. A 320 × 220 grid with 41 saves comes to about 1.2 MB.

## Sensitivity testing and calibration

The **Calibration** tab of the panel (or `lisfloodfp:sensitivity`) runs the model for
every combination of a set of roughness values and a set of inflows. It shows how much
the flood depends on each one. Give it an observed maximum flood extent, and it also
scores every run against it and ranks them: the best-scoring parameters are the
calibrated ones.

**Roughness** is given in one of two ways:

- **Floodplain Manning's n**, which replaces the uniform value on the Model tab.
  Channel n is unchanged. Use this when the model has a single floodplain roughness.
- **A multiplier of all roughness**: the Manning's n grid, the uniform value that fills
  its gaps, and channel n. This keeps a roughness map's pattern while changing its
  level. Use this when the model has a Manning's n grid; giving Manning's n values
  with a grid is refused, because the grid would override them. Log spacing (0.5 to
  2, say) treats halving and doubling alike.

The same multiplier is available for single runs as the advanced *multiply all
roughness* parameter of `buildmodel`. Roughness typed into the additional keywords is
not changed.

**Inflow** works as it does for the emulator: each value sets the combined peak of the
discharge boundaries, keeping their locations and hydrograph shapes.

**What comes out.** A cell counts as flooded when its maximum depth reaches the flood
depth threshold (default 0.1 m). For each run:

- the flooded area, and the mean and greatest maximum depth over the flooded cells.

Across the runs:

- **Fraction of runs flooded**: cells near 0 or 1 are certain either way; cells in
  between depend on the parameters.
- **Range of maximum depth**: how much each cell's maximum depth changes over the runs.
- **Relative sensitivity** of the flooded area to each parameter: the percentage change
  in area per percentage change in the parameter, from its lowest value to its highest.
  With both parameters varied, each is averaged over the other's values.

**Calibration.** With an observed extent, every run is scored with the statistics
below and gets its own agreement map. The runs are then ranked by the critical success
index (or Cohen's kappa). The panel loads the best run's maximum depth and agreement
map when the test finishes.

*Reuse completed runs* skips any run whose deck is identical to one that already
completed in the folder. A cancelled test resumes where it stopped. Running again with
a new observed extent, evaluation area or threshold rescores the runs without running
the model again.

**On disk.** The test folder holds:

- `sensitivity.json`: the design, each run's status, summary and scores, and the
  sensitivities;
- `results.csv`: one row per run, with every statistic;
- `flood_frequency.tif` and `depth_range.tif`: the two maps across the runs;
- `agreement/`: one agreement map per run, when scored;
- `runs/`: one deck per scenario, with its results.

## Performance statistics

*Performance of one result* on the Calibration tab (or `lisfloodfp:performance`)
compares any maximum depth grid with an observed maximum flood extent. The grid can be
a run's *Maximum depth* layer or an emulator prediction. The extent is a polygon layer,
such as an outline mapped from aerial or satellite images or from wrack marks.

A cell is modelled as flooded when its depth reaches the threshold. It is observed as
flooded when its centre lies inside the outline. Every cell evaluated is then one of:

| | Observed flooded | Observed dry |
|---|---|---|
| **Modelled flooded** | A, hit | B, false alarm (over-prediction) |
| **Modelled dry** | C, miss (under-prediction) | D, correct negative |

| Group | Statistic | Formula | Meaning |
|---|---|---|---|
| Accuracy | Critical success index (CSI) | A / (A + B + C) | The usual calibration measure: 1 is a perfect match, 0 no overlap. Ignores D, so a large dry domain does not flatter it. |
| | Hit rate (recall, producer's accuracy) | A / (A + C) | Share of the observed flood the model reproduces. |
| | F1 score | 2A / (2A + B + C) | Ranks runs exactly as CSI does. |
| | Overall accuracy | (A + D) / N | Rises with the amount of dry land in the domain. |
| | Cohen's kappa | | Agreement beyond chance. Also depends on D. |
| Precision | Precision (user's accuracy) | A / (A + B) | Share of the modelled flood that was observed. |
| | False alarm ratio | B / (A + B) | Share of the modelled flood that was not observed. |
| Bias | Error bias | B / C | Above 1, the model tends to over-predict; below 1, to under-predict. |
| | Modelled / observed area | (A + B) / (A + C) | Above 1, the model floods more area than was observed. |

An **agreement map** shows where the hits, false alarms and misses are. Statistics a
comparison cannot define are shown as "-": error bias with no misses, for example.

**Which cells are counted.** The comparison is made on the depth grid's own cells.
When the grid is a model result in a deck's `results` folder, cells that are nodata in
the deck's DEM are left out, because the model treats them as walls. An optional
**evaluation area** limits the comparison further. Use it for the area an image
actually covered, or to leave out the permanent river channel, which both the model
and the outline always flood and which would otherwise inflate every score. A warning
is given when much of the outline falls outside the cells evaluated.

**The threshold matters.** Very shallow water at the edge of a modelled flood is
rarely visible in an image. With a threshold of 0.01 m, a rainfall-driven model can
show a thin film over most of the domain. The default of 0.1 m is a reasonable start.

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
Wing, O. E. J., Bates, P. D., Sampson, C. C., Smith, A. M., Johnson, K. A., & Erickson, T. A. (2017). Validation of a 30 m resolution flood hazard model of the conterminous United States. Water Resources Research, 53(9), 7968-7986
