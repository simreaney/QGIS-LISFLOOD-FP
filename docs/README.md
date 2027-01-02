# LISFLOOD-FP for QGIS: the guide

![From terrain to forecast: the plugin's workflow](images/workflow.svg)

Start with **[Install](install.md)**, then **[Your first model](first-model.md)**.
After that, read the page you need.

## Set up

| Page | What it covers |
|---|---|
| [Install](install.md) | The plugin, the LISFLOOD-FP source, and the build on macOS, Linux and Windows. |
| [Your first model](first-model.md) | From terrain to a flood map, step by step. |

## Build a model

| Page | What it covers |
|---|---|
| [Terrain](terrain.md) | Your own DEM, or the GEM-15 download. |
| [Model set-up](model-setup.md) | Roughness, boundaries, channels, infiltration and solvers. |
| [Flood features](features.md) | Walls, culverts, ponds, leaky dams, ground changes and SuDS, and a with/without comparison. |
| [Rainfall](rainfall.md) | Typed-in storms, and past events from ERA5-Land or ERA5. |
| [Running and results](results.md) | The Run tab, the result layers, and the files on disk. |

## Use the results

| Page | What it covers |
|---|---|
| [Flow animation](flow-animation.md) | A 3D web page of the flood, with particles drifting on the water. |
| [Sensitivity and calibration](calibration.md) | Testing roughness and inflow, and scoring runs against an observed flood. |
| [Emulator](emulator.md) | Flood maps for any inflow or rainfall, in about a second. |
| [Forecast web page](forecast-page.md) | A page that turns the live rainfall forecast into flood maps. |

## Look something up

| Page | What it covers |
|---|---|
| [Processing algorithms](algorithms.md) | All 15 algorithms, and how to run them from a terminal. |
| [Limits and references](reference.md) | What the plugin does not support, licences, and papers to cite. |

## About the pictures

The screenshots show a demonstration model of Carlisle, in north-west England. The
**hydrograph** and the **observed outline** are made up. Flood defences are not
represented as such. Do not use these pictures as flood maps of Carlisle.

Terrain: Environment Agency LIDAR Composite DTM. © Environment Agency copyright and/or database right. Open Government Licence v3.0. Also GEM-15 © Google, CC BY 4.0.
