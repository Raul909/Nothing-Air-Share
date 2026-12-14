<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="apk/icon_dark.png">
    <source media="(prefers-color-scheme: light)" srcset="apk/icon.png">
    <img alt="Nothing AirShare Logo" src="apk/icon.png" width="96" height="96" />
  </picture>
</p>

# Nothing AirShare & Sync ⚪️⚫️

**Seamless file sharing and bidirectional clipboard sync between iOS, macOS, and Nothing OS—without custom iOS apps.**

*Featuring a custom, minimalist Nothing OS-inspired dot-matrix adaptive icon designed with transparency. It dynamically inverts between light and dark themes to fit perfectly in your browser or phone launcher! Showcasing open-source collaboration and creative interface design.*

[![Download Latest APK](apk/download_latest.svg?v=2.11.0)](https://github.com/Raul909/Nothing-Air-Share/releases/latest/download/NothingAirShare.apk)

<p align="center">
  <a href="https://github.com/Raul909/Nothing-Air-Share/releases/latest"><img alt="Latest Release" src="https://img.shields.io/github/v/release/Raul909/Nothing-Air-Share?style=for-the-badge&color=e60012&label=latest"></a>
  <img alt="Downloads" src="https://img.shields.io/github/downloads/Raul909/Nothing-Air-Share/total?style=for-the-badge&color=000000&label=downloads">
  <img alt="Platform" src="https://img.shields.io/badge/for-Nothing%20OS%20%C2%B7%20macOS%20%C2%B7%20iOS-000000?style=for-the-badge">
  <a href="https://github.com/Raul909/Nothing-Air-Share/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/Raul909/Nothing-Air-Share?style=for-the-badge&color=e60012"></a>
</p>

---

## ✨ Why Nothing AirShare?

Apple keeps AirDrop and Universal Clipboard locked to Apple devices — so your **Nothing Phone** gets left out. Nothing AirShare bridges that gap by using your Mac as a quiet relay: **nothing to install on your iPhone**, a lightweight companion app on your Nothing Phone, and everything running **locally over your own Wi‑Fi** — no cloud, no account, no telemetry.

- 🍎🤝⚫️ **Bridges Apple ↔ Nothing** — reuses native AirDrop + Universal Clipboard; zero setup on iOS
- 📋 **Instant two‑way clipboard** — copy on your Mac, paste on your phone (and back) — text *and* images
- 📁 **Effortless file sharing** — drag into a folder or use the Share Sheet; files auto‑sort into Pictures / Documents / Downloads
- 🖱️ **Phone as a trackpad + media remote** — steer your Mac's cursor and playback wirelessly
- 🔔 **Find My Phone**, 🌙 **Focus / DND sync**, and 🔋 **live battery** right in the menu bar
- 🔐 **Paired & encrypted (v2.11)** — devices pair with a PIN that never crosses the network; everything between them is end-to-end encrypted and tamper-proof
- 🧩 **Never loses your stuff** — checksummed file transfers, automatic Wi‑Fi ↔ ADB fallback, and anything sent while offline is delivered when the other side comes back
- ⚫️ **Premium Nothing OS aesthetic** — a dot‑matrix menu‑bar app with a custom adaptive icon

> New here? Jump straight to **[Install the Android app](#-install-the-android-companion-app)** and **[Install the macOS daemon](#️-install-the-macos-sync-daemon)**.

---

## ⚡️ Ecosystem Architecture

```
                           ┌──────────────────┐
                           │     MacBook       │
                           │  (Menu Bar ⚫️)    │
                           │  Custom Popover  │
                           │  unified_sync.py │
                           └─────────┬────────┘
                                     │
                 ┌───────────────────┼──────────────────┐
                 │                   │                  │
          Wireless ADB         Wi-Fi session      Apple Native
       (background sync +    (paired, encrypted)  (AirDrop + UC)
         Wi-Fi fallback)             │                  │
    ┌────────────▼───────┐           │       ┌───────────▼──────────┐
    │   Nothing Phone    │◄──────────┘       │   iPhone / iPad      │
    │                    │                   │                      │
    │  NothingAirShare   │                   │  No app required —   │
    │  Companion App     │                   │  uses native AirDrop │
    │  (APK v2.11.0)     │                   │  & Universal         │
    │                    │                   │  Clipboard           │
    └────────────────────┘                   └──────────────────────┘
```

**Three components, one seamless loop:**

| Component | What It Does |
|---|---|
| **Android APK** | Clipboard bridge, Share Sheet integration, file sender/receiver, card-grid dashboard with trackpad & media remote, Find Phone ring receiver, and a small helper the Mac runs over ADB for background clipboard sync |
| **macOS Daemon** | Menu bar popover with premium Nothing OS dark/red styling, manages the ADB stream, clipboard bridge, Bonjour discovery, the encrypted session/file server, and the AirDrop forwarder |
| **iOS** | Zero setup — Apple's native AirDrop and Universal Clipboard flow through the Mac automatically |

Wi‑Fi and ADB back each other up: whichever link is up carries the data, and if
Wi‑Fi blocks device-to-device traffic the phone reaches the Mac through the ADB
tunnel instead. The wire protocol is documented in **[PROTOCOL.md](PROTOCOL.md)**.

---

## 📲 Install the Android Companion App

### Option A — Direct Download (Recommended)
1. Download the latest version to your phone:

   [![Download Latest APK](apk/download_latest.svg?v=2.11.0)](https://github.com/Raul909/Nothing-Air-Share/releases/latest/download/NothingAirShare.apk)

   **Previous Version:**
   [![v2.10.0](apk/version_v2.10.0.svg?v=2.10.0)](https://github.com/Raul909/Nothing-Air-Share/releases/download/v2.10.0/NothingAirShare.apk)

2. Open the downloaded file on your Nothing Phone
3. Tap **Install** (you may need to allow "Install from unknown sources" for your browser)
4. Open **Nothing AirShare** once to activate background sync

> **Updating from v2.10 or earlier?** Update **both** the phone app and the Mac app — v2.11 uses a new encrypted protocol, so mixed versions won't talk over Wi‑Fi (each side tells you when the other is out of date).

### Option B — Install Over ADB from Mac
Once your phone is connected over ADB (see below), install the downloaded APK with `adb install -r NothingAirShare.apk` and open it once on the phone.

---

## 🖥️ Install the macOS Sync Daemon

### Prerequisites
- macOS 12 Monterey or later
- [Homebrew](https://brew.sh) installed (The setup script will install it for you if missing)

### One-Click Installation

For the simplest experience, we provide an automated setup script that compiles the python daemon into a native macOS Application (`.app`).

1. **Clone or Download this repository** to your Mac.
2. Open the folder and **double-click `setup_mac.command`**.
   *(Note: The first time, you may need to right-click -> Open -> Open, since it's an unverified script from the internet).*
3. The script will automatically install dependencies and bundle the app.
4. Once finished, **Nothing AirShare.app** will be installed in your `/Applications` folder!

You can now launch it anytime from Launchpad or Finder. A **Nothing Dot (`⚫️`)** will appear in your Mac's menu bar. Click it to open the Popover panel!

---

## 🔗 Connect Your Nothing Phone

### 1. Pair (one time)

Your Mac and phone share a **pairing PIN**. It is never sent over the network — the devices run a password-authenticated key exchange (SPAKE2) that proves both know it — and it keys the encryption of everything they exchange.

- **Using ADB (recommended):** nothing to do. As soon as the phone is connected over ADB (next step), the Mac hands it the PIN automatically and the phone shows *"Paired with your Mac"*.
- **Wi‑Fi only:** click `⚫️` → **🔑 PIN** on the Mac to see the 6-digit PIN, then on the phone open **☰ → Settings → Pairing PIN**, type it in and tap **Save Settings**.

You can change the PIN any time from **🔑 PIN** (*Change PIN* or *New Random PIN*); connected phones are signed out and re-pair (automatically over ADB).

### 2. Connect over Wireless ADB (recommended)

ADB unlocks background clipboard sync on Android 10+ and silent file transfers. First-time pairing:

**On your Nothing Phone:**
1. Go to **Settings > System > Developer options** (If you don't see it, go to *About phone > Software info* and tap *Build number* 7 times to enable it).
2. Enable **Wireless Debugging** and tap into it.
3. Tap **Pair device with pairing code** — note the `IP:Port` (e.g. `192.168.x.x:4XXXX`) and the 6-digit Wi-Fi pairing code.

**On your Mac:**
1. Click the `⚫️` menu bar icon -> click **Connect ADB** at the bottom.
2. Select **Pair Device**.
3. Enter the `IP:Port` and the 6-digit pairing code shown on your phone, then click **Pair**.

After that, connecting is automatic: turn on **Wireless Debugging** and within seconds the Mac discovers the phone, connects, and the menu bar dot turns solid (`⚪️`). The popover shows **Connected** and which links are up (*Wi‑Fi*, *ADB* or both).

*If automatic connection does not trigger:* click `⚫️` → **Connect ADB** → **Connect** → enter the Wireless Debugging `IP:Port` shown on the phone's main Wireless Debugging screen.

### Wi‑Fi without ADB

The phone finds the Mac on its own over Bonjour. If your router blocks discovery, set **☰ → Settings → Manual Mac IP** on the phone.

---

## 📖 How to Use

### 📋 Clipboard Sync
| Direction | How |
|---|---|
| **Mac → Phone** | Copy anything on your Mac (`Cmd+C`) — text **and images** land on your phone's clipboard, ready to paste anywhere. Click the **Clipboard** card in the popover to re-send the current clipboard. |
| **Phone → Mac (ADB connected)** | Copy text in any app — it's on your Mac within about half a second, even with the AirShare app closed. |
| **Phone → Mac (Wi‑Fi only)** | Android 10+ only lets the app on screen read the clipboard, so: tap **Send clipboard** on the AirShare notification, choose **Send to Mac** in the text-selection menu, share text to AirShare, or just open the app — whatever you copied is sent. |
| **iPhone → Phone** | Copy on iPhone → Universal Clipboard syncs to Mac → Mac forwards to phone |
| **Clipboard History** | Click `⚫️` → **Clipboard History** in the popover → click any of the last 3 items to restore it (and send it to the phone) |

Good to know:
- **Passwords stay put.** Copies marked secret by password managers (1Password, Bitwarden, Apple Passwords, Android's sensitive flag…) are never synced or kept in history.
- **Nothing is lost or overwritten by stale data.** A copy made while the other device was unreachable is delivered when it reconnects (within 5 minutes), unless the other side has copied something newer since.
- **Clipboard Sync off on the phone** really is off — over Wi‑Fi *and* ADB.
- On Android 12+ you'll see *"Shell pasted from your clipboard"* when you copy on the phone while ADB is connected: that's the background bridge reading the new copy. (Android lets you hide these toasts under *Settings → Privacy → Show clipboard access*.)

### 📁 File Sharing
| Direction | How |
|---|---|
| **Mac → Phone** | Drag files into `~/NothingDrop`, or click **Send Files** in the popover (multiple files OK). Over ADB the phone receives them silently in `Download/NothingDrop`; over Wi‑Fi it asks you to **Accept** (as a notification when the app isn't open). If the phone is unreachable, the files are sent as soon as it reconnects. |
| **Phone → Mac** | Tap **Share → Nothing AirShare** on any file, or open the app → **SEND FILES**. When the Mac has ADB the transfer is silent; otherwise it goes over Wi‑Fi and the Mac asks you to **Accept**. Offline? It's queued and delivered when the Mac is back. |
| **Phone ↔ Nearby device** | Open the app → ☰ → **Nearby Devices** → **SEND** next to a Mac or phone (on the Mac: **Send File** next to the device in the popover) |
| **iPhone → Phone** | AirDrop a file from iPhone to Mac — the daemon auto-forwards it to your phone |
| **Phone → iPhone** | After receiving a file from the phone, click **AirDrop Last** in the popover |

Every transfer is encrypted and checked end to end (SHA‑256): an interrupted or damaged transfer never leaves a partial file behind, the sender only reports success once the file is safely saved, and nothing is deleted from the source until the copy is complete.

### 📱 Find My Phone
Click the **Find Phone** card on the Mac popover dashboard. Your phone plays its alarm at full volume for 15 seconds (then restores your volume) — over Wi‑Fi or ADB.

### 🌙 Focus Mode Sync
Turn a **Focus** on or off on your Mac → your phone's **Do Not Disturb** follows (Priority mode, like the phone's own DND tile — alarms still ring). Over ADB this just works; over Wi‑Fi only, enable **☰ → Settings → Focus / Do Not Disturb Sync** and allow *Do Not Disturb access* when asked. When your phone's DND changes on its own, the Mac shows a notification.

### ⚙️ Command Control
Click the **Commands** card on the Mac popover dashboard. You can trigger predefined system actions on your Mac, such as:
- **Lock Screen**: Puts Mac display to sleep immediately.
- **Toggle Dark Mode**: OS-wide appearance shift.
- **Open Terminal**: Launches macOS Terminal app.
- **Take Screenshot**: Triggers the screen capture tool.
- **Put Mac to Sleep**: Sleeps the machine safely.

### 📁 Smart File Routing (Phone → Mac)
Files from your phone are sorted the same way whichever link carried them:
| File Type | Destination |
|---|---|
| Images (`.jpg`, `.png`, `.heic`, …) | `~/Pictures/NothingDrop/` |
| Documents (`.pdf`, `.docx`, `.txt`, …) | `~/Documents/NothingDrop/` |
| Everything else | `~/NothingDrop/` |

All received files are indexed by **Spotlight** — find them instantly with `Cmd+Space`.

### 📱 Companion App Features
| Card | What It Does |
|---|---|
| **SEND FILES** | Pick one or more files to send to your Mac (ADB, Wi‑Fi, or queued until it's back) |
| **CLIPBOARD SYNC** | Expands an inline text field — type and tap **COPY TO SYNC** to copy it and send it to the Mac |
| **REMOTE INPUT** | Opens a full-screen trackpad with **Multi-Touch Gestures**: <br>• 1-Finger Tap: Left Click (tap twice for a real double-click) <br>• Double-Tap and Drag: Click-and-drag <br>• 2-Finger Tap: Right Click <br>• 2-Finger Swipe Left/Right: Browser Back/Forward <br>• 3-Finger Swipe Up/Down: Mission Control / App Exposé <br>• 3-Finger Swipe Left/Right: Change Desktop Spaces |
| **MEDIA REMOTE** | Control Mac media playback and volume (Play/Pause, Next, Previous, Volume, Mute) for whatever is playing |
| **☰ Drawer** | Nearby devices (Macs 💻 and phones 📱), files waiting for the Mac, settings and about info |
| **⚙ Settings** | • **Pairing PIN** — must match the PIN under 🔑 in the Mac menu (set automatically over ADB) <br>• **Manual Mac IP** — for Wi‑Fi that blocks discovery (port `53317`) <br>• **Clipboard Sync**, **Find My Phone**, **Focus / Do Not Disturb Sync**, **Remote Trackpad** switches <br>• **Font Size** and **Theme** <br>• **⚙ Wireless Debugging** shortcut |

The status card at the top always tells you what's going on: **CONNECTED** (via Wi‑Fi or ADB), **NOT PAIRED**, **WRONG PIN**, or **UPDATE MAC APP**. The same status is on the AirShare notification.

---

## ⚙️ Keep It Running (Run on Mac Startup)

Since Nothing AirShare is now a native `.app`, setting it to run at login is incredibly simple!

**To launch automatically on startup:**
1. Open **System Settings** on your Mac.
2. Navigate to **General > Login Items**.
3. Click the `+` button under "Open at Login".
4. Select **Nothing AirShare.app** from your `/Applications` folder.

That's it — the `⚫️` dot will quietly appear in your menu bar every time you turn on your Mac.

---

## 🔒 Security & Privacy

- **Paired, not open:** a device must prove it knows the pairing PIN before it can read or set your clipboard, move your mouse, or send files. Pairing uses SPAKE2, a password-authenticated key exchange: the PIN never travels over the network, and someone who records your Wi‑Fi traffic — or pretends to be your Mac or phone — still can't test PIN guesses offline. Each guess needs a live attempt, and repeated wrong guesses lock the sender out. New installs get a random PIN.
- **Encrypted:** every message and file is encrypted with AES‑256‑GCM using keys unique to each connection; tampered, replayed or reordered data is rejected.
- **Local only:** no cloud, no account, no telemetry. ADB commands are accepted only from the ADB shell (`android.permission.DUMP`).
- **Your files stay private on the Mac:** settings and clipboard history (`~/.nothing_sync`) are readable only by your user account; the log never contains clipboard text, PINs or pairing codes.
- **Your PIN is still the key** — change it from **🔑 PIN** if someone else may have seen it.

Details: [PROTOCOL.md](PROTOCOL.md).

---

## 🩺 Troubleshooting

| Symptom | Fix |
|---|---|
| Something isn't syncing | Check the log at `~/.nothing_sync/airshare.log` (timestamped, auto-rotated at 2 MB). On the phone, the status card / notification says what's wrong. |
| Phone says **NOT PAIRED** or **WRONG PIN** | Click `⚫️` → **🔑 PIN** on the Mac and enter that PIN on the phone under **☰ → Settings → Pairing PIN** — or connect over ADB and it's set for you. The Mac also notifies you when a device tries the wrong PIN. |
| **UPDATE MAC APP** on the phone, or *"Your phone's AirShare app is out of date"* on the Mac | Install v2.11 on both sides (re-run `setup_mac.command`, install the new APK). |
| Phone never shows **CONNECTED** | Your router may block Bonjour/mDNS or device-to-device traffic. Connect over ADB (the phone then reaches the Mac through the ADB tunnel), or set **☰ → Settings → Manual Mac IP**. |
| Copying on the phone doesn't reach the Mac | Connect over ADB for automatic background sync. Without ADB, Android only allows it from the foreground: use **Send clipboard** on the notification or **Send to Mac** in the text-selection menu. |
| *"Shell pasted from your clipboard"* toasts on the phone | That's the background bridge reading what you just copied (Android 12+). Hide them under *Settings → Privacy → Show clipboard access*, if you like. |
| Mac Focus doesn't change the phone's DND (Wi‑Fi only) | Enable **Focus / Do Not Disturb Sync** in the phone's Settings and grant *Do Not Disturb access*. |
| "Already running" notification | Only one copy can run at a time. If you used the old LaunchAgent (`com.nothing.clipboard-sync.plist`), unload it: `launchctl unload ~/Library/LaunchAgents/com.nothing.clipboard-sync.plist` |
| Trackpad or media keys don't work | Grant **Accessibility** to *Nothing AirShare* in System Settings → Privacy & Security → Accessibility |
| `setup_mac.command` says the build failed | Your previous install is untouched; open the `build.log` it points to |

---

## 🧪 Development

```bash
# Mac side: protocol + daemon tests (uses a throwaway HOME, touches nothing real)
python3 -m unittest discover tests            # needs the .venv from setup_mac.command

# Android side: protocol tests, incl. live interop with the Python implementation
cd android
NAS_INTEROP_PYTHON=../.venv/bin/python3 ./gradlew testDebugUnitTest assembleDebug
```

The Mac (`airshare_proto.py`) and the phone (`proto/Proto.kt`) implement the same protocol and check the same test vectors — change both together.

---

## 📋 Changelog

*Full history: [CHANGELOG.md](CHANGELOG.md)*

### v2.11.0 — Paired & Encrypted, Reliable Sync Everywhere
**Security**
- Wi‑Fi connections are now paired with a PIN (SPAKE2 — no offline guessing, even by someone recording the traffic) and encrypted end to end. Before, any device on the same Wi‑Fi could read your clipboard as you copied, replace it, move your mouse, or push files.
- Random pairing PIN for new installs (was a shared `1234`), set automatically over ADB, viewable/changeable from **🔑 PIN**; wrong-PIN attempts are rate-limited and reported.
- Password-manager copies are never synced or stored; settings and history files are private to your user.

**Reliability & consistency**
- Phone → Mac clipboard now works in the background over ADB (the old method doesn't exist on stock Android), plus **Send clipboard** / **Send to Mac** for Wi‑Fi-only setups.
- Copies made while disconnected — or lost with a dropping connection — are delivered on reconnect (clips are acknowledged); stale clips can't overwrite newer ones, including whatever was on the Mac when it started; no more clipboard ping-pong between Wi‑Fi and ADB.
- Checksummed, acknowledged file transfers; phone files are deleted only after the Mac has saved them; no more overwriting same-named files on the phone; same folder routing for every path.
- Automatic fallbacks: Wi‑Fi ↔ ADB tunnel for the session, ADB ↔ Wi‑Fi ↔ queue for files, with retries.
- Fixed: media keys from the phone (never worked), click-and-drag, double-click, Focus/DND sync (both directions), **Send File** to nearby devices on the Mac, Wi‑Fi transfers to the Mac being declined without a dialog, transfers to the phone being declined when the app was closed, files shared twice after rotating the phone, the phone's Clipboard Sync switch being ignored.

### v2.10.0 — Security, Stability & Performance Overhaul
- AppleScript injection and path-traversal fixes; logs no longer contain clipboard text, PINs or pairing codes.
- ADB timeouts, single-device pinning, dead-link detection, single-instance lock, log file; crash fixes on the phone; Wi‑Fi fallback for Mac → phone files.

---

## 🖤 Tribute
This project is an unofficial tribute to the design language of [Nothing](https://nothing.tech). All rights to "Nothing", NDOT typography, and aesthetics belong to Nothing.
