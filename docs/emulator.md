# Emulator

![The Emulator tab, with a predicted flood map](images/emulator.png)

A model run takes minutes to hours. An **emulator** gives you the maximum depth map for a new inflow or
rainfall in about a second.

It works in three steps:

1. **Run** the model at a few inflows, rainfall rates or both.
2. **Fit** a curve to each cell's maximum depth.
3. **Predict** the map for any value in between.

## Train one

1. Set up the model on the **Model** tab. The emulator uses all of it.
2. On the **Emulator** tab, choose what to **vary**, the range and the number of runs.
3. Choose a folder and press **Train**.

What the values mean:

- An **inflow** sets the combined peak of all the flow boundaries. Their places and hydrograph shapes stay
  the same.
- A **rainfall** sets the peak of the rainfall profile. With no profile, it is a constant rate for the whole
  run.
- **Water level boundaries** do not change.
- With both, every inflow runs with every rainfall.

**Log spacing** puts more runs at low values, where the flooded area changes fastest.

**Reuse completed runs** skips runs that already finished with the same settings. A cancelled training
carries on where it stopped. If you add a value, only the new run is needed.

## Predict

Enter a value and press **Predict depth**. The map loads as a new layer.

The plugin refuses values outside the trained range, unless you tick **Allow extrapolation**.

## Choose a method

| Method | Use it when | Limits |
|---|---|---|
| **Monotone interpolation** (default) | Almost always. It passes through every run, and depth never falls as flow rises. | Does not extrapolate. Places the start of flooding only to within the gap between two runs. |
| **Rating curve**, depth = a·(x − x₀)^b | You want a smooth curve, or a map of the flow at which each cell first floods (x₀). | One variable. Misses sudden changes, such as water spilling over a levee. |
| **Gaussian process** | You want an uncertainty map. | Can ripple near the edge of the water. |
| **Polynomial** | You are comparing with an existing `floodEm.py` workflow. | One variable. A cubic can make depth fall as flow rises, and extrapolates badly. |

The model has no random noise: the same input gives the same flood. So methods that pass through the runs do
best.

### Compare them

![Methods compared by predicting held-out runs](images/emulator-table.png)

**Compare methods** hides a run, predicts it from the others, and scores the prediction. It needs no new
model runs.

- **RMSE** and **bias**, in metres, over cells wet in either map.
- **CSI** of the flooded area. 1 is a perfect match.

Hiding a run doubles the gap the method must bridge. So the true errors should be smaller than these scores.

With two variables, the tool hides a whole level of one variable at a time, to keep the grid of runs complete.

## On disk

| File | What it holds |
|---|---|
| `emulator.json` | The design, each run's status, and each method with its scores |
| `training_depth.tif` | One band for each completed run |
| `runs/` | One deck for each run |
| `fits/` | Maps of the rating curve and polynomial parameters |

Next: turn a rainfall emulator into a [forecast web page](forecast-page.md).
