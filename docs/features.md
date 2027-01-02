# Flood defences, natural flood management and SuDS

Add walls, ponds, leaky dams and land-use changes to a model from your own **vector layers**.
Their sizes come from **fields** in those layers.

Use the **Flood features** box on the **Model** tab. The `lisfloodfp:buildmodel` algorithm has the
same settings.

## What you can add

| Feature | Draw it as | Fields |
|---|---|---|
| **Wall**, bank or bund | A line | `height` |
| **Pond**, basin or wetland | A polygon | `depth`. Optional: `bund`, `water` |
| **Leaky dam** | A line across the stream | `height`. Optional: `gap`, `leak` |
| **SuDS or land use** | A polygon | `manning`, `infil`, or both |

- Heights and depths are in **metres**, measured from the **ground**.
- The ground is the model's own terrain, on the model's own cells.
- You can use other field names. Choose them in the panel.

## Walls

**`height`** is the height above the ground beside the wall. Where the two sides differ, the plugin
measures from the higher one.

A wall blocks the **sides of cells**, and takes up no space. Water passes only when it rises above
the crest. The flow over the top follows the weir equation.

Diagonal walls leave no gaps. The blocked cell sides form a staircase along your line.

## Ponds

| Field | Meaning |
|---|---|
| `depth` | Depth below the ground |
| `bund` | Height of a raised rim round the pond |
| `water` | Depth of water at the start of the run |

- The bed is **level**. It lies `depth` below the lowest ground in the polygon.
- The pond holds its **area × `depth`**, even on a slope or when it is smaller than a cell.
- The bund is also level. Uphill sides stay open where the ground is already higher, so runoff can
  get in.
- For a bund with no digging, leave `depth` empty.

A pond that starts full cannot store much of the flood. Leave `water` empty for a dry basin.

## Leaky dams

Draw each dam **across** the stream, from bank to bank.

| Field | Meaning | If empty |
|---|---|---|
| `height` | Height of the dam above the stream bed | Required |
| `gap` | Gap between the bed and the bottom of the dam | 0 m |
| `leak` | Share of the dam that is open, in percent | 10% |

The **10%** is a starting assumption, not a measured value. Use your own figure if you have one.

LISFLOOD-FP allows one structure on each cell side. So the plugin splits the dam:

- A narrow **slot** at the stream bed stands for the gap and the leaks.
- The **crest** goes on the other cell sides that the dam crosses.

### How accurate is it?

The slot is sized to pass the right flow when the water is level with the **top** of the dam.

- **Below the top**, a dam with a `gap` passes too little. For a 1 m dam with a 0.1 m gap, it is
  35% low when half full.
- **Above the top**, the flow is close while the dam is only just overtopped.
- **A dam on a single cell side** has no crest. It passes too little once overtopped. The plugin
  warns you.

Cells half the width of the stream, or smaller, work best. The stream must be in the **terrain**. A dam
cannot stand on a 1D channel, and the plugin stops if one does.

## SuDS and land use

| Field | Meaning |
|---|---|
| `manning` | Manning's n inside the polygon |
| `infil` | Infiltration inside the polygon, in mm/hr |

Some examples:

- **Permeable paving, rain gardens and infiltration basins**: set `infil`.
- **Woodland, hedges and buffer strips**: set `manning`, and `infil` if you know it.
- **A wide swale**: draw a shallow pond, and an area with the same outline.

An empty field leaves the model's own value in place. A cell that is only partly covered gets a
blend of the two.

`infil` has three limits:

- It needs the **Acceleration** solver.
- It cannot be used with a **channel network**. LISFLOOD-FP would drop the channel without a message.
- The rate is **constant**. The ground never fills up, so long storms lose too much water.

## Check what was blocked

1. Press **Build deck**.
2. Press **Show blocked cell sides** in the Flood features box.
3. Compare the coloured lines with the features you drew.

Each line carries its crest level and width. The file is `structures.geojson` in the deck folder.

## Compare with and without

Press **Compare with and without**. The plugin runs the model **twice**, and changes nothing else
between the two runs.

You get:

- a **map** of the change in maximum depth. Blue is shallower and red is deeper;
- a **table** of peak outflow, time of peak, most water held and flooded area;
- the peak depth and level at each **stage output point**. Set these in
  `lisfloodfp:comparefeatures`.

Cells dug out for a pond are blank on the map. A pond is meant to hold deep water.

**Peak outflow** counts water leaving through open boundaries. With no open boundary it is zero.

Everything is saved in the `comparison` folder of your deck folder.

## Which solvers work

| Solver | Walls, pond rims and leaky dams |
|---|---|
| Acceleration, adaptive and fixed storage cell | Yes |
| Diffusive | Refused. Not shown to work. |
| Roe | Refused. Water levels beside them come out wrong. |
| FV1 | Refused. The solver ignores them. |

## What you cannot model

- **Gates, pumps, wall breaches and demountable barriers.** Structures cannot change during a run.
- **Sewers, underground tanks and green roofs.** LISFLOOD-FP has no pipe network.
- **Two structures on one cell side.** The higher wall is kept. A leaky dam replaces a wall.

## For hand-written weir files

The LISFLOOD-FP 8.2 manual gives the weir directions the **wrong way round**. Test runs showed that:

| Letter | Cell side it blocks |
|---|---|
| `W` | East |
| `E` | West |
| `N` | South |
| `S` | North |

The plugin writes the tested directions.
