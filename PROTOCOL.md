# Nothing AirShare wire protocol v2 (`NAS2`)

The Mac daemon (`airshare_proto.py`) and the Android app (`proto/Proto.kt`)
implement this byte-for-byte. Both ship the same test vectors
(`tests/test_proto.py`, `ProtoTest.kt`) and a live Kotlin ↔ Python interop test —
change one side, change both.

Every TCP connection — the persistent **session** and each one-shot **file
transfer** — starts with the same handshake: **SPAKE2** (RFC 9382 style) keyed by
the pairing **PIN**. Nothing derived from the PIN alone ever crosses the wire, and
neither a passive eavesdropper nor a device impersonating the Mac or the phone can
test PIN guesses offline: each guess costs one live connection, and servers lock an
address out after repeated failures. After the handshake every frame is encrypted
and authenticated with fresh per-connection keys.

## Group and PIN

- Group: the RFC 3526 2048-bit MODP group — safe prime `P = 2Q + 1`, `G = 2`
  (which generates the subgroup of prime order `Q`). Elements are encoded as
  256-byte big-endian integers.
- `expand(prk, n)` is HKDF-Expand with SHA-256 and empty info.
- `M = (int(expand(HMAC("NAS2 SPAKE2 generator", "M"), 264)) mod P)² mod P`, and
  `N` the same with `"N"` — nobody knows their discrete logarithms.
- `w = int(expand(HMAC("NAS2 SPAKE2 w", UTF-8(PIN)), 264)) mod Q`.

An element received from the peer must satisfy `1 < v < P − 1` and `v^Q ≡ 1`;
otherwise the handshake fails as an authentication error.

## Handshake (10 s for the whole exchange)

| Step | Direction | Bytes |
|---|---|---|
| ClientHello | C → S | `"NAS2"` · version `0x02` · purpose (`1` session, `2` file) · `X = G^x · M^w` |
| ServerHello | S → C | `"NAS2"` · version `0x02` · status · `Y = G^y · N^w` (zeros unless status is ok) |
| ClientProof | C → S | `HMAC(confirm_c, ClientHello ‖ ServerHello)` |
| ServerFinish | S → C | status · `HMAC(confirm_s, ClientHello ‖ ServerHello ‖ ClientProof)` |

`x`, `y` are uniform in `[1, Q−1]`. Status: `0` ok · `1` unsupported version or
purpose · `2` authentication failed (wrong PIN, invalid share, or the server isn't
paired yet) · `3` busy (rate-limited after repeated failures). On a non-zero status
the remaining bytes are zero and the connection closes.

Both sides compute `K = G^(xy)` — the client as `(Y · N^−w)^x`, the server as
`(X · M^−w)^y` — then, with `len8` = 8-byte little-endian length prefix:

```
TT   = len8(ClientHello[0:6]) ‖ len8(ServerHello[0:6]) ‖ len8(X) ‖ len8(Y) ‖ len8(K) ‖ len8(w)
main = SHA-256("NAS2 SPAKE2" ‖ TT)
confirm_c = HMAC(main, "NAS2 confirm client")    confirm_s = HMAC(main, "NAS2 confirm server")
K_c2s     = HMAC(main, "NAS2 key c2s")           K_s2c     = HMAC(main, "NAS2 key s2c")
```

Implementations cache `M^w`, `N^w` and their inverses per PIN, so `w` is never
the exponent of a per-connection computation whose timing a peer could measure.

A peer that doesn't start with `"NAS2"` is a pre-v2.11 app and is refused.

## Frames

```
length   uint32 BE  = 1 + len(body) + 16
ciphertext          = AES-256-GCM(key, nonce = 0x00000000 ‖ uint64 BE seq,
                                  plaintext = type ‖ body, aad = length bytes)
```

`seq` starts at 0 in each direction and increments per frame, so a dropped,
replayed, reordered or modified frame fails authentication and the connection is
closed. Max body: 16 MiB.

| Type | Body |
|---|---|
| `0x01` JSON | UTF-8 JSON object with a `"type"` field |
| `0x02` MOVE | `float32 dx, float32 dy` (BE) — trackpad move |
| `0x03` SCROLL | `float32 dx, float32 dy` (BE) |
| `0x04` DATA | raw file bytes (≤ 256 KiB) |

## Session messages (purpose 1)

The phone is always the client. Its first frame is `hello`; the Mac answers with
its own `hello`.

**Keep-alive.** Any message shows that the other side is there, so a `ping` is sent
only after a quiet spell: 15 s on the Mac, 20 s on the phone. A side that gets no
answer within 30 s drops the session (8 s on the phone when the screen has just been
turned on or the network has changed). While the phone's screen is off and both
sides know `idle`, the quiet spell is 180 s on the Mac and 200 s on the phone, so
the phone can sleep. The phone counts the time to answer only while it is awake.

Versions before v2.13 ping every 15 s and drop a session after 45 s of silence;
they get the short intervals.

| `type` | From | Fields |
|---|---|---|
| `hello` | both | `name`, `app` (version); phone adds `id` (stable install id), `filePort`, `clipSync`; Mac adds `adb` and, from v2.13, `idle: true` (it understands `idle`) |
| `status` | Mac | `adb` — the Mac also reaches *this* phone over ADB (compared by install id) |
| `prefs` | phone | `clipSync` |
| `idle` | phone | `on` — the screen is off. Sent on every change, and after `hello` if it is off; only to a Mac that announced `idle` |
| `clip` | both | `format` (`text` or `image/png`), `data` (text, or base64 PNG), `id` (sender's SHA-256 of the content), optional `age` (ms since it was copied) |
| `clip_ack` | both | `id` — echoed for every `clip` received, applied or not |
| `dnd` | both | `on` |
| `battery` | phone | `level` (0–100), `charging` |
| `find_phone` | Mac | — |
| `media_key` | phone | `key` |
| `mouse_click`, `mouse_right_click`, `mouse_down`, `mouse_up` | phone | — |
| `ping`, `pong` | both | — |

**Clipboard rules (both sides):** text is limited to 1,000,000 UTF-8 bytes and
images to 8 MB; password-manager / sensitive clips are never sent. A received
clip is ignored if it echoes something we sent in the last 30 s or duplicates
something received in the last 10 s (it may arrive over both Wi-Fi and ADB). A
sent clip stays pending until its `clip_ack` arrives and is re-sent, with its
`age`, after a reconnect; a clip carrying `age` only applies if it is newer than
the receiver's own latest copy, and copies older than 5 minutes are dropped. The
Mac treats whatever is on its pasteboard at startup as old.

## Knocking

A phone with its screen off retries only every few minutes. When the Mac wakes up,
starts, or has something for a phone that isn't connected, it *knocks*: it opens a
TCP connection to the phone's file port and closes it without sending anything.

A phone (v2.13+) without a session takes any incoming connection as a reason to
look for the Mac right away, at the addresses it knows and at the one that knocked
(unless a Manual Mac IP is set). A knock carries no authority: the phone still runs
the normal handshake, in which the other side has to prove it knows the PIN. Knocks
count at most once every 10 s, and after one that led to a wrong PIN they are
ignored for 10 minutes, so knocking can't be used to try PINs faster. Older phones
just see a connection that ended.

## File transfer (purpose 2)

```
C → S  {"type":"offer","name":…,"size":N,"sender":…}
S → C  {"type":"accept"}  |  {"type":"decline","reason":"user|timeout|storage|invalid"}
C → S  DATA frames, exactly N bytes in total
C → S  {"type":"done","sha256":"<hex of the N bytes>"}      (or {"type":"abort"})
S → C  {"type":"saved","name":…}  |  {"type":"error","reason":…}
```

The receiver writes to a hidden `.part` file and only reveals it after the size
and SHA-256 match, so an interrupted or corrupted transfer never leaves a
truncated file. The sender reports success only after `saved`. A queued file is
only dropped after `saved` or a `decline` with reason `user`; `timeout` (nobody
answered the prompt) keeps it queued.

## ADB side channel

When wireless/USB ADB is connected the Mac also:

- runs `adb reverse tcp:53319 tcp:<port>` (the Mac's listening port, 53340 by
  default), so the phone can reach the session through `127.0.0.1:53319` when
  Wi-Fi peer-to-peer traffic is blocked;
- pushes its PIN to the app (`airshare.set_pin` broadcast — only the ADB shell
  can send it), so pairing is automatic; reads the app's install id from
  `files/.device_id` to know whether ADB reaches the same phone as the session;
- starts `ShellBridge` from the installed APK with `app_process`, which runs as
  the shell user and can therefore read the clipboard in the background
  (Android 10+ blocks that for apps). If it can't start, a plain shell script
  takes over.

From v2.13 the Mac starts ShellBridge with the argument `quiet`: it then sends
nothing while nothing happens, and the Mac sends `PING` when it wants to know
whether the link still works. Without the argument it sends `TICK` every ~5 s,
which older Mac apps rely on. `CAPS:PING` tells the Mac that `PING` is understood.

ShellBridge lines:

| Direction | Line |
|---|---|
| phone → Mac | `READY` · `CAPS:PING` · `TICK` (not with `quiet`) · `PONG` · `CLIP:<age ms>:<base64>` · `CLIPSYNC:<0\|1>` · `FOCUS:<zen mode>` · `FILE:<size>:<name>` · `ACK:<id>` · `SETERR:<id>` · `ERR:<message>` |
| Mac → phone | `SET:<age ms, or -1>:<id>:<base64>` — with an age, a newer clip already on the phone is kept (still `ACK`ed) · `PING` |
