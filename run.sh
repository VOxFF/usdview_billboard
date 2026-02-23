#!/usr/bin/env bash
# Launch usdview with the billboard plugin loaded.
# Usage: ./run.sh scene.usda

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# PXR_PLUGINPATH_NAME tells USD where to find plugInfo.json
export PXR_PLUGINPATH_NAME="$SCRIPT_DIR"

# PYTHONPATH tells Python where to find billboardPlugin.py
export PYTHONPATH="$SCRIPT_DIR:$PYTHONPATH"

usdview "$@"
