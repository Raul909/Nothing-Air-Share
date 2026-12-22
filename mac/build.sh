#!/bin/bash
# Builds the macOS app, and optionally its installer disk image.
#
#   mac/build.sh         →  dist/Nothing AirShare.app
#   mac/build.sh dmg     →  dist/Nothing AirShare.app and dist/NothingAirShare.dmg
#
# Needs python3 (3.10 or later). The pinned dependencies in mac/requirements.txt
# are installed into .venv the first time.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

VERSION=$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' unified_sync.py)
ASSETS="$ROOT/build/mac"
APP="$ROOT/dist/Nothing AirShare.app"
DMG="$ROOT/dist/NothingAirShare.dmg"
PY="$ROOT/.venv/bin/python3"

echo "→ Nothing AirShare v$VERSION"

if [ ! -x "$PY" ]; then
  echo "→ Creating .venv..."
  python3 -m venv .venv
fi
echo "→ Installing build dependencies..."
"$PY" -m pip install --quiet --disable-pip-version-check -r mac/requirements.txt

echo "→ Drawing the app icon and DMG background..."
rm -rf "$ASSETS" build/pyinstaller "$APP" "dist/Nothing AirShare"
"$PY" mac/make_assets.py "$ASSETS" >/dev/null

echo "→ Bundling the app..."
AIRSHARE_ASSETS="$ASSETS" "$PY" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath dist --workpath build/pyinstaller mac/NothingAirShare.spec
rm -rf "dist/Nothing AirShare"   # the intermediate folder; the .app has everything

# Seal the finished bundle. There's no Apple Developer ID here, so the
# signature is ad hoc: macOS asks once before the first launch (see README).
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"
echo "✓ $APP"

if [ "${1:-}" = "dmg" ]; then
  echo "→ Making the disk image..."
  rm -f "$DMG"
  "$PY" -m dmgbuild -s mac/dmg_settings.py -D app="$APP" -D assets="$ASSETS" "Nothing AirShare" "$DMG" >/dev/null
  hdiutil verify -quiet "$DMG"
  # Check the copy inside the image too: anything the DMG step adds to the
  # bundle (e.g. Finder flags) makes macOS call the downloaded app damaged.
  MNT="$(mktemp -d)"
  hdiutil attach -quiet -nobrowse -readonly -mountpoint "$MNT" "$DMG"
  codesign --verify --deep --strict "$MNT/$(basename "$APP")" || { hdiutil detach -quiet "$MNT"; exit 1; }
  hdiutil detach -quiet "$MNT"
  rmdir "$MNT"
  echo "✓ $DMG ($(du -h "$DMG" | cut -f1 | tr -d ' '))"
  shasum -a 256 "$DMG"
fi
