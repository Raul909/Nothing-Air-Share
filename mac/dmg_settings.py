# dmgbuild settings for NothingAirShare.dmg — run through mac/build.sh.
# dmgbuild lays the window out itself (no Finder scripting), so builds are repeatable.
import os

app = defines["app"]            # noqa: F821  (dmgbuild injects `defines`)
assets = defines["assets"]      # noqa: F821
app_name = os.path.basename(app)

format = "ULFO"                 # LZFSE: smaller than zlib, opens on macOS 10.11+
filesystem = "HFS+"
size = None
files = [app]
symlinks = {"Applications": "/Applications"}
icon = os.path.join(assets, "AppIcon.icns")
background = os.path.join(assets, "dmg-background.tiff")

# Matches DMG_W/H, APP_X, APPS_X and ICON_Y in make_assets.py.
window_rect = ((200, 140), (660, 400))
icon_size = 112
text_size = 13
icon_locations = {app_name: (165, 190), "Applications": (495, 190)}
default_view = "icon-view"
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
show_icon_preview = False
arrange_by = None
# No hide_extensions: it sets com.apple.FinderInfo on the bundle, which breaks
# strict signature checks (Finder hides .app on its own anyway).
