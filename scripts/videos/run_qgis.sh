#!/bin/sh
# Run a script in QGIS 4's Python, offscreen at 2x, with QGIS's own GDAL and PROJ.
# LISFLOOD_QGIS_APP is the macOS .app, or on Linux the folder QGIS is installed under.
export QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2
unset GDAL_DRIVER_PATH PROJ_LIB
if [ "$(uname)" = Darwin ]; then
  Q="${LISFLOOD_QGIS_APP:-/Applications/QGIS-master-6ece892.app}/Contents"
  export GDAL_DATA=$Q/Resources/qgis/gdal PROJ_DATA=$Q/Resources/qgis/proj
  export PATH="$Q/MacOS:$PATH" PYTHONHOME=$Q/Frameworks
  PYTHON="$Q/MacOS/python3.12"
else
  Q="${LISFLOOD_QGIS_APP:-/usr}"
  [ -d "$Q/share/gdal" ] && export GDAL_DATA=$Q/share/gdal
  [ -d "$Q/share/proj" ] && export PROJ_DATA=$Q/share/proj
  export PATH="$Q/bin:$PATH" PYTHONPATH="$Q/share/qgis/python:$Q/share/qgis/python/plugins"
  export QGIS_PREFIX_PATH=$Q
  PYTHON="$Q/bin/python3"
fi
cd "$(dirname "$0")"
exec "$PYTHON" -X faulthandler "$@"
