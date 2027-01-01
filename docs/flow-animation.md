# Flow animation

![The flood at Carlisle in 3D, with particles drifting on the water](images/flow.webp)

Turn a finished run into a **3D web page**. The flood rises and falls over the terrain. Particles
drift on the water and leave trails.

## Make one

1. On the Model tab, set **Outputs** to *Depth + velocity + discharge*.
2. Choose a **save interval** that shows the flood changing. Between 20 and 100 saves is plenty.
3. Run the model.
4. On the Run tab, press **Export flow animation**. Or run `lisfloodfp:exportflow`.

You get **one HTML file**. It needs no server and no internet connection. Open it, email it, or put it on
any web host. The browser needs WebGL 2, which current browsers have.

## Use the page

- **Drag** to turn the view, **scroll** to zoom, and **right-drag** to move.
- **Click the water** to follow depth and speed at that point.
- Colour the water naturally, by **depth** or by **speed**.
- Change the number of particles, their trails, and how far heights are stretched.
- Save an **image**, or record a **video** of the whole run.

**Map to drape** lays an aerial photo or street map over the terrain. It becomes part of the page, so
check that its licence lets you share it.

## Where the velocity comes from

The page says which of these it used:

| Results saved | Velocity |
|---|---|
| `.Vx` and `.Vy` | The model's own |
| `.Qx` and `.Qy` only | Discharge divided by the depth of flow between cells |
| Depth only | Estimated from the slope of the water, with Manning's equation |

An **estimate** shows roughly where the water goes. Do not quote its speeds.

With sub-grid channels, the model writes zeros to `.Vx` and `.Vy`. The page then uses the discharge
grids, so choose an output that saves them.

## What is real, and what is drawn

- **Depth and velocity** are the model's at every save. The page interpolates between saves, and moves
  the water's edge smoothly from one to the next.
- **Particles** show direction and *relative* speed. They drift slower or faster than the clock, so that
  you can follow them. *Drift in step with the clock* turns that off.
- **One velocity for each cell**, averaged over its depth. The model has no waves, no eddies smaller than
  a cell, and no faster water at the surface.
- **1D channels** have no saved velocity. The page estimates it with Manning's equation. In tests with the
  river in its banks, the estimate carried the flow the model was given.
- **Heights are stretched** on flat ground. *Height stretch* on the Display menu says by how much.

## Large models

- Above **250,000 cells**, the export averages cells in square blocks. Volume and discharge stay the same.
- Above **120 saves**, it uses evenly spaced ones.

Both limits are advanced settings. A 320 × 220 grid with 41 saves makes a file of about 1.2 MB.
