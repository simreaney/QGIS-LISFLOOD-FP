"""Draw the docs' diagrams: docs/images/workflow.svg, inputs.svg and contingency.svg.

    python3 scripts/docs/diagrams.py

Each has its own pale background, so it reads in GitHub's light and dark themes.
"""
import os
from html import escape

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "images")
INK, SOFT, PAPER, LINE = "#121a19", "#4a5a56", "#f4f7f6", "#b9c8c4"
BLUE, GREEN, PINK, SAND = "#1f6fb5", "#3f7d4e", "#b92f67", "#8a6a2f"
FONT = "font-family=\"Inter, 'Helvetica Neue', Arial, sans-serif\""


def text(x, y, words, size=18, colour=INK, weight=400, anchor="start"):
    return (f'<text x="{x}" y="{y}" {FONT} font-size="{size}" font-weight="{weight}" fill="{colour}" '
            f'text-anchor="{anchor}">{escape(words)}</text>')


def card(x, y, w, h, colour, title, lines):
    parts = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="#fff" stroke="{LINE}" stroke-width="1.5"/>',
             f'<rect x="{x}" y="{y + 14}" width="6" height="{h - 28}" rx="3" fill="{colour}"/>',
             text(x + 24, y + 36, title, 20, INK, 700)]
    parts += [text(x + 24, y + 64 + 24 * i, line, 16, SOFT) for i, line in enumerate(lines)]
    return "".join(parts)


def arrow(x0, y0, x1, y1):
    return f'<path d="M{x0} {y0} L{x1} {y1}" stroke="{SOFT}" stroke-width="2.5" fill="none" marker-end="url(#tip)"/>'


def save(name, width, height, title, parts):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as handle:
        handle.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
                     f'height="{height}" role="img"><title>{escape(title)}</title><defs><marker id="tip" '
                     f'viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
                     f'<path d="M0 0 L10 5 L0 10 Z" fill="{SOFT}"/></marker></defs>'
                     f'<rect width="{width}" height="{height}" rx="18" fill="{PAPER}"/>' + "".join(parts) + "</svg>\n")


def workflow():
    parts = []
    steps = [(GREEN, "1  Terrain", ["Your own DEM,", "or the GEM-15 download"]),
             (GREEN, "2  Water", ["Rivers, sea levels,", "rain from ERA5"]),
             (BLUE, "3  Run", ["The plugin drives", "LISFLOOD-FP"]),
             (BLUE, "4  Maps", ["Depth, timing and flow,", "as QGIS layers"])]
    for i, (colour, title, lines) in enumerate(steps):
        x = 30 + i * 290
        parts.append(card(x, 30, 250, 110, colour, title, lines))
        if i:
            parts.append(arrow(x - 38, 85, x - 4, 85))
    more = [("Flow animation", ["The flood in 3D,", "as a web page"]),
            ("Calibration", ["Score runs against", "an observed flood"]),
            ("Emulator", ["Any flood map,", "in about a second"]),
            ("Forecast page", ["Live rainfall,", "mapped as floods"])]
    xs = [30 + i * 290 for i in range(4)]
    parts.append(f'<path d="M1025 142 V182 H155" stroke="{SOFT}" stroke-width="2.5" fill="none"/>')
    for i, (title, lines) in enumerate(more):
        x = xs[i]
        parts.append(card(x, 218, 250, 110, PINK, title, lines))
        if i < 3:
            parts.append(arrow(x + 125, 182, x + 125, 214))
    parts.append(arrow(862, 273, 896, 273))
    save("workflow.svg", 1180, 358, "Terrain and water go in, the plugin runs LISFLOOD-FP, and the maps feed a flow "
         "animation, calibration and an emulator, which makes a forecast page", parts)


def inputs():
    parts = []
    left = [(GREEN, "Terrain", ["A DEM in metres. Required."]), (SAND, "Roughness", ["Manning's n: one value or a grid."]),
            (BLUE, "Rainfall", ["mm/hr on every cell."])]
    right = [(BLUE, "Boundaries", ["Flow or level in, and a way out."]),
             (BLUE, "Channels", ["Lines with width and bed level."]),
             (SAND, "Infiltration", ["A steady loss, in mm/hr."])]
    for i, (colour, title, lines) in enumerate(left):
        y = 30 + i * 108
        parts += [card(30, y, 330, 84, colour, title, lines), arrow(364, y + 42, 446, 160 + i * 28)]
    for i, (colour, title, lines) in enumerate(right):
        y = 30 + i * 108
        parts += [card(820, y, 330, 84, colour, title, lines), arrow(816, y + 42, 734, 160 + i * 28)]
    parts.append(f'<rect x="450" y="118" width="280" height="140" rx="14" fill="{INK}"/>')
    parts += [text(590, 166, "The model deck", 24, "#fff", 700, "middle"),
              text(590, 198, "Units converted, grids lined up,", 16, "#b7c7c3", 400, "middle"),
              text(590, 222, "checked before it runs", 16, "#b7c7c3", 400, "middle")]
    save("inputs.svg", 1180, 360, "Terrain, roughness, rainfall, boundaries, channels and infiltration make a model deck", parts)


def contingency():
    hit, false, miss = "#2166ac", "#f4a582", "#b2182b"  # as on the agreement map
    parts = ['<defs><clipPath id="model"><ellipse cx="270" cy="160" rx="190" ry="100"/></clipPath></defs>',
             f'<ellipse cx="270" cy="160" rx="190" ry="100" fill="{false}"/>',
             f'<ellipse cx="400" cy="160" rx="190" ry="100" fill="{miss}"/>',
             f'<ellipse cx="400" cy="160" rx="190" ry="100" fill="{hit}" clip-path="url(#model)"/>',
             f'<ellipse cx="270" cy="160" rx="190" ry="100" fill="none" stroke="{INK}" stroke-width="2.5"/>',
             f'<ellipse cx="400" cy="160" rx="190" ry="100" fill="none" stroke="{INK}" stroke-width="2.5" stroke-dasharray="9 6"/>',
             text(140, 170, "B", 32, INK, 800, "middle"), text(335, 170, "A", 32, "#fff", 800, "middle"),
             text(530, 170, "C", 32, "#fff", 800, "middle"), text(44, 292, "D", 32, INK, 800, "middle"),
             text(180, 42, "Modelled flood (solid)", 17, SOFT, 600, "middle"),
             text(490, 42, "Observed flood (dashed)", 17, SOFT, 600, "middle")]
    rows = [(hit, "A", "Hit", "both flooded"), (false, "B", "False alarm", "only the model flooded"),
            (miss, "C", "Miss", "only the observation flooded"), ("#dfe7e4", "D", "Correct dry", "neither flooded")]
    for i, (colour, letter, name, meaning) in enumerate(rows):
        y = 70 + i * 54
        parts += [f'<rect x="660" y="{y}" width="34" height="34" rx="6" fill="{colour}" stroke="{LINE}"/>',
                  text(708, y + 24, f"{letter}  {name}", 20, INK, 700), text(864, y + 24, meaning, 18, SOFT)]
    save("contingency.svg", 1180, 320, "Hits, false alarms, misses and correct dry cells, as two overlapping flood extents", parts)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    workflow()
    inputs()
    contingency()
