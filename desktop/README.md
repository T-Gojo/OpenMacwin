# OpenMacwin menu bar & Displays app (`desktop/`)

A Tauri 2 + React 19 app over the clipboard/KVM daemon (`mws`) and the Fleet registry (`~/.macwinshare/fleet/`): a menu bar icon and one interactive window styled in **Mac Glass** (native `NSVisualEffectView` sidebar vibrancy on macOS, with **Classic** and **System / Light / Dark / Black** themes in Settings). The daemon does all clipboard and input sharing; this app reads and writes its files in `~/.macwinshare/` and invokes `./mws fleet` for on-demand SSH/Fleet actions — it opens no network socket of its own.

- **Menu bar:** live summary of what the daemon is doing (clipboard devices, active cursor edge & target computer, phone link), plus quick switches for *Share clipboard* and *Share keyboard and mouse*. The daemon publishes `status.json` every two seconds and hot-applies `requests.json` without a restart. The icon dims when nothing is connected.
- **Window** (*Open MacWinShare*):
  - **Displays** (interactive **Display Arrangement Stage**, modeled after macOS *System Settings → Displays → Arrange...*): **This Mac** sits at the center and every connected Windows PC, Linux machine, Mac, Fleet node, and Android phone appears around it as a proportional display tile.
    - **Drag & snap (or use arrow keys / 1-click edge buttons)** to move any computer or Android phone to the **Left**, **Right**, **Top**, or **Bottom** edge of **This Mac**. Moving a display dynamically updates `input_edge`, `input_target`, and `display_layout` in real time (`requests.json` + `config.json`, ≤250ms, no daemon restart). Multiple controllable devices (e.g. a Windows PC on `Left` and an Android phone on `Right`/`Bottom`) are armed simultaneously with glowing edge seams on **This Mac**.
    - **Click any display** to inspect and configure its services in place:
      - **Cursor & Keyboard Control:** enable/disable Mac keyboard & trackpad sharing for both Windows PCs and Android phones (with opt-in Android `RemoteControlService`), choose crossing edge, adjust **Pointer speed** (`0.4×–3.0×`) and **Trackpad scroll speed** (`0.4×–2.5×`), and toggle **Mac shortcuts & `Fn` voice dictation** (`⌘→Ctrl`, `⌃V→Win+V` Clipboard History, `Fn` hold/double-tap dictation paste).
      - **Clipboard & File Drop:** pause/resume live sync, toggle **Text / Images / Files / Send / Receive**, and view the latest transfer.
      - **Fleet SSH, Android Terminal & GPU Access:** switch **One-Way** (`Mac → PC`) vs **Bidirectional** (`Mac ⇄ PC`) control anytime, open an elevated SSH Terminal (or Android ADB/Termux shell) in one click, connect an Android phone over Wi-Fi ADB, refresh hardware/battery/NVIDIA GPU telemetry, or wake a sleeping PC (`Wake-on-LAN`).
    - **`+ Add Device` modal:** generates and reveals single-file zero-unzip **1-Click installers** (`~/MacWinShare/Fleet/Connect-*`) or shows the phone QR code.
  - **Fleet & 1-Click:** overview of all enrolled Fleet machines (CPU, RAM, NVIDIA GPU & VRAM badges), 1-Click setup package builder, and per-machine mode switches & SSH shortcuts (see [`docs/FLEET.md`](../docs/FLEET.md)).
  - **Pair a phone:** live phone connection card and on-demand pairing QR code (see [`docs/PAIRING.md`](../docs/PAIRING.md)).
  - **Settings:** appearance (**Mac Glass** vs **Classic**, **System / Light / Dark / Black**), device name, pairing code, and *Show the menu bar icon at login*.

Device name and pairing code belong to the daemon in `~/.macwinshare/config.json`. Saving one rewrites that file (preserving other fields, mode `0600`) and restarts the daemon's LaunchAgent (`launchctl kickstart -k gui/<uid>/com.macwinshare.agent`). Live cursor edge, target, pointer/scroll speeds, display layout, and clipboard type toggles are written to both `config.json` and `requests.json` so the running daemon applies them immediately without restarting.

The window is responsive from widescreen desktop down to `420 px` compact width: only `<main>` scrolls while navigation stays fixed, and live phone status stays visible in the sidebar and on the pairing screen.

## Build and install (macOS)

```bash
npm install
npx tsc --noEmit && npm run build
(cd src-tauri && cargo check && cargo test --lib)
npx tauri build --bundles app
```

Then quit only the menu bar UI app by bundle ID (`osascript -e 'quit app id "io.github.tgojo.openmacwin"'` — never by name, so `com.macwinshare.agent` keeps running), replace `/Applications/OpenMacwin.app` with `src-tauri/target/release/bundle/macos/OpenMacwin.app`, and open it (`open -b io.github.tgojo.openmacwin`). Turn on *Show the menu bar icon at login* in **Settings**.

`npx tauri dev` runs it from source. The *MacWinShare desktop app* workflow builds macOS and Windows on GitHub Actions.

```
src-tauri/src/
  tray.rs          menu bar icon & menu: status.json in, requests.json out
  config.rs        daemon config.json (0600), live requests.json patch, pairing link, LaunchAgent restart
  commands.rs      Tauri commands: status, set_window_glass vibrancy, live config, pairing QR, Fleet CLI bridge
src/
  App.tsx          workspace shell, per-device service cards, Fleet & 1-Click, Phone QR, Settings, Add Device modal
  DisplayStage.tsx interactive 4-edge Display Arrangement Stage (pointer drag-snap + keyboard arrow support)
  DeviceVisuals.tsx realistic Mac, Windows, Linux, and Android hardware frames & studio wallpaper lookup
  icons.tsx        Lucide UI icons, MacWinShare brand mark, and vector OS / NVIDIA GPU emblems
  assets/          bundled WebP studio wallpapers (Mac, Windows, Linux, Android)
  appearance.ts    Mac Glass / Classic style & System / Light / Dark / Black theme state
  styles.css       responsive layout, display stage, hardware frames, service cards, tokens
  glass.css        Mac Glass native vibrancy surfaces & floating content card
```

The browser regression in `tests/sidebar-phone.browser.js` runs against `http://127.0.0.1:1430` with native IPC stubbed and verifies fixed navigation while `<main>` scrolls at `920 px` and `460 px`, live phone identity, disconnect/reconnect transitions, and status-refresh error handling.
