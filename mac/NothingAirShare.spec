# PyInstaller spec for "Nothing AirShare.app" — run through mac/build.sh.
# The version comes from APP_VERSION in unified_sync.py, and Info.plist is
# written here, before signing, so the bundle's signature stays valid.
import os
import re

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ASSETS = os.environ.get("AIRSHARE_ASSETS", os.path.join(ROOT, "build", "mac"))
with open(os.path.join(ROOT, "unified_sync.py"), encoding="utf-8") as f:
    VERSION = re.search(r'^APP_VERSION = "([^"]+)"', f.read(), re.M).group(1)

a = Analysis(
    [os.path.join(ROOT, "unified_sync.py")],
    pathex=[ROOT],
    excludes=["tkinter", "PIL", "numpy"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Nothing AirShare",
    console=False,
    argv_emulation=False,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Nothing AirShare")
app = BUNDLE(
    coll,
    name="Nothing AirShare.app",
    icon=os.path.join(ASSETS, "AppIcon.icns"),
    bundle_identifier="com.nothing.airshare.mac",
    version=VERSION,
    info_plist={
        "CFBundleName": "Nothing AirShare",
        "CFBundleDisplayName": "Nothing AirShare",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSUIElement": True,  # menu bar only, no Dock icon
        "LSMinimumSystemVersion": "12.0",
        "LSApplicationCategoryType": "public.app-category.utilities",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "Open source. An unofficial tribute to the design of Nothing.",
        "NSLocalNetworkUsageDescription":
            "Nothing AirShare finds your phone on your Wi-Fi and sends clipboard and files to it directly.",
        "NSBonjourServices": ["_nothing-share._tcp", "_adb-tls-connect._tcp"],
        "NSAppleEventsUsageDescription":
            "Nothing AirShare uses System Events to run the Mac commands you send from your phone, like Dark Mode.",
    },
)
