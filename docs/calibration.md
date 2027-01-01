# Sensitivity and calibration

![The Calibration tab: five runs ranked, and the best one's agreement map](images/calibration.png)

How rough is the floodplain? How much does it matter? The **Calibration** tab runs the model for a range
of values and shows you.

- **Sensitivity test**: how the flood changes with roughness, inflow or both.
- **Calibration**: the same runs, scored against a flood you have an outline for.

`lisfloodfp:sensitivity` does the same in Processing.

## Run a test

1. Set up the model on the **Model** tab.
2. On the **Calibration** tab, choose what to **vary** and the range. The plugin runs every combination.
3. To calibrate, choose the **observed extent**: a polygon layer of the largest flood seen.
4. Choose a **folder** and press **Run**.

### Roughness

- **Floodplain Manning's n** replaces the uniform value. Channel n stays the same.
- **Multiplier of all roughness** scales the Manning's n grid, the uniform value and channel n together.
  This keeps a roughness map's pattern.

Use the multiplier if your model has a Manning's n grid. The plugin refuses plain n values there, because
the grid would override them. **Log spacing** from 0.5 to 2 treats halving and doubling alike.

### Inflow

Each value sets the **combined peak** of the flow boundaries. Their places and the shapes of their
hydrographs stay the same.

## Read the results

A cell counts as **flooded** when its maximum depth reaches the *flood depth*, 0.1 m by default.

![The fraction of runs that flood each cell](images/fraction.png)

- **Fraction of runs flooded.** Near 0 or 1, the runs agree. In between, the answer depends on the values
  you chose.
- **Range of maximum depth.** How much each cell's depth changes over the runs.
- **Relative sensitivity.** The percentage change in flooded area for each 1% change in a parameter, from
  its lowest value to its highest. With two parameters, each is averaged over the other.

With an observed extent, the table **ranks** the runs by CSI, or by Cohen's kappa. The best run's depth and
agreement map load when the test ends.

**Reuse completed runs** skips runs that already finished with the same settings:

- a cancelled test carries on where it stopped;
- a new outline or flood depth rescores the runs without running the model.

## Score one result

**Performance of one result** compares any maximum depth grid with the outline. The grid can come from a
run or from the [emulator](emulator.md). `lisfloodfp:performance` does the same.

Each cell falls into one of four groups:

![Hits, false alarms, misses and correct dry cells](images/contingency.svg)

| | Observed flooded | Observed dry |
|---|---|---|
| **Modelled flooded** | A: hit | B: false alarm |
| **Modelled dry** | C: miss | D: correct dry |

### Accuracy

| Statistic | Formula | Meaning |
|---|---|---|
| **Critical success index (CSI)** | A / (A + B + C) | The usual choice. 1 is a perfect match, 0 is no overlap. It ignores D, so a large dry area does not flatter the score. |
| **Hit rate** (recall) | A / (A + C) | The share of the observed flood that the model floods. |
| **F1 score** | 2A / (2A + B + C) | Ranks runs in the same order as CSI. |
| **Overall accuracy** | (A + D) / N | Rises with the amount of dry land. |
| **Cohen's kappa** | | Agreement beyond chance. It also depends on D. |

### Precision

| Statistic | Formula | Meaning |
|---|---|---|
| **Precision** | A / (A + B) | The share of the modelled flood that was seen. |
| **False alarm ratio** | B / (A + B) | The share of the modelled flood that was not seen. |

### Bias

| Statistic | Formula | Meaning |
|---|---|---|
| **Error bias** | B / C | Above 1, the model floods too much. Below 1, too little. |
| **Modelled / observed area** | (A + B) / (A + C) | Above 1, the modelled flood is larger. |

A dash means the statistic has no value, such as error bias with no misses.

## Make the comparison fair

- **Leave out the river.** The model and the outline both flood it, which raises every score. Use
  **Evaluate within** to choose the area that counts.
- **Keep to what the image covered.** Use the same setting.
- **Mind the threshold.** An aerial photo rarely shows very shallow water. At 0.01 m, a rainfall model can
  show a thin film over most of the area. The default of 0.1 m is a fair start.
- **No-data cells do not count** when the grid sits in a deck's `results` folder.

The plugin warns you when much of the outline falls outside the cells it compares.

## On disk

| File | What it holds |
|---|---|
| `sensitivity.json` | The design, each run's status and scores, and the sensitivities |
| `results.csv` | One row for each run, with every statistic |
| `flood_frequency.tif` | Fraction of runs flooded |
| `depth_range.tif` | Range of maximum depth |
| `agreement/` | One agreement map for each scored run |
| `runs/` | One deck for each run |
