# Model set-up

![What goes into a model](images/inputs.svg)

Everything on this page lives on the **Model** tab. The `lisfloodfp:buildmodel` algorithm
offers the same settings and a few more.

## Roughness

- **Manning's n** is one value for the whole floodplain. The default is 0.06.
- **Manning's n grid** gives each cell its own value. The uniform value fills its gaps.

**Initial depth** is an optional grid of water already on the ground when the run starts.

## Boundaries

LISFLOOD-FP closes every edge unless you open it. Each boundary has a type:

| Type | What it does | Value |
|---|---|---|
| `FREE` | Lets water leave | None |
| `QFIX` | Steady flow in | m³/s |
| `QVAR` | Flow that varies with time | The name of a series, in m³/s |
| `HFIX` | Fixed water level | Metres, in the DEM's datum |
| `HVAR` | Water level that varies with time | The name of a series, in metres |

You can place a boundary in three ways:

- **Point boundaries**: a point layer with `bctype`, `value` and `series` fields.
- **Edge boundaries**: rows in the table, each covering part of the N, S, E or W edge.
- **Auto outflow**: one tick adds a `FREE` boundary at the lowest cell on the DEM's edge.
  *Width* lets it spread over more cells.

Auto outflow looks at the **edge** of the DEM. It does not look for the lowest cell inside it.

It uses the ground **before** any [flood features](features.md) change it.

The **time series table** has `name`, `time` and `value` columns. In the panel, times are in
seconds.

### You enter m³/s

LISFLOOD-FP wants boundary flow per metre of cell width. The plugin converts it for you, and
counts how many cells each boundary spans.

Two boundaries of different widths cannot share one series. The plugin stops and says so, because
no single conversion would be right for both.

## Channel network

Add a **line layer** to give the model 1D channels. Each line becomes one segment.

| Field | Meaning |
|---|---|
| `width` | Channel width, in metres |
| `manning` | Manning's n of the channel |
| `bed_up`, `bed_dn` | Bed elevation at the upstream and downstream ends |
| `bc_up`, `bc_up_value` | Boundary at the upstream end |
| `bc_dn`, `bc_dn_value` | Boundary at the downstream end |

You can choose other field names. The model interpolates between the two ends, so `bed_up` and
`bed_dn` give an even slope. Draw lines **downstream**.

**Junctions** are found for you. A segment that ends within one cell of another is snapped to it.
The plugin then writes both halves of the junction. If you write a `.river` file by hand and the two
halves differ, the model drops the tributary's flow without a message.

Channel flow is in **m³/s** and the plugin passes it on unchanged. A channel and a boundary cannot
share one time series, because they need different units.

## Walls, ponds, culverts, ground changes and SuDS

See [Flood features](features.md).

## Rainfall

See [Rainfall](rainfall.md).

## Infiltration

**Infiltration** is a steady loss in mm/hr. It takes water from wet floodplain cells. It does not
apply in 1D channel cells. The ground never fills up.

Each solver accepts one form, or neither:

| Solver | Uniform rate | Grid |
|---|---|---|
| Acceleration, storage cell, diffusive, Roe | Yes | No |
| Sub-grid model | No | Yes |
| FV1, DG2 | No | No |

LISFLOOD-FP ignores a form it cannot use, and gives no warning. The plugin refuses to build that
model.

To give some places their own rate, use [areas](features.md#suds-and-land-use). The plugin then
writes the grid and switches the sub-grid model on for you. In tests with no channels, the sub-grid
model gave the same flows as Acceleration.

The panel offers the uniform rate. The grid is an advanced setting of `lisfloodfp:buildmodel`. It
needs the sub-grid model, which you set up through the additional keywords. Cells with no data in
the grid take the uniform rate.

## Solver

**Acceleration** (local inertial) is the default and suits most floods. The others are:

- adaptive storage cell, the model's own default;
- storage cell with a fixed timestep;
- diffusive;
- Roe shallow water;
- FV1 shallow water.

## Scaling a scenario

`lisfloodfp:buildmodel` has three advanced settings that change a scenario and leave your layers
alone:

- **Combined peak inflow** multiplies every flow boundary by one factor, so that their peaks add up
  to your value.
- **Peak rainfall** scales the rainfall profile to your peak. With no profile, it is a constant rate.
- **Multiply all roughness** scales the grid, the uniform value and channel n together.

The [emulator](emulator.md) and [calibration](calibration.md) tools use the same scaling.

## Other keywords

**Additional .par keywords** takes any LISFLOOD-FP keyword, one on each line. The plugin refuses two:

- `log` sends the model's messages to a file, which hides progress and errors.
- `gzip` runs an unsafe shell command.
