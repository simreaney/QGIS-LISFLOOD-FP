# LISFLOOD-FP for QGIS

![A flood spreading through Carlisle, in the plugin's 3D flow animation](docs/images/flow.webp)

**Model floods without leaving QGIS.** This plugin drives
[LISFLOOD-FP](https://www.seamlesswave.com/), a 2D flood model. You choose the terrain and the water. The
plugin runs the model and maps the flood.

![From terrain to forecast: the plugin's workflow](docs/images/workflow.svg)

## What you can do

| | |
|---|---|
| ![The model set up in the panel](docs/images/tile-model.png) | ![Maximum flood depth](docs/images/tile-depth.png) |
| **Build and run a model.** Use your own terrain, or [download it](docs/terrain.md). Add rivers and [past storms](docs/rainfall.md). | **Map the flood.** Depth, timing and flow load as [styled layers](docs/results.md). |
| ![The 3D flow animation](docs/images/tile-flow.png) | ![Runs scored against an outline](docs/images/tile-calibration.png) |
| **Watch it move.** Export a run as a [3D web page](docs/flow-animation.md). | **Calibrate it.** [Score your runs](docs/calibration.md) against an observed flood. |
| ![A flood map predicted by the emulator](docs/images/tile-emulator.png) | ![The forecast web page](docs/images/tile-forecast.png) |
| **Skip the wait.** An [emulator](docs/emulator.md) predicts new flood maps in about a second. | **Forecast.** Put a [live flood forecast](docs/forecast-page.md) on the web. |

**Test a flood scheme.** Add [walls, culverts, ponds, leaky dams and SuDS](docs/features.md) from your own layers,
and compare the flood with and without them.

## Get started

1. **Install the plugin.** In QGIS, open *Plugins ▸ Manage and Install Plugins* and search for
   *QGIS-LISFLOOD-FP*.
2. **Download LISFLOOD-FP 8.2** from [Zenodo](https://zenodo.org/records/13121102), and unzip it.
3. **Build it.** In the Processing Toolbox, run *LISFLOOD-FP ▸ Setup ▸ Build or locate LISFLOOD-FP
   executable*.
4. **Run a model.** Follow [Your first model](docs/first-model.md).

You need QGIS 3.28 or later, CMake and a C++ compiler. [Install](docs/install.md) has the details for macOS,
Linux and Windows.

## Read more

**[The guide](docs/README.md)** covers every feature. Or go straight to the
[Processing algorithms](docs/algorithms.md), or the [limits and references](docs/reference.md).

## Licence

The plugin does not include LISFLOOD-FP. You build it from its own source, which is under GPL-2.0. To cite the
model, see the [references](docs/reference.md#references).

The pictures show a demonstration, **not a flood map**. The flood and the observed outline are made up.
Terrain: Environment Agency LIDAR Composite DTM. © Environment Agency copyright and/or database right. Open Government Licence v3.0. Map: © OpenStreetMap contributors.
