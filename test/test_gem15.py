"""Headless tests for finding GEM-15 tiles. Standard library only."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import gem15 as G


def check(condition, message="check failed"):
    if not condition:
        raise AssertionError(message)


def test_names_match_the_bucket():
    # names seen in the bucket's listings
    check(G.cell_name(-2, 52) == "wm2s52" and G.group_name(-2, 52) == "p50_m10")
    check(G.cell_name(-10, 51) == "wm10s51" and G.group_name(-10, 51) == "p50_m10")
    check(G.cell_name(140, -31) == "w140sm31" and G.group_name(140, -31) == "m40_p140")
    check(G.cell_name(0, 45) == "w0s45" and G.group_name(0, 45) == "p40_p0")
    check(G.url("p50_m10", "wm2s52") ==
          "https://storage.googleapis.com/climate-and-sustainability/gem-15/"
          "p50_m10/wm2s52/dtm/zall/mosaic.tif")
    check(G.url("p50_m10", "wm2s52", "dsm").endswith("/wm2s52/dsm/zall/mosaic.tif"))


def test_cells_cover_the_box():
    check(G.cells(-1.99, 52.6, -1.98, 52.61) == [("p50_m10", "wm2s52")])
    # across 2 W and 53 N: four tiles
    got = G.cells(-2.05, 52.95, -1.95, 53.05)
    check(sorted(c for _, c in got) == ["wm2s52", "wm2s53", "wm3s52", "wm3s53"], got)
    check(G.cells(9.5, -0.5, 10.5, 0.5)[0] == ("m10_p0", "w9sm1"), G.cells(9.5, -0.5, 10.5, 0.5))
    for bad in ((0, 0, 0, 1), (0, -80, 1, -70), (0, 0, 10, 10)):
        try:
            G.cells(*bad)
            raise AssertionError("%r must be refused" % (bad,))
        except G.Gem15Error:
            pass


def test_utm_and_size():
    check(G.utm_epsg(-1.99, 52.6) == 32630)
    check(G.utm_epsg(151.2, -33.9) == 32756)
    check(G.check_size(3000, 3000, 15) == 40000)
    try:
        G.check_size(200000, 200000, 15)
        raise AssertionError("a huge grid must be refused")
    except G.Gem15Error:
        pass
