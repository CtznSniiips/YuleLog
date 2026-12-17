#!/bin/bash
# Build an importable Dispatcharr plugin zip from src/.
# Usage: ./package.sh [--version X.Y.Z]
set -e
SRC_DIR="src"
if [ "$1" = "--version" ] || [ "$1" = "-v" ]; then
    sed -i.bak "s/\"version\": \"[^\"]*\"/\"version\": \"$2\"/" "$SRC_DIR/plugin.json" && rm -f "$SRC_DIR/plugin.json.bak"
fi
VERSION=$(python3 -c "import json; print(json.load(open('$SRC_DIR/plugin.json'))['version'])")
OUT="yulelog-${VERSION}.zip"
TMP=$(mktemp -d)
cp -r "$SRC_DIR" "$TMP/yulelog"
rm -f "$OUT"
(cd "$TMP" && zip -q -r "$OLDPWD/$OUT" yulelog -x "*.pyc" -x "*__pycache__*" -x "*.DS_Store")
rm -rf "$TMP"
echo "Package created: $OUT ($(du -h "$OUT" | cut -f1))"
