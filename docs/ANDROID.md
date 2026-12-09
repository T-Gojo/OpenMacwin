# OpenMacwin Android App (`android/`)

Local Wi-Fi companion app for **OpenMacwin** (`io.github.tgojo.openmacwin`): shared clipboard, file transfers, opt-in Mac cursor & keyboard control, and an on-device Terminal & SSH helper.

## Features
- **Home:** one-tap sharing on/off, live peer counts, **Scan QR code**, **Pairing code**, **Devices**, **Mac cursor & keyboard**, **Terminal & SSH**, **Send something**, and **Settings**.
- **QR Pairing:** **Scan QR code** reads the `mwspair://` pairing link from the desktop app ([PAIRING.md](PAIRING.md)).
- **Mac → Android Cursor & Keyboard (`RemoteControlService`):** dedicated, opt-in AccessibilityService (kept separate from clipboard copy detection) that renders a floating macOS-style pointer and translates Mac clicks, drags, two-finger scroll, pinch-zoom, typing, and `Fn` dictation over encrypted local Wi-Fi.
- **Terminal & SSH (`TerminalActivity`):** on-device `/system/bin/sh` shell plus a 1-tap Termux OpenSSH (`port 8022`) setup command.
- **Quick Settings Tile:** add **Send clipboard** to Quick Settings for 1-tap clipboard push without opening the app.

## Build & Test
Run Gradle tasks one at a time:
```bash
cd android
./gradlew testDebugUnitTest
./gradlew assembleDebug
```
