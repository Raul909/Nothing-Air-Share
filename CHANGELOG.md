# Changelog

All notable changes to **Nothing AirShare**. The newest build is always on the
[Releases page](https://github.com/Raul909/Nothing-Air-Share/releases/latest).

## v2.13.0 — Lighter on Both Batteries

> Update both apps for the full effect. v2.12 and v2.13 work together, but the
> savings that need both sides (rare pings, reconnecting on call) only apply once
> both are on v2.13.

**Phone app: battery**
- The phone can sleep again. AirShare used to hold a wake lock and a low-latency
  Wi-Fi lock for as long as it ran. Now it stays awake only for the moment it
  takes to handle a message, and for transfers and Find Phone. In a 7-minute
  test in Android's deep Doze mode it held the phone awake for 2 seconds instead
  of the whole time, and copies from the Mac still arrived
- With the screen off, the connection is checked every 3 minutes instead of every
  15 seconds, and a missing Mac is looked for less and less often (up to every
  5 minutes). Picking up the phone tries again at once
- Searching for nearby devices stops once the Mac is connected, and while the
  screen is off; opening the menu with the device list starts it again
- Low-latency Wi-Fi is on only while the trackpad is open
- The list of nearby devices is refreshed only while the menu is open, and the
  notification only when its text changes

**Phone app: ADB bridge**
- Android now tells the bridge about clipboard changes, so copies reach the Mac
  right away. It used to look every 0.4 seconds
- Do Not Disturb is read directly instead of starting a `settings` process every
  5 seconds. Over an idle minute on a test phone (emulator) the bridge's CPU time
  fell from about 0.26 s to 0.01 s or less, and it sends nothing while nothing
  happens

**Phone app: size and privacy**
- The APK is now an optimised, non-debuggable release build: 2.2 MB instead of
  7.1 MB. It has the same signature, so it installs over the previous version
- The pairing PIN and the app's id are no longer included in cloud backups or
  copied to a new phone; pair a new phone with the PIN

**Mac app: battery**
- Focus changes are reported by macOS instead of starting a `defaults` process
  every 5 seconds, and the ADB server reports devices instead of an `adb` process
  every 10–15 seconds. Over two minutes on an untouched Mac with no phone
  connected, the background work went from 32 started processes to none, and from
  about 0.5 s of CPU time to 0.02 s
- The clipboard is checked 4 times a second while you use the Mac, once a second
  after 30 seconds without input, and every 3 seconds after 10 minutes
- Connections are only pinged when they have been quiet

**Connection**
- Before the Mac sleeps it signs off, so the phone doesn't hold on to a dead
  connection. When it wakes up, or has something for a phone that isn't connected,
  it calls the phone, which reconnects within a few seconds
- When you pick up the phone or change networks, a dead connection is found within
  about 8 seconds; it could take 45 before
- The Mac no longer goes to sleep on its own in the middle of a file transfer
- **Find Phone** also works when the phone isn't connected at that moment, as long
  as it's on the same network

**Fixes**
- A copy sent over ADB just after **Clipboard Sync** was switched off on the phone
  is no longer applied
- Devices that left the network while the app was in the background no longer stay
  in the nearby list

## v2.12.0 — Mac App Download & Easy-to-Read Text

**Mac app**
- Ships as **NothingAirShare.dmg**: drag it to Applications and open it. Homebrew,
  Python and Terminal are no longer needed (`setup_mac.command` still builds it
  from source, e.g. for Intel Macs)
- ADB is optional and isn't bundled. **Connect ADB** offers **Download ADB**,
  which fetches Google's platform tools from `dl.google.com`, refuses them unless
  they're signed by Google, and keeps them in `~/.nothing_sync/platform-tools`.
  An existing Homebrew or Android Studio `adb` is used first
- If another app holds AirShare's port, the Mac app no longer retries forever:
  it moves to a free port (53341–53350), advertises that one over Bonjour and the
  ADB tunnel, and says which app is in the way
- The app asks for local-network access with a clear reason, and its Bonjour
  services are declared so macOS lets discovery through

**Works alongside LocalSend**
- AirShare's port moved from 53317, which LocalSend also uses, to **53340**, on the
  Mac and for the phone's own file server, so the two apps no longer fight over
  it on either device. Phones find the new port by themselves (Bonjour and the
  ADB tunnel); a port saved in the phone's Settings under the old default is
  updated automatically. With a Manual Mac IP on an older phone app, set *Mac
  Command Port* to 53340

**Phone app: text size**
- New **Text size** setting with six steps from 85% to 175% (**A−**/**A+** or a
  slider) that scales every piece of text in the app, including dialogs and the
  device list, on top of the phone's own font size. It applies right away; big
  headings grow a little less so they don't crowd the screen
- **Easy-to-read font** swaps the dot-matrix lettering for a plain typeface and
  darkens grey text
- An **Aa** button on the home screen opens it directly
- Layouts grow with the text instead of cutting it off: toolbars, buttons and
  fields have a minimum height and stretch, cards in a row stay the same height,
  and from 130% the home screen switches to one card per row
- Replaces the old Small/Default/Large font option (your choice carries over)

**Phone app: fixes**
- The light theme showed dark cards with dark text, and the menu and back
  icons were invisible; cards, icons and dialogs now follow the theme
- The status card and notification pointed to a "Security PIN" setting that
  doesn't exist; they now name **Pairing PIN**
- The version shown in the menu and About comes from the app itself

**Repository**
- Removed the pre-v2.11 scripts (`clipboard_sync.py`, `setup_app.py`, the old
  LaunchAgent and `build_apk.sh`) and unused images

## v2.11.0 — Paired & Encrypted, Reliable Sync Everywhere

> **Update both sides:** v2.11 speaks a new encrypted protocol (see
> [PROTOCOL.md](PROTOCOL.md)). Install the new APK *and* re-run
> `setup_mac.command`; each side tells you if the other is still on an old
> version. Phones connected over ADB are paired automatically; otherwise enter
> the PIN from the Mac's **🔑 PIN** button in the phone's Settings.

**Security**
- The Wi-Fi link was unauthenticated: any device on the same network could
  connect to port 53317 and receive every clipboard copy from the Mac, replace
  the Mac clipboard, move the mouse and press keys, or impersonate the Mac to
  receive the phone's clipboard. Every connection now starts with a SPAKE2
  handshake keyed by the pairing PIN — the PIN never crosses the network and a
  recorded or spoofed handshake can't be used to guess it offline — and all
  traffic, session and file transfers, is encrypted and authenticated with
  AES-256-GCM
- New installs get a random 6-digit pairing PIN instead of the shared default
  `1234`; the Mac pushes it to the phone over ADB; **🔑 PIN** in the menu shows
  or changes it (previously only editable in `config.json`)
- Wrong-PIN attempts lock the sender out with increasing delays and the Mac
  shows who tried; handshakes must finish within 10 s and connections per
  address are capped, so a misbehaving device can't tie up the server
- A file shared to AirShare by another app can't point into AirShare's own
  private storage
- Copies marked secret by password managers (macOS `ConcealedType`/`TransientType`,
  Android's `IS_SENSITIVE`) are never synced or saved to history
- `~/.nothing_sync` (PIN, clipboard history, log) is now readable only by you
- Clipboard text is no longer written to the phone's system log

**Clipboard**
- Phone → Mac sync works in the background again: Android 10+ blocks background
  clipboard reads for apps and `cmd clipboard` doesn't exist on stock Android,
  so over ADB the Mac now runs a small helper from the APK as the shell user
- Without ADB: **Send clipboard** on the notification, **Send to Mac** in the
  text-selection menu, or simply opening the app sends what you copied
- A copy made while the other device was away — or lost with a dropping
  connection — is delivered when it comes back (within 5 minutes): clips are
  acknowledged and re-sent until they are, unless the other side has copied
  something newer since
- Whatever was on the Mac's clipboard when the app started no longer overwrites
  a newer clip on the phone
- Rapid copies could bounce an older value back over the second link (Wi-Fi +
  ADB); echoes and duplicates are now dropped by content
- Copying text over ~100 KB no longer drops the session; both sides share a
  1 MB limit
- ADB path: text with backslashes (`\n`, Windows paths…) is no longer mangled
- Mac → phone images work over Wi-Fi too and go straight onto the phone's
  clipboard, ready to paste
- The phone's **Clipboard Sync** switch now applies to the ADB path as well
- Restoring a history item no longer sends it twice

**Files**
- Transfers are verified with SHA-256 and acknowledged: the sender reports
  success only once the receiver has stored the file; a file that grows or
  shrinks mid-transfer is rejected instead of saved truncated
- Phone → Mac over ADB: the phone's copy is deleted only after the Mac has
  saved it (it used to be deleted first), sizes are verified, failed pulls are
  retried and concurrent pulls of the same file can't collide
- Mac → phone over ADB no longer overwrites a same-named file and the result
  shows up in Files/Photos right away
- Files from the phone are routed to Pictures / Documents / NothingDrop the
  same way over Wi-Fi as over ADB
- Wi-Fi transfers to the Mac used a System Events dialog that the app isn't
  allowed to show, so they could be declined without any prompt; it's now a
  native dialog
- Transfers to the phone were declined whenever the app wasn't open; you now
  get an Accept/Decline notification
- Fallbacks everywhere: the session also runs through the ADB tunnel when Wi-Fi
  blocks device-to-device traffic; Mac → phone tries ADB, then Wi-Fi, then waits
  in an outbox; phone → Mac tries ADB, then Wi-Fi, then waits in a queue
- A queued file is only dropped once saved or explicitly declined — a prompt
  nobody answered on the Mac keeps it queued; every file of a multi-file share
  is opened right away, so later ones aren't lost if you leave the app
- ADB is only used for "the phone" when it's the same device as the Wi-Fi
  session (an emulator or tablet on ADB no longer receives your files)
- Sharing a file and rotating the phone no longer sends it twice; files saved
  into `~/NothingDrop` via rename (atomic saves) are picked up too

**Mac**
- Media keys from the phone never worked (the event type was 8, `NX_MOUSEENTERED`,
  instead of 14, `NX_SYSDEFINED`)
- Double-tap-and-drag now really drags (dragged events while the button is
  down), two taps make a real double-click, the pointer stays on screen and a
  drag is released if the phone disconnects
- **Send File** next to a nearby device did nothing (it raised an error)
- Focus → phone DND: the ADB command didn't exist (`set_dnd` is right, and
  Priority mode keeps alarms working), the phone ignored it over Wi-Fi, and the
  app switched the phone's DND off at every launch; phone DND changes are no
  longer echoed back as notifications
- `config.json` is written atomically with a backup (a crash used to reset the
  PIN); a corrupted history database is replaced instead of disabling history
- Non-ASCII file names over ADB no longer crash the event stream
- **AirDrop Last** button (forward the last received file to an iPhone),
  connection details (Wi-Fi / ADB) in the popover, multi-file **Send Files**,
  working card hover, quicker recovery after sleep, clean shutdown

**Android**
- Clear status everywhere: **CONNECTED** (Wi-Fi/ADB), **NOT PAIRED**,
  **WRONG PIN**, **UPDATE MAC APP** — on the dashboard and the notification
- Connection-state race fixed (the UI could say "Connected" after a stop);
  malformed messages no longer drop the session; discovery restarts when Wi-Fi
  returns (it used to stay broken if it failed once)
- Find Phone rings at full alarm volume and restores it afterwards
- **Focus / Do Not Disturb Sync** setting; phone DND changes are reported to
  the Mac

**Development**
- Protocol spec (`PROTOCOL.md`) with matching test vectors on both sides;
  Python tests (`python3 -m unittest discover tests`) and JVM tests including a
  live Kotlin ↔ Python interop test

## v2.10.0 — Security, Stability & Performance Overhaul

> **Update both sides:** install the new APK on your phone *and* re-run
> `setup_mac.command` on your Mac. The new APK installs over the old one — no
> uninstall needed, settings are kept.

**Security** *(Mac app — please update)*
- Fixed a critical issue where crafted clipboard text or a file name sent from
  any device on the same Wi-Fi could run commands on the Mac (AppleScript
  injection through notifications and the Accept dialog)
- Incoming file names can no longer write outside the drop folder (`../` paths)
- Logs no longer record clipboard contents, transfer PINs or ADB pairing codes

**Mac — stability**
- All ADB commands have timeouts, so a stuck `adb` can no longer freeze the app
- Works when your phone shows up twice in ADB (USB + Wi-Fi, or mDNS + IP) —
  no more "more than one device/emulator" failures
- A silently dropped wireless-ADB link is detected within 30s instead of the
  menu bar showing **Connected** forever
- Reconnecting no longer overwrites your Mac clipboard with an old phone clip or
  pops a "Do Not Disturb Disabled" notification
- Phone files with spaces in their names now transfer correctly, and files are
  never pulled while the phone is still writing them
- Files received from the phone no longer bounce straight back to it
- Interrupted transfers are cleaned up and reported instead of leaving a
  truncated file that looked successful
- **AirDrop forwarding works again** on current macOS (AirDropped files are
  tagged `sharingd`, which the forwarder didn't recognize)
- **Send Files**, the drop folder and AirDrop forwarding now fall back to Wi-Fi
  when ADB isn't connected (the phone shows an Accept prompt)
- **Find Phone** works over ADB too (the fallback broadcast was being dropped by
  Android)
- Connection status stays accurate when only one of ADB / Wi-Fi drops
- Only one copy of the app can run at a time; logs are written to
  `~/.nothing_sync/airshare.log`

**Mac — performance**
- Notifications no longer block — trackpad input stays smooth while clipboard
  notifications are shown
- The clipboard watcher only touches the main thread when the clipboard
  actually changes; the popover only redraws when something changed
- **Image clipboard sync (Mac → phone over ADB) works** — it used to error on
  every image copy

**Android — stability**
- Fixed crashes when the sync service restarts (e.g. after changing the local
  port), when network discovery fails to start, and when a file arrives after
  the app screen was closed
- Incoming files are declined if nobody can answer the prompt (instead of
  hanging forever), saved only once complete, and show up in Files/Photos
  immediately
- **Send Files** with no device selected now sends to your Mac (it used to do
  nothing); sharing large files no longer freezes the app
- Reconnects to the Mac as soon as Wi-Fi comes back
- The battery level on the Mac no longer goes stale, and is sent on connect
- The **Manual Mac IP** setting now actually works (for networks that block
  discovery)
- The battery-optimization exemption prompt now opens correctly

**Setup**
- `setup_mac.command` keeps your installed app if the build fails, shows where
  the build log is, and quits the old version before installing the new one

## v2.9.1 — Background Reliability, Trackpad Overhaul & Universal Media

**Background Connection** *(fixes "wireless debugging keeps stopping" + clipboard dropping out)*
- New persistent **foreground service** holds a high-performance **Wi-Fi lock** + wake lock, so the link survives screen-off and Doze instead of dying in the background
- One-time **battery-optimization exemption** and **notification** prompts on first launch
- **Boot receiver** auto-restarts sync after a reboot — clipboard sync and remote input stay alive

**Trackpad — now behaves like a MacBook**
- **Tap-to-click fixed** — a 0.5 px jitter threshold used to swallow most taps (and every double-tap); replaced with a proper touch-slop
- **Two-finger tap = right-click**, **two-finger drag = scroll**, **double-tap-and-drag** to grab & move
- **Haptic feedback** on clicks and drag start/stop
- **Pointer acceleration** for fast, natural movement; removed a cross-thread race + extra thread hop that were adding input lag

**Media Remote**
- **Volume up / down / mute** buttons added
- **Next / Previous now work** — replaced the Spotify/Music-only AppleScript with system-wide media keys that control whatever is actually playing (Music, Spotify, Safari, Chrome, YouTube, VLC, and more)

**Setup**
- New one-click **`setup_mac.command`** installer + a beginner-friendly setup guide for non-technical users

## v2.8.0 — Connection Stability, Menu Bar Sync & Latency Optimization

**Connection Stability**
- Fixed random socket drops caused by incomplete `recv()` reads — added reliable `recv_exact()` helper
- Android command socket (trackpad/media) now auto-reconnects with exponential backoff (3 retries)
- Added connection state lock to prevent race conditions between Bonjour auto-discovery and ADB monitor
- File transfer timeout now scales dynamically with file size (no more timeouts on large files)
- Android TCP server retries binding with backoff if port is occupied
- Socket errors are now surfaced to the Android UI with automatic reconnection

**Menu Bar Popover**
- Popover now auto-refreshes every 2 seconds while open (clipboard history, devices, battery update live)
- Clipboard history shows 3 items (was 2) — matches documentation
- Nearby devices shows up to 3 (was 2)
- Fixed memory leak from button maps growing without bound on each refresh
- Battery display no longer flickers from duplicate updates

**Latency Optimization**
- Phone→Mac clipboard sync reduced from ~2s to ~600ms (3.3× faster)
- Trackpad input uses binary protocol (9 bytes vs ~50 bytes JSON) with 16ms move coalescing for ~60fps
- `TCP_NODELAY` enabled on Mac TCP server — eliminates up to 200ms Nagle buffering
- File transfer buffers increased from 64KB to 256KB for better Wi-Fi throughput
- Removed redundant `dumpsys battery` ADB polling — uses real-time Android TCP broadcasts only
- Battery broadcasts debounced to 30s intervals to prevent socket storms
- Files sent from Android now stream directly from URI without cache copy (saves memory + storage)

---

Older versions (v2.7.x and earlier) are listed on the [Releases page](https://github.com/Raul909/Nothing-Air-Share/releases).
