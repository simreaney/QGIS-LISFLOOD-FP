"""The Instagram Reel: the whole plugin in about a minute and a half, 9:16 only.

    ./run_qgis.sh make_reel.py              # out/vertical/lisflood-fp-reel.mp4
    ./run_qgis.sh make_reel.py 1 40 72      # just stills at these times, in build/stills/

It works from drive_reel.py's capture of QGIS and pages.js's of the two web pages. Its
opening slide is the cover: out/thumbnails/lisflood-fp-reel-instagram.jpg.
"""
import csv
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from qgis.core import QgsApplication, QgsRectangle  # noqa: E402

app = QgsApplication([], True)

import film as F  # noqa: E402
import cover as C  # noqa: E402
import style  # noqa: E402
from film import MUTED, VERTICAL, Clock, Cover, Film, Track, centre, cut, mmss, union, walk  # noqa: E402

CAPTURE = os.environ.get("FILM_CAPTURE", os.path.join(HERE, "build", "capture-reel"))
OUT = os.path.join(HERE, "out")
SLUG = "lisflood-fp-reel"

with open(os.path.join(CAPTURE, "capture.json")) as handle:
    data = json.load(handle)
F.SCALE = data["scale"]
R, RUN, INFO = data["rects"], data["runs"]["model"], data["runs"]["info"]
TIMELINE = data["runs"]["timeline"]
STATES = {state["name"]: state for state in data["states"]}
with open(os.path.join(CAPTURE, "calibration.csv")) as handle:
    SCORES = list(csv.DictReader(handle))
TERRAIN = "Environment Agency LiDAR" if INFO["lidar"] else "GEM-15 terrain"
CREDIT = ("Terrain: Environment Agency LIDAR Composite DTM, © Environment Agency copyright and/or database "
          "right, Open Government Licence v3.0." if INFO["lidar"] else "Terrain: GEM-15 © Google, CC BY 4.0.")


def png(name):
    return os.path.join(CAPTURE, f"{name}.png")


def panel(y):
    """The panel's full width, with *y* a little above the middle."""
    x, _, w, _ = R["panel"]
    return (x + w / 2, y + 130, w + 12)


def on_map(rect, width=560, dx=0.0, dy=40):
    cx, cy = centre(rect)
    return (cx + dx * rect[2], cy + dy, width)


film = Film(
    "LISFLOOD-FP FOR QGIS", "From terrain to flood forecast",
    "Flood modelling, start to finish, in QGIS.",
    end_lines=[("github.com/simreaney/QGIS-LISFLOOD-FP", F.ACCENT, 40),
               ("Free and open source. The plugin builds LISFLOOD-FP from your own copy of its source "
                "(Zenodo, GPL-2.0).", MUTED, 30),
               ("A demonstration, not a flood map: the flood and the observed outline are made up. " + CREDIT,
                MUTED, 26)])
film.capture = CAPTURE
film.title_window = (-1.0, -1.0)

# ── The cover ──────────────────────────────────────────────────────────────
COVER_END = 3.0
pictures = C.pictures(os.path.join(style.CARLISLE, "dem.tif"), os.path.join(CAPTURE, "res.max"), CAPTURE,
                      boxes={"vertical": (0.0, 0.0, 1.0, 0.56)}, area=QgsRectangle(338740, 555540, 340680, 557480),
                      fill=True, water_cell=5, z_factor=2.0)
film.cover(0.0, COVER_END, Cover("LISFLOOD-FP FOR QGIS", "Terrain\nto flood\nforecast",
                                 "Flood modelling, start to finish, in QGIS",
                                 "Carlisle  ·  River Eden  ·  a made-up flood", pictures, {"vertical": 124}))

film.cursor = Track((R["city"][0] + 300, R["city"][1] + 300), arc=0.08)
clock = Clock(COVER_END - 0.4)


def caption(start, text):
    film.caption(start + 0.1, clock.t - 0.1, text)


def note(title, text, wait, rect=None, lead=0.4):
    film.note(clock.t + lead, clock.t + wait - 0.1, title, text, rect)
    clock.wait(wait)


# ── Terrain ────────────────────────────────────────────────────────────────
start = clock.t
city, whole = R["city"], R["dem_map"]
film.state(0, png("00_project"))
wide = min(620, whole[3] / 1.49)  # the terrain fills the window from top to bottom
film.camera("vertical", start=(whole[0] + whole[2] * 0.72, centre(whole)[1], wide),
            moves=[(start, start + 4.6, (whole[0] + whole[2] * 0.33, centre(whole)[1], wide))])
note("1. Terrain", f"Carlisle and the River Eden, from {TERRAIN}.", 4.6, lead=0.8)
film.state(clock.t, png("05_panel"), crossfade=0.3)
cut(film, clock.t - 0.1, None, panel(R["gem15"][1] + 80), 0.6)
clock.wait(0.5)
walk(film, clock, [(R["gem15"], "No terrain to hand?", "Download Google's 15 m terrain, for almost anywhere.")], per=3.2)
caption(start, "Start with terrain")

# ── The model ──────────────────────────────────────────────────────────────
start = clock.t
film.state(start, png("08_edges"), crossfade=0.3)
cut(film, start - 0.1, None, panel(R["edges"][1] + 40), 0.6)
clock.wait(0.4)
walk(film, clock, [(R["edges"], "2. Water in, water out",
                    "The river comes in at the east and leaves at the west. You enter m³/s.")], per=3.6)
caption(start, "Add the river")
start = clock.t
film.state(start, png("09_rain"), crossfade=0.3)
cut(film, start - 0.1, None, panel(R["rain_source"][1] + 30), 0.6)
clock.wait(0.4)
x, y, w, h = R["rain_source"]
walk(film, clock, [
    ((x, y, w, h * 3.2), "New: rain from ERA5-Land", "Hourly, 9 km, back to 1950. It needs a free Copernicus key.",
     "09_rain_open", True),
    (union(R["rain_source"], R["rain_start"]), "ERA5 needs no key", "25 km, back to 1940. Pick a start and a length.", "09_rain_era5", False),
], per=3.2)
caption(start, "Or download a past storm")

# ── The run ────────────────────────────────────────────────────────────────
start = clock.t
film.state(start, png("13_deck"), crossfade=0.3)
cut(film, start - 0.1, None, panel(R["run_button"][1] - 120), 0.6)
clock.wait(0.3)
walk(film, clock, [(R["run_button"], "3. Build and run", "The plugin writes the model files and starts LISFLOOD-FP.",
                    None, True)], per=2.2)
cut(film, clock.t - 0.2, None, panel(R["live"][1] + 190), 0.5)
t0, length = clock.t, 4.4
for i, (_, _, name) in enumerate(RUN["frames"]):
    film.state(t0 + i * length / len(RUN["frames"]), png(name), crossfade=0)
film.badge(t0 + 0.5, t0 + length, mmss(RUN["elapsed"]))
film.move_cursor(t0, t0 + 0.6, (R["live"][0] + 380, R["live"][1] + 150))
clock.wait(length)
minutes = round(RUN["elapsed"] / 60)
took = f"about {minutes} minutes" if minutes > 1 else "about a minute"
caption(start, f"{INFO['hours']} hours of flood in {took}")

# ── Through time ───────────────────────────────────────────────────────────
start = clock.t
wide = R["canvas_wide"]
width = min(600, wide[3] / 1.49)
step = 6.0 / len(TIMELINE)
ticks = []
for i, name in enumerate(TIMELINE):
    film.state(start + i * step, png(name), crossfade=0.25 if i == 0 else 0)
    minutes = STATES[name]["minutes"]
    ticks.append((start + i * step, f"{int(minutes // 60)} h {int(minutes % 60):02d}"))
film.ticker(start + 0.2, start + 6.6, "MODEL TIME", ticks)
cut(film, start - 0.05, None, (wide[0] + wide[2] * 0.72, centre(wide)[1], width), 0.1)
cut(film, start + 0.8, None, (wide[0] + wide[2] * 0.27, centre(wide)[1], width), 5.0)
clock.wait(6.7)
caption(start, "Play the flood on your map")

# ── The flow animation, frame by frame ─────────────────────────────────────
start = clock.t
film.state(start, png("25_flow_before"), crossfade=0.3)
cut(film, start - 0.05, None, panel(R["flow_button"][1] - 110), 0.1)
clock.wait(0.3)
walk(film, clock, [(R["flow_button"], "New: flow animation", "One click makes a 3D web page of the run.",
                    "26_flow_done", True)], per=2.2, gap=0)
frames = sorted(glob.glob(os.path.join(CAPTURE, "flow", "flow_*.jpg")))
t0 = clock.t
for i, path in enumerate(frames):
    film.state(t0 + i / F.FPS, png("26_flow_done"), 0.3 if i == 0 else 0, {"vertical": path})
clock.wait(len(frames) / F.FPS)
caption(start, "Watch the water move in 3D")

# ── Calibration ────────────────────────────────────────────────────────────
start = clock.t
film.state(start, png("30_cal"), crossfade=0.3)
cut(film, start - 0.05, None, panel(R["cal_roughness"][1] + 60), 0.1)
clock.wait(0.3)
walk(film, clock, [(union(R["cal_roughness"], R["cal_observed"]), "New: calibration",
                    "Try a range of roughness against an observed flood outline.")], per=3.0)
film.state(clock.t, png("32_cal_done"), crossfade=0.3)
cut(film, clock.t - 0.2, None, panel(R["cal_table"][1] + 30), 0.5)
best = SCORES[0]
walk(film, clock, [(R["cal_table"], "Every run, ranked", "Overlap, hit rate, precision and bias.")], per=3.0)
cut(film, clock.t - 0.1, None, on_map(R["city_panel"], 600), 0.7)
clock.wait(0.5)
note("Where it agrees", "Hits, false alarms and misses, cell by cell. This outline is made up.", 3.4)
caption(start, "Check it against an observed flood")

# ── The emulator ───────────────────────────────────────────────────────────
start = clock.t
film.state(start, png("40_emu"), crossfade=0.3)
cut(film, start - 0.05, None, panel(R["emu_rain"][1] + 60), 0.5)
clock.wait(0.4)
walk(film, clock, [(R["emu_rain"], "New: the emulator", "Learns from five storms: 0 to 40 mm of rain an hour.")], per=3.0)
film.state(clock.t, png("43_predict_12"), crossfade=0.3)
cut(film, clock.t - 0.2, None, panel(R["emu_value"][1] + 60), 0.5)
walk(film, clock, [(R["emu_predict"], "Then pick any rainfall", "The flood map takes about a second.")], per=2.4)
cut(film, clock.t - 0.1, None, on_map(R["city_panel"], 560), 0.6)
t0 = clock.t
film.ticker(t0 + 0.2, t0 + 4.4, "RAIN FOR THREE HOURS", [(t0, "12 mm/hr"), (t0 + 1.6, "25 mm/hr"), (t0 + 3.0, "35 mm/hr")])
film.state(t0 + 1.6, png("43_predict_25"), crossfade=0.3)
film.state(t0 + 3.0, png("43_predict_35"), crossfade=0.3)
clock.wait(4.5)
caption(start, "Predict the next flood")

# ── The forecast page ──────────────────────────────────────────────────────
start = clock.t
film.state(start, png("45_page"), crossfade=0.3)
cut(film, start - 0.05, None, panel(R["page_button"][1] - 110), 0.1)
clock.wait(0.3)
walk(film, clock, [(R["page_button"], "New: forecast web page", "Put the emulator online. No server needed.",
                    "46_page_done", True)], per=2.4, gap=0)
pages = ["page_1_map", "page_2_chart"] + [f"page_3_explore_{r}" for r in (5, 12, 20, 30)]
holds = [3.0, 2.6, 1.2, 1.2, 1.2, 2.0]
for name, hold in zip(pages, holds):
    film.state(clock.t, png("46_page_done"), 0.3, {"vertical": png(name)})
    clock.wait(hold)
caption(start, "Live forecasts, mapped")

film.cursor_window = (COVER_END, clock.t)
film.finish(clock.t, card=5.0)

if __name__ == "__main__":
    times = [float(t) for t in sys.argv[1:]]
    if times:
        folder = os.path.join(HERE, "build", "stills")
        os.makedirs(folder, exist_ok=True)
        for t in times:
            film.frame(t, VERTICAL).save(os.path.join(folder, f"reel_{t:05.1f}.png"))
    else:
        for folder in ("thumbnails", "vertical"):
            os.makedirs(os.path.join(OUT, folder), exist_ok=True)
        film.still(1.0, VERTICAL, os.path.join(OUT, "thumbnails", f"{SLUG}-instagram.jpg"), width=1080, quality=92)
        film.render(os.path.join(OUT, "vertical", f"{SLUG}.mp4"), VERTICAL)
    print(f"duration {film.duration:.1f} s")
