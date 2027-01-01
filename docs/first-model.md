# Your first model

![The Model tab, filled in for a river flood](images/model-tab.png)

This page takes you from a terrain model to a flood map. You need a built copy of
LISFLOOD-FP. If you do not have one, see [Install](install.md).

The example floods Carlisle from the River Eden. Any river valley will do.

## 1. Open the panel

Click the **LISFLOOD-FP** button on the toolbar. The panel has four tabs:

- **Model**: everything the model needs.
- **Run**: progress, messages and the flow animation.
- **Emulator**: fast predictions from a set of runs.
- **Calibration**: sensitivity tests and scores against an observed flood.

## 2. Choose the terrain

Pick your **DEM** on the Model tab. It must use a projected CRS, in metres.

With no DEM to hand, zoom to your area and press **Download GEM-15 terrain**. See
[Terrain](terrain.md).

Set a **cell size** to run on a coarser grid. Halving the cell size makes a run about eight
times longer: four times the cells, and half the timestep. The example has 1 m terrain and uses 10 m.

## 3. Let the water in and out

![Edge boundaries: the river in at the east, and out at the west](images/edges.png)

Water needs a way **in** and a way **out**. In *Edge boundaries*, each row covers part of one
side of the DEM:

| Edge | From | To | Type | Value / series |
|---|---|---|---|---|
| E | 556860 | 557010 | QVAR | eden |
| W | 556500 | 557030 | FREE | |

- **From** and **To** are map coordinates along that edge: northings for E and W, eastings for
  N and S.
- **QVAR** is a flow that varies with time. Its value names a series in the *Time series table*.
- **FREE** lets water leave.

The **time series table** is any table with `name`, `time` and `value` columns. Times are in
seconds and flows in m³/s. A CSV file loaded into QGIS works:

```csv
name,time,value
eden,0,270
eden,14400,900
eden,64800,135
```

[Model set-up](model-setup.md) lists the other boundary types, and how to use points and
channels.

## 4. Set the run

- **Simulation time**, in seconds. The example runs for 18 hours: 64,800 s.
- **Save interval**, in seconds. Every 900 s gives a map for each 15 minutes.
- **Outputs**. Choose *Depth + velocity + discharge* if you want a [flow animation](flow-animation.md).
- **Deck folder**. The model's files and results go here.

## 5. Build and run

Press **Build and run**. The Run tab shows progress and the live water balance.

![The Run tab while the model runs](images/run-tab.png)

## 6. See the flood

The results load when the run ends, styled and in the right place.

![Maximum flood depth, loaded in QGIS](images/max-depth.png)

- **Maximum depth** is the deepest water each cell saw.
- **Water depth** holds every saved map. Open QGIS's Temporal Controller to play it.

## Where next

- Watch it in 3D: [Flow animation](flow-animation.md).
- Check it against a real flood: [Sensitivity and calibration](calibration.md).
- Add rain: [Rainfall](rainfall.md).
