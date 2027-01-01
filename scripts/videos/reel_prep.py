"""The Reel's data: Carlisle's terrain, the Eden's way in and out, a made-up flood, an outline.

    ./run_qgis.sh reel_prep.py [terrain files...]

The terrain (LISFLOOD_CARLISLE_DEM, one path or several separated by commas) is the
Environment Agency's LIDAR Composite DTM at 2 m, Open Government Licence v3.0, on the
British National Grid. Tiles are joined, and trimmed to EXTENT. Any other terrain model
on the British National Grid works too: GEM-15, say, from the plugin's own download.

The Eden comes in across the eastern edge and leaves across the western one. The Caldew
and the Petteril, which join it in the city, are left out. The hydrograph is made
up: its shape and its peak belong to no real flood.
Writes build/carlisle/dem.tif, hydrograph.csv and info.json.
"""
import csv
import json
import os
import sys

import numpy as np
from osgeo import gdal

gdal.UseExceptions()
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "build", "carlisle")
EXTENT = (336500, 554200, 346000, 559700)  # west, south, east, north
INFLOW = (557900, 558150)   # northings on the eastern edge: the Eden's channel
OUTFLOW = (558000, 559100)  # and on the western: the floodplain from bank to bank
PEAK = 900.0  # m3/s
SHAPE = [(0, .3), (1, .35), (2.5, .7), (4, 1), (7, .9), (11, .5), (15, .25), (18, .15)]  # h, of peak
SOURCES = sys.argv[1:] or [p for p in os.environ.get("LISFLOOD_CARLISLE_DEM", "").split(",") if p]
if not SOURCES:
    sys.exit("Set LISFLOOD_CARLISLE_DEM to the terrain file or files for Carlisle.")


os.makedirs(OUT, exist_ok=True)
path = os.path.join(OUT, "dem.tif")
west, south, east, north = EXTENT
cell = round(gdal.Open(SOURCES[0]).GetGeoTransform()[1], 2)
gdal.Warp(path, SOURCES, outputBounds=EXTENT, xRes=cell, yRes=cell, dstSRS="EPSG:27700", dstNodata=-9999,
          resampleAlg="bilinear", creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "PREDICTOR=3"])
dem = gdal.Open(path, gdal.GA_Update)
dem.BuildOverviews("AVERAGE", [2, 4, 8, 16])
z = dem.ReadAsArray().astype(float)
z[z < -100] = np.nan
dem = None

info = {"sources": [os.path.basename(p) for p in SOURCES], "cell": cell, "extent": EXTENT,
        "peak": PEAK, "nodata": float(np.isnan(z).mean()),
        "elevation": [float(np.nanmin(z)), float(np.nanmax(z))],
        "inflow": INFLOW, "outflow": OUTFLOW}
with open(os.path.join(OUT, "hydrograph.csv"), "w", newline="") as handle:
    rows = csv.writer(handle)
    rows.writerow(["name", "time", "value"])
    rows.writerows(["eden", hour * 3600, part * PEAK] for hour, part in SHAPE)
with open(os.path.join(OUT, "info.json"), "w") as handle:
    json.dump(info, handle, indent=1)
print(json.dumps(info, indent=1))
