#!/bin/sh
# Rebuild a film: make its data (once), capture the real QGIS states, render both formats into out/.
#   ./make_video.sh              the walkthrough, on the Appleby DTM (see prep_data.py)
#   ./make_video.sh rain         direct rainfall on the River Axe DEM (see rain_prep.py)
#   ./make_video.sh reel         the Instagram Reel, on Carlisle (see reel_prep.py), and the docs' pictures
set -e
cd "$(dirname "$0")"
case "${1:-walkthrough}" in
  walkthrough) data=build/appleby/dem.tif prep=prep_data.py drive=drive.py capture=build/capture
               film=make_film.py deck=appleby timeout=900 ;;
  rain)        data=build/axe/dem.tif prep=rain_prep.py drive=drive_rain.py capture=build/capture-rain
               film=make_rain_film.py deck=axe-rain timeout=1800 ;;
  reel)        data=build/carlisle/dem.tif prep=reel_prep.py drive=drive_reel.py capture=build/capture-reel
               film=make_reel.py deck=carlisle timeout=3600 ;;
  *) echo "usage: $0 [walkthrough|rain|reel]"; exit 2 ;;
esac
[ -f "$data" ] || ./run_qgis.sh "$prep"
rm -rf "$capture"
# QGIS can crash on exit after saving, so trust capture.json, not the exit status.
python3 run_app.py "$drive" "$capture" "$timeout" || true
python3 -c "import json, sys; sys.exit('timeline' not in json.load(open(sys.argv[1]))['runs'])" "$capture/capture.json" \
  || { echo "capture incomplete: see the log in $capture/capture.json"; exit 1; }
if [ "$1" = reel ]; then
  node pages.js "$capture"
  ./run_qgis.sh ../docs/pictures.py "$PWD/$capture"
fi
case "$(uname)" in Darwin) decks="/Users/Shared/LISFLOOD-FP demo" ;; *) decks="/tmp/LISFLOOD-FP demo" ;; esac
rm -rf "$decks/$deck"  # the film works from its capture
./run_qgis.sh "$film"
