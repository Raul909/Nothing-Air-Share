"""Nothing AirShare — macOS menu-bar daemon.

Bridges the Mac and a Nothing phone: two-way clipboard, files (Wi-Fi, ADB and
AirDrop forwarding), Focus/DND, Find Phone, and the phone as trackpad / media
remote. The wire protocol lives in airshare_proto.py (see PROTOCOL.md).
"""

import base64
import contextlib
import ctypes
import fcntl
import hashlib
import json
import math
import os
import queue
import secrets
import shlex
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile

from AppKit import (
    NSApplication, NSStatusBar, NSMenu,
    NSVariableStatusItemLength, NSWorkspace,
    NSPasteboard, NSStringPboardType, NSFilenamesPboardType,
    NSTIFFPboardType, NSImage, NSBitmapImageRep, NSPNGFileType,
    NSSharingService, NSSharingServiceNameSendViaAirDrop,
    NSPopover, NSViewController, NSView, NSTextField, NSColor,
    NSFont, NSButton, NSBezelStyleRounded, NSVisualEffectView,
    NSAppearance, NSTrackingArea, NSBezierPath, NSAlert, NSPopUpButton,
    NSMutableAttributedString, NSForegroundColorAttributeName,
    NSFontAttributeName, NSPasteboardTypePNG, NSEvent, NSOpenPanel,
    NSModalPanelRunLoopMode, NSWorkspaceDidWakeNotification,
    NSWorkspaceWillSleepNotification, NSWorkspaceScreensDidWakeNotification,
    NSApplicationActivationPolicyAccessory,
)
from Foundation import (
    NSObject, NSURL, NSNetService, NSNetServiceBrowser, NSTimer, NSRunLoop, NSData,
    NSProcessInfo, NSUserDefaults, NSActivityUserInitiated,
)
import objc
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from ApplicationServices import AXIsProcessTrusted, AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
import Quartz

import airshare_proto as proto

# Ensure Homebrew and common directories are in PATH for subprocess calls
for p in ["/opt/homebrew/bin", "/usr/local/bin"]:
    if p not in os.environ.get("PATH", ""):
        os.environ["PATH"] = f"{p}:{os.environ.get('PATH', '')}"

# ── Configuration ───────────────────────────────────────────────────────────
APP_VERSION = "2.13.0"
DROP_ZONE_MAC = os.path.expanduser("~/NothingDrop")
PICTURES_DROP = os.path.expanduser("~/Pictures/NothingDrop")
DOCUMENTS_DROP = os.path.expanduser("~/Documents/NothingDrop")
DROP_ZONE_ANDROID = "/sdcard/Download/NothingDrop"
ANDROID_APP_DIR = "/sdcard/Android/data/com.nothing.airshare/files"
ANDROID_TO_MAC = f"{ANDROID_APP_DIR}/ToMac"
ANDROID_INBOX = f"{ANDROID_APP_DIR}/inbox"
TEMP_DIR = os.path.expanduser("~/.nothing_sync_temp")
CONFIG_DIR = os.path.expanduser("~/.nothing_sync")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
DB_FILE = os.path.join(CONFIG_DIR, "history.db")
LOG_FILE = os.path.join(CONFIG_DIR, "airshare.log")
LOG_MAX_BYTES = 2 * 1024 * 1024

# ── Network constants (single source of truth) ──────────────────────────────
# The Mac listens here for the phone's persistent session and for file
# transfers. Every connection is authenticated with the pairing PIN and
# encrypted (airshare_proto / PROTOCOL.md).
LAN_PORT = 53340
# LocalSend's port: AirShare used it until v2.11 and never listens there now, so
# the two apps can run side by side.
LOCALSEND_PORT = 53317
# If another app holds LAN_PORT, the server takes the first free port here and
# advertises it over Bonjour and the ADB tunnel; the phone connects to whatever
# port those give it.
LAN_PORT_FALLBACKS = range(53341, 53351)
lan_port = LAN_PORT  # the port actually listening
# `adb reverse tcp:ADB_REVERSE_PORT tcp:<lan_port>` lets the phone reach the same
# server through 127.0.0.1 when Wi-Fi blocks device-to-device traffic.
ADB_REVERSE_PORT = 53319
HEARTBEAT_INTERVAL = 15.0   # ping a session that has been quiet for this long…
# …or this long while the phone's screen is off: every ping wakes the phone.
IDLE_HEARTBEAT_INTERVAL = 180.0
PONG_TIMEOUT = 30.0         # drop a session that doesn't answer in this time
# ADB fallback reconnect: give up on the cached address after this many tries
# (the wireless-debugging port rotates, so a stale address never recovers). Once
# exhausted we wait for Bonjour to re-discover the phone and trigger a fresh connect.
MAX_ADB_RECONNECT_ATTEMPTS = 5
MAX_CONNECTIONS = 24        # concurrent inbound sockets (bounds thread count)
PENDING_CLIP_MAX_AGE = 300.0  # an undelivered copy older than this isn't resent
ADB_STREAM_STALL_TIMEOUT = 30.0  # TICK arrives every ~10s; silence means a dead link…
ADB_STREAM_IDLE_TIMEOUT = 180.0  # …unless the phone is asleep, then ask it this often
ADB_STREAM_PING_TIMEOUT = 20.0   # how long ShellBridge has to answer

AIRSHARE_PACKAGE = "com.nothing.airshare"
AIRSHARE_RECEIVER = "com.nothing.airshare/.ClipboardReceiver"
SHELL_BRIDGE_CLASS = "com.nothing.airshare.ShellBridge"
# Result code the app's ADB receiver answers with. `am broadcast` reports
# result=0 even when nothing received it (app missing or too old), so 0 can't
# mean success.
RECEIVER_OK = "result=165"
LEGACY_HELPER_RECEIVER = "com.potatodigua.clipboardhelper/.ClipperReceiver"

# Password managers mark what they copy with these pasteboard types
# (nspasteboard.org). Such clips are never synced or stored in history.
CONCEALED_PASTEBOARD_TYPES = {
    "org.nspasteboard.ConcealedType",
    "org.nspasteboard.TransientType",
    "org.nspasteboard.AutoGeneratedType",
    "com.agilebits.onepassword",
    "de.petermaurer.TransientPasteboardType",
    "Pasteboard generator type",
}

MEDIA_KEYS = {"play_pause": 16, "next": 17, "prev": 18, "vol_up": 0, "vol_down": 1, "mute": 7}
KEY_COMBOS = {
    "browser_back": (33, Quartz.kCGEventFlagMaskCommand),
    "browser_forward": (30, Quartz.kCGEventFlagMaskCommand),
    "mission_control": (126, Quartz.kCGEventFlagMaskControl),
    "app_expose": (125, Quartz.kCGEventFlagMaskControl),
    "space_left": (123, Quartz.kCGEventFlagMaskControl),
    "space_right": (124, Quartz.kCGEventFlagMaskControl),
}

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tiff", ".tif", ".dng"}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".txt", ".csv",
                       ".rtf", ".md", ".pages", ".numbers", ".key", ".odt", ".ods", ".odp", ".epub"}
# Partial downloads/copies that must not be forwarded until they're renamed.
TEMP_SUFFIXES = (".part", ".crdownload", ".download", ".tmp", ".partial")

for _d in (DROP_ZONE_MAC, TEMP_DIR, CONFIG_DIR):
    os.makedirs(_d, exist_ok=True)


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def secure_private_files():
    """config.json holds the pairing PIN and history.db the clipboard history:
    keep both readable by this user only (they used to be world-readable)."""
    for path, mode in ((CONFIG_DIR, 0o700), (TEMP_DIR, 0o700), (CONFIG_FILE, 0o600),
                       (CONFIG_FILE + ".bak", 0o600), (DB_FILE, 0o600), (LOG_FILE, 0o600),
                       (LOG_FILE + ".1", 0o600)):
        try:
            if os.path.exists(path):
                os.chmod(path, mode)
        except OSError:
            pass


# Clipboard images and pulls left behind by earlier versions
for _name in os.listdir(TEMP_DIR):
    if _name.startswith(("clip_img_", ".pull-")):
        remove_quietly(os.path.join(TEMP_DIR, _name))


def clean_label(value, limit=64):
    """A peer-supplied display string, minus control characters."""
    text = "".join(c for c in str(value or "") if c >= " " and c != "\x7f").strip()
    return text[:limit]


def get_computer_name():
    try:
        res = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=5)
        name = clean_label(res.stdout)
        if res.returncode == 0 and name:
            return name
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "Mac"


MAC_NAME = get_computer_name()

# ── Global state ────────────────────────────────────────────────────────────
LAST_CHANGE_COUNT = -1          # pasteboard changeCount we've already handled (main thread)
app_delegate = None
db = None
bonjour_manager = None
adb_bridge = None               # the running `adb shell` stream (see AdbBridge)
# The phone's "Clipboard Sync" switch as reported over ADB (the session reports
# it per connection), so the ADB path honours it too.
adb_phone_clip_sync = True
LAST_RECEIVED_FILE = None       # newest file received from the phone (AirDrop button)

# Live duplex sessions to connected phones, keyed by the phone's id.
peer_sessions = {}
peer_sessions_lock = threading.Lock()

# Connection state is the union of two independent links: the ADB stream and the
# LAN session(s). Each source flips its own flag and calls refresh_connection_state.
adb_link_up = False

# Serial of the device all device-scoped adb commands are pinned to. Without it a
# phone listed twice (USB + Wi-Fi, or mDNS name + IP:port) makes every
# `adb shell` fail with "more than one device/emulator".
ADB_SERIAL = None
# The AirShare install id of the phone on ADB (the app writes it where the shell
# can read it). Compared with the session's id, it tells whether ADB and Wi-Fi
# reach the same phone — an emulator or tablet on ADB must not get its files.
ADB_DEVICE_ID = None

# Connection state lock to prevent Bonjour auto-connect and monitor loop from racing
adb_connect_lock = threading.Lock()
adb_connecting = False

# ── Notifications ───────────────────────────────────────────────────────────
# Untrusted text (clipboard contents, peer-supplied file names) is passed to
# osascript as argv, never spliced into the script source.
NOTIFY_SCRIPT = 'on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run'

# Launching osascript takes 100-300ms, so notifications are queued to one worker
# instead of blocking the caller (often a session reader carrying trackpad input).
_notify_queue = queue.Queue(maxsize=32)


def _post_notification(title, message):
    try:
        subprocess.run(["osascript", "-e", NOTIFY_SCRIPT, title, message],
                       capture_output=True, timeout=10)
    except Exception as e:
        print(f"[Notification] Failed to send macOS notification: {e}")


def _notification_worker():
    while True:
        _post_notification(*_notify_queue.get())


threading.Thread(target=_notification_worker, daemon=True, name="notifications").start()


def send_mac_notification(title, message, wait=False):
    if wait:
        _post_notification(str(title), str(message))
        return
    try:
        _notify_queue.put_nowait((str(title), str(message)))
    except queue.Full:
        pass  # a burst is already queued; dropping one beats blocking the caller


_notify_once_times = {}


def notify_rate_limited(key, interval, title, message):
    """At most one notification per `key` every `interval` seconds."""
    now = time.monotonic()
    if now - _notify_once_times.get(key, -1e9) < interval:
        return
    _notify_once_times[key] = now
    send_mac_notification(title, message)


@contextlib.contextmanager
def keep_mac_awake(reason):
    """No idle sleep (and no App Nap) while a transfer runs: the Mac used to doze
    off in the middle of a long one and break it."""
    info = NSProcessInfo.processInfo()
    with objc.autorelease_pool():
        token = info.beginActivityWithOptions_reason_(NSActivityUserInitiated, reason)
    try:
        yield
    finally:
        with objc.autorelease_pool():
            info.endActivity_(token)


# ── Remote input (trackpad, keys) ───────────────────────────────────────────
_ax_trusted_at = 0.0
_ax_warned_at = 0.0


def _ax_ok():
    """Accessibility is needed to post input events. The answer is cached for
    30s (this runs for every trackpad move) but re-checked so a revoked or
    newly granted permission is noticed."""
    global _ax_trusted_at, _ax_warned_at
    now = time.monotonic()
    if now - _ax_trusted_at < 30:
        return True
    if AXIsProcessTrusted():
        _ax_trusted_at = now
        return True
    if now - _ax_warned_at > 60:
        _ax_warned_at = now
        print("[Accessibility] Missing permission")
        send_mac_notification(
            "Accessibility Permission Required",
            "Enable Nothing AirShare in System Settings → Privacy & Security → Accessibility.")
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    return False


_mouse_lock = threading.Lock()
_left_button_down = False
_last_click = (0.0, 0.0, 0.0, 0)   # time, x, y, click count
_scroll_residual = [0.0, 0.0]
_display_box = (0.0, None)


def _cursor():
    return Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))


def _clamp_to_displays(x, y):
    """Keep the pointer on a screen: synthetic events don't clamp themselves, and
    a drag far off-screen confuses the app being dragged in."""
    global _display_box
    now = time.monotonic()
    if _display_box[1] is None or now - _display_box[0] > 5:
        box = None
        try:
            err, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
            rects = [Quartz.CGDisplayBounds(d) for d in ids[:count]] if not err else []
            if rects:
                box = (min(r.origin.x for r in rects), min(r.origin.y for r in rects),
                       max(r.origin.x + r.size.width for r in rects) - 1,
                       max(r.origin.y + r.size.height for r in rects) - 1)
        except Exception:
            box = None
        _display_box = (now, box)
    box = _display_box[1]
    if not box:
        return x, y
    return min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])


def _post(ev):
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def _finite(dx, dy, limit=2000.0):
    if not (math.isfinite(dx) and math.isfinite(dy)):
        return None
    return max(-limit, min(limit, dx)), max(-limit, min(limit, dy))


def move_mouse(dx, dy):
    d = _finite(dx, dy)
    if d is None or not _ax_ok():
        return
    try:
        loc = _cursor()
        x, y = _clamp_to_displays(loc.x + d[0] * 1.5, loc.y + d[1] * 1.5)
        with _mouse_lock:
            dragging = _left_button_down
        # While the button is held, apps only follow LeftMouseDragged events —
        # plain MouseMoved made double-tap-and-drag do nothing.
        etype = Quartz.kCGEventLeftMouseDragged if dragging else Quartz.kCGEventMouseMoved
        _post(Quartz.CGEventCreateMouseEvent(None, etype, (x, y), Quartz.kCGMouseButtonLeft))
    except Exception as e:
        print(f"[Mouse Control] Error: {e}")


def _next_click_count(loc):
    """Click count for this click, so two quick taps become a real double-click
    (synthetic events otherwise always report a single click)."""
    global _last_click
    now = time.monotonic()
    t, x, y, n = _last_click
    same = (now - t <= NSEvent.doubleClickInterval() and abs(loc.x - x) <= 5 and abs(loc.y - y) <= 5)
    n = min(n + 1, 3) if same else 1
    _last_click = (now, loc.x, loc.y, n)
    return n


def _button_events(kind, loc, clicks):
    if kind == "left":
        types, button = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp), Quartz.kCGMouseButtonLeft
    else:
        types, button = (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp), Quartz.kCGMouseButtonRight
    events = []
    for t in types:
        ev = Quartz.CGEventCreateMouseEvent(None, t, loc, button)
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, clicks)
        events.append(ev)
    return events


def click_mouse():
    if not _ax_ok():
        return
    try:
        loc = _cursor()
        with _mouse_lock:
            clicks = _next_click_count(loc)
        for ev in _button_events("left", loc, clicks):
            _post(ev)
    except Exception as e:
        print(f"[Mouse Control] Error: {e}")


def set_mouse_button(down):
    global _left_button_down, _last_click
    if not _ax_ok():
        return
    try:
        loc = _cursor()
        with _mouse_lock:
            if down == _left_button_down:
                return
            _left_button_down = down
            # A drag must start as a single click: click count 2 on mouse-down
            # makes Finder open the file instead of dragging it.
            _last_click = (0.0, 0.0, 0.0, 0)
        down_ev, up_ev = _button_events("left", loc, 1)
        _post(down_ev if down else up_ev)
    except Exception as e:
        print(f"[Mouse Control] Error: {e}")


def release_mouse_button():
    """Never leave the button stuck down when the phone disconnects mid-drag."""
    if _left_button_down:
        set_mouse_button(False)


def right_click_mouse():
    if not _ax_ok():
        return
    try:
        for ev in _button_events("right", _cursor(), 1):
            _post(ev)
    except Exception as e:
        print(f"[Mouse Control] Error: {e}")


def scroll_wheel(dx, dy):
    d = _finite(dx, dy, limit=500.0)
    if d is None or not _ax_ok():
        return
    try:
        # Carry sub-pixel remainders so slow two-finger scrolls still move.
        _scroll_residual[0] += d[0] * 15
        _scroll_residual[1] += d[1] * 15
        px, py = int(_scroll_residual[0]), int(_scroll_residual[1])
        _scroll_residual[0] -= px
        _scroll_residual[1] -= py
        if px or py:
            _post(Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 2, py, px))
    except Exception as e:
        print(f"[Scroll] Error: {e}")


def _post_aux_key(key_code):
    """System-defined (NX_SYSDEFINED = 14, subtype 8) media key down + up. The
    old code set the event type to 8 (NX_MOUSEENTERED), so the Mac ignored every
    play/pause/next/volume press from the phone."""
    with objc.autorelease_pool():  # called from session threads, which have none
        for down in (True, False):
            state = 0xa if down else 0xb
            ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                14, (0, 0), state << 8, 0, 0, None, 8, (key_code << 16) | (state << 8), -1)
            _post(ev.CGEvent())


def simulate_key_combo(keycode, flags):
    ev_down = Quartz.CGEventCreateKeyboardEvent(None, keycode, True)
    ev_up = Quartz.CGEventCreateKeyboardEvent(None, keycode, False)
    Quartz.CGEventSetFlags(ev_down, flags)
    Quartz.CGEventSetFlags(ev_up, flags)
    Quartz.CGEventPost(Quartz.kCGSessionEventTap, ev_down)
    Quartz.CGEventPost(Quartz.kCGSessionEventTap, ev_up)


def simulate_media_key(key):
    if not _ax_ok():
        return
    try:
        if key in KEY_COMBOS:
            simulate_key_combo(*KEY_COMBOS[key])
        elif key in MEDIA_KEYS:
            _post_aux_key(MEDIA_KEYS[key])
    except Exception as e:
        print(f"[Media] Error: {e}")


# ── ADB ─────────────────────────────────────────────────────────────────────
# adb isn't bundled with the app (Google's platform-tools licence doesn't allow
# redistributing it). It is used from Homebrew or Android Studio when present,
# otherwise downloaded from Google on request (Connect ADB) into ADB_HOME.
# Without it everything still works over Wi-Fi.
ADB_HOME = os.path.join(CONFIG_DIR, "platform-tools")
ADB_DOWNLOAD_URL = "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip"
ADB_DOWNLOAD_MAX_BYTES = 200 * 1024 * 1024
# The download is used only if Apple's code signing says Google built it.
GOOGLE_CODE_REQUIREMENT = 'anchor apple generic and certificate leaf[subject.OU] = "EQHXZ8M8AV"'
ADB_BIN = None
_adb_missing_reported = False
adb_download_lock = threading.Lock()


def find_adb():
    """The user's own adb first (Homebrew, Android Studio, PATH), then ours."""
    candidates = ["/opt/homebrew/bin/adb", "/usr/local/bin/adb",
                  os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
                  shutil.which("adb"), os.path.join(ADB_HOME, "adb")]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def adb_available():
    global ADB_BIN
    if not (ADB_BIN and os.access(ADB_BIN, os.X_OK)):
        ADB_BIN = find_adb()
    return ADB_BIN is not None


# Set once our adb server is up (or there is no adb to start), so nothing uses
# adb while it restarts.
adb_server_ready = threading.Event()
adb_installed = threading.Event()  # wakes the monitor right after a download


def restart_adb_server():
    # Started without its own mDNS, which made duplicate device entries.
    os.environ["ADB_MDNS"] = "0"
    adb("kill-server", device=False, timeout=10)
    if adb("start-server", device=False, timeout=20).returncode != 0:
        print("[ADB Init Warning] Failed to restart ADB server")


def _extract_platform_tools(zip_path, dest):
    """Unpack platform-tools/ from Google's zip into dest, keeping exec bits and
    refusing anything that would land outside it."""
    root = os.path.realpath(dest)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename
            parts = name.split("/")
            if not name.startswith("platform-tools/") or ".." in parts or name.startswith("/"):
                continue
            target = os.path.realpath(os.path.join(dest, name))
            if not target.startswith(root + os.sep):
                continue
            mode = (info.external_attr >> 16) & 0o177777
            if stat.S_ISLNK(mode):
                continue
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            os.chmod(target, 0o755 if mode & 0o111 else 0o644)


def download_adb():
    """Fetch Google's Android platform tools into ADB_HOME. Returns (ok, message)."""
    global ADB_BIN
    if not adb_download_lock.acquire(blocking=False):
        return False, "A download is already running."
    work = tempfile.mkdtemp(prefix="adb-download-", dir=CONFIG_DIR)
    try:
        zip_path = os.path.join(work, "platform-tools.zip")
        req = urllib.request.Request(ADB_DOWNLOAD_URL, headers={"User-Agent": f"NothingAirShare/{APP_VERSION}"})
        size = 0
        with urllib.request.urlopen(req, timeout=60) as resp, open(zip_path, "wb") as out:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > ADB_DOWNLOAD_MAX_BYTES:
                    return False, "The download was unexpectedly large and was discarded."
                out.write(chunk)
        staging = os.path.join(work, "unpacked")
        _extract_platform_tools(zip_path, staging)
        new_home = os.path.join(staging, "platform-tools")
        new_adb = os.path.join(new_home, "adb")
        if not os.path.isfile(new_adb):
            return False, "The download didn't contain adb."
        check = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R=" + GOOGLE_CODE_REQUIREMENT, new_adb],
                               capture_output=True, text=True, timeout=30)
        if check.returncode != 0:
            print(f"[ADB] Downloaded adb failed the signature check: {check.stderr.strip()[:300]}")
            return False, "The downloaded adb isn't signed by Google, so it wasn't installed."
        version = subprocess.run([new_adb, "version"], capture_output=True, text=True, timeout=20)
        if version.returncode != 0:
            return False, "The downloaded adb doesn't run on this Mac."
        old = os.path.join(work, "previous")
        if os.path.exists(ADB_HOME):
            os.rename(ADB_HOME, old)
        os.rename(new_home, ADB_HOME)
        ADB_BIN = None
        adb_available()
        print(f"[ADB] Installed {version.stdout.splitlines()[1] if len(version.stdout.splitlines()) > 1 else 'adb'} to {ADB_HOME}")
        restart_adb_server()
        adb_installed.set()
        return True, "ADB is ready."
    except Exception as e:
        print(f"[ADB] Download failed: {e}")
        return False, f"Couldn't download ADB: {e}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
        adb_download_lock.release()


def adb(*args, timeout=15, text=True, device=True, input=None):
    """Run an adb command with a timeout so a wedged adb server can't hang a
    worker thread forever. Never raises; a timeout returns returncode 124, and
    a missing adb returns 127."""
    global _adb_missing_reported, ADB_BIN
    empty = "" if text else b""
    if not adb_available():
        if not _adb_missing_reported:
            _adb_missing_reported = True
            print("[ADB] adb isn't installed; using Wi-Fi only (menu → Connect ADB can download it)")
        return subprocess.CompletedProcess(["adb", *map(str, args)], 127, empty,
                                           "adb not installed" if text else b"adb not installed")
    _adb_missing_reported = False
    cmd = [ADB_BIN]
    if device and ADB_SERIAL:
        cmd += ["-s", ADB_SERIAL]
    cmd += [str(a) for a in args]
    # Explicit UTF-8: the bundled app has no locale, and non-ASCII file names
    # used to raise UnicodeDecodeError and kill the calling thread.
    kwargs = {"encoding": "utf-8", "errors": "replace"} if text else {}
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, input=input, **kwargs)
    except subprocess.TimeoutExpired:
        print(f"[ADB] Timed out after {timeout}s: adb {' '.join(cmd[1:4])}")
        return subprocess.CompletedProcess(cmd, 124, empty, "timeout" if text else b"timeout")
    except OSError as e:
        print(f"[ADB] Failed to run adb: {e}")
        ADB_BIN = None  # look for it again next time
        return subprocess.CompletedProcess(cmd, 127, empty, str(e) if text else str(e).encode())


def _ready_serials(listing):
    """Serials in the ready ('device') state from adb's device list."""
    rows = (line.split() for line in listing.splitlines())
    return [row[0] for row in rows if len(row) >= 2 and row[1] == "device"]


def _adb_server_request(service):
    """Ask the running adb server something over its local socket, which costs
    nothing compared to starting an adb process. Raises OSError if it isn't up."""
    try:
        port = int(os.environ.get("ANDROID_ADB_SERVER_PORT", ""))
    except ValueError:
        port = 5037
    sock = socket.create_connection(("127.0.0.1", port), timeout=2)
    try:
        sock.sendall(f"{len(service):04x}{service}".encode("ascii"))
        if proto.recv_exact(sock, 4) != b"OKAY":
            raise ConnectionError(f"adb server refused {service}")
        return sock
    except BaseException:
        sock.close()
        raise


def _read_adb_block(sock, deadline):
    try:
        size = int(proto.recv_exact(sock, 4, deadline), 16)
    except ValueError as e:
        raise ConnectionError("unexpected reply from the adb server") from e
    return proto.recv_exact(sock, size, deadline).decode("utf-8", "replace")


def list_adb_devices():
    """Serials of devices in the ready ('device') state."""
    if not adb_available():
        return []
    try:
        with _adb_server_request("host:devices") as sock:
            return _ready_serials(_read_adb_block(sock, time.monotonic() + 5))
    except OSError:
        # Not running: the command starts it.
        return _ready_serials(adb("devices", device=False, timeout=10).stdout)


def wait_for_adb_device(timeout):
    """Wait until adb has a ready device, at most `timeout` seconds. The adb server
    reports every change by itself, so a phone is noticed the moment it connects
    (it used to take a new `adb devices` process every 10-15 seconds)."""
    deadline = time.monotonic() + timeout
    if not adb_available():
        if adb_installed.wait(timeout):
            adb_installed.clear()
        return False
    try:
        with _adb_server_request("host:track-devices") as sock:
            while True:
                if _ready_serials(_read_adb_block(sock, deadline)):
                    return True
    except socket.timeout:
        return False
    except OSError:
        time.sleep(max(0.0, min(deadline - time.monotonic(), 15)))  # the server is down
        return False


def pick_adb_device(serials):
    """Prefer the current serial, then the last address we connected to, then a
    device that has AirShare installed (not an emulator or another tablet), then
    a plain IP:port entry (stable for the session) over an mDNS service name."""
    if ADB_SERIAL in serials:
        return ADB_SERIAL
    last = load_config().get("last_address")
    if last in serials:
        return last
    if len(serials) > 1:
        for s in serials:
            res = adb("-s", s, "shell", f"pm path {AIRSHARE_PACKAGE}", device=False, timeout=10)
            if res.returncode == 0 and "package:" in res.stdout:
                return s
    for s in serials:
        if ":" in s and not s.startswith("adb-"):
            return s
    return serials[0] if serials else None


def read_adb_device_id():
    """The AirShare install id the app publishes for the shell (None if unknown)."""
    res = adb("shell", f"cat {shlex.quote(ANDROID_APP_DIR + '/.device_id')}", timeout=5)
    value = res.stdout.strip()
    return value if res.returncode == 0 and 0 < len(value) <= 64 and value.isprintable() else None


def airshare_apk_path():
    """Path of the installed AirShare APK on the phone, or None."""
    res = adb("shell", f"pm path {AIRSHARE_PACKAGE}", timeout=10)
    for line in res.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:") and line.endswith("base.apk"):
            return line[len("package:"):]
    for line in res.stdout.splitlines():
        if line.strip().startswith("package:"):
            return line.strip()[len("package:"):]
    return None


def provision_pin_over_adb():
    """Give the phone app the Mac's PIN through ADB (only the ADB shell may send
    this broadcast), so pairing needs no typing for ADB users."""
    res = adb("shell", f"am broadcast -n {AIRSHARE_RECEIVER} -a airshare.set_pin -f 32 "
                       f"--es pin {shlex.quote(get_pin())}", timeout=10)
    if res.returncode == 0 and RECEIVER_OK in res.stdout:
        if "updated" in res.stdout:
            print("[Pairing] Sent the PIN to the phone over ADB")
    elif res.returncode != 0:
        print(f"[Pairing] Couldn't send the PIN over ADB: {(res.stderr or res.stdout).strip()[:200]}")


def send_android_notification(title, message):
    adb("shell", f"cmd notification post -S bigtext -t {shlex.quote(title)} "
                 f"nothing_sync {shlex.quote(message)}", timeout=10)


# ── Config ──────────────────────────────────────────────────────────────────
_config_lock = threading.RLock()
_config_cache = None
_config_mtime = None


def _read_config_file():
    for path in (CONFIG_FILE, CONFIG_FILE + ".bak"):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
            print(f"[Config] {path} is not a JSON object; ignoring it")
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            print(f"[Config] {os.path.basename(path)} is unreadable ({e}); trying the backup")
    return {}


def load_config():
    """Cached; re-read only when the file changes (it can be edited by hand)."""
    global _config_cache, _config_mtime
    with _config_lock:
        try:
            mtime = os.stat(CONFIG_FILE).st_mtime_ns
        except OSError:
            mtime = None
        if _config_cache is None or mtime != _config_mtime:
            _config_cache = _read_config_file()
            _config_mtime = mtime
        return dict(_config_cache)


def save_config(config):
    """Atomic write (temp file + fsync + rename) with the previous copy kept as
    .bak: a crash mid-write used to truncate config.json and silently reset the
    PIN and the saved ADB address."""
    global _config_cache, _config_mtime
    with _config_lock:
        try:
            tmp = CONFIG_FILE + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(CONFIG_FILE):
                shutil.copyfile(CONFIG_FILE, CONFIG_FILE + ".bak")
                os.chmod(CONFIG_FILE + ".bak", 0o600)
            os.replace(tmp, CONFIG_FILE)
            _config_cache = dict(config)
            _config_mtime = os.stat(CONFIG_FILE).st_mtime_ns
        except OSError as e:
            print(f"[Config] Error saving config: {e}")


def update_config(**changes):
    with _config_lock:
        cfg = load_config()
        cfg.update(changes)
        save_config(cfg)
        return cfg


def generate_pin():
    return f"{secrets.randbelow(10 ** 6):06d}"


def get_pin():
    """The pairing PIN. Installs that never set one get a random 6-digit PIN
    (the old shared default "1234" let anyone on the Wi-Fi in)."""
    with _config_lock:
        pin = str(load_config().get("security_pin") or "").strip()
        if not pin:
            pin = generate_pin()
            update_config(security_pin=pin)
            print("[Security] Generated a new pairing PIN")
        return pin


def current_secret():
    return proto.pin_secret(get_pin())


def set_pin(new_pin):
    update_config(security_pin=new_pin)
    print("[Security] Pairing PIN changed")
    # Sessions were authenticated with the old PIN: drop them so the phone
    # re-pairs (automatically if it's on ADB).
    with peer_sessions_lock:
        sessions = list(peer_sessions.values())
    for s in sessions:
        s.close()
    if adb_link_up:
        threading.Thread(target=provision_pin_over_adb, daemon=True).start()


# ── Bonjour discovery ───────────────────────────────────────────────────────
def resolve_mdns_hostname(hostname):
    try:
        return socket.gethostbyname(hostname.rstrip("."))
    except OSError as e:
        print(f"[Bonjour] Failed to resolve hostname '{hostname}': {e}")
        return None


class BonjourManager(NSObject):
    def init(self):
        self = objc.super(BonjourManager, self).init()
        if self:
            self.discovered_devices = {}  # name -> (host, port, role)
            self.browser = None
            self.adb_browser = None
            self.service = None
            self.services_resolving = []
        return self

    def publishOnPort_(self, port):
        """Advertise this Mac (on the main thread, once the server is bound).
        The phone looks for "Mac" in the name (older apps) or role=mac in TXT."""
        if self.service:
            self.service.stop()
        self.service = NSNetService.alloc().initWithDomain_type_name_port_(
            "local.", "_nothing-share._tcp.", "Mac Nothing Share", int(port))
        self.service.setTXTRecordData_(NSNetService.dataFromTXTRecordDictionary_(
            {"role": b"mac", "proto": b"2", "name": MAC_NAME.encode("utf-8")[:60]}))
        self.service.setDelegate_(self)
        self.service.publish()

    def start(self):
        # 1. This Mac is advertised by publishOnPort_ when the server is up.
        # 2. Browse for phones (and other Macs)
        self.browser = NSNetServiceBrowser.alloc().init()
        self.browser.setDelegate_(self)
        self.browser.searchForServicesOfType_inDomain_("_nothing-share._tcp.", "local.")

        # 3. Browse for Android Wireless Debugging
        self.adb_browser = NSNetServiceBrowser.alloc().init()
        self.adb_browser.setDelegate_(self)
        self.adb_browser.searchForServicesOfType_inDomain_("_adb-tls-connect._tcp.", "local.")
        print("[Bonjour] Started advertising, browsing for nothing-share and adb-tls-connect...")

    def netServiceBrowser_didFindService_moreComing_(self, browser, service, more):
        print(f"[Bonjour] Found service: {service.name()} ({service.type()})")
        service.setDelegate_(self)
        self.services_resolving.append(service)
        service.resolveWithTimeout_(5.0)

    def netServiceBrowser_didRemoveService_moreComing_(self, browser, service, more):
        name = service.name()
        print(f"[Bonjour] Removed service: {name}")
        if self.discovered_devices.pop(name, None) is not None and app_delegate:
            app_delegate.update_menu()

    def netServiceDidResolveAddress_(self, service):
        host = service.hostName()
        port = service.port()
        stype = service.type()
        print(f"[Bonjour] Resolved {service.name()} ({stype}) to {host}:{port}")
        if service in self.services_resolving:
            self.services_resolving.remove(service)

        if "_adb-tls-connect" in stype:
            # Name resolution blocks, so it happens off the main thread. Only
            # connect when we have no ADB link: other people's phones on the
            # same network advertise this too.
            if not adb_link_up and host:
                threading.Thread(target=self._connect_adb, args=(host, port), daemon=True).start()
            return
        if self.service is not None and service.name() == self.service.name():
            return  # our own advertisement — don't list the Mac as a nearby phone
        role = "mac" if "mac" in service.name().lower() else "phone"
        try:
            txt = NSNetService.dictionaryFromTXTRecordData_(service.TXTRecordData()) or {}
            raw = txt.get("role")
            if raw is not None:
                role = bytes(raw).decode("utf-8", "replace") or role
        except Exception:
            pass
        self.discovered_devices[service.name()] = (host, port, role)
        if app_delegate:
            app_delegate.update_menu()

    @objc.python_method
    def _connect_adb(self, host, port):
        ip = resolve_mdns_hostname(host)
        if ip:
            print(f"[Bonjour ADB] Discovered Wireless Debugging at {ip}:{port}. Dynamic connect...")
            run_adb_connect_safe(f"{ip}:{port}")

    def netService_didNotPublish_(self, service, errorDict):
        print(f"[Bonjour Error] Publishing failed: {errorDict}")

    def netService_didNotResolve_(self, service, errorDict):
        print(f"[Bonjour Error] Resolution failed for {service.name()}: {errorDict}")
        if service in self.services_resolving:
            self.services_resolving.remove(service)


def bonjour_peers(role=None):
    if not bonjour_manager:
        return []
    return [(name, host, port, r) for name, (host, port, r) in dict(bonjour_manager.discovered_devices).items()
            if role is None or r == role]


# ── Duplex LAN session ──────────────────────────────────────────────────────
class PeerSession:
    """One authenticated, encrypted phone<->Mac session.

    send() never blocks: messages go through a per-session writer thread, so a
    stalled phone can't freeze the clipboard watcher, the heartbeat or the
    reader of another session. heartbeat_loop decides when the link is dead."""

    def __init__(self, channel, hello, addr):
        self.channel = channel
        self.addr = addr
        self.name = clean_label(hello.get("name"), 40) or "Nothing Phone"
        self.key = clean_label(hello.get("id"), 64) or self.name
        self.app_version = clean_label(hello.get("app"), 20)
        port = hello.get("filePort", LAN_PORT)
        self.file_port = port if isinstance(port, int) and 0 < port < 65536 else LAN_PORT
        self.clip_sync = bool(hello.get("clipSync", True))
        # Through the ADB reverse tunnel the peer is 127.0.0.1, which is no use
        # for opening a file transfer back to the phone.
        self.via_adb = addr[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
        self.idle = False  # the phone's screen is off (it tells us)
        self.last_rx = time.monotonic()
        self.pinged_at = None  # when we asked for a sign of life still to come
        self.alive = True
        self._queue = queue.Queue(maxsize=512)
        threading.Thread(target=self._write_loop, daemon=True, name="session-writer").start()

    def send(self, msg):
        if not self.alive:
            return False
        try:
            self._queue.put_nowait(msg)
            return True
        except queue.Full:
            print(f"[Session] {self.name} isn't reading; dropping the session")
            self.close()
            return False

    def heard(self):
        self.last_rx = time.monotonic()
        self.pinged_at = None

    def probe(self):
        """Ask for a sign of life: heartbeat_loop drops the session if none comes
        within PONG_TIMEOUT."""
        if self.pinged_at is None:
            self.pinged_at = time.monotonic()  # before sending: the pong clears it
            self.send({"type": "ping"})
            _heartbeat_wake.set()

    def _write_loop(self):
        while self.alive:
            msg = self._queue.get()
            if msg is None:
                break
            try:
                self.channel.send_json(msg)
            except Exception as e:
                if self.alive:
                    print(f"[Session] Send to {self.name} failed: {e}")
                self.close()
                break

    def close(self):
        if not self.alive:
            return
        self.alive = False
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self.channel.close()
        unregister_session(self)


def register_session(session):
    with peer_sessions_lock:
        previous = peer_sessions.get(session.key)
        peer_sessions[session.key] = session
    # The phone reconnected (Wi-Fi roam, app restart) before its old socket timed
    # out — retire the stale one now rather than leaking it.
    if previous is not None and previous is not session:
        previous.close()
    link = "ADB tunnel" if session.via_adb else f"Wi-Fi {session.addr[0]}"
    print(f"[Session] {session.name} connected ({link}, app {session.app_version or '?'})")
    if app_delegate:
        app_delegate.device_model = session.name
    session.send({"type": "hello", "name": MAC_NAME, "app": APP_VERSION, "adb": session_has_adb(session),
                  "idle": True})
    _heartbeat_wake.set()
    remember_phone(session)
    refresh_connection_state()
    on_link_up()


def remember_phone(session):
    """Where to find the phone while it isn't connected (see knock_phone)."""
    if session.via_adb:
        return
    phone = {"name": session.name, "ip": session.addr[0], "port": session.file_port}
    if load_config().get("last_phone") != phone:
        update_config(last_phone=phone)


def unregister_session(session):
    with peer_sessions_lock:
        removed = peer_sessions.get(session.key) is session
        if removed:
            del peer_sessions[session.key]
    if removed:
        print(f"[Session] Closed session with {session.name}")
        release_mouse_button()
        refresh_connection_state()


def live_sessions():
    with peer_sessions_lock:
        return [s for s in peer_sessions.values() if s.alive]


def has_live_session():
    return bool(live_sessions())


def phone_link_up():
    return adb_link_up or has_live_session()


def phone_is_idle():
    """The phone said its screen is off."""
    sessions = live_sessions()
    return bool(sessions) and all(s.idle for s in sessions)


def adb_targets_session_phone():
    """True unless the ADB device is known to be a different phone than the one
    holding the Wi-Fi session."""
    sessions = live_sessions()
    if not sessions or not ADB_DEVICE_ID:
        return True
    return any(s.key == ADB_DEVICE_ID for s in sessions)


def session_has_adb(session):
    return adb_link_up and (not ADB_DEVICE_ID or session.key == ADB_DEVICE_ID)


def links_description():
    sessions = live_sessions()
    parts = []
    if any(not s.via_adb for s in sessions):
        parts.append("Wi-Fi")
    if adb_link_up or any(s.via_adb for s in sessions):
        parts.append("ADB")
    return " + ".join(parts)


def push_to_phones(msg, clip=False):
    """Queue a message on every live session (only those with clipboard sync
    switched on, for clips). True if at least one session took it."""
    delivered = False
    for s in live_sessions():
        if clip and not s.clip_sync:
            continue
        if s.send(msg):
            delivered = True
            if s.idle:
                s.probe()  # the phone wakes for this message anyway: is it still there?
    return delivered


def broadcast_status():
    for s in live_sessions():
        s.send({"type": "status", "adb": session_has_adb(s)})


def refresh_connection_state():
    if app_delegate:
        app_delegate.set_connected(phone_link_up())
    if not phone_link_up():
        focus.phone_state = None


def on_link_up():
    """A path to the phone just opened: deliver what queued up meanwhile."""
    threading.Thread(target=_on_link_up_worker, daemon=True).start()


def _on_link_up_worker():
    time.sleep(1.0)  # let the phone finish its own hello first
    clipsync.flush_pending()
    outbox.kick()


_heartbeat_wake = threading.Event()  # a session appeared, was probed, or changed pace


def check_session(session, now):
    """Ping a session that has been quiet, or drop it if the last ping went
    unanswered. Returns the seconds until it needs another look (None: gone)."""
    if session.pinged_at is not None:
        left = session.pinged_at + PONG_TIMEOUT - now
        if left > 0:
            return left
        print(f"[Session] {session.name} timed out (no answer)")
        session.close()
        return None
    left = session.last_rx + (IDLE_HEARTBEAT_INTERVAL if session.idle else HEARTBEAT_INTERVAL) - now
    if left > 0:
        return left
    session.probe()
    return PONG_TIMEOUT


def heartbeat_loop():
    """Find silently dropped links. Sleeps until a session is due, and doesn't
    run at all while no phone is connected."""
    while True:
        _heartbeat_wake.clear()
        now = time.monotonic()
        waits = [w for w in (check_session(s, now) for s in live_sessions()) if w is not None]
        _heartbeat_wake.wait(min(waits) if waits else None)


# ── Sleep, wake and knocking ────────────────────────────────────────────────
# Until this time (awake seconds) new sessions are refused: the phone would
# reconnect in the moment between our goodbye and the Mac actually sleeping, and
# then hold a dead link.
_going_to_sleep_until = 0.0
_knock_lock = threading.Lock()
_last_knock = float("-inf")


def mac_will_sleep():
    global _going_to_sleep_until
    print("[Power] Mac is going to sleep; closing sessions")
    _going_to_sleep_until = time.monotonic() + 20
    for s in live_sessions():
        s.close()


def mac_did_wake():
    global _going_to_sleep_until
    print("[Power] Mac woke up; checking links")
    _going_to_sleep_until = 0.0
    for s in live_sessions():
        s.probe()
    if adb_bridge:
        adb_bridge.ping()
    # Wi-Fi takes a few seconds to come back, so keep trying for a while.
    knock_phone_soon(delays=(1, 4, 10), min_interval=0)


def knock_phone(delays=(0,)):
    """Get a phone that isn't connected to reconnect now. With its screen off it
    retries only every few minutes, but an incoming connection wakes it (see
    "Knocking" in PROTOCOL.md). Waits delays[i] seconds before each try."""
    for delay in delays:
        time.sleep(delay)
        if has_live_session():
            return
        for _, ip, port in phone_lan_targets():
            try:
                socket.create_connection((ip, port), timeout=3).close()
            except OSError:
                pass


def knock_phone_soon(delays=(0,), min_interval=30):
    """knock_phone in the background, at most once per min_interval seconds."""
    global _last_knock
    now = time.monotonic()
    with _knock_lock:
        if has_live_session() or now - _last_knock < min_interval:
            return
        _last_knock = now
    threading.Thread(target=knock_phone, args=(delays,), daemon=True).start()


# ── TCP server: authentication, sessions, incoming files ────────────────────
auth_throttle = proto.AuthThrottle()
_connection_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
# One address can't take every slot (together with the handshake deadline this
# keeps a misbehaving device on the Wi-Fi from locking the phone out).
MAX_CONNECTIONS_PER_ADDRESS = 8
_per_address = {}
_per_address_lock = threading.Lock()


def _release_address(ip):
    with _per_address_lock:
        count = _per_address.get(ip, 0) - 1
        if count > 0:
            _per_address[ip] = count
        else:
            _per_address.pop(ip, None)


def _listen_on(port):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(('0.0.0.0', port))
        server.listen(16)
        return server
    except OSError:
        server.close()
        raise


def port_owner(port):
    """Name of the app listening on a TCP port, for the "port in use" notice."""
    try:
        res = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fc"],
                             capture_output=True, text=True, timeout=5)
        names = [line[1:] for line in res.stdout.splitlines() if line.startswith("c")]
        return names[0] if names else None
    except Exception:
        return None


def bind_lan_server(sleep=time.sleep):
    """Listen on LAN_PORT, or on a fallback port when another app holds it.
    LAN_PORT is retried for a few seconds first: right after a relaunch the
    previous instance may still be letting go of it."""
    global lan_port
    backoff = 1
    attempt = 0
    while True:
        attempt += 1
        try:
            server = _listen_on(LAN_PORT)
            lan_port = LAN_PORT
            return server
        except OSError as e:
            error = e
        if attempt >= 3:
            for port in LAN_PORT_FALLBACKS:
                try:
                    server = _listen_on(port)
                except OSError:
                    continue
                lan_port = port
                owner = port_owner(LAN_PORT) or "Another app"
                print(f"[TCP Server] Port {LAN_PORT} is taken ({owner}); using port {port}")
                send_mac_notification(
                    "Nothing AirShare",
                    f"{owner} is using port {LAN_PORT}, so AirShare uses port {port}. Your phone finds it "
                    f"automatically; with a Manual Mac IP, set the phone's Mac Command Port to {port}.")
                return server
        print(f"[TCP Server] Bind failed ({error}); retrying in {backoff}s")
        sleep(backoff)
        backoff = min(backoff * 2, 30)


def mac_tcp_server_loop():
    server = bind_lan_server()
    print(f"[TCP Server] Listening for sessions and transfers on port {lan_port}")
    if bonjour_manager:
        bonjour_manager.performSelectorOnMainThread_withObject_waitUntilDone_("publishOnPort:", lan_port, False)
    if ADB_SERIAL:  # a tunnel set up before the bind points at the old port
        adb("reverse", f"tcp:{ADB_REVERSE_PORT}", f"tcp:{lan_port}")
    knock_phone_soon(delays=(2, 6))

    while True:
        try:
            conn, addr = server.accept()
        except OSError:
            time.sleep(1)
            continue
        ip = addr[0]
        with _per_address_lock:
            if _per_address.get(ip, 0) >= MAX_CONNECTIONS_PER_ADDRESS:
                proto.close_socket(conn)
                continue
            _per_address[ip] = _per_address.get(ip, 0) + 1
        if not _connection_slots.acquire(blocking=False):
            _release_address(ip)
            proto.close_socket(conn)  # flood protection: bounded thread count
            continue
        threading.Thread(target=_serve_connection, args=(conn, addr), daemon=True).start()


def _serve_connection(conn, addr):
    try:
        handle_mac_incoming_connection(conn, addr)
    finally:
        _connection_slots.release()
        _release_address(addr[0])


def handle_mac_incoming_connection(conn, addr):
    ip = addr[0]
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(proto.HANDSHAKE_TIMEOUT)
        first = proto.recv_exact(conn, 4)
        if first != proto.MAGIC:
            # A pre-2.11 phone starts with a big-endian length (0x00…) or a
            # binary trackpad byte; anything else is just noise on the port.
            if first[0] in (0, 1, 2):
                print(f"[TCP Server] Refused a pre-v2.11 AirShare app at {ip}")
                notify_rate_limited(("legacy", ip), 3600, "Nothing AirShare",
                                    "Your phone's AirShare app is out of date. Install v2.11 on the "
                                    "phone to keep Wi-Fi sync working.")
            return
        try:
            channel, purpose = proto.server_handshake(conn, current_secret(), first_bytes=first,
                                                      busy=auth_throttle.is_locked(ip))
        except proto.AuthError:
            lock = auth_throttle.failure(ip)
            print(f"[Security] Wrong PIN from {ip}" + (f"; locked out for {lock:.0f}s" if lock else ""))
            notify_rate_limited(("auth", ip), 600, "Nothing AirShare",
                                f"A device at {ip} tried to connect with the wrong PIN. If it's your "
                                "phone, enter the PIN shown under PIN in the AirShare menu.")
            return
        except proto.BusyError:
            return
        auth_throttle.success(ip)
        if purpose == proto.PURPOSE_SESSION:
            if time.monotonic() < _going_to_sleep_until:
                return
            run_session(channel, addr)
        else:
            receive_file_from_peer(channel, ip)
    except (ConnectionError, OSError, proto.ProtocolError) as e:
        print(f"[TCP Server] Connection from {ip} ended: {e}")
    except Exception as e:
        print(f"[TCP Server] Error handling {ip}: {e!r}")
    finally:
        proto.close_socket(conn)


def run_session(channel, addr):
    channel.sock.settimeout(PONG_TIMEOUT)
    for _ in range(64):  # tolerate a stray trackpad frame racing ahead of hello
        ftype, body = channel.recv()
        if ftype == proto.FRAME_JSON:
            break
    else:
        raise proto.ProtocolError("session never sent hello")
    hello = proto.parse_json(body)
    if hello.get("type") != "hello":
        raise proto.ProtocolError("session didn't start with hello")
    # heartbeat_loop notices dead links; this is only a backstop.
    channel.sock.settimeout(2 * IDLE_HEARTBEAT_INTERVAL)
    session = PeerSession(channel, hello, addr)
    register_session(session)
    try:
        while session.alive:
            ftype, body = channel.recv()
            session.heard()
            if ftype == proto.FRAME_MOVE and len(body) >= 8:
                move_mouse(*struct.unpack("!ff", body[:8]))
            elif ftype == proto.FRAME_SCROLL and len(body) >= 8:
                scroll_wheel(*struct.unpack("!ff", body[:8]))
            elif ftype == proto.FRAME_JSON:
                try:
                    msg = proto.parse_json(body)
                except proto.ProtocolError as e:
                    print(f"[Session] Skipping a malformed message: {e}")
                    continue
                handle_session_message(session, msg)
    except (ConnectionError, OSError, proto.ProtocolError) as e:
        if session.alive:
            print(f"[Session] {session.name} disconnected: {e}")
    finally:
        session.close()


def handle_session_message(session, msg):
    mtype = msg.get("type")
    if mtype == "ping":
        session.send({"type": "pong"})
    elif mtype == "pong":
        pass  # any message counts as a sign of life (session.heard)
    elif mtype == "idle":
        session.idle = bool(msg.get("on"))
        _heartbeat_wake.set()
    elif mtype == "clip":
        clipsync.receive_from_phone(msg, via="Wi-Fi" if not session.via_adb else "ADB tunnel", session=session)
    elif mtype == "clip_ack":
        clipsync.acked(str(msg.get("id", "")))
    elif mtype == "battery":
        level, charging = msg.get("level"), msg.get("charging", False)
        if isinstance(level, int) and 0 <= level <= 100 and app_delegate:
            app_delegate.update_battery_level_charging(level, bool(charging))
    elif mtype == "dnd":
        phone_dnd_changed(bool(msg.get("on", False)))
    elif mtype == "prefs":
        session.clip_sync = bool(msg.get("clipSync", session.clip_sync))
        print(f"[Session] {session.name} clipboard sync {'on' if session.clip_sync else 'off'}")
    elif mtype == "hello":
        session.name = clean_label(msg.get("name"), 40) or session.name
    elif mtype == "media_key":
        simulate_media_key(str(msg.get("key")))
    elif mtype == "mouse_click":
        click_mouse()
    elif mtype == "mouse_right_click":
        right_click_mouse()
    elif mtype == "mouse_down":
        set_mouse_button(True)
    elif mtype == "mouse_up":
        set_mouse_button(False)
    elif mtype == "mouse_move":  # JSON fallback
        move_mouse(float(msg.get("dx", 0.0)), float(msg.get("dy", 0.0)))
    elif mtype == "scroll":
        scroll_wheel(float(msg.get("dx", 0.0)), float(msg.get("dy", 0.0)))


# ── Files: naming, routing and atomic saving ────────────────────────────────
def safe_filename(name, default="file.bin"):
    """Reduce a peer-supplied file name to a plain basename so it can't escape the
    destination folder ('../../.zshrc') or hide itself with a leading dot."""
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = "".join(c for c in name if c >= " " and c != "\x7f").strip().lstrip(".")
    if not name:
        return default
    base, ext = os.path.splitext(name)
    return base[:200] + ext[:20]


def unique_path(dest_dir, filename):
    """Return dest_dir/filename, adding _1, _2... until it doesn't collide."""
    dest_path = os.path.join(dest_dir, filename)
    base, ext = os.path.splitext(filename)
    counter = 1
    while os.path.exists(dest_path):
        dest_path = os.path.join(dest_dir, f"{base}_{counter}{ext}")
        counter += 1
    return dest_path


def destination_dir(filename):
    """Same routing whichever way the file arrived (ADB or Wi-Fi used to differ)."""
    ext = os.path.splitext(filename)[1].lower()
    if ext in IMAGE_EXTENSIONS:
        return PICTURES_DROP
    if ext in DOCUMENT_EXTENSIONS:
        return DOCUMENTS_DROP
    return DROP_ZONE_MAC


def reserve_part_file(dest_dir):
    """A hidden scratch file next to the destination so the final step is an
    atomic same-directory rename (watchers ignore dot-files)."""
    os.makedirs(dest_dir, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix=".airshare-", suffix=".part", dir=dest_dir)
    os.close(fd)
    return path


_save_lock = threading.Lock()


def finalize_received_file(part_path, filename, sender):
    """Move a complete, verified part file into place and announce it."""
    global LAST_RECEIVED_FILE
    dest_dir = os.path.dirname(part_path)
    with _save_lock:  # picking a free name and taking it must be one step
        final_path = unique_path(dest_dir, filename)
        ignore_drop_path(final_path)
        os.replace(part_path, final_path)
    print(f"[Files] Saved {os.path.basename(final_path)} to {dest_dir}")
    threading.Thread(target=lambda: subprocess.run(["mdimport", final_path], capture_output=True, timeout=30),
                     daemon=True).start()
    LAST_RECEIVED_FILE = final_path
    if app_delegate:
        app_delegate.update_menu()
    send_mac_notification("Nothing AirShare",
                          f"Received {os.path.basename(final_path)} from {sender} "
                          f"(in {os.path.basename(os.path.dirname(dest_dir)) if dest_dir != DROP_ZONE_MAC else 'NothingDrop'})")
    return final_path


# Files we wrote into a watched folder ourselves (received from the phone). The
# drop-folder watcher skips these so they don't bounce straight back to the phone.
_ignored_drop_paths = {}
_ignored_drop_lock = threading.Lock()


def ignore_drop_path(path, ttl=600):
    now = time.time()
    with _ignored_drop_lock:
        for p_, expiry in list(_ignored_drop_paths.items()):
            if expiry < now:
                del _ignored_drop_paths[p_]
        _ignored_drop_paths[os.path.realpath(path)] = now + ttl


def is_ignored_drop_path(path):
    with _ignored_drop_lock:
        expiry = _ignored_drop_paths.get(os.path.realpath(path))
    return expiry is not None and expiry > time.time()


# ── Incoming Wi-Fi transfers (phone → Mac) ──────────────────────────────────
class PromptHelper(NSObject):
    """Native Accept/Decline dialog. The old one went through System Events,
    which needs an Automation permission the bundled app never asks for — so
    Wi-Fi transfers to the Mac could be declined without any dialog showing."""

    def runAcceptPrompt_(self, ctx):
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        alert = NSAlert.alloc().init()
        alert.setMessageText_(ctx["title"])
        alert.setInformativeText_(ctx["text"])
        alert.addButtonWithTitle_("Accept")
        alert.addButtonWithTitle_("Decline")
        timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            ctx["timeout"], self, "promptTimedOut:", None, False)
        NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSModalPanelRunLoopMode)
        response = alert.runModal()
        timer.invalidate()
        # NSAlertFirstButtonReturn = 1000; abortModal (the timer) = NSModalResponseAbort
        ctx["answer"] = "accept" if response == 1000 else "timeout" if response == -1001 else "decline"

    def promptTimedOut_(self, timer):
        NSApplication.sharedApplication().abortModal()


prompt_helper = PromptHelper.alloc().init()
_prompt_lock = threading.Lock()


def ask_user_to_accept(sender, filename, size, timeout=100.0):
    """"accept", "decline" or "timeout" (nobody answered)."""
    ctx = {"title": "Incoming file",
           "text": f"{sender} wants to send you:\n\n{filename}\n{format_size(size)}",
           "timeout": timeout, "answer": "timeout"}
    with _prompt_lock:  # one dialog at a time instead of stacking them
        prompt_helper.performSelectorOnMainThread_withObject_waitUntilDone_("runAcceptPrompt:", ctx, True)
    return ctx["answer"]


def format_size(size):
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0


@keep_mac_awake("Receiving a file from the phone")
def receive_file_from_peer(channel, ip):
    channel.sock.settimeout(30)
    offer = channel.recv_json()
    size = offer.get("size")
    if offer.get("type") != "offer" or not isinstance(size, int) or size < 0:
        channel.send_json({"type": "decline", "reason": "invalid"})
        return
    filename = safe_filename(offer.get("name"))
    sender = clean_label(offer.get("sender"), 64) or ip
    dest_dir = destination_dir(filename)
    os.makedirs(dest_dir, exist_ok=True)
    if size > shutil.disk_usage(dest_dir).free - 200 * 1024 * 1024:
        channel.send_json({"type": "decline", "reason": "storage"})
        send_mac_notification("Nothing AirShare", f"Not enough space to receive {filename} from {sender}.")
        return
    print(f"[Files] {sender} offers {filename} ({size} bytes)")
    answer = ask_user_to_accept(sender, filename, size)
    if answer != "accept":
        # "timeout" tells the phone to keep the file queued and offer it later;
        # only a real Decline drops it.
        channel.send_json({"type": "decline", "reason": "timeout" if answer == "timeout" else "user"})
        print(f"[Files] Transfer {'not answered' if answer == 'timeout' else 'declined'}")
        return
    channel.send_json({"type": "accept"})
    part = reserve_part_file(dest_dir)
    try:
        with open(part, "wb") as f:
            proto.receive_file_data(channel, size, f, io_timeout=60)
            f.flush()
            os.fsync(f.fileno())
        final_path = finalize_received_file(part, filename, sender)
    except Exception as e:
        remove_quietly(part)
        print(f"[Files] Receiving {filename} failed: {e}")
        send_mac_notification("Nothing AirShare", f"Receiving {filename} from {sender} failed.")
        try:
            channel.send_json({"type": "error", "reason": str(e)[:200]})
        except OSError:
            pass
        return
    channel.send_json({"type": "saved", "name": os.path.basename(final_path)})


# ── Outgoing transfers (Mac → phone) ────────────────────────────────────────
@keep_mac_awake("Sending a file to the phone")
def lan_send_file(local_path, host, port, label):
    """One authenticated transfer. Returns TransferResult; raises on network,
    PIN or protocol errors so the caller can try the next route."""
    size = os.path.getsize(local_path)
    name = os.path.basename(local_path)
    with socket.create_connection((host, port), timeout=6) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        channel = proto.client_handshake(sock, current_secret(), proto.PURPOSE_FILE)
        send_mac_notification("Nothing AirShare", f"Waiting for {label} to accept {name}…")
        with open(local_path, "rb") as f:
            return proto.send_file(channel, f, name, size, MAC_NAME)


def phone_lan_targets():
    """Where the phone's file server can be reached: its live session's address
    first (authenticated, so it's really our phone), then Bonjour, then where it
    was last connected from."""
    targets, seen = [], set()
    for s in live_sessions():
        if not s.via_adb and (s.addr[0], s.file_port) not in seen:
            seen.add((s.addr[0], s.file_port))
            targets.append((s.name, s.addr[0], s.file_port))
    for name, host, port, _ in bonjour_peers(role="phone"):
        ip = resolve_mdns_hostname(host) if host else None
        if ip and (ip, port) not in seen:
            seen.add((ip, port))
            targets.append((name, ip, port))
    last = load_config().get("last_phone")
    if isinstance(last, dict) and last.get("ip") and isinstance(last.get("port"), int):
        if (last["ip"], last["port"]) not in seen:
            targets.append((clean_label(last.get("name"), 40) or "Your phone", last["ip"], last["port"]))
    return targets


@keep_mac_awake("Sending a file to the phone")
def push_file_over_adb(local_path):
    """Silent push into the phone's Download/NothingDrop. Pushed under a hidden
    temp name, size-checked, then renamed to a free name (it used to overwrite
    a same-named file) and indexed so it shows up in Files/Photos."""
    name = safe_filename(os.path.basename(local_path))
    base, ext = os.path.splitext(name)
    size = os.path.getsize(local_path)
    tmp_remote = f"{DROP_ZONE_ANDROID}/.airshare-{uuid.uuid4().hex}.part"
    adb("shell", f"mkdir -p {shlex.quote(DROP_ZONE_ANDROID)}")
    res = adb("push", local_path, tmp_remote, timeout=120 + size / (1024 * 1024))
    if res.returncode != 0:
        print(f"[Sync] ADB push of {name} failed: {(res.stderr or res.stdout).strip()[:200]}")
        adb("shell", f"rm -f {shlex.quote(tmp_remote)}")
        return None
    q = shlex.quote
    script = (f"t={q(tmp_remote)}; s=$(stat -c %s \"$t\") || exit 3; [ \"$s\" = {size} ] || {{ rm -f \"$t\"; exit 4; }}; "
              f"d={q(DROP_ZONE_ANDROID)}; f=\"$d\"/{q(name)}; i=1; "
              f"while [ -e \"$f\" ]; do f=\"$d\"/{q(base)}-$i{q(ext) if ext else ''}; i=$((i+1)); done; "
              f"mv \"$t\" \"$f\" && echo \"$f\"")
    res = adb("shell", script)
    final_remote = res.stdout.strip().splitlines()[-1] if res.returncode == 0 and res.stdout.strip() else ""
    if not final_remote:
        print(f"[Sync] ADB push of {name} couldn't be verified (exit {res.returncode})")
        adb("shell", f"rm -f {shlex.quote(tmp_remote)}")
        return None
    adb("shell", f"am broadcast -n {AIRSHARE_RECEIVER} -a airshare.scan -f 32 --es path {shlex.quote(final_remote)}")
    return final_remote


class MacOutbox:
    """Files that couldn't reach the phone; retried whenever a link comes up."""

    MAX_ITEMS = 50

    def __init__(self):
        self.lock = threading.Lock()
        self.items = []
        self.running = False

    def add(self, path):
        with self.lock:
            if path not in self.items:
                self.items = (self.items + [path])[-self.MAX_ITEMS:]

    def __len__(self):
        with self.lock:
            return len(self.items)

    def kick(self):
        with self.lock:
            if self.running or not self.items:
                return
            self.running = True
            batch, self.items = self.items, []
        try:
            for path in batch:
                if os.path.exists(path):
                    send_file_to_phone(path, notify_title="Delivered")
        finally:
            with self.lock:
                self.running = False


outbox = MacOutbox()
_sends_in_flight = set()
_sends_lock = threading.Lock()


def send_file_to_phone(local_path, notify_title="Received", queue_if_offline=True):
    """Deliver a Mac file to the phone over whichever link works: a silent ADB
    push, else an authenticated Wi-Fi transfer the phone accepts. If neither is
    reachable the file waits in the outbox until the phone comes back."""
    real = os.path.realpath(local_path)
    with _sends_lock:
        if real in _sends_in_flight:
            return False
        _sends_in_flight.add(real)
    try:
        return _send_file_to_phone(local_path, notify_title, queue_if_offline)
    finally:
        with _sends_lock:
            _sends_in_flight.discard(real)


def _send_file_to_phone(local_path, notify_title, queue_if_offline):
    filename = os.path.basename(local_path)
    adb_first = adb_link_up and adb_targets_session_phone()
    if adb_first and _push_over_adb_and_notify(local_path, notify_title):
        return True
    for label, host, port in phone_lan_targets():
        try:
            result = lan_send_file(local_path, host, port, label)
        except proto.AuthError:
            print(f"[Sync] {label} has a different PIN; can't send {filename} over Wi-Fi")
            continue
        except (OSError, proto.ProtocolError) as e:
            print(f"[Sync] Wi-Fi send of {filename} to {label} failed: {e}")
            continue
        if result.ok:
            print(f"[Sync] Sent {filename} to {label} over Wi-Fi")
            send_mac_notification("Nothing AirShare", f"Sent {filename} to {label}.")
            return True
        if result.outcome == proto.TransferResult.DECLINED:
            send_mac_notification("Nothing AirShare", f"{label} declined {filename}.")
        else:
            send_mac_notification("Nothing AirShare", f"{label} couldn't save {filename}: {result.detail}")
        return False
    if adb_link_up and not adb_first and _push_over_adb_and_notify(local_path, notify_title):
        return True
    if queue_if_offline:
        outbox.add(local_path)
        print(f"[Sync] Phone unreachable; queued {filename}")
        send_mac_notification("Nothing AirShare", f"Phone not reachable — {filename} will be sent when it reconnects.")
    else:
        send_mac_notification("Nothing AirShare", f"Couldn't send {filename}: phone not reachable.")
    return False


def _push_over_adb_and_notify(local_path, notify_title):
    filename = os.path.basename(local_path)
    if not push_file_over_adb(local_path):
        return False
    print(f"[Sync] Pushed to phone over ADB: {filename}")
    send_android_notification("Nothing Drop", f"{notify_title}: {filename}")
    send_mac_notification("Nothing AirShare", f"Sent {filename} to your phone.")
    return True


def send_file_to_named_device(local_path, device_name):
    """'Send File' next to a device under Nearby Devices."""
    entry = bonjour_manager.discovered_devices.get(device_name) if bonjour_manager else None
    if not entry:
        send_mac_notification("Nothing AirShare", f"{device_name} is no longer nearby.")
        return
    host, port, _ = entry
    ip = resolve_mdns_hostname(host) if host else None
    filename = os.path.basename(local_path)
    try:
        result = lan_send_file(local_path, ip or host, port, device_name)
    except proto.AuthError:
        send_mac_notification("Nothing AirShare", f"{device_name} uses a different PIN.")
        return
    except proto.VersionError:
        send_mac_notification("Nothing AirShare", f"{device_name} runs an older AirShare. Update it to v2.11.")
        return
    except (OSError, proto.ProtocolError) as e:
        send_mac_notification("Nothing AirShare", f"Couldn't send {filename} to {device_name}: {e}")
        return
    if result.ok:
        send_mac_notification("Nothing AirShare", f"Sent {filename} to {device_name}.")
    elif result.outcome == proto.TransferResult.DECLINED:
        send_mac_notification("Nothing AirShare", f"{device_name} declined {filename}.")
    else:
        send_mac_notification("Nothing AirShare", f"{device_name} couldn't save {filename}: {result.detail}")


# ── Folder watchers: ~/NothingDrop → phone, AirDrop forwarding ─────────────
def wait_until_file_settles(path, interval=1.0, timeout=900):
    """Block until a file's size and mtime stop changing (still being copied or
    AirDropped). Returns False if it disappears or never settles."""
    deadline = time.time() + timeout
    try:
        last = (os.path.getsize(path), os.path.getmtime(path))
        while time.time() < deadline:
            time.sleep(interval)
            now = (os.path.getsize(path), os.path.getmtime(path))
            if now == last:
                return True
            last = now
    except OSError:
        return False
    return False


class _WatchedFolder(FileSystemEventHandler):
    """Handles files created *or renamed into* a folder exactly once (apps that
    save via temp file + rename used to be missed)."""

    def __init__(self, folder):
        super().__init__()
        self.folder = os.path.realpath(folder)
        self.in_flight = set()
        self.lock = threading.Lock()

    def on_created(self, event):
        if not event.is_directory:
            self._consider(event.src_path)

    def on_moved(self, event):
        if not event.is_directory:
            self._consider(event.dest_path)

    def _consider(self, path):
        real = os.path.realpath(path)
        name = os.path.basename(real)
        if (os.path.dirname(real) != self.folder or name.startswith(".")
                or name.lower().endswith(TEMP_SUFFIXES) or is_ignored_drop_path(real)):
            return
        with self.lock:
            if real in self.in_flight:
                return
            self.in_flight.add(real)
        threading.Thread(target=self._run, args=(real,), daemon=True).start()

    def _run(self, path):
        try:
            self.handle(path)
        except Exception as e:
            print(f"[Watcher] {os.path.basename(path)}: {e}")
        finally:
            with self.lock:
                self.in_flight.discard(path)

    def handle(self, path):
        raise NotImplementedError


class MacDropHandler(_WatchedFolder):
    def handle(self, path):
        print(f"[Drop] New local file detected: {os.path.basename(path)}")
        if wait_until_file_settles(path):
            send_file_to_phone(path)


_libc = ctypes.CDLL(None, use_errno=True)
_libc.getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                           ctypes.c_uint32, ctypes.c_int]
_libc.getxattr.restype = ctypes.c_ssize_t


def read_xattr(path, name, limit=1024):
    """An extended attribute as text, or None. (Every new download is checked, so
    this doesn't start an `xattr` process each time.)"""
    buf = ctypes.create_string_buffer(limit)
    size = _libc.getxattr(os.fsencode(path), name.encode("ascii"), buf, limit, 0, 0)
    return buf.raw[:size].decode("utf-8", "replace") if size >= 0 else None


class DownloadsAirDropHandler(_WatchedFolder):
    def handle(self, path):
        time.sleep(0.5)  # give macOS a moment to write the quarantine attribute
        if not self.is_airdrop_file(path):
            return
        filename = os.path.basename(path)
        print(f"[AirDrop Forwarder] Detected iOS AirDropped file: {filename}")
        if not wait_until_file_settles(path):
            return
        send_mac_notification("AirDrop Forwarder", f"Forwarding {filename} to your phone")
        send_file_to_phone(path, notify_title="Received from iOS")

    @staticmethod
    def is_airdrop_file(filepath):
        # The quarantine agent for AirDropped files is "sharingd" on current
        # macOS (older releases wrote "AirDrop").
        fields = (read_xattr(filepath, "com.apple.quarantine") or "").split(";")
        return len(fields) >= 3 and fields[2] in ("sharingd", "AirDrop")


# ── Phone → Mac over ADB (the phone's ToMac queue) ──────────────────────────
_pulls_in_flight = set()
_pulls_lock = threading.Lock()


def schedule_pull(remote_name, attempt=0):
    if not remote_name or "/" in remote_name or remote_name.startswith("."):
        return
    with _pulls_lock:
        if remote_name in _pulls_in_flight:
            return  # already being pulled (the list is re-sent after reconnects)
        _pulls_in_flight.add(remote_name)
    threading.Thread(target=_pull_worker, args=(remote_name, attempt), daemon=True).start()


def _pull_worker(remote_name, attempt):
    try:
        done = pull_file_from_android(remote_name)
    except Exception as e:
        print(f"[Drop] Error pulling {remote_name}: {e}")
        done = None
    finally:
        with _pulls_lock:
            _pulls_in_flight.discard(remote_name)
    if done is None and attempt < 3 and adb_link_up:
        threading.Timer(10.0 * (attempt + 1), schedule_pull, args=(remote_name, attempt + 1)).start()


@keep_mac_awake("Receiving a file from the phone")
def pull_file_from_android(remote_name):
    """True when stored (and removed from the phone), False if the file is gone,
    None on a transient failure (retried). The phone's copy is only deleted
    after ours is complete and safely in place — it used to be deleted first."""
    remote_path = f"{ANDROID_TO_MAC}/{remote_name}"
    filename = safe_filename(remote_name)
    st = adb("shell", f"stat -c %s {shlex.quote(remote_path)}", timeout=10)
    if st.returncode != 0:
        if "No such file" in st.stdout + st.stderr:
            return False
        return None
    try:
        remote_size = int(st.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    part = reserve_part_file(destination_dir(filename))
    try:
        res = adb("pull", remote_path, part, timeout=120 + remote_size / (1024 * 1024))
        if res.returncode != 0:
            print(f"[Drop] Failed to pull {filename}: {(res.stderr or res.stdout).strip()[:200]}")
            remove_quietly(part)
            return None
        if os.path.getsize(part) != remote_size:
            print(f"[Drop] {filename} arrived incomplete ({os.path.getsize(part)}/{remote_size} bytes)")
            remove_quietly(part)
            return None
        finalize_received_file(part, filename, "your phone")
    except Exception:
        remove_quietly(part)
        raise
    adb("shell", f"rm -f {shlex.quote(remote_path)}")
    return True


# ── Clipboard ───────────────────────────────────────────────────────────────
class ClipboardHelper(NSObject):
    """Pasteboard access happens on the main thread."""

    def readClipboard_(self, context):
        global LAST_CHANGE_COUNT
        pb = NSPasteboard.generalPasteboard()
        change_count = pb.changeCount()
        if change_count == LAST_CHANGE_COUNT:
            return
        LAST_CHANGE_COUNT = change_count
        types = set(pb.types() or [])
        if types & CONCEALED_PASTEBOARD_TYPES:
            context["item"] = {"type": "concealed"}
            return
        # Finder copies put the file *and* its icon on the pasteboard; don't
        # send the icon as if it were an image.
        if NSFilenamesPboardType in types:
            context["item"] = {"type": "file"}
            return
        # Images are only encoded (main-thread work) when a phone can take them.
        if phone_link_up() and pb.availableTypeFromArray_([NSPasteboardTypePNG, NSTIFFPboardType]):
            png = None
            try:
                png = pb.dataForType_(NSPasteboardTypePNG)
                if not png:
                    image = NSImage.alloc().initWithPasteboard_(pb)
                    if image:
                        bitmap = NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
                        png = bitmap.representationUsingType_properties_(NSPNGFileType, None)
            except Exception as e:
                print(f"[Clipboard] Could not read image: {e}")
            if png:
                context["item"] = {"type": "image", "data": bytes(png)}
                return
        content = pb.stringForType_(NSStringPboardType)
        if content:
            context["item"] = {"type": "text", "data": str(content)}

    def writeClipboard_(self, context):
        global LAST_CHANGE_COUNT
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        if context["type"] == "text":
            pb.setString_forType_(context["data"], NSStringPboardType)
        elif context["type"] == "image":
            png = NSData.dataWithBytes_length_(context["data"], len(context["data"]))
            image = NSImage.alloc().initWithData_(png)
            pb.declareTypes_owner_([NSPasteboardTypePNG, NSTIFFPboardType], None)
            pb.setData_forType_(png, NSPasteboardTypePNG)
            if image:
                pb.setData_forType_(image.TIFFRepresentation(), NSTIFFPboardType)
        if not context.get("as_local"):
            # Our own write: mark it handled so the watcher doesn't send it back.
            LAST_CHANGE_COUNT = pb.changeCount()


clip_helper = ClipboardHelper.alloc().init()


def get_mac_clipboard():
    ctx = {}
    clip_helper.performSelectorOnMainThread_withObject_waitUntilDone_("readClipboard:", ctx, True)
    return ctx.get("item")


def set_mac_clipboard(type_, data, as_local=False):
    """as_local=True treats the write like a user copy (history restore), so the
    watcher syncs it to the phone."""
    ctx = {"type": type_, "data": data, "as_local": as_local}
    clip_helper.performSelectorOnMainThread_withObject_waitUntilDone_("writeClipboard:", ctx, True)


def get_current_mac_clipboard_text():
    content = NSPasteboard.generalPasteboard().stringForType_(NSStringPboardType)
    return str(content) if content else ""


class ClipSync:
    """Two-way clipboard sync over any mix of Wi-Fi session and ADB.

    Echoes are dropped by content hash (what we sent in the last 30s), duplicates
    by what we received in the last 10s (a clip can arrive over both links). A
    copy stays pending until the phone confirms it (clip_ack / bridge ACK), so a
    clip lost to a dying link is resent when the phone is back — unless the
    phone has something newer by then (compared by age, not wall clocks)."""

    ACK_TIMEOUT = 4.0  # no confirmation from ShellBridge by then: try the other link

    def __init__(self):
        self.lock = threading.Lock()
        self.current = None        # hash of what's on the Mac pasteboard
        self.changed_at = 0.0      # monotonic time of the last Mac clipboard change
        self.sent = proto.RecentValues(30)
        self.received = proto.RecentValues(10)
        self.pending = None        # (text, hash, changed_at) sent but not confirmed yet
        self.too_large_noted = 0.0

    def seed(self, item):
        """What's already on the pasteboard when the app starts: remembered (so
        it isn't mistaken for a new copy) and treated as old — never pushed over
        a newer clip on the phone."""
        if item.get("type") == "text":
            digest = proto.text_digest(item["data"])
        elif item.get("type") == "image":
            digest = hashlib.sha256(item["data"]).hexdigest()
        else:
            digest = None
        with self.lock:
            self.current, self.changed_at = digest, 0.0

    # Mac → phone
    def on_local_change(self, item):
        kind = item.get("type")
        now = time.monotonic()
        if kind == "concealed":
            with self.lock:
                self.current, self.changed_at, self.pending = None, now, None
            print("[Clipboard] Skipped a password-manager copy (not synced)")
            return
        if kind == "text":
            text = item["data"]
            digest = proto.text_digest(text)
        elif kind == "image":
            digest = hashlib.sha256(item["data"]).hexdigest()
        else:
            return
        with self.lock:
            if digest == self.current:
                return
            self.current, self.changed_at = digest, now
        if kind == "text":
            if db:
                db.add_item(text)
            self._deliver_text(text, digest, now)
        else:
            self._deliver_image(item["data"], digest)

    def force_send_current(self):
        text = get_current_mac_clipboard_text()
        if not text:
            return None
        digest = proto.text_digest(text)
        with self.lock:
            self.current = digest
        return self._deliver_text(text, digest, time.monotonic())

    def _deliver_text(self, text, digest, changed_at, age_ms=None, skip_bridge=False):
        if len(text.encode("utf-8", "replace")) > proto.MAX_CLIP_TEXT_BYTES:
            if time.monotonic() - self.too_large_noted > 600:
                self.too_large_noted = time.monotonic()
                send_mac_notification("Nothing Clipboard", "That copy is over 1 MB, so it wasn't sent to your phone.")
            return False
        self.sent.add(digest)
        with self.lock:
            if self.current == digest:
                self.pending = (text, digest, changed_at)  # until the phone confirms it
        msg = {"type": "clip", "format": "text", "data": text, "id": digest}
        if age_ms is not None:
            msg["age"] = int(age_ms)
        bridge = adb_bridge
        same_phone = adb_targets_session_phone()
        via_bridge = False
        if (not skip_bridge and adb_link_up and adb_phone_clip_sync and bridge
                and bridge.kind == "helper" and bridge.ready):
            # Prefer ShellBridge: a clip the shell itself set is read back
            # without Android's "pasted from your clipboard" toast.
            via_bridge = bridge.set_clip(text, digest, age_ms)
        via_session = False
        if not via_bridge or not same_phone:
            # (A different device on ADB than in the session: give both.)
            via_session = push_to_phones(msg, clip=True)
        via_broadcast = False
        if not via_bridge and not via_session and adb_link_up and adb_phone_clip_sync:
            via_broadcast = push_text_over_adb(text)  # the broadcast's result confirms it
            if via_broadcast:
                self.acked(digest)
        if via_bridge:
            threading.Timer(self.ACK_TIMEOUT, self._bridge_watchdog, args=(digest,)).start()
        sent = via_bridge or via_session or via_broadcast
        if sent:
            print(f"[Sync] Clipboard sent to phone ({len(text)} chars)")
        else:
            knock_phone_soon()  # it's delivered as soon as the phone is back
        return sent

    def _bridge_watchdog(self, digest):
        with self.lock:
            pending = self.pending if self.pending and self.pending[1] == digest else None
        if pending:
            print("[Sync] ShellBridge didn't confirm the clipboard; using the other link")
            self._deliver_text(pending[0], digest, pending[2], skip_bridge=True)

    def acked(self, digest):
        with self.lock:
            if self.pending and self.pending[1] == digest:
                self.pending = None

    def bridge_failed(self, digest):
        self._bridge_watchdog(digest)

    def _deliver_image(self, png, digest):
        if len(png) > proto.MAX_CLIP_IMAGE_BYTES:
            print(f"[Sync] Clipboard image too large to sync ({len(png)} bytes)")
            return False
        self.sent.add(digest)
        msg = {"type": "clip", "format": "image/png", "data": base64.b64encode(png).decode("ascii"), "id": digest}
        if push_to_phones(msg, clip=True):
            print(f"[Sync] Clipboard image sent to phone ({len(png)} bytes)")
            return True
        if adb_link_up and adb_phone_clip_sync:
            return push_image_over_adb(png)
        return False

    def flush_pending(self):
        with self.lock:
            pending = self.pending
        if not pending:
            return
        text, digest, changed_at = pending
        age = time.monotonic() - changed_at
        if age > PENDING_CLIP_MAX_AGE or digest != self.current:
            with self.lock:
                self.pending = None
            return
        print("[Sync] Re-sending a clipboard change the phone hasn't confirmed")
        self._deliver_text(text, digest, changed_at, age_ms=age * 1000)

    # phone → Mac
    def receive_from_phone(self, msg, via, session=None):
        fmt = msg.get("format", "text")
        data = msg.get("data")
        if not isinstance(data, str) or not data:
            return
        if fmt == "text":
            payload = data
            if len(payload.encode("utf-8", "replace")) > proto.MAX_CLIP_TEXT_BYTES:
                return
            digest = proto.text_digest(payload)
        elif fmt == "image/png":
            try:
                payload = base64.b64decode(data, validate=True)
            except ValueError:
                return
            if len(payload) > proto.MAX_CLIP_IMAGE_BYTES:
                return
            digest = hashlib.sha256(payload).hexdigest()
        else:
            return
        if session is not None:
            # Confirm receipt even if we ignore it below: either way the phone
            # can stop holding it for a resend.
            session.send({"type": "clip_ack", "id": str(msg.get("id") or digest)[:64]})
        age = msg.get("age")
        age = age / 1000.0 if isinstance(age, (int, float)) and age >= 0 else None
        now = time.monotonic()
        with self.lock:
            if digest in self.sent or digest in self.received or digest == self.current:
                return  # echo of what we sent, or a duplicate via the other link
            if age is not None:
                if age > PENDING_CLIP_MAX_AGE or now - age <= self.changed_at:
                    print("[Sync] Ignored an older phone clipboard (the Mac's is newer)")
                    return
            self.received.add(digest)
            self.current = digest
            self.changed_at = now - (age or 0.0)
            self.pending = None
        if fmt == "text":
            set_mac_clipboard("text", payload)
            print(f"[Phone] Clipboard changed via {via} ({len(payload)} chars)")
            if db:
                db.add_item(payload)
            preview = payload.strip().replace("\n", " ")
            send_mac_notification("Nothing Clipboard", f"Copied from phone: {preview[:40]}")
        else:
            set_mac_clipboard("image", payload)
            print(f"[Phone] Clipboard image via {via} ({len(payload)} bytes)")
            send_mac_notification("Nothing Clipboard", "Image copied from phone")


clipsync = ClipSync()

# Without ShellBridge (an older phone app) Mac → phone text goes through an
# `am broadcast`, which has to fit on a command line — bigger text is handed
# over as a file instead.
ADB_BROADCAST_TEXT_LIMIT = 64 * 1024


def push_text_over_adb(text):
    if len(text.encode("utf-8", "replace")) <= ADB_BROADCAST_TEXT_LIMIT:
        res = adb("shell", f"am broadcast -n {shlex.quote(AIRSHARE_RECEIVER)} -a clipper.set -f 32 "
                           f"-e text {shlex.quote(text)}", timeout=10)
        # The v2.10 app answers clipper.set with result=0 + "copied into clipboard".
        ok = res.returncode == 0 and (RECEIVER_OK in res.stdout or "copied into clipboard" in res.stdout)
    else:
        ok = _push_payload_file(text.encode("utf-8", "replace"), "txt", "airshare.clip_file")
    if not ok:
        print("[Sync Warning] Couldn't set the phone clipboard over ADB")
    return ok


def push_image_over_adb(png):
    if _push_payload_file(png, "png", "airshare.clip_image"):
        print(f"[Sync] Clipboard image sent to phone over ADB ({len(png)} bytes)")
        return True
    return False


def _push_payload_file(data, ext, action):
    fd, local = tempfile.mkstemp(prefix="clip-", suffix=f".{ext}", dir=TEMP_DIR)
    remote = f"{ANDROID_INBOX}/clip-{uuid.uuid4().hex}.{ext}"
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if adb("push", local, remote, timeout=60).returncode != 0:
            return False
        res = adb("shell", f"am broadcast -n {AIRSHARE_RECEIVER} -a {action} -f 32 --es path {shlex.quote(remote)}",
                  timeout=10)
        if res.returncode == 0 and RECEIVER_OK in res.stdout:
            return True
        adb("shell", f"rm -f {shlex.quote(remote)}")
        return False
    finally:
        remove_quietly(local)


def clipboard_poll_interval():
    """macOS has no clipboard notification, so it has to be polled. Copies come
    from someone using the Mac: poll less while nobody has touched it."""
    untouched = Quartz.CGEventSourceSecondsSinceLastEventType(
        Quartz.kCGEventSourceStateCombinedSessionState, 0xFFFFFFFF)  # kCGAnyInputEventType
    return 0.25 if untouched < 30 else 1.0 if untouched < 600 else 3.0


def mac_clipboard_watcher():
    # changeCount is polled here; we only hop to the main thread to read the
    # contents when it actually changed.
    print("[Watcher] Started macOS Clipboard monitor")
    pb = NSPasteboard.generalPasteboard()
    seeded = False
    while True:
        try:
            with objc.autorelease_pool():
                if pb.changeCount() != LAST_CHANGE_COUNT:
                    item = get_mac_clipboard()
                    if not seeded:
                        # Whatever was copied before the app started is old news:
                        # pushing it would overwrite a newer clip on the phone.
                        if item:
                            clipsync.seed(item)
                        seeded = True
                    elif item:
                        clipsync.on_local_change(item)
        except Exception as e:
            print(f"[Watcher] Error: {e}")
            time.sleep(1)
        time.sleep(clipboard_poll_interval())


# SQLite Clipboard History helper
class ClipboardHistoryDB:
    """One shared connection plus an in-memory copy of the newest rows, so the
    popover's 2s refresh never touches the disk. A corrupted database is moved
    aside and replaced instead of disabling history for good."""
    CACHE_SIZE = 10
    KEEP = 50

    def __init__(self):
        self.db_path = DB_FILE
        self.lock = threading.Lock()
        self.conn = None
        self.recent = []
        self.init_db()

    def _open(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            conn.close()
            raise sqlite3.DatabaseError("quick_check failed")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                timestamp REAL NOT NULL
            )
        """)
        conn.commit()
        return conn

    def init_db(self):
        try:
            try:
                self.conn = self._open()
            except sqlite3.DatabaseError as e:
                print(f"[DB] History database unusable ({e}); starting a fresh one")
                os.replace(self.db_path, self.db_path + ".corrupt")
                self.conn = self._open()
            os.chmod(self.db_path, 0o600)
            rows = self.conn.execute("SELECT content FROM history ORDER BY id DESC LIMIT ?", (self.CACHE_SIZE,))
            self.recent = [row[0] for row in rows]
        except Exception as e:
            self.conn = None
            print(f"[DB Error] Init failed: {e}")

    def add_item(self, content):
        if not content or not content.strip() or len(content) > 10000:
            return
        with self.lock:
            if self.recent and self.recent[0] == content:
                return
            self.recent = [content] + [c for c in self.recent if c != content][:self.CACHE_SIZE - 1]
            if self.conn is None:
                return
            try:
                with self.conn:  # one transaction
                    self.conn.execute("INSERT INTO history (content, timestamp) VALUES (?, ?)", (content, time.time()))
                    self.conn.execute("DELETE FROM history WHERE id NOT IN "
                                      "(SELECT id FROM history ORDER BY id DESC LIMIT ?)", (self.KEEP,))
            except Exception as e:
                print(f"[DB Error] Insert failed: {e}")

    def get_history(self):
        with self.lock:
            return list(self.recent)


# ── Focus / Do Not Disturb ──────────────────────────────────────────────────
class FocusState:
    def __init__(self):
        self.mac = None          # last Focus state seen on the Mac (None = not read yet)
        self.pushed = (None, 0.0)  # (state, time) we last pushed to the phone
        self.phone_state = None  # last DND state the phone reported


focus = FocusState()


# Control Center records its visible menu-bar items under these names (newer
# macOS versions use "VisibleCC").
FOCUS_KEYS = ("NSStatusItem Visible FocusModes", "NSStatusItem VisibleCC FocusModes")
_control_center = NSUserDefaults.alloc().initWithSuiteName_("com.apple.controlcenter")
_focus_changed = threading.Event()


class FocusObserver(NSObject):
    def observeValueForKeyPath_ofObject_change_context_(self, key_path, obj, change, context):
        _focus_changed.set()


def get_macos_focus_state():
    """The Focus menu-bar item is visible exactly while a Focus is on (unless
    pinned to always show)."""
    return any(_control_center.boolForKey_(key) for key in FOCUS_KEYS)


def push_focus_to_phone(on):
    focus.pushed = (on, time.monotonic())
    sent = push_to_phones({"type": "dnd", "on": on})
    if adb_link_up:
        # `set_dnd priority` matches the phone's own DND toggle. The old command
        # (`cmd notification dnd …`) doesn't exist, and `set_dnd on` would be
        # total silence that also blocks alarms.
        res = adb("shell", f"cmd notification set_dnd {'priority' if on else 'off'}", timeout=10)
        sent = sent or res.returncode == 0
    print(f"[Focus] Mac Focus {'on' if on else 'off'} → phone" + ("" if sent else " (not delivered)"))


def phone_dnd_changed(on):
    """The phone's DND changed (reported over ADB or the session)."""
    previous, focus.phone_state = focus.phone_state, on
    if previous is None or previous == on:
        return  # first report after connecting, or the same change via the other link
    pushed_state, pushed_at = focus.pushed
    if pushed_state == on and time.monotonic() - pushed_at < 30:
        return  # the phone is just following the Mac
    print(f"[Phone] DND {'on' if on else 'off'}")
    send_mac_notification("Nothing Phone", f"Do Not Disturb {'on' if on else 'off'}")


def status_polling_loop():
    """Mac Focus → phone DND, on changes only. (It used to push the current state
    on every start, switching the phone's DND off whenever the app launched.)

    macOS tells us when the setting changes; the slow check is only a backstop."""
    observer = FocusObserver.alloc().init()
    for key in FOCUS_KEYS:
        _control_center.addObserver_forKeyPath_options_context_(observer, key, 0, None)
    while True:
        _focus_changed.clear()
        with objc.autorelease_pool():
            state = get_macos_focus_state()
        if focus.mac is None:
            focus.mac = state
        elif state != focus.mac:
            focus.mac = state
            if phone_link_up():
                try:
                    push_focus_to_phone(state)
                except Exception as e:
                    print(f"[Focus] Error syncing DND to the phone: {e}")
        _focus_changed.wait(120)


# ── ADB connection & event stream ───────────────────────────────────────────
def run_adb_connect(address):
    print(f"[ADB] Attempting connection to: {address}")
    res = adb("connect", address, device=False, timeout=20)
    out = res.stdout.strip()
    print(f"[ADB] Result: {out}")
    if "connected to" in out or "already connected to" in out:
        update_config(last_address=address)
        adb("-s", address, "reverse", f"tcp:{ADB_REVERSE_PORT}", f"tcp:{lan_port}", device=False)


def run_adb_connect_safe(address):
    """Thread-safe ADB connect: Bonjour discovery and the monitor loop can both try."""
    global adb_connecting
    adb_server_ready.wait(40)  # at launch the monitor restarts the adb server first
    with adb_connect_lock:
        if adb_connecting:
            print(f"[ADB] Skipping duplicate connect attempt to {address} (already connecting)")
            return
        adb_connecting = True
    try:
        run_adb_connect(address)
    finally:
        with adb_connect_lock:
            adb_connecting = False


def run_adb_pair(address, code):
    print(f"[ADB] Attempting to pair with: {address}")
    try:
        if not adb_available():
            return False, "adb isn't installed."
        proc = subprocess.Popen([ADB_BIN, "pair", address], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
    except OSError as e:
        return False, str(e)
    try:
        stdout, stderr = proc.communicate(input=f"{code}\n", timeout=20)
        out = (stdout or "").strip() + "\n" + (stderr or "").strip()
        return "Successfully paired to" in out, out.strip()
    except Exception as e:
        proc.kill()
        return False, str(e)


# The fallback when ShellBridge can't run (an AirShare app older than v2.11):
# DND and the ToMac queue via plain shell commands. Clipboard reading only works
# on ROMs that implement `cmd clipboard` (stock Android doesn't), and text is
# printed with printf — `echo -n` mangled backslashes and dropped text after "\c".
LEGACY_SHELL_SCRIPT = r"""
base=/sdcard/Android/data/com.nothing.airshare/files
to_mac="$base/ToMac"
has_clip=0
if cmd clipboard help 2>&1 | grep -q get-text; then has_clip=1; fi
clip_on() { [ ! -e "$base/.clip_sync_off" ]; }
read_clip() { cur=$(cmd clipboard get-text 2>/dev/null); }
if clip_on; then last_sync=1; else last_sync=0; fi
echo "CLIPSYNC:$last_sync"
last_clip=""
[ "$has_clip" = 1 ] && read_clip && last_clip="$cur"
last_zen=$(settings get global zen_mode 2>/dev/null)
echo "FOCUS:$last_zen"
last_files=""
count=0
while true; do
  count=$((count + 1))
  if [ "$has_clip" = 1 ] && [ $((count % 2)) -eq 0 ] && clip_on; then
    read_clip
    if [ -n "$cur" ] && [ "$cur" != "$last_clip" ]; then
      printf 'CLIPBOARD:%s\n' "$(printf '%s' "$cur" | base64 | tr -d '\r\n')"
      last_clip="$cur"
    fi
  fi
  if [ $((count % 10)) -eq 0 ]; then
    echo "TICK"
    if clip_on; then s=1; else s=0; fi
    if [ "$s" != "$last_sync" ]; then echo "CLIPSYNC:$s"; last_sync=$s; fi
    curr_zen=$(settings get global zen_mode 2>/dev/null)
    if [ "$curr_zen" != "$last_zen" ]; then echo "FOCUS:$curr_zen"; last_zen="$curr_zen"; fi
    curr_files=$(ls -1 "$to_mac" 2>/dev/null)
    if [ "$curr_files" != "$last_files" ]; then
      printf '%s\n' "$curr_files" | while IFS= read -r file; do
        [ -z "$file" ] && continue
        if ! printf '%s\n' "$last_files" | grep -qxF -- "$file"; then echo "FILE:$file"; fi
      done
      last_files="$curr_files"
    fi
    count=0
  fi
  sleep 0.5
done
"""


class AdbBridge:
    """The running `adb shell` stream: ShellBridge from the phone's APK
    (preferred: it can read the clipboard in the background and takes clipboard
    updates on stdin) or the legacy shell script."""

    def __init__(self, proc, kind):
        self.proc = proc
        self.kind = kind
        self.ready = kind == "script"
        self.can_ping = False  # answers PING (v2.13+), so silence is fine
        self.last_seen = time.monotonic()
        self.pinged_at = None
        self.ended = threading.Event()
        self.poke = threading.Event()  # watch_adb_stream has something new to consider
        self.lock = threading.Lock()

    def heard(self):
        self.last_seen = time.monotonic()
        self.pinged_at = None

    def ping(self):
        """Ask for a sign of life; watch_adb_stream restarts the stream if none comes."""
        if self.can_ping and self.pinged_at is None:
            self.pinged_at = time.monotonic()  # before writing: the answer clears it
            self._write("PING\n")
            self.poke.set()

    def _write(self, line):
        try:
            with self.lock:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def set_clip(self, text, clip_id, age_ms=None):
        """Queue a clipboard update for ShellBridge, which answers ACK:<id> (or
        SETERR:<id>). With an age it keeps a newer clip already on the phone."""
        if self.kind != "helper" or not self.ready or self.proc.poll() is not None:
            return False
        age = int(age_ms) if age_ms is not None else -1
        line = f"SET:{age}:{clip_id}:" + base64.b64encode(text.encode("utf-8", "replace")).decode("ascii") + "\n"
        return self._write(line)

    def stop(self):
        self.ended.set()
        self.poke.set()
        try:
            self.proc.kill()
        except OSError:
            pass


def start_adb_stream(serial, apk_path):
    if apk_path:
        # "quiet" (v2.13+, ignored by older apps): no TICKs, which would keep
        # waking the phone's Wi-Fi. watch_adb_stream asks when it needs to know.
        command = f"export CLASSPATH={shlex.quote(apk_path)}; exec app_process /system/bin {SHELL_BRIDGE_CLASS} quiet"
        kind = "helper"
    else:
        encoded = base64.b64encode(LEGACY_SHELL_SCRIPT.encode("utf-8")).decode("ascii")
        command = f"echo {encoded} | base64 -d | sh"
        kind = "script"
    proc = subprocess.Popen([ADB_BIN or "adb", "-s", serial, "shell", command],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            encoding="utf-8", errors="replace", bufsize=1)
    return AdbBridge(proc, kind)


def watch_adb_stream(bridge):
    """Restart a stream whose link has died. A bridge that answers PING is asked
    first, and only rarely while the phone is asleep; older ones send a TICK
    every few seconds, so for them silence alone means the link is dead."""
    while not bridge.ended.is_set():
        bridge.poke.clear()
        if not bridge.ready:
            due = bridge.last_seen + 15
        elif bridge.pinged_at is not None:
            due = bridge.pinged_at + ADB_STREAM_PING_TIMEOUT
        else:
            idle = bridge.can_ping and phone_is_idle()
            due = bridge.last_seen + (ADB_STREAM_IDLE_TIMEOUT if idle else ADB_STREAM_STALL_TIMEOUT)
        left = due - time.monotonic()
        if left > 0:
            bridge.poke.wait(left)
        elif bridge.ready and bridge.can_ping and bridge.pinged_at is None:
            bridge.ping()
        else:
            print("[ADB Stream] No answer from the phone; restarting the stream")
            bridge.stop()


def handle_adb_line(bridge, line):
    global adb_phone_clip_sync
    if line.startswith("CLIP:"):
        age, _, encoded = line[5:].partition(":")
        try:
            text = base64.b64decode(encoded, validate=True).decode("utf-8")
            clipsync.receive_from_phone({"format": "text", "data": text, "age": int(age)}, via="ADB")
        except (ValueError, UnicodeDecodeError) as e:
            print(f"[Sync] Bad clipboard line from the phone: {e}")
    elif line.startswith("CLIPBOARD:"):  # legacy script: a fresh change, no age
        try:
            text = base64.b64decode(line[10:], validate=True).decode("utf-8")
            clipsync.receive_from_phone({"format": "text", "data": text}, via="ADB")
        except (ValueError, UnicodeDecodeError) as e:
            print(f"[Sync] Bad clipboard line from the phone: {e}")
    elif line.startswith("CLIPSYNC:"):
        adb_phone_clip_sync = line[9:].strip() != "0"
    elif line.startswith("FOCUS:"):
        mode = line[6:].strip()
        if mode.isdigit():
            phone_dnd_changed(mode != "0")
    elif line.startswith("FILE:"):
        rest = line[5:]
        name = rest.partition(":")[2] if bridge.kind == "helper" else rest
        if name:
            print(f"[Android] New file drop: {name}")
            schedule_pull(name)
    elif line.startswith("ACK:"):
        clipsync.acked(line[4:].strip())
    elif line.startswith("SETERR:"):
        print("[ShellBridge] Couldn't set the phone clipboard")
        clipsync.bridge_failed(line[7:].strip())
    elif line.startswith("ERR:"):
        print(f"[ShellBridge] {line[4:][:300]}")
    else:
        print(f"[ADB Stream] {line[:200]}")


def android_event_monitor():
    global ADB_SERIAL, ADB_DEVICE_ID, adb_link_up, adb_bridge, adb_phone_clip_sync
    reconnect_attempts = 0
    helper_failed = set()  # APK paths whose ShellBridge didn't start
    if adb_available():
        restart_adb_server()
    adb_server_ready.set()
    while True:
        bridge = None
        try:
            serial = pick_adb_device(list_adb_devices())
            if not serial:
                if adb_link_up:
                    adb_link_up = False
                    refresh_connection_state()
                    broadcast_status()
                # A live LAN session already carries everything — don't churn
                # ADB reconnects (this was the source of the log spam).
                if has_live_session():
                    reconnect_attempts = 0
                    wait_for_adb_device(60)
                    continue
                # Retry the saved address with capped backoff, then give up (the
                # wireless-debugging port rotates; Bonjour triggers a fresh connect).
                config = load_config()
                if "last_address" in config and reconnect_attempts < MAX_ADB_RECONNECT_ATTEMPTS:
                    reconnect_attempts += 1
                    backoff = min(10 * (2 ** (reconnect_attempts - 1)), 120)
                    print(f"[ADB] Auto-reconnect {reconnect_attempts}/{MAX_ADB_RECONNECT_ATTEMPTS} "
                          f"to {config['last_address']} (next retry in {backoff}s)")
                    run_adb_connect_safe(config["last_address"])
                    wait_for_adb_device(backoff)
                    continue
                wait_for_adb_device(60)
                continue

            if serial != ADB_SERIAL:
                print(f"[ADB] Using device {serial}")
            ADB_SERIAL = serial
            reconnect_attempts = 0
            adb("reverse", f"tcp:{ADB_REVERSE_PORT}", f"tcp:{lan_port}")
            if app_delegate and not has_live_session():
                model_res = adb("shell", "getprop ro.product.model", timeout=5)
                model = model_res.stdout.strip() if model_res.returncode == 0 else ""
                app_delegate.device_model = model or "Nothing Phone"
            apk_path = airshare_apk_path()
            if apk_path:
                provision_pin_over_adb()
                ADB_DEVICE_ID = read_adb_device_id()
            else:
                ADB_DEVICE_ID = None
                print("[ADB] Nothing AirShare isn't installed on the phone; using the basic shell bridge")
            use_helper = apk_path if apk_path and apk_path not in helper_failed else None
            adb_phone_clip_sync = True
            bridge = start_adb_stream(serial, use_helper)
            adb_bridge = bridge
            adb_link_up = True
            refresh_connection_state()
            broadcast_status()
            if bridge.kind == "script":
                on_link_up()

            threading.Thread(target=watch_adb_stream, args=(bridge,), daemon=True).start()

            if not apk_path:
                def install_watchdog(b=bridge):
                    # Installed while ADB is up: restart the stream so pairing and
                    # ShellBridge kick in without waiting for a reconnect.
                    while not b.ended.wait(60):
                        if airshare_apk_path():
                            print("[ADB] Nothing AirShare was installed; restarting the bridge")
                            b.stop()

                threading.Thread(target=install_watchdog, daemon=True).start()

            for raw in iter(bridge.proc.stdout.readline, ""):
                bridge.heard()
                line = raw.strip()
                if not line or line in ("TICK", "PONG"):
                    continue
                if line == "READY":
                    if not bridge.ready:
                        bridge.ready = True
                        print("[ADB] ShellBridge running (background clipboard sync enabled)")
                        on_link_up()
                    continue
                if line == "CAPS:PING":
                    bridge.can_ping = True
                    continue
                handle_adb_line(bridge, line)

            bridge.proc.wait()
            if bridge.kind == "helper" and not bridge.ready:
                print("[ADB] ShellBridge couldn't start on this phone; falling back to the shell script")
                helper_failed.add(use_helper)
            print("[ADB Stream] Process exited")
        except Exception as e:
            print(f"[ADB Stream] Connection broke: {e}")
        finally:
            if bridge:
                bridge.stop()
            if adb_bridge is bridge:
                adb_bridge = None
        adb_link_up = False
        ADB_DEVICE_ID = None
        refresh_connection_state()
        broadcast_status()
        time.sleep(3)


# ── Actions ─────────────────────────────────────────────────────────────────
def trigger_phone_ring():
    print("[Find My Phone] Triggering phone alarm...")
    if not phone_link_up():
        knock_phone(delays=(0, 2))
        deadline = time.monotonic() + 10
        while not phone_link_up() and time.monotonic() < deadline:
            time.sleep(0.25)
        if not phone_link_up():
            send_mac_notification("Nothing AirShare", "Couldn't reach your phone. Is it on the same Wi-Fi?")
            return
    if push_to_phones({"type": "find_phone"}):
        print("[Find My Phone] Sent over the session.")
        return
    # Explicit component: Android 8+ never delivers implicit broadcasts to
    # manifest receivers.
    res = adb("shell", f"am broadcast -n {AIRSHARE_RECEIVER} -a clipper.ring -f 32")
    if res.returncode == 0 and "Permission Denial" not in res.stdout + res.stderr:
        print("[Find My Phone] Sent via ADB.")
    else:
        print(f"[Find My Phone] ADB broadcast failed: {(res.stderr or res.stdout).strip()[:200]}")
        send_mac_notification("Nothing AirShare", "Couldn't reach your phone to ring it.")


def run_local_command(cmd_id):
    commands_dict = {
        "lock_screen": "pmset displaysleepnow",
        "screenshot": "screencapture -i ~/Desktop/screenshot_$(date +%Y%m%d_%H%M%S).png",
        "open_terminal": "open -a Terminal",
        "toggle_dark_mode": "osascript -e 'tell app \"System Events\" to tell appearance preferences to set dark mode to not dark mode'",
        "sleep": "pmset sleepnow"
    }
    cmd = commands_dict.get(cmd_id)
    if cmd:
        print(f"[Command] Running: {cmd_id}")
        subprocess.Popen(cmd, shell=True)
        send_mac_notification("Command Executed", f"Ran command: {cmd_id.replace('_', ' ').title()}")


def show_info_alert(title, text):
    alert = NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(text)
    alert.addButtonWithTitle_("OK")
    alert.runModal()


def show_accessibility_alert():
    alert = NSAlert.alloc().init()
    alert.setMessageText_("Accessibility Permission Required")
    alert.setInformativeText_(
        "Remote Input features require Accessibility permission to simulate mouse and keyboard events on this Mac.\n\n"
        "Click 'Grant Permission' to open System Settings, then enable Nothing AirShare in the Accessibility list."
    )
    alert.addButtonWithTitle_("Grant Permission")
    alert.addButtonWithTitle_("Later")
    if alert.runModal() == 1000:
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        url = NSURL.URLWithString_("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
        NSWorkspace.sharedWorkspace().openURL_(url)


def show_commands_alert(popover_vc):
    alert = NSAlert.alloc().init()
    alert.setMessageText_("Run Command on Mac")
    alert.setInformativeText_("Select a predefined command to run on this Mac:")

    popup = NSPopUpButton.alloc().initWithFrame_(((0, 0), (240, 24)), pullsDown=False)
    commands = [
        ("Lock Screen", "lock_screen"),
        ("Toggle Dark Mode", "toggle_dark_mode"),
        ("Open Terminal", "open_terminal"),
        ("Take Screenshot", "screenshot"),
        ("Put Mac to Sleep", "sleep")
    ]
    for label, _ in commands:
        popup.addItemWithTitle_(label)

    alert.setAccessoryView_(popup)
    alert.addButtonWithTitle_("Run")
    alert.addButtonWithTitle_("Cancel")

    if alert.runModal() == 1000:
        selected_index = popup.indexOfSelectedItem()
        if 0 <= selected_index < len(commands):
            run_local_command(commands[selected_index][1])


def show_pin_dialog():
    """View or change the pairing PIN (it used to live only in config.json)."""
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    pin = get_pin()
    alert = NSAlert.alloc().init()
    alert.setMessageText_(f"Pairing PIN: {pin}")
    alert.setInformativeText_(
        "Phones connected over ADB receive this PIN automatically.\n\n"
        "Otherwise enter it on the phone: Nothing AirShare → ☰ → Settings → Security PIN.\n\n"
        "To use a different PIN, type 6 to 12 digits below."
    )
    alert.addButtonWithTitle_("Done")
    alert.addButtonWithTitle_("Change PIN")
    alert.addButtonWithTitle_("New Random PIN")
    field = NSTextField.alloc().initWithFrame_(((0, 0), (240, 24)))
    field.setPlaceholderString_("New PIN")
    alert.setAccessoryView_(field)
    response = alert.runModal()
    if response == 1001:
        new_pin = str(field.stringValue()).strip()
        if not (new_pin.isascii() and new_pin.isdigit() and 6 <= len(new_pin) <= 12):
            show_info_alert("PIN not changed", "Use 6 to 12 digits — the phone's PIN field is numeric.")
            return
        set_pin(new_pin)
    elif response == 1002:
        set_pin(generate_pin())
    else:
        return
    show_info_alert("PIN changed", f"The new PIN is {get_pin()}.\n\nEnter it on your phone unless it's connected over ADB.")


class CardView(NSView):
    def initWithFrame_icon_title_action_(self, frame, icon, title, action):
        self = objc.super(CardView, self).initWithFrame_(frame)
        if self:
            self.icon = icon
            self.title = title
            self.action = action
            self.hovered = False
            self.tracking_area = None
            self.setup_ui()
        return self

    def setup_ui(self):
        self.icon_label = NSTextField.labelWithString_(self.icon)
        self.icon_label.setFont_(NSFont.systemFontOfSize_(24))
        self.icon_label.setFrame_(((0, self.frame().size.height - 45), (self.frame().size.width, 30)))
        self.icon_label.setAlignment_(1)  # NSTextAlignmentCenter
        self.icon_label.setTextColor_(NSColor.whiteColor())
        self.icon_label.setEditable_(False)
        self.icon_label.setSelectable_(False)
        self.icon_label.setDrawsBackground_(False)
        self.icon_label.setBezeled_(False)
        self.addSubview_(self.icon_label)

        self.title_label = NSTextField.labelWithString_(self.title)
        self.title_label.setFont_(NSFont.boldSystemFontOfSize_(11))
        self.title_label.setFrame_(((0, 10), (self.frame().size.width, 20)))
        self.title_label.setAlignment_(1)  # NSTextAlignmentCenter
        self.title_label.setTextColor_(NSColor.whiteColor())
        self.title_label.setEditable_(False)
        self.title_label.setSelectable_(False)
        self.title_label.setDrawsBackground_(False)
        self.title_label.setBezeled_(False)
        self.addSubview_(self.title_label)

    def drawRect_(self, rect):
        bounds = self.bounds()
        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.08, 0.08, 0.08, 1.0).setFill()
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 12, 12)
        path.fill()
        if self.hovered:
            border_color = NSColor.colorWithCalibratedRed_green_blue_alpha_(211/255.0, 47/255.0, 47/255.0, 1.0)
            path.setLineWidth_(2.0)
        else:
            border_color = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.2, 0.2, 0.2, 1.0)
            path.setLineWidth_(1.0)
        border_color.setStroke()
        path.stroke()

    def updateTrackingAreas(self):
        if self.tracking_area:
            self.removeTrackingArea_(self.tracking_area)
        # MouseEnteredAndExited | ActiveAlways | InVisibleRect. The old options
        # combined two "active" flags, which is invalid, so hover never showed.
        options = 0x01 | 0x80 | 0x200
        self.tracking_area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), options, self, None)
        self.addTrackingArea_(self.tracking_area)
        objc.super(CardView, self).updateTrackingAreas()

    def mouseEntered_(self, event):
        self.hovered = True
        self.setNeedsDisplay_(True)

    def mouseExited_(self, event):
        self.hovered = False
        self.setNeedsDisplay_(True)

    def mouseDown_(self, event):
        if self.action:
            self.action()


def make_button(frame, title, target, action):
    btn = NSButton.alloc().initWithFrame_(frame)
    btn.setTitle_(title)
    btn.setBezelStyle_(NSBezelStyleRounded)
    btn.setTarget_(target)
    btn.setAction_(action)
    return btn


def choose_files():
    """NSOpenPanel on the main thread; returns a list of paths."""
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    panel = NSOpenPanel.openPanel()
    panel.setCanChooseFiles_(True)
    panel.setCanChooseDirectories_(False)
    panel.setAllowsMultipleSelection_(True)
    if panel.runModal() != 1:  # NSModalResponseOK
        return []
    return [str(url.path()) for url in panel.URLs() if url.path()]


class NothingPopoverViewController(NSViewController):
    def init(self):
        self = objc.super(NothingPopoverViewController, self).init()
        if self:
            self.app_delegate = None
            self.button_device_map = {}
            self.button_history_map = {}
            self._last_snapshot = None
        return self

    def loadView(self):
        self.main_effect_view = NSVisualEffectView.alloc().initWithFrame_(((0, 0), (360, 530)))
        self.main_effect_view.setMaterial_(4)
        self.main_effect_view.setBlendingMode_(0)
        self.main_effect_view.setState_(1)
        self.main_effect_view.setAppearance_(NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua"))

        self.content_view = NSView.alloc().initWithFrame_(((0, 0), (360, 530)))
        self.main_effect_view.addSubview_(self.content_view)
        self.setView_(self.main_effect_view)
        self.setup_ui()

    def setup_ui(self):
        red = NSColor.colorWithCalibratedRed_green_blue_alpha_(211/255.0, 47/255.0, 47/255.0, 1.0)
        # Header
        header_bg = NSView.alloc().initWithFrame_(((0, 490), (360, 40)))
        header_bg.setWantsLayer_(True)
        header_bg.layer().setBackgroundColor_(NSColor.blackColor().CGColor())

        dot_label = NSTextField.labelWithString_("●")
        dot_label.setFont_(NSFont.boldSystemFontOfSize_(14))
        dot_label.setTextColor_(red)
        dot_label.setFrame_(((16, 10), (15, 20)))
        header_bg.addSubview_(dot_label)

        title_label = NSTextField.labelWithString_("NOTHING AIRSHARE")
        title_label.setFont_(NSFont.boldSystemFontOfSize_(13))
        title_label.setTextColor_(NSColor.whiteColor())
        title_label.setFrame_(((32, 10), (200, 20)))
        header_bg.addSubview_(title_label)

        version_label = NSTextField.labelWithString_(f"v{APP_VERSION}")
        version_label.setFont_(NSFont.systemFontOfSize_(10))
        version_label.setTextColor_(NSColor.grayColor())
        version_label.setFrame_(((300, 10), (44, 20)))
        version_label.setAlignment_(2)
        header_bg.addSubview_(version_label)

        self.content_view.addSubview_(header_bg)

        # Status Card
        self.status_card = NSView.alloc().initWithFrame_(((16, 410), (328, 70)))
        self.status_card.setWantsLayer_(True)
        self.status_card.layer().setCornerRadius_(12)
        self.status_card.layer().setBackgroundColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.08, 0.08, 0.08, 1.0).CGColor())
        self.status_card.layer().setBorderWidth_(1)
        self.status_card.layer().setBorderColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.2, 0.2, 0.2, 1.0).CGColor())

        self.status_dot = NSTextField.labelWithString_("●")
        self.status_dot.setFont_(NSFont.boldSystemFontOfSize_(12))
        self.status_dot.setFrame_(((16, 40), (15, 20)))
        self.status_card.addSubview_(self.status_dot)

        self.status_title = NSTextField.labelWithString_("Searching...")
        self.status_title.setFont_(NSFont.boldSystemFontOfSize_(12))
        self.status_title.setTextColor_(NSColor.whiteColor())
        self.status_title.setFrame_(((32, 40), (200, 20)))
        self.status_card.addSubview_(self.status_title)

        self.btn_pin = make_button(((236, 36), (80, 26)), "🔑 PIN", self, "pinClicked:")
        self.status_card.addSubview_(self.btn_pin)

        self.status_subtitle = NSTextField.labelWithString_("Open Nothing AirShare on your phone")
        self.status_subtitle.setFont_(NSFont.systemFontOfSize_(10))
        self.status_subtitle.setTextColor_(NSColor.grayColor())
        self.status_subtitle.setFrame_(((16, 12), (300, 20)))
        self.status_card.addSubview_(self.status_subtitle)

        self.content_view.addSubview_(self.status_card)

        # Action Cards Grid
        cards = [
            ((16, 325), "📋", "Clipboard", self.action_clipboard),
            ((130, 325), "📁", "Send Files", self.action_send_files),
            ((244, 325), "🖱️", "Remote Input", self.action_remote_input),
            ((16, 245), "🎵", "Media", self.action_media),
            ((130, 245), "📱", "Find Phone", self.action_find_phone),
            ((244, 245), "⚙️", "Commands", self.action_commands),
        ]
        for origin, icon, title, action in cards:
            card = CardView.alloc().initWithFrame_icon_title_action_((origin, (100, 75)), icon, title, action)
            self.content_view.addSubview_(card)

        # Nearby Devices Section
        self.devices_section_title = NSTextField.labelWithString_("─── NEARBY DEVICES ───")
        self.devices_section_title.setFont_(NSFont.boldSystemFontOfSize_(9))
        self.devices_section_title.setTextColor_(red)
        self.devices_section_title.setFrame_(((16, 215), (328, 15)))
        self.content_view.addSubview_(self.devices_section_title)

        self.devices_container = NSView.alloc().initWithFrame_(((16, 165), (328, 45)))
        self.content_view.addSubview_(self.devices_container)

        # Clipboard History Section
        self.clipboard_section_title = NSTextField.labelWithString_("─── CLIPBOARD HISTORY ───")
        self.clipboard_section_title.setFont_(NSFont.boldSystemFontOfSize_(9))
        self.clipboard_section_title.setTextColor_(red)
        self.clipboard_section_title.setFrame_(((16, 140), (328, 15)))
        self.content_view.addSubview_(self.clipboard_section_title)

        self.clipboard_container = NSView.alloc().initWithFrame_(((16, 80), (328, 55)))
        self.content_view.addSubview_(self.clipboard_container)

        # Bottom Action Buttons
        self.btn_open_folder = make_button(((16, 40), (104, 32)), "Open Folder", self, "openFolderClicked:")
        self.btn_airdrop = make_button(((128, 40), (104, 32)), "AirDrop Last", self, "airdropClicked:")
        self.btn_connect_adb = make_button(((240, 40), (104, 32)), "Connect ADB", self, "connectAdbClicked:")
        for btn in (self.btn_open_folder, self.btn_airdrop, self.btn_connect_adb):
            self.content_view.addSubview_(btn)

        self.btn_quit = make_button(((16, 6), (328, 32)), "Quit Nothing AirShare", self, "quitClicked:")
        self.content_view.addSubview_(self.btn_quit)

        self.refresh_data()

    def refresh_data(self, force=False):
        # Runs every 2s while the popover is open; only rebuild when something
        # visible changed instead of tearing down and recreating every row.
        delegate = self.app_delegate
        devices = [name for name, _, _, _ in bonjour_peers()]
        history = db.get_history() if db else []
        connected = bool(delegate and delegate.connected)
        snapshot = (
            connected, links_description(), len(outbox),
            getattr(delegate, "battery_level", None), getattr(delegate, "charging", None),
            getattr(delegate, "device_model", None), tuple(devices[:3]), tuple(history[:3]),
            bool(LAST_RECEIVED_FILE and os.path.exists(LAST_RECEIVED_FILE)),
        )
        if snapshot == self._last_snapshot and not force:
            return
        self._last_snapshot = snapshot

        self.button_device_map.clear()
        self.button_history_map.clear()
        if connected:
            self.status_dot.setTextColor_(NSColor.greenColor())
            self.status_title.setStringValue_("Connected")
            battery = delegate.battery_level
            battery_str = f"Battery {battery}%" if battery != "--" else "Battery —"
            if delegate.charging:
                battery_str += " ⚡️"
            parts = [delegate.device_model or "Nothing Phone", battery_str, links_description()]
            self.status_subtitle.setStringValue_("  ·  ".join(p for p in parts if p))
        else:
            self.status_dot.setTextColor_(NSColor.redColor())
            self.status_title.setStringValue_("Searching...")
            waiting = f"  ·  {len(outbox)} file(s) waiting" if len(outbox) else ""
            self.status_subtitle.setStringValue_(f"Open Nothing AirShare on your phone{waiting}")
        self.btn_airdrop.setEnabled_(bool(LAST_RECEIVED_FILE and os.path.exists(LAST_RECEIVED_FILE)))

        for subview in list(self.devices_container.subviews()):
            subview.removeFromSuperview()
        y_offset = 25
        if not devices:
            lbl = NSTextField.labelWithString_("No nearby sharing devices found")
            lbl.setFont_(NSFont.systemFontOfSize_(11))
            lbl.setTextColor_(NSColor.grayColor())
            lbl.setFrame_(((0, y_offset), (328, 18)))
            self.devices_container.addSubview_(lbl)
        else:
            for name in devices[:3]:
                row_view = NSView.alloc().initWithFrame_(((0, y_offset), (328, 22)))
                device_lbl = NSTextField.labelWithString_(f"📱 {name}")
                device_lbl.setFont_(NSFont.systemFontOfSize_(12))
                device_lbl.setTextColor_(NSColor.whiteColor())
                device_lbl.setFrame_(((0, 1), (230, 20)))
                row_view.addSubview_(device_lbl)
                btn = make_button(((240, -2), (88, 24)), "Send File", self, "sendToNearbyDevice:")
                self.button_device_map[btn] = name
                row_view.addSubview_(btn)
                self.devices_container.addSubview_(row_view)
                y_offset -= 22

        for subview in list(self.clipboard_container.subviews()):
            subview.removeFromSuperview()
        y_offset = 32
        if not history:
            lbl = NSTextField.labelWithString_("Clipboard history is empty")
            lbl.setFont_(NSFont.systemFontOfSize_(11))
            lbl.setTextColor_(NSColor.grayColor())
            lbl.setFrame_(((0, y_offset), (328, 18)))
            self.clipboard_container.addSubview_(lbl)
        else:
            for text in history[:3]:
                display_text = text.replace('\n', ' ')
                if len(display_text) > 42:
                    display_text = display_text[:39] + "..."
                row_btn = NSButton.alloc().initWithFrame_(((0, y_offset), (328, 20)))
                row_btn.setButtonType_(0)
                row_btn.setBezelStyle_(1)
                row_btn.setBordered_(False)
                row_btn.setAlignment_(0)
                row_btn.setAttributedTitle_(NSMutableAttributedString.alloc().initWithString_attributes_(
                    f"● {display_text}",
                    {NSForegroundColorAttributeName: NSColor.lightGrayColor(),
                     NSFontAttributeName: NSFont.systemFontOfSize_(11)}))
                row_btn.setTarget_(self)
                row_btn.setAction_("historyItemClicked:")
                self.button_history_map[row_btn] = text
                self.clipboard_container.addSubview_(row_btn)
                y_offset -= 22

    @objc.IBAction
    def historyItemClicked_(self, sender):
        text = self.button_history_map.get(sender)
        if text:
            # Treated as a fresh copy: the watcher stores it and syncs it once
            # (it used to be pushed twice).
            set_mac_clipboard("text", text, as_local=True)
            send_mac_notification("Clipboard Restored", f"Restored: {text[:30]}")

    @objc.IBAction
    def sendToNearbyDevice_(self, sender):
        # Used to build a fake NSMenuItem by setting an attribute on a plain
        # NSObject, which raised AttributeError — the button did nothing.
        device_name = self.button_device_map.get(sender)
        if not device_name:
            return
        if self.app_delegate:
            self.app_delegate.close_popover()
        for path in choose_files():
            threading.Thread(target=send_file_to_named_device, args=(path, device_name), daemon=True).start()

    @objc.IBAction
    def pinClicked_(self, sender):
        if self.app_delegate:
            self.app_delegate.close_popover()
        show_pin_dialog()

    @objc.IBAction
    def airdropClicked_(self, sender):
        if self.app_delegate:
            self.app_delegate.airdropLastFile_(sender)

    @objc.IBAction
    def openFolderClicked_(self, sender):
        if self.app_delegate:
            self.app_delegate.openNothingDrop_(sender)

    @objc.IBAction
    def connectAdbClicked_(self, sender):
        if self.app_delegate:
            self.app_delegate.connectADB_(sender)

    @objc.IBAction
    def quitClicked_(self, sender):
        if self.app_delegate:
            self.app_delegate.quitApp_(sender)

    @objc.python_method
    def action_clipboard(self):
        if not get_current_mac_clipboard_text():
            send_mac_notification("Nothing Clipboard", "Mac clipboard is empty.")
            return

        def send():
            if clipsync.force_send_current():
                send_mac_notification("Nothing Clipboard", "Clipboard sent to your phone.")
            else:
                send_mac_notification("Nothing Clipboard", "Phone not reachable — it will get the clipboard when it reconnects.")
        threading.Thread(target=send, daemon=True).start()

    @objc.python_method
    def action_send_files(self):
        if self.app_delegate:
            self.app_delegate.close_popover()
        paths = choose_files()
        if paths and not phone_link_up():
            send_mac_notification("Nothing AirShare", "Phone not connected — files will be sent when it reconnects.")

        def send_all():
            for path in paths:
                send_file_to_phone(path)
        if paths:
            threading.Thread(target=send_all, daemon=True).start()

    @objc.python_method
    def action_remote_input(self):
        if AXIsProcessTrusted():
            show_info_alert(
                "Remote Input Active",
                "Accessibility permission is granted. To control this Mac, open 'Nothing AirShare' on your Nothing Phone, tap 'Remote Input' and use the trackpad surface."
            )
        else:
            show_accessibility_alert()

    @objc.python_method
    def action_media(self):
        show_info_alert(
            "Media Control",
            "To control media/volume on this Mac, open 'Nothing AirShare' on your Nothing Phone, tap 'Media Remote' and use the play, pause, next, and previous buttons."
        )

    @objc.python_method
    def action_find_phone(self):
        send_mac_notification("Nothing Phone", "Ringing your phone…" if phone_link_up()
                              else "Phone not connected — trying to reach it…")
        threading.Thread(target=trigger_phone_ring, daemon=True).start()

    @objc.python_method
    def action_commands(self):
        show_commands_alert(self)


# App startup logic
class ApplicationBootstrap(NSObject):
    def applicationDidFinishLaunching_(self, notification):
        global app_delegate, db, bonjour_manager

        db = ClipboardHistoryDB()
        bonjour_manager = BonjourManager.alloc().init()
        bonjour_manager.start()

        # Status bar item
        self.status_item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        button = self.status_item.button()
        button.setImage_(create_template_dot(filled=False))
        button.setImagePosition_(2)  # NSImageLeft

        # Initialise state before publishing app_delegate: the server thread
        # starts below and a phone that connects instantly reads these.
        self.connected = False
        self.battery_level = "--"
        self.charging = False
        self.device_model = "Nothing Phone"
        self._refresh_timer = None
        self.observer = None
        app_delegate = self

        self.popover = NSPopover.alloc().init()
        self.popover.setBehavior_(1)  # NSPopoverBehaviorTransient
        self.popover.setContentSize_((360, 530))
        self.popover_vc = NothingPopoverViewController.alloc().init()
        self.popover_vc.app_delegate = self
        self.popover.setContentViewController_(self.popover_vc)

        # An empty NSMenu with a delegate is the reliable way to detect status
        # bar clicks from pyobjc; menuWillOpen_ shows the popover instead.
        self._status_menu = NSMenu.alloc().init()
        self._status_menu.setDelegate_(self)
        self.status_item.setMenu_(self._status_menu)

        self.updateUIOnMainThread()

        threading.Thread(target=mac_tcp_server_loop, daemon=True).start()
        threading.Thread(target=android_event_monitor, daemon=True).start()
        threading.Thread(target=mac_clipboard_watcher, daemon=True).start()
        threading.Thread(target=status_polling_loop, daemon=True).start()
        threading.Thread(target=heartbeat_loop, daemon=True).start()

        # Watch ~/NothingDrop (Mac → phone) and ~/Downloads (AirDrop forwarding)
        self.observer = Observer()
        self.observer.schedule(MacDropHandler(DROP_ZONE_MAC), DROP_ZONE_MAC, recursive=False)
        downloads_dir = os.path.expanduser("~/Downloads")
        if os.path.exists(downloads_dir):
            self.observer.schedule(DownloadsAirDropHandler(downloads_dir), downloads_dir, recursive=False)
        self.observer.start()

        center = NSWorkspace.sharedWorkspace().notificationCenter()
        for selector, name in (("macWillSleep:", NSWorkspaceWillSleepNotification),
                               ("macDidWake:", NSWorkspaceDidWakeNotification),
                               ("screensDidWake:", NSWorkspaceScreensDidWakeNotification)):
            center.addObserver_selector_name_object_(self, selector, name, None)

    def macWillSleep_(self, notification):
        mac_will_sleep()

    def macDidWake_(self, notification):
        mac_did_wake()

    def screensDidWake_(self, notification):
        knock_phone_soon()  # someone is back at the Mac; does nothing if connected

    def applicationWillTerminate_(self, notification):
        print("[Shutdown] Closing sessions and the ADB stream")
        for s in live_sessions():
            s.close()
        if adb_bridge:
            adb_bridge.stop()
        if self.observer:
            self.observer.stop()

    @objc.python_method
    def set_connected(self, val):
        # Called from worker threads: no AppKit calls here, update_menu hops to
        # the main thread (the popover's own timer refreshes link details).
        if self.connected == val:
            return
        self.connected = val
        self.update_menu()

    @objc.python_method
    def update_battery_level_charging(self, level, charging):
        new_level = str(level)
        if new_level == self.battery_level and charging == self.charging:
            return
        self.battery_level = new_level
        self.charging = charging
        self.update_menu()

    @objc.python_method
    def update_menu(self):
        self.performSelectorOnMainThread_withObject_waitUntilDone_("updateUIOnMainThread", None, False)

    @objc.python_method
    def close_popover(self):
        if self.popover.isShown():
            self.popover.performClose_(None)
            self._stopRefreshTimer()

    @objc.signature(b'v@:@')
    def menuWillOpen_(self, menu):
        menu.cancelTracking()
        self._togglePopover()

    def _togglePopover(self):
        button = self.status_item.button()
        if self.popover.isShown():
            self.popover.performClose_(None)
            self._stopRefreshTimer()
            return
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if self.popover_vc.isViewLoaded():
            try:
                self.popover_vc.refresh_data()
            except Exception as e:
                print(f"[Popover] Error in refresh_data: {e}")
        self.popover.showRelativeToRect_ofView_preferredEdge_(button.bounds(), button, 1)  # NSMinYEdge
        try:
            self.popover.contentViewController().view().window().makeKeyWindow()
        except Exception as e:
            print(f"[Popover] Error making window key: {e}")
        self._startRefreshTimer()

    def _startRefreshTimer(self):
        if self._refresh_timer:
            self._refresh_timer.invalidate()
        self._refresh_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            2.0, self, "_refreshTimerFired:", None, True)

    def _stopRefreshTimer(self):
        if self._refresh_timer:
            self._refresh_timer.invalidate()
            self._refresh_timer = None

    def _refreshTimerFired_(self, timer):
        if self.popover.isShown() and self.popover_vc.isViewLoaded():
            try:
                self.popover_vc.refresh_data()
            except Exception as e:
                print(f"[Popover] Auto-refresh error: {e}")
        else:
            self._stopRefreshTimer()

    def updateUIOnMainThread(self):
        if self.connected:
            battery_str = f" {self.battery_level}%" if self.battery_level != "--" else ""
            if self.charging and battery_str:
                battery_str += " ⚡️"
            self.status_item.button().setTitle_(battery_str)
            self.status_item.button().setImage_(create_template_dot(filled=True))
        else:
            self.status_item.button().setTitle_("")
            self.status_item.button().setImage_(create_template_dot(filled=False))
        if self.popover.isShown():
            self.popover_vc.refresh_data()

    def airdropLastFile_(self, sender):
        path = LAST_RECEIVED_FILE
        if path and os.path.exists(path):
            self.close_popover()
            service = NSSharingService.sharingServiceNamed_(NSSharingServiceNameSendViaAirDrop)
            if service:
                service.performWithItems_([NSURL.fileURLWithPath_(path)])
                print(f"[AirDrop] Sharing {os.path.basename(path)} via AirDrop")

    def openNothingDrop_(self, sender):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.fileURLWithPath_(DROP_ZONE_MAC))

    def connectADB_(self, sender):
        threading.Thread(target=self.show_connect_dialog, daemon=True).start()

    @objc.python_method
    def show_connect_dialog(self):
        self.performSelectorOnMainThread_withObject_waitUntilDone_("runConnectDialogOnMainThread", None, True)

    def runConnectDialogOnMainThread(self):
        self.close_popover()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if not adb_available():
            self.offer_adb_download()
            return

        alert = NSAlert.alloc().init()
        alert.setMessageText_("Connect or Pair ADB Wireless")
        alert.setInformativeText_(
            "If your Nothing Phone is not paired with this Mac yet, click 'Pair Device' first.\n"
            "Otherwise, enter the Wireless Debugging IP & Port (e.g. 192.168.x.x:4XXXX) and click 'Connect':"
        )
        alert.addButtonWithTitle_("Connect")
        alert.addButtonWithTitle_("Pair Device")
        alert.addButtonWithTitle_("Cancel")

        input_field = NSTextField.alloc().initWithFrame_(((0, 0), (240, 24)))
        input_field.setPlaceholderString_("192.168.1.100:5555")
        input_field.setStringValue_(load_config().get("last_address", ""))
        alert.setAccessoryView_(input_field)

        response = alert.runModal()
        if response == 1000:  # Connect
            address = str(input_field.stringValue()).strip()
            if address:
                update_config(last_address=address)
                threading.Thread(target=run_adb_connect_safe, args=(address,), daemon=True).start()
        elif response == 1001:  # Pair Device
            self.performSelectorOnMainThread_withObject_waitUntilDone_("runPairDialogOnMainThread", None, False)

    @objc.python_method
    def offer_adb_download(self):
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Set up ADB")
        alert.setInformativeText_(
            "Nothing AirShare works over Wi-Fi without it. ADB adds pairing without typing the PIN, "
            "copying from the phone in the background, and silent file transfers.\n\n"
            "Download Google's Android platform tools (about 15 MB)? They're kept in ~/.nothing_sync "
            "and used only by Nothing AirShare.\n\n"
            "Already use Homebrew? You can run \"brew install android-platform-tools\" instead."
        )
        alert.addButtonWithTitle_("Download ADB")
        alert.addButtonWithTitle_("Cancel")
        if alert.runModal() == 1000:
            threading.Thread(target=self.download_adb_bg, daemon=True).start()

    @objc.python_method
    def download_adb_bg(self):
        send_mac_notification("Nothing AirShare", "Downloading ADB from Google…")
        ok, message = download_adb()
        if ok:
            send_mac_notification("Nothing AirShare", "ADB is ready. Turn on Wireless debugging on your phone to connect.")
            self.performSelectorOnMainThread_withObject_waitUntilDone_("runConnectDialogOnMainThread", None, False)
        else:
            self.performSelectorOnMainThread_withObject_waitUntilDone_("showAdbDownloadError:", message, False)

    def showAdbDownloadError_(self, message):
        show_info_alert("ADB Not Installed", message)

    def runPairDialogOnMainThread(self):
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Pair Device via ADB")
        alert.setInformativeText_(
            "1. On your phone, go to 'Developer Options' -> 'Wireless debugging'.\n"
            "2. Tap 'Pair device with pairing code'.\n"
            "3. Enter the pairing IP & Port and the 6-digit Wi-Fi pairing code below:"
        )
        alert.addButtonWithTitle_("Pair")
        alert.addButtonWithTitle_("Cancel")

        container = NSView.alloc().initWithFrame_(((0, 0), (280, 60)))
        ip_field = NSTextField.alloc().initWithFrame_(((0, 32), (280, 24)))
        ip_field.setPlaceholderString_("Pairing IP & Port (e.g. 192.168.x.x:4XXXX)")
        last_addr = load_config().get("last_address", "")
        ip_field.setStringValue_(f"{last_addr.split(':')[0]}:" if ":" in last_addr else "")
        code_field = NSTextField.alloc().initWithFrame_(((0, 0), (140, 24)))
        code_field.setPlaceholderString_("Pairing Code")
        container.addSubview_(ip_field)
        container.addSubview_(code_field)
        alert.setAccessoryView_(container)

        if alert.runModal() == 1000:  # Pair
            address = str(ip_field.stringValue()).strip()
            code = str(code_field.stringValue()).strip()
            if address and code:
                threading.Thread(target=self.run_adb_pair_bg, args=(address, code), daemon=True).start()

    @objc.python_method
    def run_adb_pair_bg(self, address, code):
        send_mac_notification("Nothing AirShare", f"Pairing with {address}...")
        success, out = run_adb_pair(address, code)
        print(f"[ADB] Pairing {'succeeded' if success else 'failed'}: {out[:300]}")
        if success:
            send_mac_notification("Nothing AirShare Success", "Devices successfully paired! You can now Connect.")
        else:
            self.performSelectorOnMainThread_withObject_waitUntilDone_("showPairError:", f"Pairing failed:\n{out}", False)

    def showPairError_(self, message):
        show_info_alert("Pairing Failed", message)

    def quitApp_(self, sender):
        NSApplication.sharedApplication().terminate_(None)


# Helper to create styled template images for status bar (drawn once, then reused)
_dot_images = {}


def create_template_dot(filled=True):
    if filled in _dot_images:
        return _dot_images[filled]
    img = NSImage.alloc().initWithSize_((16, 16))
    img.setTemplate_(True)
    img.lockFocus()
    NSColor.blackColor().set()
    path = NSBezierPath.bezierPathWithOvalInRect_(((4, 4), (8, 8)))
    if filled:
        path.fill()
    else:
        path.setLineWidth_(1.5)
        path.stroke()
    img.unlockFocus()
    _dot_images[filled] = img
    return img


class RotatingLog:
    """stdout/stderr replacement for the bundled .app, which has no console.
    Timestamps lines and keeps one backup."""

    def __init__(self, path, max_bytes):
        self.path = path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.at_line_start = True
        self.f = self._open()

    def _open(self):
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        return os.fdopen(fd, "a", encoding="utf-8", errors="replace")

    def write(self, text):
        with self.lock:
            if self.at_line_start and text not in ("\n", ""):
                self.f.write(time.strftime("%m-%d %H:%M:%S "))
            self.f.write(text)
            self.at_line_start = text.endswith("\n")
            self.f.flush()
            if self.at_line_start and self.f.tell() > self.max_bytes:
                self.f.close()
                os.replace(self.path, self.path + ".1")
                self.f = self._open()
        return len(text)

    def flush(self):
        with self.lock:
            self.f.flush()

    def isatty(self):
        return False


def setup_logging():
    if sys.stdout is not None and sys.stdout.isatty():
        return  # running from a terminal: keep printing there
    try:
        sys.stdout = sys.stderr = RotatingLog(LOG_FILE, LOG_MAX_BYTES)
    except OSError as e:
        print(f"[Log] Could not open {LOG_FILE}: {e}")


_instance_lock_file = None


def acquire_single_instance_lock():
    """Refuse to start a second copy (e.g. the .app plus the legacy launchd agent):
    two daemons fight over the AirShare port and keep restarting each other's adb server."""
    global _instance_lock_file
    try:
        _instance_lock_file = open(os.path.join(CONFIG_DIR, "daemon.lock"), "w")
        fcntl.flock(_instance_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def main():
    setup_logging()
    print(f"===== Nothing AirShare v{APP_VERSION} starting =====")
    if not acquire_single_instance_lock():
        print("[Startup] Another Nothing AirShare instance is already running; exiting.")
        send_mac_notification("Nothing AirShare", "Already running — look for the dot in your menu bar.", wait=True)
        return

    secure_private_files()
    get_pin()  # make sure a pairing PIN exists before the server starts

    if adb_available():
        print(f"[ADB] Using {ADB_BIN}")  # android_event_monitor starts its server
    else:
        print("[ADB] adb isn't installed; Wi-Fi only until it is (menu → Connect ADB)")

    app = NSApplication.sharedApplication()
    # Menu bar only: no Dock icon, no main window
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    delegate = ApplicationBootstrap.alloc().init()
    app.setDelegate_(delegate)
    app.run()


if __name__ == "__main__":
    main()
