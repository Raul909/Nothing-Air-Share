"""Integration tests for the Mac daemon (unified_sync.py) with a fake phone.

Nothing here touches the real Mac: HOME points at a temp folder, and the
pasteboard, notifications, adb and input-event posting are replaced by fakes.
Needs the app's dependencies (pyobjc, watchdog, cryptography); skipped otherwise.

    python3 -m unittest discover tests
"""

import base64
import io
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile

_HOME = tempfile.mkdtemp(prefix="airshare-test-home-")
os.environ["HOME"] = _HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import unified_sync as u  # noqa: E402
    import airshare_proto as p  # noqa: E402
except ImportError as e:  # pragma: no cover - depends on the machine
    u = None
    _IMPORT_ERROR = e

PIN = "246810"


def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@unittest.skipIf(u is None, "unified_sync dependencies not installed")
class DaemonTestCase(unittest.TestCase):
    def setUp(self):
        u.update_config(security_pin=PIN, last_phone=None)
        u._going_to_sleep_until, u._last_knock = 0.0, float("-inf")
        self.clipboard_writes = []
        self.notifications = []
        self.adb_calls = []
        self.adb_handler = None
        self.events = []
        self._saved = {name: getattr(u, name) for name in (
            "set_mac_clipboard", "send_mac_notification", "adb", "_post", "_ax_ok",
            "ask_user_to_accept", "app_delegate", "adb_link_up", "schedule_pull")}
        u.set_mac_clipboard = lambda t, d, as_local=False: self.clipboard_writes.append((t, d))
        u.send_mac_notification = lambda title, msg, wait=False: self.notifications.append((title, msg))
        u.adb = self._fake_adb
        u._post = lambda ev: self.events.append(ev)
        u._ax_ok = lambda: True
        u.ask_user_to_accept = lambda *a, **k: "accept"
        u.app_delegate = None
        u.adb_link_up = False
        u.clipsync = u.ClipSync()
        u.focus = u.FocusState()
        u.outbox = u.MacOutbox()
        u.auth_throttle = p.AuthThrottle()
        u._notify_once_times.clear()
        u.db = u.ClipboardHistoryDB()
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def tearDown(self):
        # A retry timer this test left behind (e.g. the bridge watchdog) must not
        # deliver its clip into the next test's session.
        u.clipsync.pending = None
        for s in u.live_sessions():
            s.close()
        self.server.close()
        for name, value in self._saved.items():
            setattr(u, name, value)

    def _accept_loop(self):
        while True:
            try:
                conn, addr = self.server.accept()
            except OSError:
                return
            threading.Thread(target=u.handle_mac_incoming_connection, args=(conn, addr), daemon=True).start()

    def _fake_adb(self, *args, **kwargs):
        self.adb_calls.append(args)
        if self.adb_handler:
            return self.adb_handler(args, kwargs)
        return subprocess.CompletedProcess(["adb"], 0, "", "")

    def connect(self, purpose=p.PURPOSE_SESSION, pin=PIN):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        return p.client_handshake(sock, p.pin_secret(pin), purpose)

    def open_session(self, **hello):
        ch = self.connect()
        ch.send_json({"type": "hello", "id": "phone-1", "name": "Test Phone", "app": "2.11.0",
                      "filePort": 1234, "clipSync": True, **hello})
        reply = ch.recv_json()
        self.assertEqual(reply["type"], "hello")
        ch.mac_hello = reply
        self.assertTrue(wait_for(u.has_live_session))
        return ch

    def next_message(self, ch, mtype, timeout=5):
        ch.sock.settimeout(timeout)
        while True:
            msg = ch.recv_json()
            if msg.get("type") == mtype:
                return msg


class SessionTests(DaemonTestCase):
    def test_clipboard_both_ways_without_echo(self):
        phone = self.open_session()
        phone.send_json({"type": "clip", "format": "text", "data": "from phone"})
        self.assertTrue(wait_for(lambda: ("text", "from phone") in self.clipboard_writes))

        u.clipsync.on_local_change({"type": "text", "data": "from mac"})
        self.assertEqual(self.next_message(phone, "clip")["data"], "from mac")

        # The phone echoes it back (its listener saw the change): must be ignored,
        # as must the same phone clip arriving again via the other link.
        phone.send_json({"type": "clip", "format": "text", "data": "from mac"})
        phone.send_json({"type": "clip", "format": "text", "data": "from phone"})
        phone.send_json({"type": "ping"})
        self.next_message(phone, "pong")
        self.assertEqual(self.clipboard_writes, [("text", "from phone")])

    def test_clip_made_offline_is_delivered_on_connect(self):
        u.clipsync.on_local_change({"type": "text", "data": "copied while away"})
        self.assertIsNotNone(u.clipsync.pending)
        phone = self.open_session()
        msg = self.next_message(phone, "clip")
        self.assertEqual(msg["data"], "copied while away")
        self.assertIn("age", msg)
        self.assertIsNotNone(u.clipsync.pending)  # held until the phone confirms
        phone.send_json({"type": "clip_ack", "id": msg["id"]})
        self.assertTrue(wait_for(lambda: u.clipsync.pending is None))

    def test_unconfirmed_clip_is_resent_after_reconnect(self):
        phone = self.open_session()
        u.clipsync.on_local_change({"type": "text", "data": "lost in transit"})
        self.next_message(phone, "clip")  # arrives, but the link dies before the ack
        phone.sock.close()
        self.assertTrue(wait_for(lambda: not u.has_live_session()))
        phone2 = self.open_session()
        msg = self.next_message(phone2, "clip")
        self.assertEqual((msg["data"], "age" in msg), ("lost in transit", True))

    def test_phone_clips_are_acknowledged(self):
        phone = self.open_session()
        phone.send_json({"type": "clip", "format": "text", "data": "from phone", "id": "abc123"})
        self.assertEqual(self.next_message(phone, "clip_ack")["id"], "abc123")
        phone.send_json({"type": "clip", "format": "text", "data": "from phone", "id": "abc123"})
        self.assertEqual(self.next_message(phone, "clip_ack")["id"], "abc123")  # duplicate: acked, not applied
        self.assertEqual(self.clipboard_writes, [("text", "from phone")])

    def test_clipboard_present_at_startup_is_not_pushed(self):
        u.clipsync.seed({"type": "text", "data": "hours old"})
        u.clipsync.on_local_change({"type": "text", "data": "hours old"})  # same content: not a new copy
        self.assertIsNone(u.clipsync.pending)
        phone = self.open_session()
        # ...and a newer phone clip with an age wins over the seeded one
        phone.send_json({"type": "clip", "format": "text", "data": "fresh from phone", "age": 60_000})
        self.assertTrue(wait_for(lambda: ("text", "fresh from phone") in self.clipboard_writes))

    def test_bridge_that_never_confirms_falls_back_to_the_session(self):
        class SilentBridge:
            kind, ready = "helper", True
            def __init__(self):
                self.lines = []
            def set_clip(self, text, clip_id, age_ms=None):
                self.lines.append(clip_id)
                return True  # "written" — but no ACK ever comes back
        phone = self.open_session(id="phone-1")
        bridge = SilentBridge()
        saved = (u.adb_bridge, u.adb_link_up, u.ADB_DEVICE_ID, u.ClipSync.ACK_TIMEOUT)
        u.adb_bridge, u.adb_link_up, u.ADB_DEVICE_ID, u.ClipSync.ACK_TIMEOUT = bridge, True, "phone-1", 0.3
        try:
            u.clipsync.on_local_change({"type": "text", "data": "via bridge first"})
            self.assertEqual(len(bridge.lines), 1)
            self.assertEqual(self.next_message(phone, "clip")["data"], "via bridge first")
        finally:
            u.adb_bridge, u.adb_link_up, u.ADB_DEVICE_ID, u.ClipSync.ACK_TIMEOUT = saved

    def test_adb_status_only_for_the_same_phone(self):
        saved = (u.adb_link_up, u.ADB_DEVICE_ID)
        u.adb_link_up, u.ADB_DEVICE_ID = True, "some-emulator"
        try:
            phone = self.open_session(id="phone-1")
            self.assertFalse(phone.mac_hello["adb"])  # ADB reaches a different device
            self.assertFalse(u.adb_targets_session_phone())
            u.ADB_DEVICE_ID = "phone-1"
            self.assertTrue(u.adb_targets_session_phone())
        finally:
            u.adb_link_up, u.ADB_DEVICE_ID = saved

    def test_older_phone_clip_loses_to_newer_mac_copy(self):
        phone = self.open_session()
        u.clipsync.on_local_change({"type": "text", "data": "fresh mac copy"})
        self.next_message(phone, "clip")
        phone.send_json({"type": "clip", "format": "text", "data": "old phone copy", "age": 60_000})
        phone.send_json({"type": "ping"})
        self.next_message(phone, "pong")
        self.assertEqual(self.clipboard_writes, [])

    def test_newer_phone_clip_wins(self):
        u.clipsync.changed_at = time.monotonic() - 30
        phone = self.open_session()
        phone.send_json({"type": "clip", "format": "text", "data": "newer phone copy", "age": 2_000})
        self.assertTrue(wait_for(lambda: ("text", "newer phone copy") in self.clipboard_writes))

    def test_password_manager_copy_is_not_sent(self):
        phone = self.open_session()
        u.clipsync.on_local_change({"type": "concealed"})
        u.clipsync.on_local_change({"type": "text", "data": "x" * (p.MAX_CLIP_TEXT_BYTES + 1)})
        u.clipsync.on_local_change({"type": "text", "data": "ok to send"})
        self.assertEqual(self.next_message(phone, "clip")["data"], "ok to send")

    def test_phone_with_clip_sync_off_gets_no_clips(self):
        phone = self.open_session(clipSync=False)
        u.clipsync.on_local_change({"type": "text", "data": "private"})
        self.assertIsNotNone(u.clipsync.pending)
        phone.send_json({"type": "ping"})
        self.next_message(phone, "pong")  # and no clip before it

    def test_image_clip_reaches_phone(self):
        phone = self.open_session()
        png = b"\x89PNG\r\n\x1a\n" + os.urandom(2000)
        u.clipsync.on_local_change({"type": "image", "data": png})
        msg = self.next_message(phone, "clip")
        self.assertEqual(msg["format"], "image/png")
        self.assertEqual(base64.b64decode(msg["data"]), png)

    def test_battery_and_bad_values(self):
        class Delegate:
            device_model = ""

            def __init__(self):
                self.updates = []

            def set_connected(self, value):
                pass

            def update_battery_level_charging(self, level, charging):
                self.updates.append((level, charging))
        u.app_delegate = Delegate()
        phone = self.open_session()
        phone.send_json({"type": "battery", "level": "<script>", "charging": True})
        phone.send_json({"type": "battery", "level": 81, "charging": True})
        self.assertTrue(wait_for(lambda: u.app_delegate.updates == [(81, True)]))

    def test_trackpad_frame_racing_ahead_of_hello_is_tolerated(self):
        import struct
        ch = self.connect()
        ch.send(p.FRAME_MOVE, struct.pack("!ff", 1.0, 1.0))
        ch.send_json({"type": "hello", "id": "phone-2", "name": "Racy Phone"})
        self.assertEqual(ch.recv_json()["type"], "hello")
        self.assertTrue(wait_for(u.has_live_session))

    def test_malformed_message_does_not_drop_session(self):
        phone = self.open_session()
        phone.send(p.FRAME_JSON, b"{not json")
        phone.send_json({"type": "ping"})
        self.next_message(phone, "pong")
        self.assertTrue(u.has_live_session())

    def test_trackpad_frames(self):
        import struct
        phone = self.open_session()
        phone.send(p.FRAME_MOVE, struct.pack("!ff", 3.0, 4.0))
        phone.send(p.FRAME_MOVE, struct.pack("!ff", float("nan"), 1.0))  # ignored
        self.assertTrue(wait_for(lambda: len(self.events) == 1))


class SecurityTests(DaemonTestCase):
    def test_wrong_pin_is_rejected_and_reported(self):
        with self.assertRaises(p.AuthError):
            self.connect(pin="000000")
        self.assertTrue(wait_for(lambda: any("wrong PIN" in m for _, m in self.notifications)))
        self.assertFalse(u.has_live_session())

    def test_repeated_wrong_pins_lock_the_address_out(self):
        for _ in range(p.AuthThrottle.FREE_FAILURES + 1):
            with self.assertRaises(p.AuthError):
                self.connect(pin="000000")
        with self.assertRaises(p.BusyError):
            self.connect()  # even the right PIN waits out the lockout

    def test_pre_2_11_phone_is_refused_with_notice(self):
        import json
        import struct
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        hello = json.dumps({"type": "hello", "name": "old"}).encode()
        sock.sendall(struct.pack("!I", len(hello)) + hello)
        self.assertEqual(sock.recv(10), b"")  # closed without a word
        self.assertTrue(wait_for(lambda: any("out of date" in m for _, m in self.notifications)))

    def test_pin_change_drops_existing_sessions(self):
        self.open_session()
        u.set_pin("135790")
        self.assertTrue(wait_for(lambda: not u.has_live_session()))
        u.update_config(security_pin=PIN)


class FileTransferTests(DaemonTestCase):
    def send(self, name, payload, tamper=False):
        ch = self.connect(purpose=p.PURPOSE_FILE)
        if tamper:
            real_send = ch.send

            def corrupt(ftype, body=b""):
                if ftype == p.FRAME_JSON and b'"done"' in body:
                    body = body.replace(b'"sha256":"', b'"sha256":"0')
                return real_send(ftype, body)
            ch.send = corrupt
        return p.send_file(ch, io.BytesIO(payload), name, len(payload), "Test Phone")

    def test_received_file_is_verified_routed_and_complete(self):
        payload = os.urandom(600_000)
        result = self.send("../../holiday photo.jpg", payload)
        self.assertTrue(result.ok, result)
        saved = os.path.join(u.PICTURES_DROP, "holiday photo.jpg")
        with open(saved, "rb") as f:
            self.assertEqual(f.read(), payload)
        self.assertEqual([n for n in os.listdir(u.PICTURES_DROP) if n.endswith(".part")], [])

    def test_name_collision_gets_a_new_name(self):
        self.assertTrue(self.send("report.pdf", b"one").ok)
        result = self.send("report.pdf", b"two")
        self.assertEqual(result.detail, "report_1.pdf")

    def test_declined(self):
        u.ask_user_to_accept = lambda *a, **k: "decline"
        result = self.send("nope.bin", b"data")
        self.assertEqual(result.outcome, p.TransferResult.DECLINED)
        self.assertFalse(os.path.exists(os.path.join(u.DROP_ZONE_MAC, "nope.bin")))

    def test_unanswered_prompt_is_a_timeout_not_a_decline(self):
        u.ask_user_to_accept = lambda *a, **k: "timeout"
        result = self.send("later.bin", b"data")
        self.assertEqual((result.outcome, result.detail), (p.TransferResult.DECLINED, "timeout"))

    def test_corrupted_transfer_leaves_nothing_behind(self):
        result = self.send("broken.bin", os.urandom(10_000), tamper=True)
        self.assertEqual(result.outcome, p.TransferResult.FAILED)
        leftovers = [n for n in os.listdir(u.DROP_ZONE_MAC) if "broken" in n or n.endswith(".part")]
        self.assertEqual(leftovers, [])

    def test_mac_to_phone_over_wifi(self):
        received = {}
        phone_server = socket.socket()
        phone_server.bind(("127.0.0.1", 0))
        phone_server.listen(1)
        self.addCleanup(phone_server.close)

        def fake_phone():
            conn, _ = phone_server.accept()
            with conn:
                ch, _ = p.server_handshake(conn, p.pin_secret(PIN))
                offer = ch.recv_json()
                ch.send_json({"type": "accept"})
                out = io.BytesIO()
                p.receive_file_data(ch, offer["size"], out)
                received["data"] = out.getvalue()
                ch.send_json({"type": "saved", "name": offer["name"]})

        threading.Thread(target=fake_phone, daemon=True).start()
        path = os.path.join(_HOME, "to phone.txt")
        with open(path, "wb") as f:
            f.write(b"hello phone" * 1000)
        result = u.lan_send_file(path, "127.0.0.1", phone_server.getsockname()[1], "Phone")
        self.assertTrue(result.ok, result)
        self.assertEqual(received["data"], b"hello phone" * 1000)

    def test_unreachable_phone_queues_file_in_outbox(self):
        path = os.path.join(_HOME, "later.txt")
        with open(path, "w") as f:
            f.write("later")
        u.outbox = u.MacOutbox()
        self.assertFalse(u.send_file_to_phone(path))
        self.assertEqual(len(u.outbox), 1)


class AdbTests(DaemonTestCase):
    def test_stream_lines(self):
        pulls = []
        u.schedule_pull = pulls.append
        bridge = u.AdbBridge(proc=None, kind="helper")
        u.handle_adb_line(bridge, "CLIP:500:" + base64.b64encode("tab\there\\n ✓".encode()).decode())
        u.handle_adb_line(bridge, "FILE:1234:my file.pdf")
        u.handle_adb_line(bridge, "CLIPSYNC:0")
        self.assertEqual(self.clipboard_writes, [("text", "tab\there\\n ✓")])
        self.assertEqual(pulls, ["my file.pdf"])
        self.assertFalse(u.adb_phone_clip_sync)
        u.adb_phone_clip_sync = True

    def test_pull_deletes_phone_copy_only_after_saving(self):
        content = b"phone file contents"
        order = []

        def handler(args, kwargs):
            if args[0] == "shell" and "stat -c %s" in args[1]:
                return subprocess.CompletedProcess(args, 0, f"{len(content)}\n", "")
            if args[0] == "pull":
                with open(args[2], "wb") as f:
                    f.write(content)
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[0] == "shell" and args[1].startswith("rm -f"):
                order.append(("rm", os.path.exists(os.path.join(u.DOCUMENTS_DROP, "notes.txt"))))
            return subprocess.CompletedProcess(args, 0, "", "")
        self.adb_handler = handler
        self.assertTrue(u.pull_file_from_android("notes.txt"))
        self.assertEqual(order, [("rm", True)])

    def test_failed_pull_keeps_phone_copy(self):
        def handler(args, kwargs):
            if args[0] == "shell" and "stat -c %s" in args[1]:
                return subprocess.CompletedProcess(args, 0, "99\n", "")
            if args[0] == "pull":
                return subprocess.CompletedProcess(args, 1, "", "device offline")
            return subprocess.CompletedProcess(args, 0, "", "")
        self.adb_handler = handler
        self.assertIsNone(u.pull_file_from_android("keep.txt"))
        self.assertFalse(any(a[0] == "shell" and a[1].startswith("rm -f") for a in self.adb_calls))

    def test_adb_push_script_picks_a_free_name(self):
        """Run the generated device-side script with sh (and a `stat -c %s` shim)
        against a real folder containing a same-named file."""
        drop = tempfile.mkdtemp(prefix="phone-drop-")
        shim = tempfile.mkdtemp(prefix="shim-")
        with open(os.path.join(shim, "stat"), "w") as f:
            f.write('#!/bin/sh\nwc -c < "$3" | tr -d " "\n')
        os.chmod(os.path.join(shim, "stat"), 0o755)
        name = "it's $HOME a `file`.txt"
        with open(os.path.join(drop, name), "w") as f:
            f.write("existing")
        local = os.path.join(_HOME, name)
        with open(local, "w") as f:
            f.write("new data")
        scripts = []

        def handler(args, kwargs):
            if args[0] == "push":
                with open(os.path.join(drop, os.path.basename(args[2])), "wb") as out, open(args[1], "rb") as src:
                    out.write(src.read())
            elif args[0] == "shell" and "mv " in args[1]:
                scripts.append(args[1])
                return subprocess.run(["sh", "-c", args[1]], capture_output=True, encoding="utf-8",
                                      env={**os.environ, "PATH": shim + ":" + os.environ["PATH"]})
            return subprocess.CompletedProcess(args, 0, "", "")
        self.adb_handler = handler
        saved_drop = u.DROP_ZONE_ANDROID
        u.DROP_ZONE_ANDROID = drop
        try:
            final = u.push_file_over_adb(local)
        finally:
            u.DROP_ZONE_ANDROID = saved_drop
        self.assertEqual(os.path.basename(final), "it's $HOME a `file`-1.txt")
        with open(final) as f:
            self.assertEqual(f.read(), "new data")
        with open(os.path.join(drop, name)) as f:
            self.assertEqual(f.read(), "existing")  # untouched
        self.assertEqual([n for n in os.listdir(drop) if n.startswith(".")], [])


class InputAndFocusTests(DaemonTestCase):
    def test_media_key_is_a_system_defined_event(self):
        import Quartz
        from AppKit import NSEvent
        u.simulate_media_key("play_pause")
        self.assertEqual(len(self.events), 2)
        for ev, state in zip(self.events, (0xa, 0xb)):
            self.assertEqual(Quartz.CGEventGetType(ev), 14)
            ns = NSEvent.eventWithCGEvent_(ev)
            self.assertEqual((ns.subtype(), ns.data1()), (8, (16 << 16) | (state << 8)))

    def test_drag_uses_dragged_events_and_double_click_counts(self):
        import Quartz
        u.set_mouse_button(True)
        u.move_mouse(5, 5)
        u.set_mouse_button(False)
        types = [Quartz.CGEventGetType(e) for e in self.events]
        self.assertEqual(types, [Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseDragged,
                                 Quartz.kCGEventLeftMouseUp])
        self.events.clear()
        u.click_mouse()
        u.click_mouse()
        counts = [Quartz.CGEventGetIntegerValueField(e, Quartz.kCGMouseEventClickState) for e in self.events]
        self.assertEqual(counts, [1, 1, 2, 2])

    def test_dnd_notifications_skip_first_report_and_echoes(self):
        u.phone_dnd_changed(False)          # first report after connecting
        u.focus.pushed = (True, time.monotonic())
        u.phone_dnd_changed(True)           # the phone following the Mac
        u.phone_dnd_changed(True)           # same change via the other link
        self.assertEqual(self.notifications, [])
        u.phone_dnd_changed(False)          # a real change on the phone
        self.assertEqual(len(self.notifications), 1)

    def test_focus_push_uses_priority_mode(self):
        u.adb_link_up = True
        u.push_focus_to_phone(True)
        u.push_focus_to_phone(False)
        cmds = [a[1] for a in self.adb_calls if a[0] == "shell"]
        self.assertEqual(cmds, ["cmd notification set_dnd priority", "cmd notification set_dnd off"])


class PowerTests(DaemonTestCase):
    """What keeps the phone asleep, and what still finds a dead link."""

    def session(self, **hello):
        phone = self.open_session(**hello)
        return phone, u.live_sessions()[0]

    def test_quiet_session_is_pinged_and_less_often_while_the_phone_sleeps(self):
        phone, s = self.session()
        self.assertTrue(phone.mac_hello["idle"])  # tells the phone it may report "idle"
        self.assertGreater(u.check_session(s, s.last_rx + u.HEARTBEAT_INTERVAL - 1), 0)
        self.assertIsNone(s.pinged_at)
        phone.send_json({"type": "idle", "on": True})
        self.assertTrue(wait_for(u.phone_is_idle))
        u.check_session(s, s.last_rx + u.HEARTBEAT_INTERVAL + 1)
        self.assertIsNone(s.pinged_at)  # asleep: left alone
        u.check_session(s, s.last_rx + u.IDLE_HEARTBEAT_INTERVAL + 1)
        self.next_message(phone, "ping")
        phone.send_json({"type": "pong"})
        self.assertTrue(wait_for(lambda: s.pinged_at is None))
        phone.send_json({"type": "idle", "on": False})
        self.assertTrue(wait_for(lambda: not s.idle))
        u.check_session(s, s.last_rx + u.HEARTBEAT_INTERVAL + 1)
        self.next_message(phone, "ping")

    def test_unanswered_ping_drops_the_session(self):
        _, s = self.session()
        s.probe()
        self.assertGreater(u.check_session(s, s.pinged_at + u.PONG_TIMEOUT - 1), 0)
        self.assertTrue(s.alive)
        self.assertIsNone(u.check_session(s, s.pinged_at + u.PONG_TIMEOUT + 1))
        self.assertFalse(u.has_live_session())

    def test_heartbeat_loop_drops_a_dead_link_by_itself(self):
        saved = u.HEARTBEAT_INTERVAL, u.PONG_TIMEOUT
        u.HEARTBEAT_INTERVAL, u.PONG_TIMEOUT = 0.2, 0.3
        try:
            threading.Thread(target=u.heartbeat_loop, daemon=True).start()
            phone, _ = self.session()
            self.next_message(phone, "ping")  # …and never answer
            self.assertTrue(wait_for(lambda: not u.has_live_session()))
        finally:
            u.HEARTBEAT_INTERVAL, u.PONG_TIMEOUT = saved

    def test_sending_to_a_sleeping_phone_checks_the_link(self):
        phone, s = self.session()
        phone.send_json({"type": "idle", "on": True})
        self.assertTrue(wait_for(lambda: s.idle))
        u.clipsync.on_local_change({"type": "text", "data": "are you there"})
        self.next_message(phone, "clip")
        self.next_message(phone, "ping")
        self.assertIsNotNone(s.pinged_at)

    def test_sleeping_mac_lets_go_of_the_phone(self):
        saved, u.knock_phone_soon = u.knock_phone_soon, lambda *a, **k: None
        try:
            self.open_session()
            u.mac_will_sleep()
            self.assertFalse(u.has_live_session())
            late = self.connect()  # the phone retries before the Mac is really asleep
            late.send_json({"type": "hello", "id": "phone-1", "name": "Test Phone"})
            with self.assertRaises((ConnectionError, OSError)):
                late.recv_json()
            self.assertFalse(u.has_live_session())
            u.mac_did_wake()
            self.open_session()
        finally:
            u.knock_phone_soon = saved

    def test_knock_reaches_the_phone_where_it_was_last_seen(self):
        phone_server = socket.socket()
        phone_server.bind(("127.0.0.1", 0))
        phone_server.listen(4)
        phone_server.settimeout(5)
        self.addCleanup(phone_server.close)
        u.update_config(last_phone={"name": "Phone", "ip": "127.0.0.1", "port": phone_server.getsockname()[1]})
        u.knock_phone_soon()
        conn, _ = phone_server.accept()
        self.assertEqual(conn.recv(1), b"")
        conn.close()
        u.knock_phone_soon()  # rate-limited
        phone_server.settimeout(0.3)
        with self.assertRaises(socket.timeout):
            phone_server.accept()

    def test_find_phone_waits_for_the_phone_to_reconnect(self):
        rung = []

        def reconnect():
            ch = self.open_session()
            self.next_message(ch, "find_phone")
            rung.append(True)
        saved, u.knock_phone = u.knock_phone, lambda delays=(0,): threading.Thread(target=reconnect).start()
        try:
            u.trigger_phone_ring()
            self.assertTrue(wait_for(lambda: rung))
        finally:
            u.knock_phone = saved

    def test_wifi_phone_address_is_remembered(self):
        class Session:
            name, addr, file_port, via_adb = "Phone", ("192.168.7.9", 5), 1234, False
        u.remember_phone(Session)
        self.assertEqual(u.load_config()["last_phone"], {"name": "Phone", "ip": "192.168.7.9", "port": 1234})
        self.assertIn(("Phone", "192.168.7.9", 1234), u.phone_lan_targets())

    def test_focus_is_read_under_both_names(self):
        class Defaults:
            def __init__(self, *on):
                self.on = on

            def boolForKey_(self, key):
                return key in self.on
        saved = u._control_center
        try:
            for key in u.FOCUS_KEYS:
                u._control_center = Defaults(key)
                self.assertTrue(u.get_macos_focus_state())
            u._control_center = Defaults()
            self.assertFalse(u.get_macos_focus_state())
        finally:
            u._control_center = saved

    def test_airdropped_files_are_recognised(self):
        path = os.path.join(_HOME, "airdrop.jpg")
        open(path, "w").close()
        is_airdrop = u.DownloadsAirDropHandler.is_airdrop_file
        self.assertFalse(is_airdrop(path))
        self.assertFalse(is_airdrop(path + ".missing"))
        for agent, expected in (("sharingd", True), ("Safari", False)):
            subprocess.run(["xattr", "-w", "com.apple.quarantine", f"0083;65000000;{agent};X", path], check=True)
            self.assertEqual(is_airdrop(path), expected)


class AdbStreamTests(DaemonTestCase):
    class Bridge:
        """An `adb shell` process whose far end answers PING, or doesn't."""
        def __init__(self, answers):
            self.bridge = u.AdbBridge(proc=self, kind="helper")
            self.bridge.ready = self.bridge.can_ping = True
            self.stdin, self.answers, self.pings, self.killed = self, answers, 0, False

        def write(self, line):
            self.pings += line == "PING\n"

        def flush(self):
            if self.answers:
                threading.Timer(0.02, self.bridge.heard).start()

        def kill(self):
            self.killed = True

    def watch(self, bridge):
        saved = u.ADB_STREAM_STALL_TIMEOUT, u.ADB_STREAM_PING_TIMEOUT
        u.ADB_STREAM_STALL_TIMEOUT, u.ADB_STREAM_PING_TIMEOUT = 0.1, 0.2
        try:
            t = threading.Thread(target=u.watch_adb_stream, args=(bridge.bridge,), daemon=True)
            t.start()
            t.join(1)
            return not t.is_alive()
        finally:
            bridge.bridge.stop()
            u.ADB_STREAM_STALL_TIMEOUT, u.ADB_STREAM_PING_TIMEOUT = saved

    def test_silent_stream_that_answers_is_kept(self):
        bridge = self.Bridge(answers=True)
        self.assertFalse(self.watch(bridge))
        self.assertGreater(bridge.pings, 1)

    def test_silent_stream_that_does_not_answer_is_restarted(self):
        bridge = self.Bridge(answers=False)
        self.assertTrue(self.watch(bridge))
        self.assertEqual((bridge.pings, bridge.killed), (1, True))

    def test_older_bridge_is_restarted_without_a_ping(self):
        bridge = self.Bridge(answers=True)
        bridge.bridge.can_ping = False
        self.assertTrue(self.watch(bridge))
        self.assertEqual((bridge.pings, bridge.killed), (0, True))

    def adb_server(self, *listings):
        """A stand-in for the adb server's socket: answers with these device lists."""
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        requests = []

        def serve():
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                requests.append(conn.recv(4 + int(conn.recv(4, socket.MSG_PEEK), 16))[4:].decode())
                conn.sendall(b"OKAY")
                for delay, text in listings:
                    time.sleep(delay)
                    conn.sendall(f"{len(text):04x}{text}".encode())
                conn.recv(1)
        threading.Thread(target=serve, daemon=True).start()
        saved_env, saved_bin = os.environ.get("ANDROID_ADB_SERVER_PORT"), u.ADB_BIN
        os.environ["ANDROID_ADB_SERVER_PORT"], u.ADB_BIN = str(server.getsockname()[1]), "/bin/echo"

        def restore():
            u.ADB_BIN = saved_bin
            if saved_env is None:
                del os.environ["ANDROID_ADB_SERVER_PORT"]
            else:
                os.environ["ANDROID_ADB_SERVER_PORT"] = saved_env
        self.addCleanup(restore)
        return requests

    def test_device_list_comes_from_the_adb_server(self):
        requests = self.adb_server((0, "abc\tdevice\n10.0.0.2:5555\toffline\nxyz\tunauthorized\n"))
        self.assertEqual(u.list_adb_devices(), ["abc"])
        self.assertEqual((requests, self.adb_calls), (["host:devices"], []))

    def test_device_list_falls_back_to_the_adb_command(self):
        self.adb_server()  # (for its clean-up)
        os.environ["ANDROID_ADB_SERVER_PORT"] = "1"  # nothing listens there
        self.adb_handler = lambda a, k: subprocess.CompletedProcess(a, 0, "List of devices attached\nabc\tdevice\n", "")
        self.assertEqual(u.list_adb_devices(), ["abc"])

    def test_new_device_is_noticed_at_once(self):
        self.adb_server((0, ""), (0.2, "abc\toffline\n"), (0.2, "abc\tdevice\n"))
        started = time.monotonic()
        self.assertTrue(u.wait_for_adb_device(10))
        self.assertLess(time.monotonic() - started, 2)

    def test_waiting_for_a_device_ends_in_time(self):
        self.adb_server((0, ""))
        started = time.monotonic()
        self.assertFalse(u.wait_for_adb_device(0.4))
        self.assertLess(time.monotonic() - started, 2)


class ConfigTests(DaemonTestCase):
    def test_atomic_save_with_backup_recovery(self):
        u.update_config(last_address="10.0.0.2:5555")
        u.update_config(last_address="10.0.0.3:5555")
        with open(u.CONFIG_FILE, "w") as f:
            f.write("{truncated")
        cfg = u.load_config()
        self.assertEqual(cfg.get("security_pin"), PIN)   # recovered from .bak
        os.chmod(u.CONFIG_FILE, 0o644)
        u.save_config(cfg)
        self.assertEqual(oct(os.stat(u.CONFIG_FILE).st_mode & 0o777), "0o600")

    def test_safe_filename(self):
        self.assertEqual(u.safe_filename("../../.zshrc"), "zshrc")
        self.assertEqual(u.safe_filename("a\x00b\nc.txt"), "abc.txt")
        self.assertEqual(u.safe_filename(""), "file.bin")


class MacSetupTests(DaemonTestCase):
    def test_never_listens_on_the_localsend_port(self):
        ours = {u.LAN_PORT, u.ADB_REVERSE_PORT, *u.LAN_PORT_FALLBACKS}
        self.assertNotIn(u.LOCALSEND_PORT, ours)
        self.assertEqual(u.LOCALSEND_PORT, 53317)

    def test_port_taken_by_another_app_uses_a_fallback(self):
        blocker = socket.socket()
        blocker.bind(("0.0.0.0", 0))
        blocker.listen(1)
        spare = socket.socket()
        spare.bind(("0.0.0.0", 0))
        free_port = spare.getsockname()[1]
        spare.close()
        saved = (u.LAN_PORT, u.LAN_PORT_FALLBACKS, u.lan_port)
        u.LAN_PORT, u.LAN_PORT_FALLBACKS = blocker.getsockname()[1], [blocker.getsockname()[1], free_port]
        try:
            server = u.bind_lan_server(sleep=lambda s: None)
            self.assertEqual((server.getsockname()[1], u.lan_port), (free_port, free_port))
            server.close()
            self.assertIn(str(free_port), self.notifications[-1][1])
        finally:
            u.LAN_PORT, u.LAN_PORT_FALLBACKS, u.lan_port = saved
            blocker.close()

    def test_free_default_port_is_used(self):
        spare = socket.socket()
        spare.bind(("0.0.0.0", 0))
        port = spare.getsockname()[1]
        spare.close()
        saved = (u.LAN_PORT, u.lan_port)
        u.LAN_PORT = port
        try:
            server = u.bind_lan_server(sleep=lambda s: None)
            self.assertEqual(u.lan_port, port)
            server.close()
            self.assertEqual(self.notifications, [])
        finally:
            u.LAN_PORT, u.lan_port = saved

    def test_platform_tools_zip_is_unpacked_safely(self):
        work = tempfile.mkdtemp()
        zip_path = os.path.join(work, "tools.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            def add(name, data, mode):
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                zf.writestr(info, data)
            add("platform-tools/adb", b"#!/bin/sh\n", stat.S_IFREG | 0o755)
            add("platform-tools/NOTICE.txt", b"notice", stat.S_IFREG | 0o644)
            add("platform-tools/../../escape.txt", b"no", stat.S_IFREG | 0o644)
            add("other/thing", b"no", stat.S_IFREG | 0o644)
            add("platform-tools/link", b"/etc/passwd", stat.S_IFLNK | 0o777)
        dest = os.path.join(work, "out")
        u._extract_platform_tools(zip_path, dest)
        self.assertEqual(sorted(os.listdir(os.path.join(dest, "platform-tools"))), ["NOTICE.txt", "adb"])
        self.assertTrue(os.access(os.path.join(dest, "platform-tools", "adb"), os.X_OK))
        self.assertFalse(os.access(os.path.join(dest, "platform-tools", "NOTICE.txt"), os.X_OK))
        self.assertFalse(os.path.exists(os.path.join(work, "escape.txt")))
        self.assertFalse(os.path.exists(os.path.join(dest, "other")))

    def test_missing_adb_is_reported_not_raised(self):
        real_adb, real_find, saved_bin = self._saved["adb"], u.find_adb, u.ADB_BIN
        u.find_adb, u.ADB_BIN = (lambda: None), None
        try:
            res = real_adb("devices", device=False)
            self.assertEqual(res.returncode, 127)
            self.assertFalse(u.adb_available())
        finally:
            u.find_adb, u.ADB_BIN = real_find, saved_bin


if __name__ == "__main__":
    unittest.main()
