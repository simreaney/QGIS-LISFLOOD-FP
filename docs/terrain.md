# Terrain

![GEM-15 terrain, downloaded for the map view](images/terrain.png)

The **DEM** sets the model's grid, its extent and its CRS. Use the best terrain you can get.
Lidar shows banks and channels that satellite terrain smooths away.

The DEM needs:

- a **projected CRS in metres**;
- **bare ground**, without buildings or trees;
- its **outlet on an edge**, because water can leave only across the edges.

The model treats **no-data cells as walls**.

## Your own DEM

Choose any raster layer on the Model tab.

- **Extent** limits the model to part of the DEM.
- **Cell size** resamples it. 0 keeps the DEM's own.

The plugin warps every other grid (roughness, initial depth, infiltration) onto the DEM's
grid. LISFLOOD-FP itself does not check that they match.

For England, the Environment Agency's
[LIDAR Composite DTM](https://environment.data.gov.uk/survey) is free at 1 m and 2 m, under
the Open Government Licence.

## Download GEM-15

**Download GEM-15 terrain** on the Model tab fetches
[GEM-15](https://developers.google.com/earth-engine/datasets/catalog/projects_climate-and-sustainability_assets_gem-15_v1),
Google's near-global 15 m elevation model. Google made it from sub-metre stereo satellite
images. You can also run `lisfloodfp:downloadgem15`.

The panel uses the **extent** if you set one, and otherwise the **map view**. The result
becomes the DEM.

- **No account or key.** The tiles sit in a public Google Cloud bucket.
- **Only the part you need.** A few square kilometres take seconds.
- **Terrain or surface.** The default is the bare-earth model (DTM). The surface model (DSM)
  keeps buildings and trees.
- **Joined and reprojected.** An area across several tiles gets all of them. The output uses the
  area's CRS, or its UTM zone if that CRS is not in metres.
- **Gaps filled.** See below.

### Gaps

GEM-15 has no data over water, snow and ice, or where the stereo matching failed. A gap left
alone would be a wall in the model. So the plugin fills gaps by interpolation.

- An optional **gaps layer** shows which cells were filled.
- A filled river has **no channel**. Add one with the [channel network](model-setup.md#channel-network).
- Large filled gaps are smooth guesses. The tool warns you when it fills more than a fifth of the
  area.

### Before you rely on it

- Google marks GEM-15 *experimental*.
- Heights are metres above the **EGM96 geoid**. That can differ from your national datum. Google
  reports regional offsets of several metres against lidar. Check local levels before you set a
  fixed water level.
- The terrain is weaker under dense forest.
- It covers 60°S to 84°N, except Russia, China, Mongolia, Greenland and Antarctica.

GEM-15 © Google, CC BY 4.0. Batchu et al. (2026), [doi:10.31223/X55N75](https://doi.org/10.31223/X55N75).
