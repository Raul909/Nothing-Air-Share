"""Nothing AirShare wire protocol v2 ("NAS2").

Authenticated, encrypted framing shared by the Mac daemon and — byte for byte —
by the Android app's proto/Proto.kt. See PROTOCOL.md for the specification.

Pure Python + `cryptography` (no AppKit), so it can be unit tested anywhere:
    python3 -m unittest discover tests
"""

import hashlib
import hmac
import json
import secrets
import socket
import struct
import threading
import time
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"NAS2"
VERSION = 2

PURPOSE_SESSION = 1
PURPOSE_FILE = 2

STATUS_OK = 0
STATUS_UNSUPPORTED = 1
STATUS_BAD_AUTH = 2
STATUS_BUSY = 3

# SPAKE2 (RFC 9382 style) over the RFC 3526 2048-bit MODP group: a safe prime
# P = 2Q + 1 where 2 generates the subgroup of prime order Q.
P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
Q = (P - 1) // 2
G = 2
ELEMENT_LEN = 256
HELLO_LEN = len(MAGIC) + 2 + ELEMENT_LEN  # 262
PROOF_LEN = 32

FRAME_JSON = 0x01
FRAME_MOVE = 0x02
FRAME_SCROLL = 0x03
FRAME_DATA = 0x04

TAG_LEN = 16
MAX_BODY = 16 * 1024 * 1024
MAX_WIRE_LEN = 1 + MAX_BODY + TAG_LEN

# Limits shared with the phone so neither side ever sends what the other drops.
MAX_CLIP_TEXT_BYTES = 1_000_000
MAX_CLIP_IMAGE_BYTES = 8_000_000
FILE_CHUNK = 256 * 1024
# The whole handshake must finish within this, not just each read: a peer
# dribbling one byte at a time can't hold a connection slot open.
HANDSHAKE_TIMEOUT = 10.0


class ProtocolError(Exception):
    """The peer broke the protocol (bad frame, failed MAC, unexpected message)."""


class AuthError(ProtocolError):
    """The two sides don't share the same PIN."""


class VersionError(ProtocolError):
    """The peer doesn't speak NAS2 — almost always an app older than v2.11."""


class PeerClosedError(VersionError):
    """The peer hung up mid-handshake. Old apps do exactly this when they see a
    NAS2 hello, but so does a flaky network, so callers should only blame the
    version after it happens repeatedly."""


class BusyError(ProtocolError):
    """The server is rate-limiting us after repeated wrong-PIN attempts."""


def recv_exact(sock, n, deadline=None):
    """Receive exactly n bytes or raise ConnectionError (or socket.timeout once
    `deadline`, a time.monotonic() value, has passed)."""
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("handshake took too long")
            sock.settimeout(remaining)
        k = sock.recv_into(view[got:], n - got)
        if not k:
            raise ConnectionError(f"connection closed after {got}/{n} bytes")
        got += k
    return bytes(buf)


def _hmac(key, *parts):
    h = hmac.new(key, digestmod=hashlib.sha256)
    for p in parts:
        h.update(p)
    return h.digest()


def _expand(prk, length):
    """HKDF-Expand (SHA-256, empty info)."""
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = _hmac(prk, block, bytes((counter,)))
        out += block
        counter += 1
    return out[:length]


def _to_int(data):
    return int.from_bytes(data, "big")


def element_bytes(value):
    return value.to_bytes(ELEMENT_LEN, "big")


def _hash_to_group(label):
    # 64 extra bits make the reduction mod P unbiased; squaring lands in the
    # order-Q subgroup. Nobody knows the discrete log of the result.
    return pow(_to_int(_expand(_hmac(b"NAS2 SPAKE2 generator", label), ELEMENT_LEN + 8)) % P, 2, P)


M = _hash_to_group(b"M")
N = _hash_to_group(b"N")


def valid_element(value):
    """In the prime-order subgroup and not degenerate (blocks small-subgroup tricks)."""
    return 1 < value < P - 1 and pow(value, Q, P) == 1


class PinSecret:
    """What the PIN contributes to SPAKE2. The powers of M and N by w are
    computed once, so w never appears in a per-connection exponentiation whose
    timing a peer could measure."""

    def __init__(self, pin):
        self.w = _to_int(_expand(_hmac(b"NAS2 SPAKE2 w", str(pin).encode("utf-8")), ELEMENT_LEN + 8)) % Q
        self.w_bytes = element_bytes(self.w)
        self.m_w = pow(M, self.w, P)
        self.n_w = pow(N, self.w, P)
        self.m_w_inv = pow(M, Q - self.w, P)
        self.n_w_inv = pow(N, Q - self.w, P)


@lru_cache(maxsize=8)
def pin_secret(pin):
    return PinSecret(str(pin))


def _random_scalar():
    return secrets.randbelow(Q - 1) + 1


def client_element(secret, x):
    return pow(G, x, P) * secret.m_w % P


def server_element(secret, y):
    return pow(G, y, P) * secret.n_w % P


def _len8(data):
    return len(data).to_bytes(8, "little") + data


def derive_keys(secret, client_hello, server_hello, shared):
    """(confirm_client, confirm_server, K_c2s, K_s2c) from the RFC 9382-style
    transcript: both headers, both elements, the shared element and w."""
    transcript = b"".join(_len8(part) for part in (
        client_hello[:6], server_hello[:6], client_hello[6:], server_hello[6:],
        element_bytes(shared), secret.w_bytes))
    main = hashlib.sha256(b"NAS2 SPAKE2" + transcript).digest()
    return (_hmac(main, b"NAS2 confirm client"), _hmac(main, b"NAS2 confirm server"),
            _hmac(main, b"NAS2 key c2s"), _hmac(main, b"NAS2 key s2c"))


def _nonce(seq):
    return b"\x00\x00\x00\x00" + struct.pack("!Q", seq)


class SecureChannel:
    """AES-256-GCM framed channel over a connected socket (see PROTOCOL.md).

    send() is thread-safe; recv() must only be called from one thread."""

    def __init__(self, sock, send_key, recv_key):
        self.sock = sock
        self._enc = AESGCM(send_key)
        self._dec = AESGCM(recv_key)
        self._send_seq = 0
        self._recv_seq = 0
        self._send_lock = threading.Lock()

    def send(self, ftype, body=b""):
        if len(body) > MAX_BODY:
            raise ValueError(f"frame body too large ({len(body)} bytes)")
        header = struct.pack("!I", 1 + len(body) + TAG_LEN)
        with self._send_lock:
            ct = self._enc.encrypt(_nonce(self._send_seq), bytes((ftype,)) + body, header)
            self._send_seq += 1
            self.sock.sendall(header + ct)

    def recv(self):
        """Return (frame_type, body). Raises ProtocolError on any tampering."""
        header = recv_exact(self.sock, 4)
        n = struct.unpack("!I", header)[0]
        if n < 1 + TAG_LEN or n > MAX_WIRE_LEN:
            raise ProtocolError(f"bad frame length {n}")
        ct = recv_exact(self.sock, n)
        try:
            pt = self._dec.decrypt(_nonce(self._recv_seq), ct, header)
        except InvalidTag:
            raise ProtocolError("frame failed authentication") from None
        self._recv_seq += 1
        return pt[0], pt[1:]

    def send_json(self, obj):
        self.send(FRAME_JSON, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def recv_json(self):
        """Next frame, which must be a JSON object."""
        ftype, body = self.recv()
        if ftype != FRAME_JSON:
            raise ProtocolError(f"expected a JSON frame, got type {ftype}")
        return parse_json(body)

    def close(self):
        close_socket(self.sock)


def parse_json(body):
    try:
        obj = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise ProtocolError(f"malformed JSON frame: {e}") from None
    if not isinstance(obj, dict):
        raise ProtocolError("JSON frame is not an object")
    return obj


def close_socket(sock):
    try:
        sock.shutdown(2)  # SHUT_RDWR: wakes a reader blocked in recv()
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def client_handshake(sock, secret, purpose, timeout=HANDSHAKE_TIMEOUT, _x=None):
    previous = sock.gettimeout()
    deadline = time.monotonic() + timeout
    try:
        x = _x or _random_scalar()
        client_hello = MAGIC + bytes((VERSION, purpose)) + element_bytes(client_element(secret, x))
        sock.settimeout(timeout)
        sock.sendall(client_hello)
        try:
            server_hello = recv_exact(sock, HELLO_LEN, deadline)
        except ConnectionError as e:
            raise PeerClosedError("peer closed the connection during the handshake") from e
        if server_hello[:4] != MAGIC:
            raise VersionError("peer is not an AirShare v2.11+ app")
        status = server_hello[5]
        if server_hello[4] != VERSION or status == STATUS_UNSUPPORTED:
            raise VersionError(f"peer speaks protocol version {server_hello[4]}")
        if status == STATUS_BUSY:
            raise BusyError("too many failed attempts; peer asked us to wait")
        if status == STATUS_BAD_AUTH:
            raise AuthError("the other device rejected the handshake")
        if status != STATUS_OK:
            raise ProtocolError(f"unexpected handshake status {status}")
        y_elem = _to_int(server_hello[6:])
        if not valid_element(y_elem):
            raise AuthError("the other device sent an invalid key share")
        shared = pow(y_elem * secret.n_w_inv % P, x, P)
        confirm_c, confirm_s, k_c2s, k_s2c = derive_keys(secret, client_hello, server_hello, shared)
        client_proof = _hmac(confirm_c, client_hello, server_hello)
        sock.sendall(client_proof)
        finish = recv_exact(sock, 1 + PROOF_LEN, deadline)
        if finish[0] == STATUS_BAD_AUTH:
            raise AuthError("the other device has a different PIN")
        if finish[0] != STATUS_OK:
            raise ProtocolError(f"unexpected handshake status {finish[0]}")
        expected = _hmac(confirm_s, client_hello, server_hello, client_proof)
        if not hmac.compare_digest(finish[1:], expected):
            raise AuthError("the other device could not prove it knows the PIN")
        return SecureChannel(sock, k_c2s, k_s2c)
    finally:
        sock.settimeout(previous)


def server_handshake(sock, secret, first_bytes=b"", purposes=(PURPOSE_SESSION, PURPOSE_FILE),
                     busy=False, timeout=HANDSHAKE_TIMEOUT, _y=None):
    """Run the responder side. `first_bytes` are any bytes the caller already
    read to sniff the protocol. Returns (channel, purpose)."""
    previous = sock.gettimeout()
    deadline = time.monotonic() + timeout
    zero = bytes(ELEMENT_LEN)
    try:
        if len(first_bytes) < 4:
            first_bytes += recv_exact(sock, 4 - len(first_bytes), deadline)
        if first_bytes[:4] != MAGIC:  # check before waiting for the rest
            raise VersionError("client is not an AirShare v2.11+ app")
        client_hello = first_bytes + recv_exact(sock, HELLO_LEN - len(first_bytes), deadline)
        if client_hello[4] != VERSION or client_hello[5] not in purposes:
            sock.sendall(MAGIC + bytes((VERSION, STATUS_UNSUPPORTED)) + zero)
            raise VersionError(f"client sent version {client_hello[4]}, purpose {client_hello[5]}")
        if busy:
            sock.sendall(MAGIC + bytes((VERSION, STATUS_BUSY)) + zero)
            raise BusyError("refused: too many failed attempts from this address")
        x_elem = _to_int(client_hello[6:])
        if not valid_element(x_elem):
            sock.sendall(MAGIC + bytes((VERSION, STATUS_BAD_AUTH)) + zero)
            raise AuthError("client sent an invalid key share")
        y = _y or _random_scalar()
        server_hello = MAGIC + bytes((VERSION, STATUS_OK)) + element_bytes(server_element(secret, y))
        sock.sendall(server_hello)
        shared = pow(x_elem * secret.m_w_inv % P, y, P)
        confirm_c, confirm_s, k_c2s, k_s2c = derive_keys(secret, client_hello, server_hello, shared)
        client_proof = recv_exact(sock, PROOF_LEN, deadline)
        if not hmac.compare_digest(client_proof, _hmac(confirm_c, client_hello, server_hello)):
            sock.sendall(bytes((STATUS_BAD_AUTH,)) + bytes(PROOF_LEN))
            raise AuthError("client used a different PIN")
        sock.sendall(bytes((STATUS_OK,)) + _hmac(confirm_s, client_hello, server_hello, client_proof))
        return SecureChannel(sock, k_s2c, k_c2s), client_hello[5]
    finally:
        sock.settimeout(previous)


class AuthThrottle:
    """Per-address lockout after repeated wrong-PIN attempts, so a 6-digit PIN
    can't be brute-forced online. The first few misses are free (typos); after
    that each miss doubles the lockout, up to 15 minutes. Success clears it."""

    FREE_FAILURES = 3
    BASE_LOCK = 10.0
    MAX_LOCK = 15 * 60.0
    FORGET_AFTER = 30 * 60.0

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._state = {}  # addr -> [failures, locked_until, last_failure]

    def is_locked(self, addr):
        with self._lock:
            entry = self._state.get(addr)
            return bool(entry) and entry[1] > self._clock()

    def failure(self, addr):
        """Record a failure; returns the lockout in seconds now in force (0 if none)."""
        now = self._clock()
        with self._lock:
            for key, (_, until, last) in list(self._state.items()):
                if until < now and now - last > self.FORGET_AFTER:
                    del self._state[key]
            failures, _, _ = self._state.get(addr, (0, 0.0, now))
            failures += 1
            lock = 0.0
            if failures > self.FREE_FAILURES:
                lock = min(self.BASE_LOCK * 2 ** (failures - self.FREE_FAILURES - 1), self.MAX_LOCK)
            self._state[addr] = [failures, now + lock, now]
            return lock

    def success(self, addr):
        with self._lock:
            self._state.pop(addr, None)


class RecentValues:
    """Hashes seen in the last `ttl` seconds (echo / duplicate suppression)."""

    def __init__(self, ttl, clock=time.monotonic):
        self.ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._items = {}

    def add(self, digest):
        now = self._clock()
        with self._lock:
            self._items = {k: t for k, t in self._items.items() if now - t < self.ttl}
            self._items[digest] = now

    def __contains__(self, digest):
        with self._lock:
            t = self._items.get(digest)
            return t is not None and self._clock() - t < self.ttl

    def discard(self, digest):
        with self._lock:
            self._items.pop(digest, None)


def text_digest(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


# ── File transfer ───────────────────────────────────────────────────────────

class TransferResult:
    SAVED = "saved"
    DECLINED = "declined"
    FAILED = "failed"

    def __init__(self, outcome, detail=""):
        self.outcome = outcome
        self.detail = detail

    @property
    def ok(self):
        return self.outcome == self.SAVED

    def __repr__(self):
        return f"TransferResult({self.outcome!r}, {self.detail!r})"


def send_file(channel, stream, name, size, sender, on_progress=None,
              approval_timeout=130.0, io_timeout=60.0):
    """Offer `size` bytes from the binary `stream` and stream them if accepted.

    Raises on network/protocol errors. Returns TransferResult: SAVED only once
    the receiver has verified the SHA-256 and stored the file."""
    sock = channel.sock
    channel.send_json({"type": "offer", "name": name, "size": int(size), "sender": sender})
    sock.settimeout(approval_timeout)
    reply = channel.recv_json()
    if reply.get("type") == "decline":
        return TransferResult(TransferResult.DECLINED, str(reply.get("reason", "user")))
    if reply.get("type") != "accept":
        raise ProtocolError(f"unexpected reply to offer: {reply.get('type')!r}")

    sock.settimeout(io_timeout)
    digest = hashlib.sha256()
    sent = 0
    while sent < size:
        chunk = stream.read(min(FILE_CHUNK, size - sent))
        if not chunk:
            channel.send_json({"type": "abort", "reason": "source ended early"})
            raise ProtocolError(f"source ended after {sent}/{size} bytes")
        digest.update(chunk)
        channel.send(FRAME_DATA, chunk)
        sent += len(chunk)
        if on_progress:
            on_progress(sent, size)
    if stream.read(1):
        # The file grew while we were sending it: what arrived is a truncated
        # copy, so tell the receiver to throw it away instead of saving it.
        channel.send_json({"type": "abort", "reason": "source changed while sending"})
        raise ProtocolError("source is larger than its declared size")
    channel.send_json({"type": "done", "sha256": digest.hexdigest()})
    reply = channel.recv_json()
    if reply.get("type") == "saved":
        return TransferResult(TransferResult.SAVED, str(reply.get("name", name)))
    return TransferResult(TransferResult.FAILED, str(reply.get("reason", "receiver error")))


def receive_file_data(channel, size, out, on_progress=None, io_timeout=60.0):
    """After sending "accept": read exactly `size` bytes of DATA frames into the
    binary file `out`, then the sender's "done" and verify its SHA-256.

    Raises ProtocolError if the sender aborts, sends too much, or the hash
    doesn't match. The caller answers "saved"/"error" after storing the file."""
    channel.sock.settimeout(io_timeout)
    digest = hashlib.sha256()
    received = 0
    while True:
        ftype, body = channel.recv()
        if ftype == FRAME_DATA:
            received += len(body)
            if received > size:
                raise ProtocolError("sender sent more data than it offered")
            digest.update(body)
            out.write(body)
            if on_progress:
                on_progress(received, size)
            continue
        if ftype != FRAME_JSON:
            raise ProtocolError(f"unexpected frame type {ftype} during transfer")
        msg = parse_json(body)
        if msg.get("type") == "abort":
            raise ProtocolError(f"sender aborted: {msg.get('reason', '')}")
        if msg.get("type") != "done":
            raise ProtocolError(f"unexpected message {msg.get('type')!r} during transfer")
        if received != size:
            raise ProtocolError(f"received {received}/{size} bytes")
        if not constant_time_equal(msg.get("sha256", ""), digest.hexdigest()):
            raise ProtocolError("checksum mismatch — file corrupted in transit")
        return digest.hexdigest()


def constant_time_equal(a, b):
    """compare_digest for peer-supplied strings: str arguments raise TypeError
    on non-ASCII input, which a malicious peer could use to crash a handler."""
    return hmac.compare_digest(str(a).encode("utf-8", "surrogatepass"),
                               str(b).encode("utf-8", "surrogatepass"))
