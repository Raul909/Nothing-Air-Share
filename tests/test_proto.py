"""Tests for the NAS2 wire protocol (airshare_proto.py).

Run from the repo root:  python3 -m unittest discover tests

The VECTOR_* constants are mirrored in
android/app/src/test/java/com/nothing/airshare/proto/ProtoTest.kt — if one side
changes, both must, or the Mac and the phone stop understanding each other.
"""

import hashlib
import io
import json
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import airshare_proto as p  # noqa: E402

VECTOR_PIN = "482915"
# Fixed SPAKE2 scalars so both implementations can be checked against each other.
VECTOR_X = int("11" * 32, 16)
VECTOR_Y = int("22" * 32, 16)
# 256-byte values are compared by SHA-256 to keep the vectors short.
VECTOR_W_SHA256 = "400ca1ca09eace9d8b93523f83f80a3701dba2cb83be58f9ffa430bebd1b2de5"
VECTOR_M_SHA256 = "cb003b0d7c83f97df194dad5ac9fc0f30deee77588306d29da1c942acc889592"
VECTOR_N_SHA256 = "5ff0697d72b80dee47b2f54dfcba54afe0a6e5c5fb12e68b0de7468b263b65ae"
VECTOR_CLIENT_HELLO_SHA256 = "062af83692366a871828363733e2cd04a693d4d8efa7c6313b5640923402fb61"
VECTOR_SERVER_HELLO_SHA256 = "4ccc6aa9739efb54700f34b0638067711af70c043febd5dcb4072cf93c32766f"
VECTOR_SHARED_SHA256 = "f33967491b99ecccbf10d9e8bf48e2317680e6cdaba689e1337fef1127a17369"
VECTOR_K_C2S = "980ff711793607239842377f9bffc9a93519eb29d00264092d8a75f0bcc3cce7"
VECTOR_K_S2C = "bc6f121c72c4231aa518a203efd50838ae9ca34cdcfe1ea5ef72c0ad2e0d27c6"
VECTOR_CLIENT_PROOF = "224972d4ba8c8f18825d454db4afc0d4602be7ebd913144540baf67adc5e64f8"
VECTOR_SERVER_PROOF = "5d5bc497e7b46d538ae3642c6e6d18f674c046ca9953f005e8313189fc556d3d"
# First client->server frame (seq 0): JSON {"type":"ping"}
VECTOR_FRAME0 = "00000020f3eb08292cf4201abeefdad2232793fc93080f034fb651a46c995d1de3b2440e"


def sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else p.element_bytes(value)).hexdigest()


def vector_handshake():
    """Hellos, shared element and keys for the fixed scalars."""
    s = p.pin_secret(VECTOR_PIN)
    ch = p.MAGIC + bytes((2, 1)) + p.element_bytes(p.client_element(s, VECTOR_X))
    sh = p.MAGIC + bytes((2, 0)) + p.element_bytes(p.server_element(s, VECTOR_Y))
    shared = pow(p.server_element(s, VECTOR_Y) * s.n_w_inv % p.P, VECTOR_X, p.P)
    return s, ch, sh, shared, p.derive_keys(s, ch, sh, shared)


def channel_pair(pin_client=VECTOR_PIN, pin_server=VECTOR_PIN, purpose=p.PURPOSE_SESSION,
                 busy=False):
    """Run both handshake sides over a socketpair; returns (client, server) results."""
    a, b = socket.socketpair()
    result = {}

    def serve():
        try:
            result["server"] = p.server_handshake(b, p.pin_secret(pin_server), busy=busy)
        except Exception as e:  # noqa: BLE001 - surfaced to the test
            result["server"] = e

    t = threading.Thread(target=serve)
    t.start()
    try:
        client = p.client_handshake(a, p.pin_secret(pin_client), purpose)
    except Exception as e:  # noqa: BLE001
        client = e
    t.join(5)
    return client, result.get("server"), (a, b)


class VectorTests(unittest.TestCase):
    """Fixed inputs -> fixed outputs, shared with the Kotlin implementation."""

    def test_group_and_generators(self):
        self.assertEqual(p.P.bit_length(), 2048)
        self.assertEqual(pow(p.G, p.Q, p.P), 1)
        self.assertTrue(p.valid_element(p.M) and p.valid_element(p.N))
        self.assertEqual(sha(p.M), VECTOR_M_SHA256)
        self.assertEqual(sha(p.N), VECTOR_N_SHA256)

    def test_pin_scalar(self):
        self.assertEqual(sha(p.pin_secret(VECTOR_PIN).w_bytes), VECTOR_W_SHA256)

    def test_shares_keys_and_proofs(self):
        s, ch, sh, shared, (confirm_c, confirm_s, c2s, s2c) = vector_handshake()
        self.assertEqual(sha(ch), VECTOR_CLIENT_HELLO_SHA256)
        self.assertEqual(sha(sh), VECTOR_SERVER_HELLO_SHA256)
        self.assertEqual(shared, pow(p.G, VECTOR_X * VECTOR_Y, p.P))  # both sides agree
        self.assertEqual(sha(shared), VECTOR_SHARED_SHA256)
        self.assertEqual(c2s.hex(), VECTOR_K_C2S)
        self.assertEqual(s2c.hex(), VECTOR_K_S2C)
        cp = p._hmac(confirm_c, ch, sh)
        self.assertEqual(cp.hex(), VECTOR_CLIENT_PROOF)
        self.assertEqual(p._hmac(confirm_s, ch, sh, cp).hex(), VECTOR_SERVER_PROOF)

    def test_frame_encoding(self):
        *_, (_, _, c2s, s2c) = vector_handshake()
        a, b = socket.socketpair()
        with a, b:
            p.SecureChannel(a, c2s, s2c).send_json({"type": "ping"})
            wire = b.recv(4096)
        self.assertEqual(wire.hex(), VECTOR_FRAME0)


class PakeTests(unittest.TestCase):
    def test_captured_handshake_cannot_be_checked_offline(self):
        """A fake server that guessed wrong records the client's proof. Even
        knowing its own secret scalar, it can't confirm ANY PIN offline — not
        even the right one — so each guess costs a live, rate-limited attempt."""
        real, guess = "482915", "000000"
        a, b = socket.socketpair()
        captured = {}
        y = 0x1234567890ABCDEF ** 8 % p.Q

        def rogue_server():
            ch = p.recv_exact(b, p.HELLO_LEN)
            sh = p.MAGIC + bytes((2, 0)) + p.element_bytes(p.server_element(p.pin_secret(guess), y))
            b.sendall(sh)
            captured.update(ch=ch, sh=sh, proof=p.recv_exact(b, p.PROOF_LEN))
            b.sendall(bytes((p.STATUS_BAD_AUTH,)) + bytes(p.PROOF_LEN))

        t = threading.Thread(target=rogue_server)
        t.start()
        with a, b:
            with self.assertRaises(p.AuthError):
                p.client_handshake(a, p.pin_secret(real), p.PURPOSE_SESSION)
        t.join(5)
        x_elem = int.from_bytes(captured["ch"][6:], "big")
        for candidate in (real, guess, "123456", "111111"):
            s = p.pin_secret(candidate)
            shared = pow(x_elem * s.m_w_inv % p.P, y, p.P)
            confirm_c, *_ = p.derive_keys(s, captured["ch"], captured["sh"], shared)
            self.assertNotEqual(p._hmac(confirm_c, captured["ch"], captured["sh"]), captured["proof"], candidate)

    def test_invalid_key_shares_rejected(self):
        for bad in (0, 1, p.P - 1, p.P + 5):
            a, b = socket.socketpair()
            with a, b:
                hello = p.MAGIC + bytes((2, 1)) + (bad % (1 << 2048)).to_bytes(256, "big")
                a.sendall(hello)
                with self.assertRaises(p.AuthError):
                    p.server_handshake(b, p.pin_secret(VECTOR_PIN))

    def test_slow_handshake_is_cut_off(self):
        """One byte at a time keeps each read alive; the overall deadline doesn't."""
        a, b = socket.socketpair()
        stop = threading.Event()

        def dribble():
            for byte in p.MAGIC + bytes((2, 1)) + bytes(256):
                if stop.wait(0.2):
                    return
                try:
                    a.send(bytes((byte,)))
                except OSError:
                    return

        threading.Thread(target=dribble, daemon=True).start()
        with a, b:
            with self.assertRaises((socket.timeout, TimeoutError)):
                p.server_handshake(b, p.pin_secret(VECTOR_PIN), timeout=1.0)
        stop.set()


class HandshakeTests(unittest.TestCase):
    def test_success_and_messages_both_ways(self):
        client, (server, purpose), socks = channel_pair()
        with socks[0], socks[1]:
            self.assertEqual(purpose, p.PURPOSE_SESSION)
            client.send_json({"type": "hello", "name": "Phone ✓"})
            self.assertEqual(server.recv_json(), {"type": "hello", "name": "Phone ✓"})
            # Bigger than the socket buffer, so the send must run concurrently.
            sender = threading.Thread(
                target=server.send_json, args=({"type": "clip", "data": "x" * 100_000},))
            sender.start()
            self.assertEqual(len(client.recv_json()["data"]), 100_000)
            sender.join(5)
            client.send(p.FRAME_MOVE, struct.pack("!ff", 1.5, -2.0))
            ftype, body = server.recv()
            self.assertEqual((ftype, struct.unpack("!ff", body)), (p.FRAME_MOVE, (1.5, -2.0)))

    def test_wrong_pin_fails_on_both_sides(self):
        client, server, socks = channel_pair(pin_client="111111", pin_server="222222")
        with socks[0], socks[1]:
            self.assertIsInstance(client, p.AuthError)
            self.assertIsInstance(server, p.AuthError)

    def test_busy(self):
        client, server, socks = channel_pair(busy=True)
        with socks[0], socks[1]:
            self.assertIsInstance(client, p.BusyError)
            self.assertIsInstance(server, p.BusyError)

    def test_legacy_client_rejected(self):
        a, b = socket.socketpair()
        with a, b:
            legacy = json.dumps({"type": "hello", "name": "old"}).encode()
            a.sendall(struct.pack("!I", len(legacy)) + legacy + bytes(64))
            with self.assertRaises(p.VersionError):
                p.server_handshake(b, p.pin_secret(VECTOR_PIN))

    def test_legacy_server_hangs_up(self):
        a, b = socket.socketpair()

        def old_server():
            b.recv(4)  # reads "NAS2" as an absurd length prefix and gives up
            b.close()

        threading.Thread(target=old_server).start()
        with a:
            with self.assertRaises(p.PeerClosedError):
                p.client_handshake(a, p.pin_secret(VECTOR_PIN), p.PURPOSE_SESSION)

    def test_rogue_server_without_pin_is_detected(self):
        """A fake 'Mac' that says OK without knowing the PIN must not get through."""
        a, b = socket.socketpair()

        def rogue():
            p.recv_exact(b, p.HELLO_LEN)
            share = p.server_element(p.pin_secret("999999"), 12345)  # valid, but the wrong PIN
            b.sendall(p.MAGIC + bytes((2, 0)) + p.element_bytes(share))
            p.recv_exact(b, p.PROOF_LEN)
            b.sendall(bytes((0,)) + os.urandom(32))  # claims success with a made-up proof

        threading.Thread(target=rogue).start()
        with a, b:
            with self.assertRaises(p.AuthError):
                p.client_handshake(a, p.pin_secret(VECTOR_PIN), p.PURPOSE_SESSION)


class FrameIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.client, (self.server, _), self.socks = channel_pair()

    def tearDown(self):
        for s in self.socks:
            s.close()

    def _intercept(self, msg):
        """Return the raw bytes the client would put on the wire for msg."""
        a, b = socket.socketpair()
        with a, b:
            spy = p.SecureChannel(a, b"\0" * 32, b"\0" * 32)
            spy._enc = self.client._enc
            spy._send_seq = self.client._send_seq
            spy.send_json(msg)
            return b.recv(65536)

    def test_tampered_frame_rejected(self):
        wire = bytearray(self._intercept({"type": "clip", "data": "pay me"}))
        wire[10] ^= 0x01
        self.socks[0].sendall(bytes(wire))
        with self.assertRaises(p.ProtocolError):
            self.server.recv()

    def test_replayed_frame_rejected(self):
        wire = self._intercept({"type": "mouse_click"})
        self.socks[0].sendall(wire)
        self.assertEqual(self.server.recv_json(), {"type": "mouse_click"})
        self.socks[0].sendall(wire)  # same bytes again
        with self.assertRaises(p.ProtocolError):
            self.server.recv()

    def test_absurd_length_rejected_without_allocating(self):
        self.socks[0].sendall(struct.pack("!I", 0xFFFFFFF0))
        with self.assertRaises(p.ProtocolError):
            self.server.recv()

    def test_non_object_json_rejected(self):
        self.client.send(p.FRAME_JSON, b"[1,2,3]")
        with self.assertRaises(p.ProtocolError):
            self.server.recv_json()


class FileTransferTests(unittest.TestCase):
    def _run(self, payload, declared_size=None, receiver="accept", corrupt_hash=False,
             grow=b""):
        client, (server, _), socks = channel_pair(purpose=p.PURPOSE_FILE)
        out = io.BytesIO()
        outcome = {}

        def receive():
            try:
                offer = server.recv_json()
                outcome["offer"] = offer
                if receiver != "accept":
                    server.send_json({"type": "decline", "reason": receiver})
                    return
                server.send_json({"type": "accept"})
                if corrupt_hash:
                    real_recv = server.recv

                    def tamper():
                        ftype, body = real_recv()
                        if ftype == p.FRAME_JSON and b'"done"' in body:
                            body = body.replace(b'"sha256":"', b'"sha256":"00')
                        return ftype, body
                    server.recv = tamper
                p.receive_file_data(server, offer["size"], out)
                server.send_json({"type": "saved", "name": offer["name"]})
            except Exception as e:  # noqa: BLE001
                outcome["error"] = e
                try:
                    server.send_json({"type": "error", "reason": str(e)})
                except OSError:
                    pass

        t = threading.Thread(target=receive)
        t.start()
        size = len(payload) if declared_size is None else declared_size
        try:
            result = p.send_file(client, io.BytesIO(payload + grow), "a.bin", size, "test")
        except Exception as e:  # noqa: BLE001
            result = e
        t.join(5)
        for s in socks:
            s.close()
        return result, outcome, out.getvalue()

    def test_roundtrip_multi_chunk(self):
        payload = os.urandom(p.FILE_CHUNK * 3 + 123)
        result, outcome, data = self._run(payload)
        self.assertTrue(result.ok, result)
        self.assertEqual(data, payload)
        self.assertNotIn("error", outcome)

    def test_empty_file(self):
        result, _, data = self._run(b"")
        self.assertTrue(result.ok, result)
        self.assertEqual(data, b"")

    def test_declined(self):
        result, _, _ = self._run(b"abc", receiver="user")
        self.assertEqual(result.outcome, p.TransferResult.DECLINED)

    def test_source_shorter_than_declared_aborts(self):
        result, outcome, _ = self._run(b"abc", declared_size=10)
        self.assertIsInstance(result, p.ProtocolError)
        self.assertIsInstance(outcome.get("error"), p.ProtocolError)

    def test_source_grew_while_sending_aborts(self):
        result, outcome, _ = self._run(b"abc", grow=b"more")
        self.assertIsInstance(result, p.ProtocolError)
        self.assertIsInstance(outcome.get("error"), p.ProtocolError)

    def test_checksum_mismatch_is_reported_as_failure(self):
        result, outcome, _ = self._run(os.urandom(5000), corrupt_hash=True)
        self.assertEqual(result.outcome, p.TransferResult.FAILED)
        self.assertIn("checksum", str(outcome.get("error")))


class HelperTests(unittest.TestCase):
    def test_throttle(self):
        now = [1000.0]
        t = p.AuthThrottle(clock=lambda: now[0])
        for _ in range(p.AuthThrottle.FREE_FAILURES):
            self.assertEqual(t.failure("1.2.3.4"), 0.0)
        self.assertFalse(t.is_locked("1.2.3.4"))
        self.assertEqual(t.failure("1.2.3.4"), p.AuthThrottle.BASE_LOCK)
        self.assertTrue(t.is_locked("1.2.3.4"))
        self.assertFalse(t.is_locked("5.6.7.8"))
        self.assertEqual(t.failure("1.2.3.4"), p.AuthThrottle.BASE_LOCK * 2)
        now[0] += 10_000
        self.assertFalse(t.is_locked("1.2.3.4"))
        t.success("1.2.3.4")
        self.assertEqual(t.failure("1.2.3.4"), 0.0)

    def test_throttle_caps(self):
        t = p.AuthThrottle()
        for _ in range(40):
            lock = t.failure("x")
        self.assertEqual(lock, p.AuthThrottle.MAX_LOCK)

    def test_recent_values_expire(self):
        now = [0.0]
        r = p.RecentValues(30, clock=lambda: now[0])
        r.add("a")
        self.assertIn("a", r)
        now[0] = 29.9
        self.assertIn("a", r)
        now[0] = 30.1
        self.assertNotIn("a", r)

    def test_constant_time_equal_handles_non_ascii(self):
        self.assertFalse(p.constant_time_equal("é", "1234"))
        self.assertTrue(p.constant_time_equal("✓", "✓"))

    def test_text_digest_survives_lone_surrogates(self):
        self.assertEqual(len(p.text_digest("a\ud83db")), 64)

    def test_digest_matches_hashlib(self):
        self.assertEqual(p.text_digest("hi"), hashlib.sha256(b"hi").hexdigest())


if __name__ == "__main__":
    unittest.main()
