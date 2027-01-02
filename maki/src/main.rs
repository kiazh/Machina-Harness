#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod actions;
mod canvas;
mod desktop;
#[cfg(debug_assertions)]
mod devctl;
mod gateway;
mod instant;
mod native;
mod placement;
mod poller;
mod sketch;
mod state;
mod threads;
mod turns;
mod voice;
mod windows;

use gateway::{home_dir, Gateway};
use serde_json::json;
use state::{now_ms, platform_name, AppState};
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

fn has_native(root: &Path) -> bool {
    root.join("native").join("macos").exists() || root.join("native").join("windows").exists()
}

fn resolve_source_root() -> PathBuf {
    if let Ok(configured) = std::env::var("MAKI_SOURCE_ROOT") {
        let path = PathBuf::from(configured);
        if has_native(&path) {
            return path;
        }
    }
    let compile_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    if has_native(&compile_root) {
        return compile_root;
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut cursor = exe.parent().map(|p| p.to_path_buf());
        while let Some(current) = cursor {
            if has_native(&current) {
                return current;
            }
            let resources = current.join("Resources");
            if has_native(&resources) {
                return resources;
            }
            cursor = current.parent().map(|p| p.to_path_buf());
        }
    }
    compile_root
}

fn create_windows(app: &AppHandle, state: &Arc<AppState>) -> tauri::Result<()> {
    let (mx, my, mw, mh) = windows::monitor_logical(app);
    let (x, y, w, h) = {
        let core = state.core.lock().unwrap();
        windows::presence_fixed_bounds(state, &core, mx, my, mw, mh)
    };
    if std::env::var("MAKI_TRACE").ok().as_deref() == Some("1") {
        eprintln!("[maki] create_windows fixed={w}x{h} at {x},{y} monitor={mw}x{mh}");
    }
    let presence = WebviewWindowBuilder::new(app, "presence", WebviewUrl::App("presence.html".into()))
        .title("Maki")
        .inner_size(w, h)
        .position(x, y)
        .decorations(false)
        .transparent(true)
        .always_on_top(true)
        .visible_on_all_workspaces(true)
        .skip_taskbar(true)
        .shadow(false)
        .resizable(false)
        .focused(false)
        .visible(false)
        .build()?;
    windows::allow_window_over_notch(&presence, 1002);
    windows::allow_first_mouse(&presence);
    let _ = presence.set_ignore_cursor_events(true);

    let overlay = WebviewWindowBuilder::new(app, "overlay-main", WebviewUrl::App("overlay.html".into()))
        .title("Maki overlay")
        .inner_size(mw, mh)
        .position(mx, my)
        .decorations(false)
        .transparent(true)
        .always_on_top(true)
        .visible_on_all_workspaces(true)
        .skip_taskbar(true)
        .shadow(false)
        .resizable(false)
        .focused(false)
        .visible(false)
        .build()?;
    windows::allow_window_over_notch(&overlay, 1000);
    let _ = overlay.set_ignore_cursor_events(true);
    let _ = overlay.set_focusable(false);
    Ok(())
}

fn register_shortcuts(app: &AppHandle, state: &Arc<AppState>) {
    let open_ok = app
        .global_shortcut()
        .on_shortcut("CmdOrCtrl+Shift+Space", |app, _shortcut, event| {
            if event.state() != ShortcutState::Pressed {
                return;
            }
            let state = app.state::<Arc<AppState>>().inner().clone();
            let panel = state.core.lock().unwrap().shell == "panel";
            if panel {
                windows::collapse_panel(app, &state);
            } else {
                windows::open_panel(app, &state);
            }
        })
        .is_ok();
    let voice_ok = app
        .global_shortcut()
        .on_shortcut("CmdOrCtrl+Shift+M", |app, _shortcut, event| {
            if event.state() != ShortcutState::Pressed {
                return;
            }
            let state = app.state::<Arc<AppState>>().inner().clone();
            voice::toggle_voice(app, &state);
        })
        .is_ok();
    state.open_shortcut_ok.store(open_ok, Ordering::Relaxed);
    state.voice_shortcut_ok.store(voice_ok, Ordering::Relaxed);
    if !open_ok {
        native::log(state, "open shortcut registration failed");
    }
    if !voice_ok {
        native::log(state, "voice shortcut registration failed");
    }
}

fn tray_shortcut(state: &AppState) -> &'static str {
    if state.platform == "darwin" { "⌘⇧M" } else { "Ctrl+Shift+M" }
}

pub fn rebuild_tray_menu(app: &AppHandle) {
    let Some(tray) = app.tray_by_id("maki-tray") else { return };
    let state = app.state::<Arc<AppState>>().inner().clone();
    let (notifications, launch_at_login) = {
        let core = state.core.lock().unwrap();
        (core.settings.notifications, core.settings.launch_at_login)
    };
    let shortcut = tray_shortcut(&state);
    let built = (|| -> tauri::Result<Menu<tauri::Wry>> {
        let open_item = MenuItem::with_id(app, "open", "Open Maki", true, None::<&str>)?;
        let talk_item = MenuItem::with_id(app, "talk", format!("Talk to Maki ({shortcut})"), true, None::<&str>)?;
        let stop_item = MenuItem::with_id(app, "stop", "Stop Maki", true, None::<&str>)?;
        let clear_item = MenuItem::with_id(app, "clear-ink", "Clear ink", true, None::<&str>)?;
        let separator = PredefinedMenuItem::separator(app)?;
        let notifications_item = CheckMenuItem::with_id(
            app,
            "notifications",
            "Notifications",
            true,
            notifications,
            None::<&str>,
        )?;
        let launch_item = CheckMenuItem::with_id(
            app,
            "launchAtLogin",
            "Start at login",
            true,
            launch_at_login,
            None::<&str>,
        )?;
        let separator_two = PredefinedMenuItem::separator(app)?;
        let quit_item = MenuItem::with_id(app, "quit", "Quit Maki", true, None::<&str>)?;
        Menu::with_items(
            app,
            &[
                &open_item,
                &talk_item,
                &stop_item,
                &clear_item,
                &separator,
                &notifications_item,
                &launch_item,
                &separator_two,
                &quit_item,
            ],
        )
    })();
    if let Ok(menu) = built {
        let _ = tray.set_menu(Some(menu));
    }
}

fn create_tray(app: &tauri::App, state: &Arc<AppState>) -> tauri::Result<()> {
    let mut builder = TrayIconBuilder::with_id("maki-tray")
        .tooltip("Maki")
        .on_menu_event(|app, event| {
            let state = app.state::<Arc<AppState>>().inner().clone();
            match event.id.as_ref() {
                "open" => windows::open_panel(app, &state),
                "talk" => voice::toggle_voice(app, &state),
                "stop" => turns::stop_current(app, &state),
                "clear-ink" => {
                    windows::send_overlay_command(app, &state, json!({"type": "clear"}), false);
                    state.core.lock().unwrap().last_reply = None;
                    windows::emit_snapshot(app, &state);
                }
                "notifications" | "launchAtLogin" => {
                    let key = event.id.as_ref();
                    let current = {
                        let core = state.core.lock().unwrap();
                        if key == "notifications" { core.settings.notifications } else { core.settings.launch_at_login }
                    };
                    actions::handle_action(
                        app,
                        &state,
                        &json!({"type": "setting", "key": key, "value": !current}),
                    );
                }
                "quit" => {
                    native::stop_input_helper();
                    app.exit(0);
                }
                _ => {}
            }
        })
        .on_tray_icon_event(|tray, event| {
            let app = tray.app_handle();
            let state = app.state::<Arc<AppState>>().inner().clone();
            match event {
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                } => {
                    if state.core.lock().unwrap().shell == "panel" {
                        windows::collapse_panel(app, &state);
                    } else {
                        windows::open_panel(app, &state);
                    }
                }
                TrayIconEvent::DoubleClick { button: MouseButton::Left, .. } => {
                    windows::open_panel(app, &state);
                }
                _ => {}
            }
        });
    let icon_path = state
        .source_root()
        .join("assets")
        .join(if state.platform == "darwin" { "trayTemplate.png" } else { "tray.png" });
    if let Ok(icon) = tauri::image::Image::from_path(&icon_path) {
        builder = if state.platform == "darwin" {
            builder.icon_templated(icon)
        } else {
            builder.icon(icon)
        };
    } else if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    let _tray = builder.build(app)?;
    Ok(())
}

fn close_legacy_notch() {
    #[cfg(target_os = "macos")]
    {
        if let Ok(mut child) = std::process::Command::new("/usr/bin/pkill")
            .args(["-f", "MachinaNotch.app/Contents/MacOS/MachinaNotch"])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn()
        {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
}

fn main() {
    // Fast non-cached TCC probe subprocess: macOS caches CGPreflightScreenCaptureAccess()
    // as false for the lifetime of a running process even after the user enables Screen
    // Recording in System Settings. Spawning a 4ms self-probe gets a fresh OS answer.
    if std::env::args().any(|arg| arg == "--check-screen-recording") {
        let allowed = native::preflight_screen_recording_direct();
        println!("{}", if allowed { "1" } else { "0" });
        std::process::exit(0);
    }
    let home = home_dir();
    let gateway = Gateway::from_env(&home);
    let source_root = resolve_source_root();
    let state = Arc::new(AppState::new(gateway, home, source_root, platform_name().to_string()));
    let setup_state = state.clone();
    let event_state = state.clone();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(state.clone())
        .invoke_handler(tauri::generate_handler![actions::maki_invoke, actions::maki_send, actions::maki_log])
        .setup(move |app| {
            #[cfg(target_os = "macos")]
            {
                let _ = app.handle().set_activation_policy(tauri::ActivationPolicy::Accessory);
            }
            let handle = app.handle().clone();
            if let Ok(resource_dir) = app.path().resource_dir() {
                if has_native(&resource_dir) && !has_native(&setup_state.source_root()) {
                    *setup_state.source_root.lock().unwrap() = resource_dir;
                }
            }
            create_windows(&handle, &setup_state)?;
            windows::apply_shell_bounds(&handle, &setup_state);
            if let Some(window) = handle.get_webview_window("presence") {
                windows::show_inactive(&handle, &window);
            }
            register_shortcuts(&handle, &setup_state);
            let _ = create_tray(app, &setup_state);
            rebuild_tray_menu(&handle);
            close_legacy_notch();
            let metrics_state = setup_state.clone();
            let metrics_handle = handle.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(250));
                native::refresh_notch_metrics(metrics_handle, metrics_state);
            });
            let voice_state = setup_state.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(2500));
                let _ = voice::ensure_voice_ready(&voice_state);
            });
            if setup_state.core.lock().unwrap().settings.launch_at_login {
                thread::spawn(|| {
                    let _ = native::set_launch_at_login(true);
                });
            }
            poller::spawn(handle.clone(), setup_state.clone());
            #[cfg(debug_assertions)]
            devctl::spawn(handle.clone(), setup_state.clone());
            Ok(())
        })
        .on_window_event(move |window, event| {
            if window.label() != "presence" {
                return;
            }
            match event {
                tauri::WindowEvent::Focused(focused) => {
                    let app = window.app_handle().clone();
                    let state = app.state::<Arc<AppState>>().inner().clone();
                    {
                        let mut core = state.core.lock().unwrap();
                        core.focused = *focused;
                    }
                    if *focused {
                        // Returning from System Settings? Refresh all OS + voice
                        // permissions immediately so badges flip to Granted live.
                        actions::refresh_permissions_async(app.clone(), state.clone(), false, false);
                    } else {
                        let app = app.clone();
                        let state = event_state.clone();
                        thread::spawn(move || {
                            thread::sleep(Duration::from_millis(140));
                            let now = now_ms();
                            let should = {
                                let core = state.core.lock().unwrap();
                                core.shell == "panel"
                                    && !core.focused
                                    && now >= core.switching_until
                                    && core.local_turn.is_none()
                                    && !core.instant_busy
                                    && !core.desktop.delivering
                                    && !core.voice.active
                            };
                            if should {
                                windows::collapse_panel(&app, &state);
                            }
                        });
                    }
                }
                tauri::WindowEvent::CloseRequested { api, .. } => {
                    api.prevent_close();
                }
                _ => {}
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building Maki");

    app.run(|app_handle, event| {
        if let tauri::RunEvent::Exit = event {
            native::stop_input_helper();
            let state = app_handle.state::<Arc<AppState>>().inner().clone();
            if state.core.lock().unwrap().cursor_system_hidden {
                state.core.lock().unwrap().cursor_system_hidden = false;
                native::hide_system_cursor(false);
            }
            voice::shutdown(&state);
        }
    });
}
