# OpenMacwin

**One keyboard, one mouse, one clipboard, file sharing, and 1-Click Fleet SSH / GPU control across your Mac, Windows PC, Linux workstation, and Android phone — 100% over your local Wi-Fi.**

No cloud account. No internet relay. No subscriptions. Everything stays on your local network and is end-to-end encrypted with **AES-256-GCM** using your own pairing code.

---

## Features

- **Instant Local Clipboard & File Sharing (Mac ↔ Windows ↔ Linux ↔ Android)**
  - Copy text, screenshots, images, or files/folders (`Cmd+C` / `Ctrl+C`) on one device and paste directly on any other device on your Wi-Fi.
  - Files arrive verified (SHA-256) in `~/MacWinShare/Received` (Mac/Linux), `%USERPROFILE%\MacWinShare\Received` (Windows), or Android **Downloads**.
- **Choose Any Primary Device & Primary Monitor (Cross-Platform Software KVM)**
  - **No MacBook required:** Pick **any** device (macOS, Windows, Linux, or Android) as your **Primary** device in the Displays stage or via `./mws primary <device|self>`.
  - **Bidirectional Control:** Both **macOS** (`MacController`) and **Windows** (`WindowsController`) can drive **Windows**, **macOS** (`MacInjector`), **Linux** (`LinuxInjector` via `xdotool`), and **Android** (`RemoteControlService`) over any of the 4 screen edges (Left, Right, Top, or Bottom) simultaneously.
  - **Multi-Monitor Support:** Pick which physical monitor triggers cursor crossing (`./mws displays` or the **Primary Monitor** card in the Displays UI).
  - Full macOS ↔ Windows shortcut translation (`Cmd` ↔ `Ctrl`, `Control+V` → `Win+V` Clipboard History, trackpad scroll & pinch-zoom, and `Fn` voice dictation relay).
  - **Android Control (No Root):** Dedicated opt-in Android AccessibilityService (`RemoteControlService`) renders a floating pointer with tap, long-press, drag, smooth scroll, pinch-zoom, Back (right-click), Home (middle-click), keyboard typing, and dictation paste.
- **Interactive Desktop App (`desktop/`)**
  - *Displays*-style 4-edge **Display Arrangement Stage**: choose your **Primary** device, drag other PCs and phones around it to set cursor crossing edges live without restarting, and pick your **Primary Monitor**.
  - Per-device cards for pointer/scroll speed, clipboard type toggles, Android telemetry & terminal launch, and Fleet SSH/GPU controls.
  - Native **Mac Glass** vibrancy (`Effect::Sidebar`) with **Classic** mode and **System / Light / Dark / Black** themes.
- **Android Companion App (`android/`)**
  - Instant **QR Code** pairing with the desktop app, automatic receiving, 1-tap Quick Settings tile, opt-in **Mac cursor & keyboard**, and a built-in **Terminal & SSH** screen (on-device shell + 1-tap Termux OpenSSH setup).
- **1-Click Fleet SSH, Android Terminal & NVIDIA GPU Offloading (`./mws fleet`)**
  - Generate standalone, zero-unzip **One-Click setup installers** (`./mws fleet oneclick`) for Windows, macOS, Linux, and Android Termux.
  - Choose **One-Way** (`Mac → Device`) or **Bidirectional** (`Mac ⇄ Device`) control and switch anytime.
  - Run elevated commands, interactive desktop-session jobs, compressed folder sync (`push`/`pull`), Android Wi-Fi/USB ADB shell & telemetry (`./mws fleet android-enroll`), and remote **NVIDIA GPU** workloads (`./mws fleet gpu` / `gpu-run`), plus a built-in stdio **MCP server** (`./mws fleet mcp`).

---

## Quick Start

### 1. Start the Local Daemon (Mac / Linux / Windows)

```bash
git clone https://github.com/T-Gojo/OpenMacwin.git
cd OpenMacwin
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# On macOS, also install PyObjC for clipboard images/files and cursor KVM:
.venv/bin/pip install pyobjc-framework-Cocoa pyobjc-framework-Quartz

# Generate or set your shared pairing code, then start:
./mws pair
./mws start
```

> Or run the platform installer scripts in [`install/`](install/) (see [`docs/MACOS.md`](docs/MACOS.md) and [`docs/WINDOWS.md`](docs/WINDOWS.md)).

### 2. Build the Interactive Desktop App (`desktop/`)

Requires Node.js 20+ and Rust (Tauri v2):

```bash
cd desktop
npm install
npx tsc --noEmit && npm run build
npx tauri build --bundles app
```

See [`desktop/README.md`](desktop/README.md) for macOS installation details.

### 3. Build the Android App (`android/`)

Requires JDK 17 and Android SDK 35:

```bash
cd android
./gradlew testDebugUnitTest
./gradlew assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Open **OpenMacwin** on Android → tap **Scan QR code** → scan the QR shown in **OpenMacwin → Pair a phone** on your Mac.

### 4. Connect Fleet Devices & Android Terminal

```bash
# Generate standalone 1-Click installers for Windows, macOS, Linux & Android Termux:
./mws fleet oneclick

# Connect an Android phone over USB or Wireless Debugging (enables Wi-Fi ADB + shell):
./mws fleet android-enroll --enable-cursor

# Daily commands:
./mws fleet list
./mws fleet info
./mws fleet ssh <device>
./mws fleet run <device> "uname -a"
./mws fleet push <device> ./MyProject
./mws fleet gpu
```

---

## How Networking & Security Work

- **100% Local Wi-Fi / LAN:** Devices discover each other via encrypted UDP beacons (`port 45788`) and exchange clipboard, files, and input frames over direct TCP (`port 45789`).
- **End-to-End Encrypted:** Every beacon and TCP frame is sealed with **AES-256-GCM** using a 256-bit key derived from your pairing code via **HKDF-SHA256**. No cloud server or external relay is used.
- **No Unwanted Access:** Fleet devices use dedicated `ed25519` keys with pinned host keys (`StrictHostKeyChecking yes`), LAN-scoped firewall rules, and instant revocation when switching from `bidirectional` back to `one-way`.

---

## Documentation

| Guide | Covers |
| :--- | :--- |
| [`desktop/README.md`](desktop/README.md) | Mac Glass Displays app, tray, settings & build steps |
| [`docs/FLEET.md`](docs/FLEET.md) | 1-Click setup, One-Way vs Bidirectional SSH, Android ADB/Termux, NVIDIA GPU & MCP |
| [`docs/PAIRING.md`](docs/PAIRING.md) | QR code pairing protocol (`mwspair://`) |
| [`docs/ANDROID.md`](docs/ANDROID.md) | Android companion app, cursor control & terminal |
| [`docs/MACOS.md`](docs/MACOS.md) | macOS permissions, LaunchAgent & setup details |
| [`docs/WINDOWS.md`](docs/WINDOWS.md) | Windows installation, startup & input injection |

---

## License

[MIT](LICENSE)
