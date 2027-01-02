# Limits and references

## What the plugin does not support

- **GPU solvers.** `cuda`, `fv2`, `acc_nugrid`, `mwdg2` and `hwfv1` need a CUDA build, which macOS cannot make.
  If your executable reports *CUDA supported*, the plugin stops blocking them. `mwdg2` and `hwfv1` also need a
  kind of `.par` file that the plugin does not write. Write that by hand, and run it with `lisfloodfp:runmodel`.
- **The `dg2` solver.** It needs the terrain prepared by `generateDG2DEM` and `generateDG2start`.
- **Sub-grid channels.** They have no boxes of their own. Use the additional keywords in
  `lisfloodfp:buildmodel`. Weirs and bridges **in** sub-grid channels go wrong in LISFLOOD-FP 8.2.
- **Gates, pumps, breaches and sewers.** See [Flood features](features.md#what-you-cannot-model).
- **Rain that varies across the model.** See [Rainfall](rainfall.md#what-the-numbers-mean).

## Found a problem?

Please [open an issue](https://github.com/simreaney/QGIS-LISFLOOD-FP/issues). Include the messages from the Run
tab and the deck's `.par` file.

## Licences

The plugin does not include LISFLOOD-FP, as source or as a program. The copy on Zenodo is under the GNU General
Public License v2.0 only.

## References

- LISFLOOD-FP developers (2024). *LISFLOOD-FP v8.2 hydrodynamic model* (Version 8.2) [Computer software]. Zenodo.
  <https://doi.org/10.5281/zenodo.13121102>
- Bates, P. D., & de Roo, A. P. J. (2000). A simple raster-based model for flood inundation simulation. *Journal
  of Hydrology*, 236(1-2), 54-77.
- Wing, O. E. J., Bates, P. D., Sampson, C. C., Smith, A. M., Johnson, K. A., & Erickson, T. A. (2017).
  Validation of a 30 m resolution flood hazard model of the conterminous United States. *Water Resources
  Research*, 53(9), 7968-7986.
- Batchu et al. (2026), on GEM-15. [doi:10.31223/X55N75](https://doi.org/10.31223/X55N75)
