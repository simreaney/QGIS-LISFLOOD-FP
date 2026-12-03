"""
GEM-15, Google's 15 m terrain and surface elevation models: which files cover an area.

QGIS-free; standard library only. The download and mosaic are in gis/gem15.py.

GEM-15 (Batchu et al., 2026, doi:10.31223/X55N75) is a near-global elevation model at
15 m from sub-metre optical stereo imagery. It has a bare-earth terrain model (DTM),
which a flood model wants, and a surface model (DSM) with buildings and trees. It
covers 60 S to 84 N, except Russia, China, Mongolia, Greenland and Antarctica.
Heights are metres above the EGM96 geoid. Licence: CC BY 4.0, "GEM-15 (c) Google".
Google marks it experimental.

**Layout.** The files are public Cloud-Optimized GeoTIFFs on Google Cloud Storage,
readable over plain HTTPS without an account:

    gem-15/<group>/<cell>/<product>/zall/mosaic.tif

- `cell` is a 1 x 1 degree cell named by its south-west corner, `w<lon>s<lat>`, with
  `m` for minus, e.g. `wm2s52` for 2 W to 1 W, 52 N to 53 N, or `w140sm31`.
- `group` is the 10 x 10 degree block holding it, `<lat>_<lon>` with `p` or `m`,
  e.g. `p50_m10`.
- Each file is one float32 band (band 1 of the DSM is the surface; the others are
  percentiles), NaN for no data, at 15 m in the cell's own UTM zone.
- A tile is NaN outside its own cell, so an area across a cell edge needs every tile
  it touches. A cell with no data (open sea, excluded countries) has no file.

**Gaps.** Water bodies (with a 9 m buffer), snow and ice, salt pans, failed stereo
matches, and pixels more than 50 m from Copernicus GLO-30 are no data. The flood model
treats a no-data cell as a wall, so the download fills the gaps by interpolation and
says how much was filled.
"""

import math

BASE_URL = "https://storage.googleapis.com/climate-and-sustainability/gem-15"
PRODUCTS = ("dtm", "dsm")
LABELS = {"dtm": "GEM-15 terrain (DTM, bare earth)", "dsm": "GEM-15 surface (DSM)"}
NATIVE = 15.0                   # metres
ATTRIBUTION = "GEM-15 (c) Google, CC BY 4.0"
MAX_CELLS = 16                  # 1-degree tiles in one download
MAX_PIXELS = 60000000           # output cells, about 115 MB of float32
SOUTH, NORTH = -60.0, 84.0


class Gem15Error(Exception):
    pass


def _signed(n, plus=""):
    n = int(n)
    return ("m%d" % -n) if n < 0 else ("%s%d" % (plus, n))


def cell_name(lon, lat):
    """The 1-degree cell whose south-west corner is (lon, lat), e.g. 'wm2s52'."""
    return "w%ss%s" % (_signed(lon), _signed(lat))


def group_name(lon, lat):
    """The 10-degree block holding a cell, latitude first, e.g. 'p50_m10'."""
    return "%s_%s" % (_signed(math.floor(lat / 10.0) * 10, "p"),
                      _signed(math.floor(lon / 10.0) * 10, "p"))


def cells(west, south, east, north):
    """(group, cell) of every 1-degree cell a longitude/latitude box touches."""
    if not (east > west and north > south):
        raise Gem15Error("The area has no extent.")
    if north <= SOUTH or south >= NORTH:
        raise Gem15Error("GEM-15 covers 60 S to 84 N; this area is outside it.")
    out = []
    for lat in range(int(math.floor(max(south, SOUTH))), int(math.ceil(min(north, NORTH)))):
        for lon in range(int(math.floor(west)), int(math.ceil(east))):
            wrapped = ((lon + 180) % 360) - 180
            out.append((group_name(wrapped, lat), cell_name(wrapped, lat)))
    if len(out) > MAX_CELLS:
        raise Gem15Error(
            "The area touches %d one-degree GEM-15 tiles; at most %d can be downloaded "
            "at once. Choose a smaller area." % (len(out), MAX_CELLS))
    return out


def url(group, cell, product="dtm"):
    if product not in PRODUCTS:
        raise Gem15Error("Unknown GEM-15 product %r." % product)
    return "%s/%s/%s/%s/zall/mosaic.tif" % (BASE_URL, group, cell, product)


def utm_epsg(lon, lat):
    """The WGS 84 UTM zone for a point, as an EPSG code."""
    zone = int(math.floor((lon + 180.0) / 6.0)) % 60 + 1
    return (32600 if lat >= 0 else 32700) + zone


def check_size(width_m, height_m, cellsize):
    """Refuse an output grid too large to be sensible for a flood model."""
    if cellsize <= 0:
        raise Gem15Error("The cell size must be above 0 m.")
    n = (width_m / cellsize) * (height_m / cellsize)
    if n > MAX_PIXELS:
        raise Gem15Error(
            "That is %.0f million cells at %g m, more than the %d million allowed. "
            "Choose a smaller area or a larger cell size."
            % (n / 1e6, cellsize, MAX_PIXELS // 1000000))
    return int(n)
