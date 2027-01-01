# Running and results

![A finished run, with the results loaded](images/run-done.png)

## The Run tab

**Build and run** writes the model files, starts LISFLOOD-FP and switches to the Run tab.
**Build deck** writes the files and stops there.

While the model runs, you see:

- **progress**, in model time;
- the **wetted area** and the **volume** of water;
- the **flow in and out**, in m³/s;
- the **smallest timestep**. A tiny one means a slow run;
- the model's own messages.

**Cancel** stops the run. **Load results** loads the layers again.

## The layers

| Layer | File | Meaning |
|---|---|---|
| Water depth | `.wd` | Every saved depth grid, as one layer with a band for each time |
| Maximum depth | `.max` | The deepest water in each cell |
| Water surface | `.elev` | Ground plus depth, in the DEM's datum |
| Velocity | `.Vx`, `.Vy` | Speed across the cell faces, m/s |
| Discharge | `.Qx`, `.Qy` | Flow across the cell faces, m³/s |
| Time grids | `.inittm`, `.maxtm`, `.totaltm` | When water arrived, when it was deepest, and how long it stayed |

Open QGIS's **Temporal Controller** to play the water depth through time.

![The flood through time](images/through-time.webp)

**Dry land is transparent.** The model writes it as `0.000`, which would otherwise draw the whole
area in blue.

**Flow and velocity grids sit between cells.** `.Qx` and `.Vx` have one more column than the depth
grid, and start half a cell to the west. The files are right as they are. Do not combine them with
depth in the raster calculator.

## On disk

The **deck folder** holds everything the model read and wrote:

```
carlisle/
├── model.par        the control file
├── dem.asc          terrain
├── bc.bci           boundaries
├── bc.bdy           time series
└── results/
    ├── res.mass     water balance
    ├── res.max      maximum depth
    └── res-0001.wd  one depth grid for each save
```

You can run the deck again without the plugin: start LISFLOOD-FP from inside the folder.

Three details, if you write decks by hand:

- **Filenames are relative.** LISFLOOD-FP cuts a path short at its first space. The plugin runs the model
  from inside the deck, so your folder can have spaces in its name.
- **The results folder already exists.** The model's own way of making it fails on spaces.
- **Progress comes from the mass balance file.** The model holds back its printed progress, so that
  arrives late and in lumps.
