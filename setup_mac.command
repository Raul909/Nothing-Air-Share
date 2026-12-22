#!/bin/bash
# =============================================================================
#  Nothing AirShare — build and install the Mac app from source
#
#  Most people should use the DMG from the Releases page instead.
#  This is for building it yourself (or on an Intel Mac): double-click it.
#  (First time: right-click it -> Open -> Open, because it's from the internet.)
# =============================================================================

# Always run from the folder this script lives in.
cd "$(dirname "$0")" || exit 1

echo ""
echo "  ⚫️  Nothing AirShare — building the Mac app..."
echo "  ----------------------------------------------"
echo ""

# --- 1. Homebrew, for Python and adb ------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  echo "→ Installing Homebrew. macOS may ask for your Mac password."
  echo "  (When typing your password, nothing shows on screen — that's normal.)"
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
fi
[ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)"
[ -x /usr/local/bin/brew ] && eval "$(/usr/local/bin/brew shellenv)"
if ! command -v brew >/dev/null 2>&1; then
  echo "❌ Homebrew isn't available. Please restart your Mac and run this again."
  echo "   Press Return to close."; read -r _; exit 1
fi

if ! command -v adb >/dev/null 2>&1; then
  echo "→ Installing Android platform tools (adb)..."
  brew install android-platform-tools
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "→ Installing Python..."
  brew install python
fi

# --- 2. Build (same script as the release DMG) --------------------------------
if ! mac/build.sh >build.log 2>&1; then
  echo "❌ Build failed — your installed app was left untouched."
  echo "   Details are in: $(pwd)/build.log"
  echo "   Press Return to close."; read -r _; exit 1
fi
rm -f build.log

# --- 3. Install and launch ----------------------------------------------------
echo "→ Installing to /Applications..."
# Quit the running copy first so the new version can take over its port.
pkill -f "Nothing AirShare.app/Contents/MacOS/" >/dev/null 2>&1 && sleep 1
rm -rf "/Applications/Nothing AirShare.app"
ditto "dist/Nothing AirShare.app" "/Applications/Nothing AirShare.app"

echo ""
echo "  ✅ Ready! Launching Nothing AirShare."
echo "  Look for the  ⚫️  dot in your menu bar (top-right of the screen)."
echo "  Logs (for troubleshooting): ~/.nothing_sync/airshare.log"
echo ""
open "/Applications/Nothing AirShare.app"
