//! The clipboard daemon's settings, read and changed in its own file.
//!
//! The daemon (`mws`) keeps everything in `~/.macwinshare/config.json`: its
//! device id, device name, and pairing code. This app shows and
//! edits those same values, so the phone pairs with the daemon itself (the QR
//! code names the daemon's device id), and there is one pairing code per Mac.
//!
//! The daemon reads its file only at start, and rewrites it from memory when a
//! menu toggle arrives, so a change here is followed by a restart of the
//! daemon (`launchctl kickstart -k`, it runs as a LaunchAgent with KeepAlive).

use std::path::PathBuf;

use serde::Serialize;
use serde_json::{Map, Value};

/// The daemon's LaunchAgent (macwinshare/autostart.py `LAUNCH_AGENT_LABEL`).
#[cfg(target_os = "macos")]
const AGENT_LABEL: &str = "com.macwinshare.agent";

/// `~/.macwinshare`, or `MACWINSHARE_HOME` (as the daemon reads it).
pub fn daemon_dir() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os("MACWINSHARE_HOME") {
        return Some(PathBuf::from(dir));
    }
    Some(dirs::home_dir()?.join(".macwinshare"))
}

fn config_path() -> Option<PathBuf> {
    Some(daemon_dir()?.join("config.json"))
}

/// The part of the daemon's settings this app shows.
#[derive(Debug, Clone, Default, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct DaemonConfig {
    pub device_id: String,
    pub device_name: String,
    #[serde(skip)]
    pub secret: String,
}

fn read_map() -> Result<Map<String, Value>, String> {
    let path = config_path().ok_or("No home folder.")?;
    let bytes = std::fs::read(&path).map_err(|_| {
        "OpenMacwin isn't set up on this Mac yet. Run ./mws start once (or the installer), then try again.".to_string()
    })?;
    serde_json::from_slice(&bytes).map_err(|e| format!("{} could not be read: {e}", path.display()))
}

fn text(map: &Map<String, Value>, key: &str) -> String {
    map.get(key).and_then(Value::as_str).unwrap_or_default().trim().to_string()
}

pub fn load() -> Result<DaemonConfig, String> {
    let map = read_map()?;
    Ok(DaemonConfig {
        device_id: text(&map, "device_id"),
        device_name: text(&map, "device_name"),
        secret: text(&map, "secret"),
    })
}

pub fn read_raw_map() -> Option<Map<String, Value>> {
    read_map().ok()
}

/// Merge multiple JSON values into `config.json` keeping mode 0600 and all other fields.
pub fn set_values(patch: &Map<String, Value>) -> Result<(), String> {
    let mut map = read_map()?;
    for (k, v) in patch {
        if k == "display_layout" {
            if let (Some(existing), Some(incoming)) = (
                map.get_mut("display_layout").and_then(Value::as_object_mut),
                v.as_object(),
            ) {
                for (dk, dv) in incoming {
                    existing.insert(dk.clone(), dv.clone());
                }
                continue;
            }
        }
        map.insert(k.clone(), v.clone());
    }
    let path = config_path().ok_or("No home folder.")?;
    let tmp = path.with_extension("json.tmp");
    let mut body = serde_json::to_vec_pretty(&map).map_err(|e| e.to_string())?;
    body.push(b'\n');
    std::fs::write(&tmp, body).map_err(|e| format!("Could not save: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600));
    }
    std::fs::rename(&tmp, &path).map_err(|e| format!("Could not save: {e}"))
}

/// Change one value in the daemon's file, keeping every other field as it is.
pub fn set(key: &str, value: &str) -> Result<(), String> {
    let mut patch = Map::new();
    patch.insert(key.into(), Value::String(value.into()));
    set_values(&patch)
}

/// Locate the `./mws` CLI wrapper from the user's LaunchAgent or workspace.
pub fn mws_cli() -> Option<PathBuf> {
    if let Some(env_p) = std::env::var_os("MWS_CLI") {
        let p = PathBuf::from(env_p);
        if p.is_file() {
            return Some(p);
        }
    }
    if let Some(home) = dirs::home_dir() {
        let plist = home.join("Library/LaunchAgents/com.macwinshare.agent.plist");
        if let Ok(xml) = std::fs::read_to_string(plist) {
            if let Some(after) = xml.split("<key>WorkingDirectory</key>").nth(1) {
                if let Some(start) = after.find("<string>") {
                    let rest = &after[start + 8..];
                    if let Some(end) = rest.find("</string>") {
                        let candidate = PathBuf::from(rest[..end].trim()).join("mws");
                        if candidate.is_file() {
                            return Some(candidate);
                        }
                    }
                }
            }
        }
    }
    if let Ok(mut cur) = std::env::current_dir() {
        for _ in 0..4 {
            let cand = cur.join("mws");
            if cand.is_file() {
                return Some(cand);
            }
            if !cur.pop() {
                break;
            }
        }
    }
    None
}

/// Restart the daemon so it reads its file again. False when it does not run
/// as the LaunchAgent (started by hand, or not on macOS): the user restarts it.
pub fn restart_daemon() -> bool {
    #[cfg(target_os = "macos")]
    {
        let uid = std::process::Command::new("id").arg("-u").output().ok();
        let Some(uid) = uid.and_then(|o| String::from_utf8(o.stdout).ok()) else { return false };
        let target = format!("gui/{}/{AGENT_LABEL}", uid.trim());
        std::process::Command::new("launchctl")
            .args(["kickstart", "-k", &target])
            .status()
            .is_ok_and(|s| s.success())
    }
    #[cfg(not(target_os = "macos"))]
    false
}

/// The `mwspair://` link a phone scans to join (docs/PAIRING.md).
pub fn pairing_link(c: &DaemonConfig) -> String {
    format!(
        "mwspair://pair?c={}&i={}&n={}",
        percent(&c.secret),
        percent(&c.device_id),
        percent(&c.device_name)
    )
}

/// RFC 3986 percent-encoding of everything but unreserved characters.
fn percent(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'.' | b'_' | b'~') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

/// Normalise a typed pairing code: trim, uppercase, and accept it without dashes.
pub fn normalise_code(code: &str) -> String {
    let compact: String = code.chars().filter(|c| c.is_ascii_alphanumeric()).collect::<String>().to_uppercase();
    if compact.len() == 20 {
        (0..4).map(|i| &compact[i * 5..i * 5 + 5]).collect::<Vec<_>>().join("-")
    } else {
        code.trim().to_string()
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::sync::Mutex;

    /// Tests that point MACWINSHARE_HOME somewhere run one at a time.
    pub static HOME: Mutex<()> = Mutex::new(());

    #[test]
    fn reads_and_changes_the_daemons_file_keeping_other_fields() {
        let _guard = HOME.lock().unwrap();
        let dir = std::env::temp_dir().join(format!("mws-config-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        // SAFETY: serialised by HOME.
        unsafe { std::env::set_var("MACWINSHARE_HOME", &dir) };
        assert!(load().is_err(), "no file yet");
        std::fs::write(
            dir.join("config.json"),
            r#"{"device_id":"1d3be324d6b64c4b","device_name":"Mac","secret":"ABCDE-FGHIJ-KLMNO-PQRST","tcp_port":45789}"#,
        )
        .unwrap();
        let c = load().unwrap();
        assert_eq!(c.device_name, "Mac");

        set("device_name", "Work Mac").unwrap();
        let c = load().unwrap();
        assert_eq!(c.device_name.as_str(), "Work Mac");
        let raw: Value = serde_json::from_slice(&std::fs::read(dir.join("config.json")).unwrap()).unwrap();
        assert_eq!(raw["tcp_port"], 45789);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(dir.join("config.json")).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        unsafe { std::env::remove_var("MACWINSHARE_HOME") };
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn pairing_link_is_encoded() {
        let c = DaemonConfig {
            secret: "ABCDE-FGHIJ-KLMNO-PQRST".into(),
            device_id: "a1b2".into(),
            device_name: "Studio's Mac".into(),
        };
        assert_eq!(
            pairing_link(&c),
            "mwspair://pair?c=ABCDE-FGHIJ-KLMNO-PQRST&i=a1b2&n=Studio%27s%20Mac"
        );
    }

    #[test]
    fn codes_are_normalised() {
        assert_eq!(normalise_code(" abcdefghijklmnopqrst "), "ABCDE-FGHIJ-KLMNO-PQRST");
        assert_eq!(normalise_code("ABCDE-FGHIJ-KLMNO-PQRST"), "ABCDE-FGHIJ-KLMNO-PQRST");
        assert_eq!(normalise_code("  custom code "), "custom code");
    }
}
