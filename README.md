<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="apk/icon_dark.png">
    <source media="(prefers-color-scheme: light)" srcset="apk/icon.png">
    <img alt="Nothing AirShare Logo" src="apk/icon.png" width="96" height="96" />
  </picture>
</p>

# Nothing AirShare & Sync ⚪️⚫️

**Seamless file sharing and two-way clipboard sync between iPhone, Mac and Nothing Phone, with no app to install on the iPhone.**

<p align="center">
  <a href="https://github.com/Raul909/Nothing-Air-Share/releases/latest/download/NothingAirShare.apk"><img alt="Download Latest APK" src="apk/download_latest.svg?v=2.13.0"></a>
  &nbsp;
  <a href="https://github.com/Raul909/Nothing-Air-Share/releases/latest/download/NothingAirShare.dmg"><img alt="Download Mac App" src="apk/download_mac.svg?v=2.13.0"></a>
</p>

<p align="center">
  <a href="https://github.com/Raul909/Nothing-Air-Share/releases/latest"><img alt="Latest Release" src="https://img.shields.io/github/v/release/Raul909/Nothing-Air-Share?style=for-the-badge&color=e60012&label=latest"></a>
  <img alt="Downloads" src="https://img.shields.io/github/downloads/Raul909/Nothing-Air-Share/total?style=for-the-badge&color=000000&label=downloads">
  <img alt="Platform" src="https://img.shields.io/badge/for-Nothing%20OS%20%C2%B7%20macOS%20%C2%B7%20iOS-000000?style=for-the-badge">
  <a href="https://github.com/Raul909/Nothing-Air-Share/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/Raul909/Nothing-Air-Share?style=for-the-badge&color=e60012"></a>
</p>

---

## ✨ Why Nothing AirShare?

Apple keeps AirDrop and Universal Clipboard locked to Apple devices, so your **Nothing Phone** gets left out. Nothing AirShare bridges that gap by using your Mac as a quiet relay: **nothing to install on your iPhone**, a lightweight companion app on your Nothing Phone, and everything running **locally over your own Wi‑Fi**. No cloud, no account, no telemetry.

- 🍎🤝⚫️ **Bridges Apple ↔ Nothing**: reuses native AirDrop and Universal Clipboard, with zero setup on iOS
- 📋 **Instant two‑way clipboard**: copy on your Mac, paste on your phone (and back), text *and* images
- 📁 **Effortless file sharing**: drag into a folder or use the Share Sheet; files auto‑sort into Pictures / Documents / Downloads
- 🖱️ **Phone as a trackpad + media remote** for your Mac
- 🔔 **Find My Phone**, 🌙 **Focus / DND sync**, and 🔋 **live battery** in the menu bar
- 🔐 **Paired & encrypted**: devices pair with a PIN that never crosses the network; everything between them is end-to-end encrypted
- 🧩 **Never loses your stuff**: checksummed transfers, automatic Wi‑Fi ↔ ADB fallback, and anything sent while offline is delivered later
- 🪫 **Easy on the battery**: both apps stay idle until there is something to do
- 🔠 **Easy to read**: text size up to 175% on top of your phone's own font size, and a plain easy-to-read font

**New here?** [Install the phone app](#-install-the-android-companion-app) → [install the Mac app](#-install-the-mac-app) → [connect them](#-connect-your-nothing-phone).
**More:** [How to use](#-how-to-use) · [Battery](#-battery) · [Troubleshooting](#-troubleshooting) · [Development](#-development) · [What's new](#-whats-new)

---

## ⚡️ How It Fits Together

```
                           ┌──────────────────┐
                           │     MacBook      │
                           │  (Menu Bar ⚫️)   │
                           │ Nothing AirShare │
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
    │  NothingAirShare   │                   │  No app required:    │
    │  companion app     │                   │  uses native AirDrop │
    │                    │                   │  & Universal         │
    │                    │                   │  Clipboard           │
    └────────────────────┘                   └──────────────────────┘
```

| Component | What It Does |
|---|---|
| **Android app** | Clipboard bridge, Share Sheet integration, file sender/receiver, card dashboard with trackpad and media remote, Find Phone, and a small helper the Mac runs over ADB for background clipboard sync |
| **Mac app** | Menu-bar popover in Nothing OS dark/red styling; runs the ADB link, clipboard bridge, Bonjour discovery, the encrypted session/file server and the AirDrop forwarder |
| **iPhone** | Nothing to install: Apple's AirDrop and Universal Clipboard flow through the Mac |

Wi‑Fi and ADB back each other up: whichever link is up carries the data, and if
Wi‑Fi blocks device-to-device traffic the phone reaches the Mac through the ADB
tunnel instead. The wire protocol is documented in **[PROTOCOL.md](PROTOCOL.md)**.

---

## 📲 Install the Android Companion App

1. Download the latest version on your phone:

   [![Download Latest APK](apk/download_latest.svg?v=2.13.0)](https://github.com/Raul909/Nothing-Air-Share/releases/latest/download/NothingAirShare.apk)

   **Previous version:**
   [![v2.12.0](apk/version_v2.12.0.svg?v=2.12.0)](https://github.com/Raul909/Nothing-Air-Share/releases/download/v2.12.0/NothingAirShare.apk)

2. Open the downloaded file and tap **Install** (you may need to allow "Install unknown apps" for your browser)
3. Open **Nothing AirShare** once to start background sync, and allow it to run in the background when it asks

Already connected over ADB? `adb install -r NothingAirShare.apk` works too.

> **Coming from v2.10 or earlier?** Update **both** the phone app and the Mac app: since v2.11 they use an encrypted protocol, and each side tells you if the other is out of date.

---

## 💻 Install the Mac App

Needs macOS 12 Monterey or later on an Apple Silicon Mac (M1 or newer). On an Intel Mac, [build it from source](#-development) instead.

1. Download **NothingAirShare.dmg**:

   [![Download Mac App](apk/download_mac.svg?v=2.13.0)](https://github.com/Raul909/Nothing-Air-Share/releases/latest/download/NothingAirShare.dmg)

2. Open it and drag **Nothing AirShare** into **Applications**.
3. Open **Nothing AirShare** from Applications. A **dot (`⚫️`)** appears in your menu bar; click it to open the panel.

**The first time you open it**, macOS may say it can't check the app for malware, because it isn't signed with a paid Apple developer certificate. Click **Done**, open **System Settings → Privacy & Security**, scroll down to *"Nothing AirShare" was blocked* and click **Open Anyway**. You only need to do this once.

macOS may also ask to let it **find devices on your local network** (click **Allow**: that's how it reaches your phone). For the trackpad and media keys it asks for **Accessibility** access later, when you first use them.

**Start it with your Mac:** System Settings → General → Login Items → **+** → *Nothing AirShare*.

**Updating:** download the new DMG and drag the app into Applications again (choose **Replace**).

---

## 🔗 Connect Your Nothing Phone

### 1. Pair (one time)

Your Mac and phone share a **pairing PIN**. It is never sent over the network: the devices run a password-authenticated key exchange (SPAKE2) that proves both know it, and it keys the encryption of everything they exchange.

- **Using ADB (recommended):** nothing to do. As soon as the phone is connected over ADB (next step), the Mac hands it the PIN and the phone shows *"Paired with your Mac"*.
- **Wi‑Fi only:** click `⚫️` → **🔑 PIN** on the Mac to see the 6-digit PIN, then on the phone open **☰ → Settings → Pairing PIN**, type it in and tap **Save Settings**.

You can change the PIN any time from **🔑 PIN** (*Change PIN* or *New Random PIN*); connected phones are signed out and pair again (automatically over ADB).

### 2. Connect over Wireless ADB (recommended)

ADB unlocks background clipboard sync on Android 10+, pairing without typing the PIN, and silent file transfers.

**The first time, the Mac app offers to set ADB up for you.** Click `⚫️` → **Connect ADB** → **Download ADB**: it fetches Google's official Android platform tools (about 15 MB), checks they're signed by Google, and keeps them in `~/.nothing_sync`. If you already have `adb` (Homebrew or Android Studio), it uses that.

**On your Nothing Phone:**
1. Go to **Settings → System → Developer options** (no Developer options? Go to *About phone → Software info* and tap *Build number* 7 times).
2. Turn on **Wireless debugging** and tap into it.
3. Tap **Pair device with pairing code**: note the `IP:Port` (e.g. `192.168.x.x:4XXXX`) and the 6-digit code.

**On your Mac:**
1. Click `⚫️` → **Connect ADB** → **Pair Device**.
2. Enter the `IP:Port` and the 6-digit code shown on your phone, then click **Pair**.

After that, connecting is automatic: turn on **Wireless debugging** and within seconds the Mac finds the phone, connects, and the menu bar dot turns solid (`⚪️`). The panel shows **Connected** and which links are up (*Wi‑Fi*, *ADB* or both).

*If it doesn't connect by itself:* click `⚫️` → **Connect ADB** → **Connect** and enter the `IP:Port` from the phone's main Wireless debugging screen.

### Wi‑Fi without ADB

The phone finds the Mac on its own over Bonjour. If your router blocks discovery, set **☰ → Settings → Manual Mac IP** on the phone.

---

## 📖 How to Use

### 📋 Clipboard Sync
| Direction | How |
|---|---|
| **Mac → Phone** | Copy anything on your Mac (`Cmd+C`): text **and images** land on your phone's clipboard. Click the **Clipboard** card in the panel to send the current clipboard again. |
| **Phone → Mac (ADB connected)** | Copy text in any app: it's on your Mac almost instantly, even with AirShare closed. |
| **Phone → Mac (Wi‑Fi only)** | Android 10+ only lets the app on screen read the clipboard, so tap **Send clipboard** on the AirShare notification, choose **Send to Mac** in the text-selection menu, share text to AirShare, or just open the app. |
| **iPhone → Phone** | Copy on iPhone → Universal Clipboard syncs to the Mac → the Mac forwards it to the phone |
| **Clipboard History** | Click `⚫️` → **Clipboard History** → click any of the last 3 items to restore it (and send it to the phone) |

Good to know:
- **Passwords stay put.** Copies marked secret by password managers (1Password, Bitwarden, Apple Passwords, Android's sensitive flag…) are never synced or kept in history.
- **Nothing is lost or overwritten by stale data.** A copy made while the other device was unreachable is delivered when it reconnects (within 5 minutes), unless the other side has copied something newer since.
- **Clipboard Sync off on the phone** really is off, over Wi‑Fi *and* ADB.
- On Android 12+ you'll see *"Shell pasted from your clipboard"* when you copy on the phone while ADB is connected: that's the background bridge reading the new copy. (You can hide these under *Settings → Privacy → Show clipboard access*.)

### 📁 File Sharing
| Direction | How |
|---|---|
| **Mac → Phone** | Drag files into `~/NothingDrop`, or click **Send Files** in the panel. Over ADB the phone receives them silently in `Download/NothingDrop`; over Wi‑Fi it asks you to **Accept**. If the phone is unreachable, they're sent as soon as it's back. |
| **Phone → Mac** | **Share → Nothing AirShare** on any file, or open the app → **SEND FILES**. Silent over ADB; over Wi‑Fi the Mac asks you to **Accept**. Offline? It's queued and delivered later. |
| **Phone ↔ Nearby device** | In the app: ☰ → **Nearby Devices** → **SEND** next to a Mac or phone (on the Mac: **Send File** next to the device in the panel) |
| **iPhone → Phone** | AirDrop a file from the iPhone to the Mac: it's forwarded to the phone automatically |
| **Phone → iPhone** | After receiving a file from the phone, click **AirDrop Last** in the panel |

Every transfer is encrypted and checked end to end (SHA‑256): an interrupted or damaged transfer never leaves a partial file behind, and nothing is deleted from the source until the copy is complete.

Files from the phone are sorted the same way whichever link carried them:

| File Type | Destination |
|---|---|
| Images (`.jpg`, `.png`, `.heic`, …) | `~/Pictures/NothingDrop/` |
| Documents (`.pdf`, `.docx`, `.txt`, …) | `~/Documents/NothingDrop/` |
| Everything else | `~/NothingDrop/` |

### 📱 Find My Phone
Click the **Find Phone** card in the Mac panel. Your phone plays its alarm at full volume for 15 seconds (then restores your volume), over Wi‑Fi or ADB.

### 🌙 Focus Mode Sync
Turn a **Focus** on or off on your Mac and your phone's **Do Not Disturb** follows (Priority mode, like the phone's own DND tile; alarms still ring). Over ADB this just works; over Wi‑Fi only, turn on **☰ → Settings → Focus / Do Not Disturb Sync** and allow *Do Not Disturb access*. When the phone's DND changes on its own, the Mac shows a notification.

### ⚙️ Mac Commands
The **Commands** card in the Mac panel runs: **Lock Screen**, **Toggle Dark Mode**, **Open Terminal**, **Take Screenshot**, **Put Mac to Sleep**.

### 📱 Phone App
| Card | What It Does |
|---|---|
| **SEND FILES** | Pick one or more files to send to your Mac (ADB, Wi‑Fi, or queued until it's back) |
| **CLIPBOARD SYNC** | Type text and tap **COPY TO SYNC** to copy it and send it to the Mac |
| **REMOTE INPUT** | A full-screen trackpad: tap to click (twice for a double-click), tap twice and drag to drag, two-finger tap to right-click, two-finger swipe for Back/Forward, three-finger swipe for Mission Control, App Exposé and switching Spaces |
| **MEDIA REMOTE** | Play/Pause, Next, Previous, Volume and Mute for whatever is playing on the Mac |
| **Aa** | Straight to **Text size** |
| **☰ Menu** | Nearby devices (Macs 💻 and phones 📱), files waiting for the Mac, Settings and About |

**Settings:**
- **Text size**: six steps from 85% to 175% (**A−** / **A+** or the slider). It adds to your phone's own font size and applies right away. At the larger sizes the home screen shows one card per row.
- **Easy-to-read font**: swaps the dot-matrix lettering for a plain typeface and makes grey text darker
- **Pairing PIN**: must match **🔑 PIN** on the Mac (set automatically over ADB)
- **Manual Mac IP**: for Wi‑Fi that blocks discovery
- **Clipboard Sync**, **Find My Phone**, **Focus / Do Not Disturb Sync** and **Remote Trackpad** switches, **Theme**, and a **Wireless Debugging** shortcut

The status card at the top always says what's going on: **CONNECTED** (via Wi‑Fi or ADB), **NOT PAIRED**, **WRONG PIN** or **UPDATE MAC APP**. The AirShare notification shows the same.

---

## 🔒 Security & Privacy

- **Paired, not open:** a device must prove it knows the pairing PIN before it can read or set your clipboard, move your mouse or send files. Pairing uses SPAKE2: the PIN never travels over the network, and someone who records your Wi‑Fi traffic, or pretends to be your Mac or phone, still can't test PIN guesses offline. Repeated wrong guesses lock the sender out. New installs get a random PIN.
- **Encrypted:** every message and file is encrypted with AES‑256‑GCM using keys unique to each connection; tampered, replayed or reordered data is rejected.
- **Local only:** no cloud, no account, no telemetry. ADB commands are accepted only from the ADB shell. The only download the app ever makes is Google's platform tools, and only when you click **Download ADB**.
- **Private on the Mac:** settings and clipboard history (`~/.nothing_sync`) are readable only by your user account; the log never contains clipboard text, PINs or pairing codes.

Details: [PROTOCOL.md](PROTOCOL.md).

---

## 🪫 Battery

There is nothing to set up. Both apps wait for something to happen instead of checking for it over and over:

- **Phone, screen off:** AirShare lets the phone sleep and only wakes it for a moment when the Mac sends something. It checks the connection every few minutes and looks for nearby devices only while you're using the phone.
- **Phone, in use:** Wi‑Fi runs at full speed only while a file is moving or the trackpad is open.
- **Mac:** Focus, ADB devices and phone clipboard changes are reported by the system. While nobody touches the Mac, its clipboard is checked less often.
- **Mac asleep:** AirShare signs off before the Mac sleeps and calls the phone back when it wakes. It keeps the Mac awake only until a running transfer is done.

For the full effect, update both apps. v2.12 and v2.13 work together, but an old Mac app connected over ADB still needs the phone to stay awake.

---

## 🩺 Troubleshooting

| Symptom | Fix |
|---|---|
| macOS won't open the app | System Settings → Privacy & Security → **Open Anyway** (see [Install the Mac App](#-install-the-mac-app)) |
| Something isn't syncing | Check the log at `~/.nothing_sync/airshare.log`. On the phone, the status card and notification say what's wrong. |
| Phone says **NOT PAIRED** or **WRONG PIN** | Click `⚫️` → **🔑 PIN** on the Mac and enter that PIN on the phone under **☰ → Settings → Pairing PIN**, or connect over ADB and it's set for you |
| **UPDATE MAC APP** on the phone, or *"Your phone's AirShare app is out of date"* on the Mac | Install the latest version on both sides |
| Phone never shows **CONNECTED** | Your router may block Bonjour or device-to-device traffic. Connect over ADB (the phone then reaches the Mac through the ADB tunnel), or set **☰ → Settings → Manual Mac IP** |
| Mac says another app is using AirShare's port | AirShare has already moved to a free port and phones follow automatically. With a Manual Mac IP, enter the port from that notification as the phone's *Mac Command Port*. |
| Copies reach the phone late, or it keeps disconnecting while locked | On the phone: **Settings → Apps → Nothing AirShare → Battery → Unrestricted** (names vary by Android version) |
| Copying on the phone doesn't reach the Mac | Connect over ADB for automatic background sync. Without ADB, Android only allows it from the foreground: use **Send clipboard** on the notification or **Send to Mac** in the text-selection menu. |
| Trackpad or media keys don't work | Allow **Nothing AirShare** in System Settings → Privacy & Security → **Accessibility**. After an update, remove it from that list and add it again. |
| Mac Focus doesn't change the phone's DND (Wi‑Fi only) | Turn on **Focus / Do Not Disturb Sync** in the phone's Settings and grant *Do Not Disturb access* |
| Text on the phone is too small | Tap **Aa** on the home screen and move **Text size** up; turn on **Easy-to-read font** too |
| "Already running" notification | Only one copy can run at a time: quit the other one (`⚫️` → **Quit**) |

---

## 🧪 Development

```bash
# Mac app: build dist/Nothing AirShare.app (add "dmg" for dist/NothingAirShare.dmg)
mac/build.sh dmg

# Mac tests: protocol + daemon (uses a throwaway HOME, touches nothing real)
.venv/bin/python3 -m unittest discover tests      # .venv is created by mac/build.sh

# Android: unit tests (incl. live interop with the Python side) and the APK
cd android
NAS_INTEROP_PYTHON=../.venv/bin/python3 ./gradlew testDebugUnitTest assembleRelease
```

The APK lands in `android/app/build/outputs/apk/release/`. It is signed with your local debug key, so uninstall the released app before installing your own build.

`setup_mac.command` builds the Mac app from source and installs it into `/Applications` (it also works on Intel Macs).
The Mac (`airshare_proto.py`) and the phone (`proto/Proto.kt`) implement the same protocol and check the same test vectors, so change both together.

---

## 📋 What's New

### v2.13.0 — Lighter on Both Batteries
- **The phone can sleep again:** AirShare no longer keeps the processor and Wi‑Fi awake around the clock. Copies from the Mac still arrive while the screen is off.
- **A quieter Mac app:** it reacts to Focus, ADB and clipboard changes instead of starting helper processes every few seconds.
- **Faster to come back:** the Mac calls the phone when it wakes up, and a dead connection is noticed within seconds of picking the phone up.
- **Smaller phone app:** the download went from 7 MB to 2 MB.

*Full history: [CHANGELOG.md](CHANGELOG.md)*

---

## 🖤 Tribute
This project is an unofficial tribute to the design language of [Nothing](https://nothing.tech). All rights to "Nothing", NDOT typography, and aesthetics belong to Nothing.
