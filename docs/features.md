# Flood defences, natural flood management and SuDS

Add walls, culverts, ponds, leaky dams, ground changes and land-use changes to a model from your own **vector layers**.
Their sizes come from **fields** in those layers.

Use the **Flood features** box on the **Model** tab. The `lisfloodfp:buildmodel` algorithm has the
same settings.

## What you can add

| Feature | Draw it as | Fields |
|---|---|---|
| **Wall**, bank or bund | A line | `height` |
| **Pond**, basin or wetland | A polygon | `depth`. Optional: `bund`, `water` |
| **Leaky dam** | A line across the stream | `height`. Optional: `gap`, `leak` |
| **Culvert**, outfall or flow control | A line from inlet to outlet | `width`. Optional: `height`, `sill`, `flap`, `flow` |
| **Spillway**, low section or gap | A line along the wall | `height` |
| **Ground change** | A polygon | `change` or `remove` |
| **Relief channel**, ditch or swale | A line, drawn downstream | `width`, `depth` |
| **SuDS or land use** | A polygon | `manning`, `infil`, or both |

- Heights and depths are in **metres**, measured from the **ground**.
- The ground is the model's own terrain, on the model's own cells.
- **Ground changes** and **relief channels** go in first. Every other height is measured from the
  ground they leave behind.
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

## Culverts, outfalls and flow controls

Draw each culvert from its **inlet** to its **outlet**. It must pass through a wall, a pond rim, or a
bank in the terrain.

| Field | Meaning | If empty |
|---|---|---|
| `width` | Width of the culvert, or the diameter of a pipe | Required, unless `flow` is set |
| `height` | Height of the opening | A round pipe |
| `sill` | Height of the culvert floor above the ground | 0 m |
| `flap` | `1` or `yes` for a flap valve | Water can go either way |
| `flow` | Flow in m³/s with water level with the top of the wall | Worked out from the size |

- **The floor** is measured from the higher of the ground at the two ends.
- **A flap valve** lets water go only from inlet to outlet. An arrow in the check layer shows which way.
- **A flow control**, such as a Hydro-Brake on a storage dam, needs only `flow`.
- **A bank in the terrain** is cut down to the culvert floor along your line.
- **An outfall into a 1D channel** works. The culvert must start outside the channel.

### How accurate is it?

The model has no pipes. The plugin uses a narrow **slot** that passes the right flow when the water is
level with the **top** of the wall or bank.

- **Below the top**, it passes too little. For a 1 m high culvert in a 2 m wall, it is about 30% low
  when the water just reaches the culvert's roof.
- **Above the top**, it passes too much, because a slot has no roof.
- **The wall cannot overtop** on the cell side that holds the culvert.
- **Friction and blockage** are not included.

## Spillways and gaps

Draw the line **along** the wall or pond rim, within one cell of it.

**`height`** is the height of the low section above the ground. It must be lower than the wall. Use `0`
for a gap, where water flows straight through.

## Ground changes

Use one of these fields for each polygon:

| Field | Meaning |
|---|---|
| `change` | Metres to raise (+) or lower (−) the ground |
| `remove` | `1` or `yes` to take away a bank |

- **`change`** moves the polygon's **area × `change`**. Cells that are partly covered change in
  proportion.
- **`remove`** levels the ground to match the land round the polygon. Draw it round the **whole** bank,
  to the foot of both slopes.

To **set back** a bank, remove the old one and draw a wall on the new line.

## Relief channels

Draw the line **downstream**. The bed is `depth` below the ground, and it never rises on the way.

A channel **narrower than a cell** is made shallower, so that it carries the right flow when full. It then
holds too much water. The plugin warns you, and smaller cells fix it.

## SuDS and land use

| Field | Meaning |
|---|---|
| `manning` | Manning's n inside the polygon |
| `infil` | Infiltration inside the polygon, in mm/hr |

Some examples:

- **Permeable paving, rain gardens and infiltration basins**: set `infil`.
- **Woodland, hedges and buffer strips**: set `manning`, and `infil` if you know it.
- **A swale**: draw a relief channel, and an area over it.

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

**Auto outflow** stays in the same place in both runs, even if a feature lowers the ground at the edge of
the model. If a relief channel should drain out of the model, add an **edge boundary** where it
leaves. The plugin warns you when this matters.

You get:

- a **map** of the change in maximum depth. Blue is shallower and red is deeper;
- a **table** of peak outflow, time of peak, most water held and flooded area;
- the peak depth and level at each **stage output point**. Set these in
  `lisfloodfp:comparefeatures`.

Cells with reshaped ground are blank on the map, and are left out of the flooded area. This covers
ponds, ground changes, relief channels and culverts through banks.

**Peak outflow** counts water leaving through open boundaries. With no open boundary it is zero.

Everything is saved in the `comparison` folder of your deck folder.

## Which solvers work

| Solver | Walls, rims, leaky dams, culverts and spillways |
|---|---|
| Acceleration, adaptive and fixed storage cell | Yes |
| Diffusive | Refused. Not shown to work. |
| Roe | Refused. Water levels beside them come out wrong. |
| FV1 | Refused. The solver ignores them. |

**Ground changes** and **relief channels** work with every solver.

## What you cannot model

- **Gates, pumps, wall breaches and demountable barriers.** Structures cannot change during a run.
- **Sewers, underground tanks and green roofs.** LISFLOOD-FP has no pipe network.
- **Two structures on one cell side.** The plugin keeps the first of these: culvert, leaky dam,
  spillway, higher wall.

## For hand-written weir files

The LISFLOOD-FP 8.2 manual gives the weir directions the **wrong way round**. Test runs showed that:

| Letter | Cell side it blocks |
|---|---|
| `W` | East |
| `E` | West |
| `N` | South |
| `S` | North |

With an `F` added, such as `EF`, water passes only in the direction of the letter. `EF` lets water go
east.

The plugin writes the tested directions.
