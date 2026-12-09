//! The menu bar icon, for everything MacWinShare does on this computer.
//!
//! The Python daemon (`mws`) does the work (clipboard, files, keyboard and
//! mouse, the phone link) and has no UI of its own. It publishes its state to
//! `~/.macwinshare/status.json` every two seconds and takes toggles from
//! `requests.json` beside it; this menu shows one and writes the other, split
//! into a status section and an options section:
//!
//! ```text
//! OpenMacwin on Mac
//!   Clipboard: 1 device (Pixel 9)
//!   Keyboard and mouse: no computer to control
//!   Phone: Pixel 9, Wi-Fi
//! ─────
//!   Open OpenMacwin
//!   ✓ Share clipboard
//!   ✓ Share keyboard and mouse
//! ─────
//!   Quit
//! ```

use std::sync::Mutex;
use std::time::Duration;

use serde::Deserialize;
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, IsMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{TrayIcon, TrayIconBuilder};
use serde::Serialize;
use tauri::{AppHandle, Manager, Wry};

use crate::config::daemon_dir;

const OPEN_TITLE: &str = "Open OpenMacwin";
const REFRESH: Duration = Duration::from_secs(2);
/// The daemon rewrites its status every 2s; older than this means it is gone.
const STALE_SECS: f64 = 10.0;

// -- what the daemon publishes ------------------------------------------------

#[derive(Debug, Default, Clone, Deserialize, Serialize, PartialEq)]
#[serde(default)]
pub struct DaemonDisplay {
    pub id: String,
    pub name: String,
    pub width: u32,
    pub height: u32,
    pub x: i32,
    pub y: i32,
    pub primary: bool,
}

#[derive(Debug, Default, Clone, Deserialize, PartialEq)]
#[serde(default)]
pub struct DaemonStatus {
    pub updated: f64,
    pub device: String,
    pub device_id: String,
    pub platform: String,
    pub primary_device: String,
    pub displays: Vec<DaemonDisplay>,
    pub devices: Vec<DaemonDevice>,
    pub clipboard: DaemonClipboard,
    pub input: DaemonInput,
    pub last_transfer: Option<DaemonTransfer>,
    pub display_layout: serde_json::Map<String, serde_json::Value>,
}

#[derive(Debug, Default, Clone, Deserialize, Serialize, PartialEq)]
#[serde(default, rename_all = "camelCase")]
pub struct DaemonTransfer {
    pub direction: String,
    pub what: String,
    pub peers: usize,
    pub at: f64,
}

#[derive(Debug, Default, Clone, Deserialize, PartialEq)]
#[serde(default)]
pub struct DaemonDevice {
    pub id: String,
    pub name: String,
    pub platform: String,
    pub host: String,
    pub controllable: bool,
    /// Connection transport ("lan").
    pub via: String,
    pub screen: Option<[u32; 2]>,
}

#[derive(Debug, Default, Clone, Deserialize, PartialEq)]
#[serde(default)]
pub struct DaemonClipboard {
    pub paused: bool,
    pub send: Option<bool>,
    pub receive: Option<bool>,
    pub text: Option<bool>,
    pub images: Option<bool>,
    pub files: Option<bool>,
}

#[derive(Debug, Default, Clone, Deserialize, Serialize, PartialEq)]
#[serde(default)]
pub struct DaemonEdgeTarget {
    pub id: String,
    pub name: String,
    pub platform: String,
}

#[derive(Debug, Default, Clone, Deserialize, PartialEq)]
#[serde(default)]
pub struct DaemonInput {
    pub enabled: bool,
    pub state: String,
    pub target: Option<String>,
    pub target_id: Option<String>,
    pub preferred_target: String,
    pub edge: String,
    pub active_edge: Option<String>,
    pub edges: std::collections::HashMap<String, DaemonEdgeTarget>,
    pub pointer_speed: Option<f64>,
    pub scroll_speed: Option<f64>,
    pub normalise_keys: Option<bool>,
    pub display: String,
    pub primary_device: String,
    pub can_control: Option<bool>,
    pub error: Option<String>,
}

/// The daemon's state, or None when it is not running.
pub fn read_daemon(now: f64) -> Option<DaemonStatus> {
    let bytes = std::fs::read(daemon_dir()?.join("status.json")).ok()?;
    let status: DaemonStatus = serde_json::from_slice(&bytes).ok()?;
    (now - status.updated < STALE_SECS).then_some(status)
}

/// Merge multiple key/value updates into `requests.json` atomically so the
/// running daemon picks them up within 2 seconds without restarting.
pub fn request_map(patch: serde_json::Map<String, serde_json::Value>) -> std::io::Result<()> {
    let dir = daemon_dir().ok_or_else(|| std::io::Error::other("no home directory"))?;
    let path = dir.join("requests.json");
    let mut req: serde_json::Map<String, serde_json::Value> = std::fs::read(&path)
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or_default();
    for (k, v) in patch {
        if k == "display_layout" {
            if let (Some(existing), Some(incoming)) = (
                req.get_mut("display_layout").and_then(serde_json::Value::as_object_mut),
                v.as_object(),
            ) {
                for (dk, dv) in incoming {
                    existing.insert(dk.clone(), dv.clone());
                }
                continue;
            }
        }
        req.insert(k, v);
    }
    let tmp = dir.join("requests.json.tmp");
    std::fs::write(&tmp, serde_json::to_vec(&req)?)?;
    std::fs::rename(tmp, path)
}

/// Ask the daemon to change a boolean setting.
pub fn request(key: &str, value: bool) -> std::io::Result<()> {
    let mut patch = serde_json::Map::new();
    patch.insert(key.into(), value.into());
    request_map(patch)
}

// -- what the menu says -------------------------------------------------------

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct View {
    pub header: String,
    pub clipboard: String,
    pub input: String,
    pub phone: String,
    pub tooltip: String,
    /// Daemon toggles are greyed out while it is not running.
    pub daemon_running: bool,
    pub share_clipboard: bool,
    pub share_input: bool,
    /// Nothing is connected at all: the icon is drawn dimmed.
    pub idle: bool,
}

fn plural(n: usize, one: &str) -> String {
    if n == 1 { format!("1 {one}") } else { format!("{n} {one}s") }
}

/// Everything the menu (and the window) shows, from the daemon's state.
/// `name` is the device name from its settings, for when it is not running.
pub fn view(daemon: Option<&DaemonStatus>, name: &str) -> View {
    let header = match daemon.map(|d| d.device.as_str()).filter(|n| !n.is_empty()) {
        Some(name) => format!("OpenMacwin on {name}"),
        None if !name.is_empty() => format!("OpenMacwin on {name}"),
        None => "OpenMacwin".to_string(),
    };

    let clipboard = match daemon {
        None => "Clipboard: not running".to_string(),
        Some(d) if d.clipboard.paused => "Clipboard: paused".to_string(),
        Some(d) if d.devices.is_empty() => "Clipboard: no devices connected".to_string(),
        Some(d) => {
            let names: Vec<&str> = d.devices.iter().map(|x| x.name.as_str()).collect();
            if names.len() <= 2 {
                format!("Clipboard: {} ({})", plural(names.len(), "device"), names.join(", "))
            } else {
                format!("Clipboard: {}", plural(names.len(), "device"))
            }
        }
    };

    let input = match daemon {
        None => "Keyboard and mouse: not running".to_string(),
        Some(d) => {
            let target = d.input.target.as_deref().unwrap_or("the other computer");
            match d.input.state.as_str() {
                "off" => "Keyboard and mouse: off".into(),
                "unavailable" => "Keyboard and mouse: needs Accessibility permission".into(),
                "no_target" => "Keyboard and mouse: no computer to control".into(),
                "ready" => {
                    if d.input.edges.len() > 1 {
                        format!("Keyboard and mouse: {} edges armed", d.input.edges.len())
                    } else {
                        let edge = if d.input.edge.is_empty() { "left" } else { d.input.edge.as_str() };
                        format!("Keyboard and mouse: {edge} edge goes to {target}")
                    }
                }
                "controlling" => format!("Keyboard and mouse: controlling {target}"),
                other => format!("Keyboard and mouse: {other}"),
            }
        }
    };

    // Phones are the daemon's devices that run Android; it lists only live links.
    let linked: Vec<&DaemonDevice> = daemon.map_or(Vec::new(), |d| d.devices.iter().filter(|x| x.platform == "android").collect());
    let phone_line = if daemon.is_none() {
        "Phone: not running".to_string()
    } else if linked.is_empty() {
        "Phone: not connected".to_string()
    } else {
        let p = linked[0];
        let more = if linked.len() > 1 { format!(" and {} more", linked.len() - 1) } else { String::new() };
        format!("Phone: {}, Wi-Fi{more}", p.name)
    };

    let devices = daemon.map_or(0, |d| d.devices.len());
    let idle = devices == 0;
    let tooltip = if idle {
        "OpenMacwin: nothing connected".to_string()
    } else {
        let mut parts = Vec::new();
        if devices > 0 {
            parts.push(format!("clipboard with {}", plural(devices, "device")));
        }
        if let Some(p) = linked.first() {
            parts.push(format!("phone {}", p.name));
        }
        format!("OpenMacwin: {}", parts.join(", "))
    };

    View {
        header,
        clipboard,
        input,
        phone: phone_line,
        tooltip,
        daemon_running: daemon.is_some(),
        share_clipboard: daemon.is_some_and(|d| !d.clipboard.paused),
        share_input: daemon.is_some_and(|d| d.input.enabled),
        idle,
    }
}

// -- the menu itself ----------------------------------------------------------

struct Items {
    header: MenuItem<Wry>,
    clipboard: MenuItem<Wry>,
    input: MenuItem<Wry>,
    phone: MenuItem<Wry>,
    share_clipboard: CheckMenuItem<Wry>,
    share_input: CheckMenuItem<Wry>,
}

pub struct Tray {
    icon: TrayIcon<Wry>,
    items: Items,
    normal: Option<Image<'static>>,
    dimmed: Option<Image<'static>>,
    shown: Mutex<Option<View>>,
}

/// The app icon at reduced opacity, for when nothing is connected.
fn dim(icon: &Image<'_>) -> Image<'static> {
    let mut rgba = icon.rgba().to_vec();
    for px in rgba.chunks_exact_mut(4) {
        px[3] = (px[3] as u16 * 2 / 5) as u8;
    }
    Image::new_owned(rgba, icon.width(), icon.height())
}

pub fn now_secs() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64())
}

pub fn build(app: &AppHandle, show_main: fn(&AppHandle)) -> tauri::Result<()> {
    let status = |id: &str| MenuItem::with_id(app, id, "…", false, None::<&str>);
    let items = Items {
        header: status("status-header")?,
        clipboard: status("status-clipboard")?,
        input: status("status-input")?,
        phone: status("status-phone")?,
        share_clipboard: CheckMenuItem::with_id(app, "share-clipboard", "Share clipboard", false, false, None::<&str>)?,
        share_input: CheckMenuItem::with_id(app, "share-input", "Share keyboard and mouse", false, false, None::<&str>)?,
    };
    let open = MenuItem::with_id(app, "open", OPEN_TITLE, true, None::<&str>)?;
    // Quits this menu only; the daemon keeps sharing.
    let quit = MenuItem::with_id(app, "quit", "Quit Menu Bar Icon", true, None::<&str>)?;
    let (sep1, sep2) = (PredefinedMenuItem::separator(app)?, PredefinedMenuItem::separator(app)?);
    // Each row with its SF Symbol, alternatives first-to-last for older macOS.
    let rows: [(&dyn IsMenuItem<Wry>, &'static [&'static str]); 10] = [
        (&items.header, &["laptopcomputer"]),
        (&items.clipboard, &["doc.on.clipboard"]),
        (&items.input, &["keyboard"]),
        (&items.phone, &["smartphone", "iphone"]),
        (&sep1, &[]),
        (&open, &["macwindow"]),
        (&items.share_clipboard, &["arrow.left.arrow.right", "doc.on.clipboard"]),
        (&items.share_input, &["computermouse", "cursorarrow"]),
        (&sep2, &[]),
        (&quit, &["power"]),
    ];
    let build_menu = || Menu::with_items(app, &rows.iter().map(|r| r.0).collect::<Vec<_>>());
    #[cfg(target_os = "macos")]
    let menu = symbols::with_symbols(build_menu, &rows.iter().map(|r| r.1).collect::<Vec<_>>())?;
    #[cfg(not(target_os = "macos"))]
    let menu = build_menu()?;

    let normal = app.default_window_icon().map(|i| i.clone().to_owned());
    let dimmed = normal.as_ref().map(dim);

    let mut builder = TrayIconBuilder::with_id("main")
        .tooltip("OpenMacwin")
        .menu(&menu)
        // A menu bar item opens its menu on click; on Windows a click on the
        // tray icon conventionally opens the window and the menu is on right click.
        .show_menu_on_left_click(cfg!(target_os = "macos"))
        .on_menu_event(move |app, event| match event.id.as_ref() {
            "open" => show_main(app),
            "quit" => app.exit(0),
            "share-clipboard" => toggled(app, |t| t.items.share_clipboard.is_checked(), |on| {
                request("clipboard_paused", !on)
            }),
            "share-input" => toggled(app, |t| t.items.share_input.is_checked(), |on| {
                request("input_share_enabled", on)
            }),
            _ => {}
        });
    #[cfg(not(target_os = "macos"))]
    {
        builder = builder.on_tray_icon_event(|tray, event| {
            use tauri::tray::{MouseButton, MouseButtonState, TrayIconEvent};
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                show_main(tray.app_handle());
            }
        });
    }
    if let Some(icon) = &normal {
        builder = builder.icon(icon.clone());
    }
    let icon = builder.build(app)?;
    app.manage(Tray { icon, items, normal, dimmed, shown: Mutex::new(None) });

    refresh(app);
    let handle = app.clone();
    tauri::async_runtime::spawn(async move {
        loop {
            tokio::time::sleep(REFRESH).await;
            refresh(&handle);
        }
    });
    Ok(())
}

/// A daemon toggle was clicked. The check mark has already flipped; send the
/// new value, and put the old one back if the request could not be written.
fn toggled(
    app: &AppHandle,
    read: impl Fn(&Tray) -> tauri::Result<bool>,
    send: impl Fn(bool) -> std::io::Result<()>,
) {
    let tray = app.state::<Tray>();
    let Ok(on) = read(&tray) else { return };
    if let Err(e) = send(on) {
        log::warn!("could not ask the clipboard daemon to change a setting: {e}");
    }
    // Forget what was shown, so the next refresh draws the daemon's answer
    // (which can lag a couple of seconds) rather than trusting the click.
    *tray.shown.lock().unwrap() = None;
}

/// Redraw the menu from current state, touching only what changed.
pub fn refresh(app: &AppHandle) {
    let Some(tray) = app.try_state::<Tray>() else { return };
    let daemon = read_daemon(now_secs());
    let name = crate::config::load().map(|c| c.device_name).unwrap_or_default();
    let v = view(daemon.as_ref(), &name);

    let mut shown = tray.shown.lock().unwrap();
    let old = shown.as_ref();
    let changed = |f: fn(&View) -> &String| old.is_none_or(|o| f(o) != f(&v));
    let i = &tray.items;
    if changed(|v| &v.header) {
        let _ = i.header.set_text(&v.header);
    }
    if changed(|v| &v.clipboard) {
        let _ = i.clipboard.set_text(&v.clipboard);
    }
    if changed(|v| &v.input) {
        let _ = i.input.set_text(&v.input);
    }
    if changed(|v| &v.phone) {
        let _ = i.phone.set_text(&v.phone);
    }
    if changed(|v| &v.tooltip) {
        let _ = tray.icon.set_tooltip(Some(&v.tooltip));
    }
    if old.is_none_or(|o| o.daemon_running != v.daemon_running) {
        let _ = i.share_clipboard.set_enabled(v.daemon_running);
        let _ = i.share_input.set_enabled(v.daemon_running);
    }
    if old.is_none_or(|o| o.share_clipboard != v.share_clipboard) {
        let _ = i.share_clipboard.set_checked(v.share_clipboard);
    }
    if old.is_none_or(|o| o.share_input != v.share_input) {
        let _ = i.share_input.set_checked(v.share_input);
    }
    if old.is_none_or(|o| o.idle != v.idle) {
        let icon = if v.idle { &tray.dimmed } else { &tray.normal };
        if let Some(icon) = icon {
            let _ = tray.icon.set_icon(Some(icon.clone()));
        }
    }
    *shown = Some(v);
}

/// SF Symbols beside each menu row.
///
/// Tauri's menus take only bitmaps, and never on a checkbox row, but macOS
/// draws a check mark and an image side by side happily. macOS 27 also needs
/// each item to opt in before it shows an image at all. Tauri does not hand
/// out the native menu, so it is caught while being built: AppKit announces
/// every item added to a menu, and ours is the one that gains the Open row.
/// Symbols are template images, so they follow light and dark mode and grey
/// out on the disabled status rows by themselves.
#[cfg(target_os = "macos")]
mod symbols {
    use std::cell::RefCell;
    use std::ptr::NonNull;
    use std::rc::Rc;

    use block2::RcBlock;
    use objc2::rc::Retained;
    use objc2::{msg_send, sel, Message};
    use objc2_app_kit::{NSImage, NSMenu, NSMenuDidAddItemNotification, NSMenuItem};
    use objc2_foundation::{NSNotification, NSNotificationCenter, NSObjectProtocol, NSString};

    pub fn with_symbols<T>(build: impl FnOnce() -> tauri::Result<T>, rows: &[&[&str]]) -> tauri::Result<T> {
        let seen: Rc<RefCell<Vec<Retained<NSMenu>>>> = Rc::default();
        let sink = seen.clone();
        let block = RcBlock::new(move |note: NonNull<NSNotification>| {
            let note = unsafe { note.as_ref() };
            if let Some(menu) = note.object().as_deref().and_then(|o| o.downcast_ref::<NSMenu>()) {
                let mut seen = sink.borrow_mut();
                if !seen.iter().any(|m| std::ptr::eq(&**m, menu)) {
                    seen.push(menu.retain());
                }
            }
        });
        let center = NSNotificationCenter::defaultCenter();
        let token = unsafe {
            center.addObserverForName_object_queue_usingBlock(Some(NSMenuDidAddItemNotification), None, None, &block)
        };
        let built = build();
        unsafe { center.removeObserver(token.as_ref()) };

        let menus = seen.borrow();
        let ours = menus.iter().find(|m| {
            m.numberOfItems() as usize == rows.len()
                && m.itemAtIndex(super::OPEN_INDEX).is_some_and(|i| i.title().to_string() == super::OPEN_TITLE)
        });
        match ours {
            Some(menu) => log::info!("menu bar icons: {} of {} rows", apply(menu, rows), rows.len()),
            None => log::warn!("menu bar icons: the menu was not found ({} candidates)", menus.len()),
        }
        built
    }

    /// macOS 27 hides menu item images unless the item asks for them, through
    /// `preferredImageVisibility` (1 means always). Earlier versions have no
    /// such property and always show the image.
    fn always_show_image(item: &NSMenuItem) {
        if item.respondsToSelector(sel!(setPreferredImageVisibility:)) {
            let always: isize = 1;
            unsafe { let _: () = msg_send![item, setPreferredImageVisibility: always]; }
        }
    }

    fn apply(menu: &NSMenu, rows: &[&[&str]]) -> usize {
        let mut set = 0;
        for (i, names) in rows.iter().enumerate() {
            let Some(item) = menu.itemAtIndex(i as isize) else { continue };
            let image = names.iter().find_map(|name| {
                NSImage::imageWithSystemSymbolName_accessibilityDescription(&NSString::from_str(name), None)
            });
            if let Some(image) = image {
                item.setImage(Some(&image));
                always_show_image(&item);
                set += 1;
            }
        }
        set
    }
}

/// Where the Open row sits, for recognising the menu.
#[cfg(target_os = "macos")]
const OPEN_INDEX: isize = 5;

#[cfg(test)]
mod tests {
    use super::*;

    fn daemon(json: &str) -> DaemonStatus {
        serde_json::from_str(json).unwrap()
    }

    #[test]
    fn nothing_running_is_said_plainly_and_dims_the_icon() {
        let v = view(None, "Mac");
        assert_eq!(v.header, "OpenMacwin on Mac");
        assert_eq!(v.clipboard, "Clipboard: not running");
        assert_eq!(v.input, "Keyboard and mouse: not running");
        assert_eq!(v.phone, "Phone: not running");
        assert!(!v.daemon_running && !v.share_clipboard);
        assert!(v.idle);
    }

    #[test]
    fn a_phone_on_wifi_and_no_computer_to_control() {
        let d = daemon(
            r#"{"updated":100,"device":"Mac","devices":[{"name":"Pixel","platform":"android","controllable":false,"via":"lan"}],
                "clipboard":{"paused":false},"input":{"enabled":true,"state":"no_target"},"last_transfer":null}"#,
        );
        let v = view(Some(&d), "");
        assert_eq!(v.header, "OpenMacwin on Mac");
        assert_eq!(v.clipboard, "Clipboard: 1 device (Pixel)");
        assert_eq!(v.input, "Keyboard and mouse: no computer to control");
        assert_eq!(v.phone, "Phone: Pixel, Wi-Fi");
        assert!(v.share_clipboard && v.share_input && !v.idle);
    }

    #[test]
    fn ready_controlling_and_paused() {
        let mut d = daemon(
            r#"{"updated":100,"devices":[{"name":"Desk PC","platform":"windows","controllable":true,"via":"lan"}],
                "input":{"enabled":true,"state":"ready","target":"Desk PC"},
                "last_transfer":{"direction":"sent","what":"text (5 chars)","peers":2,"at":-20}}"#,
        );
        let v = view(Some(&d), "Mac");
        assert_eq!(v.input, "Keyboard and mouse: left edge goes to Desk PC");
        assert_eq!(v.phone, "Phone: not connected");

        d.input.state = "controlling".into();
        d.clipboard.paused = true;
        d.devices.push(DaemonDevice { name: "Pixel".into(), platform: "android".into(), controllable: false, via: "lan".into(), ..Default::default() });
        let v = view(Some(&d), "Mac");
        assert_eq!(v.input, "Keyboard and mouse: controlling Desk PC");
        assert_eq!(v.clipboard, "Clipboard: paused");
        assert_eq!(v.phone, "Phone: Pixel, Wi-Fi");
        assert!(!v.share_clipboard);
    }

    #[test]
    fn a_stale_status_file_means_the_daemon_is_gone() {
        let _guard = crate::config::tests::HOME.lock().unwrap();
        let dir = std::env::temp_dir().join(format!("mws-tray-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("status.json"), r#"{"updated":100}"#).unwrap();
        // SAFETY: serialised by config::tests::HOME.
        unsafe { std::env::set_var("MACWINSHARE_HOME", &dir) };
        assert!(read_daemon(105.0).is_some());
        assert!(read_daemon(100.0 + STALE_SECS + 1.0).is_none());

        request("clipboard_paused", true).unwrap();
        request("input_share_enabled", false).unwrap();
        let req: serde_json::Value =
            serde_json::from_slice(&std::fs::read(dir.join("requests.json")).unwrap()).unwrap();
        assert_eq!(req, serde_json::json!({"clipboard_paused": true, "input_share_enabled": false}));
        unsafe { std::env::remove_var("MACWINSHARE_HOME") };
        let _ = std::fs::remove_dir_all(&dir);
    }
}
