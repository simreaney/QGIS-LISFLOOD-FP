"""Cut the docs' pictures from the Reel's capture: docs/images/*.png and *.webp.

    scripts/videos/run_qgis.sh ../docs/pictures.py [capture folder]

Run drive_reel.py and pages.js (flow, page and docs) first: see scripts/videos/README.md.
Needs Pillow in QGIS's Python.
"""
import json
import os
import sys

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
CAPTURE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "videos", "build", "capture-reel")
OUT = os.path.join(HERE, "..", "..", "docs", "images")
with open(os.path.join(CAPTURE, "capture.json")) as handle:
    data = json.load(handle)
K, R = data["scale"], data["rects"]
WINDOW = [0, 0, 1920, 1080]
TILE = (640, 400)


def load(name):
    return Image.open(os.path.join(CAPTURE, name + ".png")).convert("RGB")


def crop(image, rect, pad=0):
    x, y, w, h = rect
    box = [max(0, (x - pad) * K), max(0, (y - pad) * K),
           min(image.width, (x + w + pad) * K), min(image.height, (y + h + pad) * K)]
    return image.crop([round(v) for v in box])


def save(image, name, width):
    if image.width > width:
        image = image.resize((width, round(image.height * width / image.width)), Image.LANCZOS)
    edge = ImageDraw.Draw(image)  # a hairline, so pale panels have an edge on a white page
    edge.rectangle([0, 0, image.width - 1, image.height - 1], outline="#b9c8c4")
    image.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG).save(
        os.path.join(OUT, name + ".png"), optimize=True)


def below(rect, bottom):
    """A rectangle from *rect*'s top down to *bottom*'s foot, the panel wide."""
    x, _, w, _ = R["panel"]
    return [x, rect[1], w, bottom[1] + bottom[3] - rect[1]]


def tile(name, source, rect):
    image = crop(load(source), rect) if isinstance(source, str) else source
    want = TILE[0] / TILE[1]
    w, h = image.size
    if w / h > want:
        cut = round(h * want)
        image = image.crop([(w - cut) // 2, 0, (w - cut) // 2 + cut, h])
    else:
        cut = round(w / want)
        image = image.crop([0, (h - cut) // 2, w, (h - cut) // 2 + cut])
    save(image.resize(TILE, Image.LANCZOS), name, TILE[0])


def animate(paths, name, fps, width, rect=None, quality=60):
    """An animated WebP: GitHub plays them, at a fraction of a GIF's size."""
    frames = []
    for path in paths:
        image = Image.open(path).convert("RGB")
        if rect:
            image = crop(image, rect)
        frames.append(image.resize((width, round(image.height * width / image.width)), Image.LANCZOS))
    frames[0].save(os.path.join(OUT, name + ".webp"), save_all=True, append_images=frames[1:],
                   duration=round(1000 / fps), loop=0, quality=quality, method=4)


runs = [s["name"] for s in data["states"] if s["name"].startswith("run_")]
panel, canvas, map_ = R["panel"], R["canvas_panel"], R["gem15_canvas"]
save(load("08_edges"), "model-tab", 1400)
save(crop(load("08_edges"), below(R["boundaries"], R["boundaries"]), 6), "edges", 1000)
save(crop(load(runs[len(runs) * 2 // 3]), panel), "run-tab", 560)
save(crop(load("20_done"), canvas), "max-depth", 1100)
save(load("26_flow_done"), "run-done", 1400)
save(load("50_gem15"), "terrain", 1400)
save(crop(load("09_rain_open"), below(R["rain_box"], R["rain_box"]), 6), "rainfall", 1000)
save(load("32_cal_done"), "calibration", 1400)
save(crop(load("33_fraction"), canvas), "fraction", 1000)
save(load("43_predict_25"), "emulator", 1400)
save(crop(load("42_emu_table"), R["emu_table"], 8), "emulator-table", 1000)
save(crop(load("51_toolbox"), R["toolbox"][:3] + [400]), "toolbox", 700)
save(load("build-tool"), "build-tool", 1000)

phones = [load(n) for n in ("page_0_top", "page_1_map", "page_2_chart")]
strip = Image.new("RGB", (sum(p.width for p in phones) + 80, phones[0].height), "#ffffff")
x = 0
for phone in phones:
    strip.paste(phone, (x, 0))
    x += phone.width + 40
save(strip, "forecast-page", 1500)

middle = lambda r, w, h: [r[0] + (r[2] - w) / 2, r[1] + (r[3] - h) / 2, w, h]  # noqa: E731
tile("tile-model", "08_edges", [panel[0] - 40, R["boundaries"][1] - 10, 640, 400])
tile("tile-depth", "20_done", middle(canvas, 860, 538))
tile("tile-calibration", "32_cal_done", middle(canvas, 860, 538))
tile("tile-emulator", "43_predict_25", middle(canvas, 860, 538))
tile("tile-forecast", load("page_3_explore_30").crop([40, 0, 1040, 760]), None)
frames = sorted(os.listdir(os.path.join(CAPTURE, "flow-docs")))
still = Image.open(os.path.join(CAPTURE, "flow-docs", frames[int(len(frames) * 0.9)])).convert("RGB")
tile("tile-flow", still.crop([150, 60, 950, 445]), None)

animate([os.path.join(CAPTURE, "flow-docs", f) for f in frames], "flow", 12, 800)
animate([os.path.join(CAPTURE, n + ".png") for n in data["runs"]["timeline"]], "through-time", 9, 800, R["canvas_wide"])
total = 0
for name in sorted(os.listdir(OUT)):
    size = os.path.getsize(os.path.join(OUT, name))
    total += size
    print(f"{name:24s}{size / 1e3:8.0f} kB")
print(f"{'total':24s}{total / 1e6:8.1f} MB")
