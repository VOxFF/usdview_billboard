#!/usr/bin/env bash
# Install the billboard plugin into a USD install so it loads automatically.
#
# Usage:
#   ./install.sh /path/to/usd_install

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
USD_ROOT="$1"

if [ -z "$USD_ROOT" ]; then
    echo "Usage: $0 /path/to/usd_install"
    exit 1
fi

if [ ! -d "$USD_ROOT/plugin/usd" ]; then
    echo "ERROR: '$USD_ROOT/plugin/usd' not found. Is '$USD_ROOT' a valid USD install?"
    exit 1
fi

PLUGIN_DIR="$USD_ROOT/plugin/usd/BillboardPlugin/resources"
echo "Installing to: $PLUGIN_DIR"
mkdir -p "$PLUGIN_DIR"

cp "$SCRIPT_DIR/billboardPlugin.py" "$PLUGIN_DIR/"

# Root ".." points up from resources/ to BillboardPlugin/ where the .py lives.
cat > "$PLUGIN_DIR/plugInfo.json" <<'EOF'
{
    "Plugins": [
        {
            "Type": "python",
            "Name": "billboardPlugin",
            "Root": "..",
            "Info": {
                "Types": {
                    "billboardPlugin.BillboardPlugin": {
                        "bases": ["pxr.Usdviewq.plugin.PluginContainer"],
                        "displayName": "Camera-facing Billboards"
                    }
                }
            }
        }
    ]
}
EOF

echo "Done. To uninstall: rm -rf $USD_ROOT/plugin/usd/BillboardPlugin"
