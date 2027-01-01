# Rainfall

![The Rainfall box, with ERA5-Land and ERA5 in the list](images/rainfall.png)

Rain falls on **every cell** of the model at the same rate. The rate can change with time. You can
type in a storm, or download a past one.

## Type in a storm

Press **Add row** and enter a time in seconds and a rate in mm/hr. The model draws a straight line
between rows. It holds the last value to the end of the run, so finish with a row of 0.

## Download a past event

Choose a source, a start time in **UTC** and a number of hours. Press **Download rainfall**. The
plugin fills the table and sets the simulation time to match.

| | **ERA5-Land** | **ERA5** |
|---|---|---|
| Cell size | 9 km | About 25 km |
| First day | 2 January 1950 | 1 January 1940 |
| Latest day | About 5 days ago | About 5 days ago |
| From | Copernicus Climate Data Store | Open-Meteo |
| Key | Your own, free | None |
| Speed | Waits in a queue | Seconds |

Both are **reanalyses**: a weather model run over the past and corrected with observations. Neither
gives a forecast. For forecasts, see the [forecast web page](forecast-page.md).

## Get a Copernicus key

You do this once.

1. Make a free account at the [Climate Data Store](https://cds.climate.copernicus.eu).
2. Open the [ERA5-Land time series](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-land-timeseries)
   page, go to *Download*, and accept the licence at the foot of the form.
3. Copy your **personal access token** from your profile page.
4. In the Rainfall box, press **Add free key** and paste it.

QGIS keeps the key in your profile, **unencrypted**. Do not share that profile. If you already use
Copernicus tools, the plugin also finds `CDSAPI_KEY` and `~/.cdsapirc`.

## What the numbers mean

- **One rate for the area.** The plugin averages the cells over your DEM, or over the extent if you set
  one. It weights each cell by how much of the area it covers.
- **Steps, hour by hour.** Each hour keeps its own rate. The series ends at 0.
- **At most 16 cells of ERA5-Land.** Each cell is a separate request. Use a smaller area, or ERA5, if
  yours needs more.

> **Reanalysis smooths short downpours.** Each value is a mean over a large cell and a whole hour. A
> cloudburst over one valley will look far too light. Use rain gauges or radar for flash floods.

Rain that varies across the model needs LISFLOOD-FP's own `dynamicrainfile` and a build with NetCDF.

## In Processing

`lisfloodfp:downloadrainfall` writes a CSV of time in seconds and rate in mm/hr. Give it to
`buildmodel` or `simulate` as the **rainfall file**. They use it when the rainfall table is empty.

## Credits

- **ERA5-Land**: generated using Copernicus Climate Change Service information,
  [doi:10.24381/ee82e357](https://doi.org/10.24381/ee82e357).
- **ERA5**: Copernicus Climate Change Service, through
  [Open-Meteo.com](https://open-meteo.com) (CC BY 4.0). Open-Meteo is free for non-commercial use.
