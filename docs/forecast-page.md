# Forecast web page

![The forecast page on a phone: the verdict, the map and the outlook](images/forecast-page.png)

Turn a rainfall [emulator](emulator.md) into a web page that forecasts **surface-water flooding**. The idea
comes from [ManyFEWS](https://github.com/DurhamARC/ManyFEWS), which does this for river floods.

The page needs **no server**. Open `index.html`, or put the folder on a static host such as GitHub Pages. Keep
`flood-data.js` beside it.

## Make one

1. Clear the rainfall table on the Model tab, and set a simulation time of **an hour or more**.
2. Train an emulator on **rainfall**, with **0 mm/hr** as one of the values.
3. On the Emulator tab, go to **Forecast webpage**. Give it a title and a folder.
4. Press **Export webpage**. Or run `lisfloodfp:exportforecast`.

## What happens when someone opens it

1. The browser fetches the rainfall forecast for the middle of the area from
   [Open-Meteo](https://open-meteo.com). No key is needed.
2. For each forecast in the ensemble, the page finds the heaviest spell of each day. A spell lasts as long as
   the training storm.
3. It maps the flood that spell would cause, from depth maps stored in the page.

## What it shows

- **Flood depth**, for the median or the 90th percentile of the forecasts.
- **Chance of flooding**: the share of forecasts that flood each spot.
- **A daily outlook**, and the rainfall forecast with its spread.
- **Explore by rainfall**: a slider for any rate.
- **A test storm**, to see a flood when the real forecast is dry.

The page flags flooding when more than the **alert area** (1 ha by default) is deeper than the **flood depth**
(0.1 m by default). Water that is there with no rain does not count.

Viewers can switch between forecasts. The 2 km models show heavy showers best, but reach two to five days
ahead. They are ICON-D2 over central Europe and MOGREPS-UK over the UK.

## Before you share it

- **Say what it is.** It is a model's view of a weather forecast. It does not replace official warnings.
- **Include infiltration.** With none, every drop runs off, and the page flags a flood on any wet afternoon. Set a
  rate on the Model tab before you train.
- **Heavier rain than you trained for.** The page shows your heaviest run, and says the real flood would be
  worse.
- **Lighter rain than your lightest run.** The page scales depth down to nothing at 0 mm/hr.
- **A rainfall profile** works too. The page assumes that every storm has its shape.
- **Large models.** Each pixel holds a real model cell, in one byte for each rainfall rate. A 1000 × 1000 grid
  that floods in a quarter of its cells makes about 5 MB. Above 2 million cells, the page uses a coarser grid.

Forecasts come from Open-Meteo.com (CC BY 4.0), free for non-commercial use. Basemaps come from OpenStreetMap,
OpenTopoMap and Esri.
