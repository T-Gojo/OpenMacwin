//! OpenMacwin's desktop app: a menu bar icon and interactive workspace over
//! the local Wi-Fi daemon (`mws`). The daemon does all the sharing; this app
//! reads its status file, writes its requests file, edits its settings, and
//! shows the phone pairing QR code. It opens no network connection of its own.

mod commands;
mod config;
mod tray;

use tauri::{AppHandle, Manager, RunEvent, WindowEvent};

/// Passed by the login item, so a start at login stays in the menu bar.
const HIDDEN_ARG: &str = "--hidden";

pub struct AppState {
    pub launched_hidden: bool,
}

fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let launched_hidden = std::env::args().any(|a| a == HIDDEN_ARG);

    let app = tauri::Builder::default()
        // First, so a second launch focuses this one instead of adding a second icon.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| show_main(app)))
        .plugin(tauri_plugin_log::Builder::new().level(log::LevelFilter::Info).build())
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec![HIDDEN_ARG]),
        ))
        .setup(move |app| {
            app.manage(AppState { launched_hidden });
            tray::build(app.handle(), show_main)?;
            // The UI reveals the window after first paint; this is the safety
            // net in case the frontend fails to load.
            if !launched_hidden {
                let handle = app.handle().clone();
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(std::time::Duration::from_secs(3)).await;
                    if let Some(w) = handle.get_webview_window("main") {
                        if !w.is_visible().unwrap_or(true) {
                            let _ = w.show();
                        }
                    }
                });
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing hides: the icon stays in the menu bar.
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_status,
            commands::set_window_glass,
            commands::launched_hidden,
            commands::get_settings,
            commands::set_pairing_code,
            commands::set_device_name,
            commands::set_autostart,
            commands::set_sharing,
            commands::update_live_config,
            commands::pairing_qr,
            commands::get_fleet,
            commands::fleet_set_mode,
            commands::fleet_build_oneclick,
            commands::fleet_refresh_info,
            commands::fleet_wake,
            commands::fleet_open_ssh,
            commands::fleet_enroll_android,
        ])
        .build(tauri::generate_context!())
        .expect("error while building the app");

    app.run(|app, event| {
        // macOS: clicking the Dock icon with the window hidden brings it back.
        #[cfg(target_os = "macos")]
        if let RunEvent::Reopen { .. } = event {
            show_main(app);
        }
        #[cfg(not(target_os = "macos"))]
        let _ = (app, event);
    });
}
