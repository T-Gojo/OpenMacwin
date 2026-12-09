//! Commands the window calls (typed wrappers live in src/api.ts).

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use tauri::{AppHandle, State};
use tauri_plugin_autostart::ManagerExt;

use std::collections::HashMap;
use crate::config;
use crate::tray::{self, DaemonDevice, DaemonDisplay, DaemonEdgeTarget, DaemonTransfer};
use crate::AppState;

type CmdResult<T> = Result<T, String>;

fn host_platform() -> &'static str {
    if cfg!(target_os = "macos") {
        "macos"
    } else if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "linux") {
        "linux"
    } else {
        "unknown"
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Status {
    #[serde(flatten)]
    view: tray::View,
    device_id: String,
    platform: String,
    primary_device: String,
    displays: Vec<DaemonDisplay>,
    devices: Vec<Device>,
    clipboard_config: ClipboardConfigView,
    input_config: InputConfigView,
    last_transfer: Option<DaemonTransfer>,
    display_layout: Map<String, Value>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Device {
    id: String,
    name: String,
    platform: String,
    host: String,
    via: String,
    controllable: bool,
    screen: Option<[u32; 2]>,
}

impl From<DaemonDevice> for Device {
    fn from(d: DaemonDevice) -> Self {
        Device {
            id: d.id,
            name: d.name,
            platform: d.platform,
            host: d.host,
            via: d.via,
            controllable: d.controllable,
            screen: d.screen,
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClipboardConfigView {
    paused: bool,
    send: bool,
    receive: bool,
    text: bool,
    images: bool,
    files: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct InputConfigView {
    enabled: bool,
    state: String,
    edge: String,
    active_edge: Option<String>,
    edges: HashMap<String, DaemonEdgeTarget>,
    target: Option<String>,
    target_id: Option<String>,
    preferred_target: String,
    pointer_speed: f64,
    scroll_speed: f64,
    normalise_keys: bool,
    display: String,
    primary_device: String,
    can_control: bool,
    error: Option<String>,
}

fn cfg_bool(raw: Option<&Map<String, Value>>, key: &str, default: bool) -> bool {
    raw.and_then(|m| m.get(key)).and_then(Value::as_bool).unwrap_or(default)
}

fn cfg_f64(raw: Option<&Map<String, Value>>, key: &str, default: f64) -> f64 {
    raw.and_then(|m| m.get(key)).and_then(Value::as_f64).unwrap_or(default)
}

fn cfg_str(raw: Option<&Map<String, Value>>, key: &str, default: &str) -> String {
    raw.and_then(|m| m.get(key))
        .and_then(Value::as_str)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| default.to_string())
}

/// The daemon's state as the menu shows it, plus devices, live service toggles, and display arrangement.
#[tauri::command]
pub fn get_status() -> Status {
    let daemon = tray::read_daemon(tray::now_secs());
    let raw_cfg = config::read_raw_map();
    let raw_ref = raw_cfg.as_ref();
    let cfg_loaded = config::load().ok();
    let name = cfg_loaded.as_ref().map(|c| c.device_name.clone()).unwrap_or_default();
    let local_device_id = daemon
        .as_ref()
        .map(|d| d.device_id.clone())
        .filter(|s| !s.is_empty())
        .or_else(|| cfg_loaded.as_ref().map(|c| c.device_id.clone()))
        .unwrap_or_default();
    let local_platform = daemon
        .as_ref()
        .map(|d| d.platform.clone())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| host_platform().to_string());
    let primary_device = daemon
        .as_ref()
        .map(|d| d.primary_device.clone())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            let from_cfg = cfg_str(raw_ref, "primary_device", "");
            if from_cfg.is_empty() {
                local_device_id.clone()
            } else {
                from_cfg
            }
        });
    let displays = daemon.as_ref().map(|d| d.displays.clone()).unwrap_or_default();
    let view = tray::view(daemon.as_ref(), &name);

    let clipboard_config = match daemon.as_ref() {
        Some(d) => ClipboardConfigView {
            paused: d.clipboard.paused,
            send: d.clipboard.send.unwrap_or_else(|| cfg_bool(raw_ref, "send_enabled", true)),
            receive: d.clipboard.receive.unwrap_or_else(|| cfg_bool(raw_ref, "receive_enabled", true)),
            text: d.clipboard.text.unwrap_or_else(|| cfg_bool(raw_ref, "sync_text", true)),
            images: d.clipboard.images.unwrap_or_else(|| cfg_bool(raw_ref, "sync_images", true)),
            files: d.clipboard.files.unwrap_or_else(|| cfg_bool(raw_ref, "sync_files", true)),
        },
        None => ClipboardConfigView {
            paused: cfg_bool(raw_ref, "clipboard_paused", false),
            send: cfg_bool(raw_ref, "send_enabled", true),
            receive: cfg_bool(raw_ref, "receive_enabled", true),
            text: cfg_bool(raw_ref, "sync_text", true),
            images: cfg_bool(raw_ref, "sync_images", true),
            files: cfg_bool(raw_ref, "sync_files", true),
        },
    };

    let input_config = match daemon.as_ref() {
        Some(d) => InputConfigView {
            enabled: d.input.enabled,
            state: if d.input.state.is_empty() { "off".into() } else { d.input.state.clone() },
            edge: if d.input.edge.is_empty() {
                cfg_str(raw_ref, "input_edge", "left")
            } else {
                d.input.edge.clone()
            },
            active_edge: d.input.active_edge.clone(),
            edges: d.input.edges.clone(),
            target: d.input.target.clone(),
            target_id: d.input.target_id.clone(),
            preferred_target: if d.input.preferred_target.is_empty() {
                cfg_str(raw_ref, "input_target", "")
            } else {
                d.input.preferred_target.clone()
            },
            pointer_speed: d.input.pointer_speed.unwrap_or_else(|| cfg_f64(raw_ref, "input_pointer_speed", 1.0)),
            scroll_speed: d.input.scroll_speed.unwrap_or_else(|| cfg_f64(raw_ref, "input_scroll_speed", 1.0)),
            normalise_keys: d.input.normalise_keys.unwrap_or_else(|| cfg_bool(raw_ref, "input_normalise_keys", true)),
            display: if d.input.display.is_empty() {
                cfg_str(raw_ref, "input_display", "")
            } else {
                d.input.display.clone()
            },
            primary_device: if d.input.primary_device.is_empty() {
                primary_device.clone()
            } else {
                d.input.primary_device.clone()
            },
            can_control: d
                .input
                .can_control
                .unwrap_or_else(|| matches!(local_platform.as_str(), "macos" | "windows")),
            error: d.input.error.clone(),
        },
        None => InputConfigView {
            enabled: cfg_bool(raw_ref, "input_share_enabled", false),
            state: "offline".into(),
            edge: cfg_str(raw_ref, "input_edge", "left"),
            active_edge: None,
            edges: HashMap::new(),
            target: None,
            target_id: None,
            preferred_target: cfg_str(raw_ref, "input_target", ""),
            pointer_speed: cfg_f64(raw_ref, "input_pointer_speed", 1.0),
            scroll_speed: cfg_f64(raw_ref, "input_scroll_speed", 1.0),
            normalise_keys: cfg_bool(raw_ref, "input_normalise_keys", true),
            display: cfg_str(raw_ref, "input_display", ""),
            primary_device: primary_device.clone(),
            can_control: matches!(local_platform.as_str(), "macos" | "windows"),
            error: None,
        },
    };

    let last_transfer = daemon.as_ref().and_then(|d| d.last_transfer.clone());
    let display_layout = daemon
        .as_ref()
        .filter(|d| !d.display_layout.is_empty())
        .map(|d| d.display_layout.clone())
        .or_else(|| raw_ref.and_then(|m| m.get("display_layout")).and_then(Value::as_object).cloned())
        .unwrap_or_default();

    let devices = daemon
        .map(|d| d.devices.into_iter().map(Device::from).collect())
        .unwrap_or_default();

    Status {
        view,
        device_id: local_device_id,
        platform: local_platform,
        primary_device,
        displays,
        devices,
        clipboard_config,
        input_config,
        last_transfer,
        display_layout,
    }
}

/// Apply macOS native sidebar vibrancy for Mac Glass (or clear it for Classic).
#[tauri::command]
pub async fn set_window_glass(window: tauri::WebviewWindow, on: bool, dark: Option<bool>) -> CmdResult<bool> {
    #[cfg(target_os = "macos")]
    {
        use tauri::window::{Effect, EffectState, EffectsBuilder};
        let theme = dark.map(|d| if d { tauri::Theme::Dark } else { tauri::Theme::Light });
        window.set_theme(theme).map_err(|e| e.to_string())?;
        let effects = on.then(|| {
            EffectsBuilder::new()
                .effect(Effect::Sidebar)
                .state(EffectState::FollowsWindowActiveState)
                .build()
        });
        window.set_effects(effects).map_err(|e| e.to_string())?;
        Ok(on)
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = (window, on, dark);
        Ok(false)
    }
}

#[tauri::command]
pub fn launched_hidden(state: State<'_, AppState>) -> bool {
    state.launched_hidden
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SettingsView {
    /// Why the daemon's settings could not be read (not set up yet), if so.
    error: Option<String>,
    #[serde(flatten)]
    daemon: config::DaemonConfig,
    has_code: bool,
    autostart: bool,
}

#[tauri::command]
pub fn get_settings(app: AppHandle) -> SettingsView {
    let autostart = app.autolaunch().is_enabled().unwrap_or(false);
    match config::load() {
        Ok(daemon) => SettingsView { error: None, has_code: !daemon.secret.is_empty(), daemon, autostart },
        Err(e) => SettingsView { error: Some(e), daemon: Default::default(), has_code: false, autostart },
    }
}

/// What became of a change: saved, and whether the daemon was restarted to use it.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Saved {
    restarted: bool,
}

fn save(key: &str, value: &str) -> CmdResult<Saved> {
    config::set(key, value)?;
    Ok(Saved { restarted: config::restart_daemon() })
}

#[tauri::command]
pub fn set_pairing_code(code: String) -> CmdResult<Saved> {
    let code = config::normalise_code(&code);
    if code.len() < 8 {
        return Err("That code is too short. Copy it from the phone's Pairing code screen.".into());
    }
    save("secret", &code)
}

#[tauri::command]
pub fn set_device_name(name: String) -> CmdResult<Saved> {
    let name = name.trim();
    if name.is_empty() {
        return Err("The name cannot be empty.".into());
    }
    save("device_name", &name.chars().take(64).collect::<String>())
}

#[tauri::command]
pub fn set_autostart(on: bool, app: AppHandle) -> CmdResult<bool> {
    let launcher = app.autolaunch();
    let result = if on { launcher.enable() } else { launcher.disable() };
    result.map_err(|e| format!("Could not change start at login: {e}"))?;
    Ok(launcher.is_enabled().unwrap_or(on))
}

/// The menu's two toggles, from the window. Picked up by the daemon within two seconds.
#[tauri::command]
pub fn set_sharing(what: String, on: bool) -> CmdResult<()> {
    let result = match what.as_str() {
        "clipboard" => tray::request("clipboard_paused", !on),
        "input" => tray::request("input_share_enabled", on),
        _ => return Err("Unknown setting.".into()),
    };
    result.map_err(|e| format!("Could not ask MacWinShare to change it: {e}"))
}

/// Live workspace & service configuration (cursor edge, target PC, speeds, clipboard types, display stage layout).
/// Written both to `requests.json` (picked up in <=2s by a running daemon without restarting) and `config.json`.
#[tauri::command]
pub fn update_live_config(patch: Map<String, Value>) -> CmdResult<()> {
    let mut clean = Map::new();
    for (k, v) in patch {
        match k.as_str() {
            "clipboard_paused" | "send_enabled" | "receive_enabled" | "sync_text" | "sync_images"
            | "sync_files" | "input_share_enabled" | "input_normalise_keys" => {
                if let Some(b) = v.as_bool() {
                    clean.insert(k, Value::Bool(b));
                }
            }
            "input_edge" => {
                if let Some(s) = v.as_str() {
                    let norm = s.trim().to_lowercase();
                    if matches!(norm.as_str(), "left" | "right" | "top" | "bottom") {
                        clean.insert(k, Value::String(norm));
                    } else {
                        return Err("Edge must be left, right, top, or bottom.".into());
                    }
                }
            }
            "input_target" | "primary_device" | "input_display" => {
                if let Some(s) = v.as_str() {
                    clean.insert(k, Value::String(s.trim().chars().take(80).collect()));
                }
            }
            "input_pointer_speed" | "input_scroll_speed" => {
                if let Some(n) = v.as_f64() {
                    let clamped = (n.clamp(0.2, 5.0) * 100.0).round() / 100.0;
                    if let Some(num) = serde_json::Number::from_f64(clamped) {
                        clean.insert(k, Value::Number(num));
                    }
                }
            }
            "display_layout" => {
                if v.is_object() {
                    clean.insert(k, v);
                }
            }
            _ => {}
        }
    }
    if clean.is_empty() {
        return Ok(());
    }
    let _ = config::set_values(&clean);
    tray::request_map(clean).map_err(|e| format!("Could not update MacWinShare: {e}"))
}

#[derive(Serialize)]
pub struct PairingQr {
    link: String,
    svg: String,
}

/// The QR code a phone scans to pair with this Mac's daemon (docs/PAIRING.md).
#[tauri::command]
pub fn pairing_qr() -> CmdResult<PairingQr> {
    let c = config::load()?;
    if c.secret.is_empty() || c.device_id.is_empty() {
        return Err("MacWinShare has no pairing code yet. Set one below.".into());
    }
    let link = config::pairing_link(&c);
    let svg = qrcode::QrCode::new(link.as_bytes())
        .map_err(|e| format!("Could not draw the QR code: {e}"))?
        .render::<qrcode::render::svg::Color>()
        .min_dimensions(220, 220)
        .quiet_zone(true)
        .build();
    Ok(PairingQr { link, svg })
}

// ---------------------------------------------------------------------------
// Fleet devices & One-Click package helpers (file-based + `mws fleet` CLI)
// ---------------------------------------------------------------------------

#[derive(Debug, Default, Clone, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct FleetBattery {
    pub pct: Option<u32>,
    pub charging: bool,
}

#[derive(Debug, Default, Clone, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct FleetSummary {
    pub os: Option<String>,
    pub cpu: Option<String>,
    pub threads: Option<u32>,
    #[serde(alias = "mem_mb")]
    pub mem_mb: Option<f64>,
    pub gpus: Vec<String>,
    pub nvidia: bool,
    pub cuda: Option<String>,
    pub battery: Option<FleetBattery>,
    pub screen: Option<[u32; 2]>,
    #[serde(alias = "disk_total_gb")]
    pub disk_total_gb: Option<f64>,
    #[serde(alias = "disk_free_gb")]
    pub disk_free_gb: Option<f64>,
}

#[derive(Debug, Default, Clone, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct FleetDeviceView {
    pub name: String,
    pub id: String,
    pub os: String,
    pub user: String,
    pub host: String,
    pub hostname: String,
    pub port: u16,
    pub transport: String,
    #[serde(alias = "adb_serial")]
    pub adb_serial: String,
    pub mode: String,
    pub admin: bool,
    #[serde(alias = "last_seen")]
    pub last_seen: f64,
    pub summary: FleetSummary,
}

#[derive(Debug, Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FleetOverview {
    pub devices: Vec<FleetDeviceView>,
    pub oneclick_dir: String,
    pub oneclick_files: Vec<String>,
    pub cli_available: bool,
}

fn valid_fleet_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 40
        && name.bytes().next().is_some_and(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
        && name
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'.' | b'_' | b'-'))
}

#[tauri::command]
pub fn get_fleet() -> FleetOverview {
    let mut devices = Vec::new();
    if let Some(dir) = config::daemon_dir() {
        let reg_path = dir.join("fleet/devices.json");
        if let Ok(bytes) = std::fs::read(reg_path) {
            if let Ok(val) = serde_json::from_slice::<Value>(&bytes) {
                if let Some(map) = val.get("devices").and_then(Value::as_object) {
                    for (_k, v) in map {
                        if let Ok(dev) = serde_json::from_value::<FleetDeviceView>(v.clone()) {
                            devices.push(dev);
                        }
                    }
                }
            }
        }
    }
    devices.sort_by(|a, b| a.name.cmp(&b.name));

    let mut oneclick_dir = String::new();
    let mut oneclick_files = Vec::new();
    if let Some(home) = dirs::home_dir() {
        let pkg_dir = home.join("MacWinShare/Fleet");
        oneclick_dir = pkg_dir.display().to_string();
        if let Ok(entries) = std::fs::read_dir(&pkg_dir) {
            for e in entries.flatten() {
                if let Some(fname) = e.file_name().to_str() {
                    if fname.starts_with("Connect-") || fname.ends_with(".zip") {
                        oneclick_files.push(fname.to_string());
                    }
                }
            }
        }
    }
    oneclick_files.sort();

    FleetOverview {
        devices,
        oneclick_dir,
        oneclick_files,
        cli_available: config::mws_cli().is_some(),
    }
}

fn run_mws_fleet(args: &[&str]) -> CmdResult<String> {
    let cli = config::mws_cli().ok_or("Could not find the ./mws CLI in your MacWinShare workspace.")?;
    let mut cmd = std::process::Command::new(&cli);
    cmd.arg("fleet").args(args);
    if let Some(parent) = cli.parent() {
        cmd.current_dir(parent);
    }
    let out = cmd.output().map_err(|e| format!("Failed to run mws fleet: {e}"))?;
    let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
    if out.status.success() {
        Ok(if stdout.is_empty() { "Done.".into() } else { stdout })
    } else {
        Err(if stderr.is_empty() { stdout } else { stderr })
    }
}

#[tauri::command]
pub async fn fleet_set_mode(device: String, mode: String) -> CmdResult<String> {
    let dev = device.trim().to_lowercase();
    if !valid_fleet_name(&dev) {
        return Err("Invalid Fleet device name.".into());
    }
    if mode != "one-way" && mode != "bidirectional" {
        return Err("Mode must be one-way or bidirectional.".into());
    }
    tauri::async_runtime::spawn_blocking(move || run_mws_fleet(&["mode", &dev, &mode]))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn fleet_build_oneclick(reveal: bool) -> CmdResult<String> {
    tauri::async_runtime::spawn_blocking(move || {
        if reveal {
            run_mws_fleet(&["package", "--reveal"])
        } else {
            run_mws_fleet(&["package"])
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn fleet_refresh_info(device: String) -> CmdResult<String> {
    let dev = device.trim().to_lowercase();
    if dev != "all" && !valid_fleet_name(&dev) {
        return Err("Invalid Fleet device name.".into());
    }
    tauri::async_runtime::spawn_blocking(move || run_mws_fleet(&["info", &dev]))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn fleet_wake(device: String) -> CmdResult<String> {
    let dev = device.trim().to_lowercase();
    if !valid_fleet_name(&dev) {
        return Err("Invalid Fleet device name.".into());
    }
    tauri::async_runtime::spawn_blocking(move || run_mws_fleet(&["wake", &dev]))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn fleet_enroll_android(wifi: bool, enable_cursor: bool) -> CmdResult<String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut args = vec!["android-enroll"];
        if !wifi {
            args.push("--no-wifi");
        }
        if enable_cursor {
            args.push("--enable-cursor");
        }
        run_mws_fleet(&args)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub fn fleet_open_ssh(device: String) -> CmdResult<()> {
    let dev = device.trim().to_lowercase();
    if !valid_fleet_name(&dev) {
        return Err("Invalid Fleet device name.".into());
    }
    let is_adb = get_fleet()
        .devices
        .into_iter()
        .find(|d| d.name == dev)
        .is_some_and(|d| d.transport == "adb");
    #[cfg(target_os = "macos")]
    {
        let shell_cmd = if is_adb {
            let cli = config::mws_cli()
                .ok_or("Could not find ./mws CLI to open Android shell.")?;
            let escaped = cli.display().to_string().replace('\\', "\\\\").replace('"', "\\\"");
            format!("\\\"{escaped}\\\" fleet ssh {dev}")
        } else {
            format!("ssh {dev}")
        };
        let script = format!(
            "tell application \"Terminal\"\nactivate\ndo script \"{shell_cmd}\"\nend tell"
        );
        std::process::Command::new("osascript")
            .args(["-e", &script])
            .status()
            .map_err(|e| format!("Could not open Terminal: {e}"))?;
        Ok(())
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = is_adb;
        Err("Opening SSH Terminal directly is only supported on macOS.".into())
    }
}
