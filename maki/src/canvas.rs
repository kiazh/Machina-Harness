use crate::state::{now_ms, AppState, LastReply};
use serde_json::{json, Value};
use std::sync::{mpsc, Arc};
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

fn trace_enabled() -> bool {
    std::env::var("MAKI_TRACE").ok().as_deref() == Some("1")
}

/// Start the paint job for the pending request. Called from `maki:canvas-ready`
/// (first open) or directly when the window is already warm.
fn start_paint_job(app: AppHandle, state: Arc<AppState>, variant: String) {
    thread::spawn(move || run_paint_job(app, state, variant));
}

/// The canvas page has registered its controls and is ready for pointer events.
pub fn canvas_ready(app: &AppHandle, state: &Arc<AppState>) -> bool {
    let pending = {
        let mut core = state.core.lock().unwrap();
        core.canvas_ready = true;
        core.canvas_pending.take()
    };
    if let Some(pending) = pending {
        if pending.get("kind").and_then(|v| v.as_str()) == Some("paint") {
            let variant = pending.get("variant").and_then(|v| v.as_str()).unwrap_or("3d").to_string();
            start_paint_job(app.clone(), state.clone(), variant);
        }
    }
    true
}

/// Open or focus Maki Paint and schedule a live, cursor-driven drawing job.
pub fn show_and_draw(app: &AppHandle, state: &Arc<AppState>, variant: &str) -> Result<(), String> {
    let variant = match variant {
        "2d" => "2d",
        "castle3d" => "castle3d",
        "dragon" => "dragon",
        _ => "3d",
    };
    let pending = json!({"kind": "paint", "variant": variant, "nonce": now_ms()});
    let (exists, ready) = {
        let mut core = state.core.lock().unwrap();
        core.canvas_pending = Some(pending);
        match app.get_webview_window("canvas") {
            Some(_) => {
                let ready = core.canvas_ready;
                (true, ready)
            }
            None => {
                core.canvas_ready = false;
                (false, false)
            }
        }
    };
    if exists {
        if let Some(presence) = app.get_webview_window("presence") {
            crate::windows::release_key(app, &presence);
        }
        if let Some(window) = app.get_webview_window("canvas") {
            let _ = window.show();
            let _ = window.unminimize();
            let _ = window.set_focus();
        }
        if ready {
            let pending = state.core.lock().unwrap().canvas_pending.take();
            if let Some(pending) = pending {
                let variant = pending.get("variant").and_then(|v| v.as_str()).unwrap_or(variant).to_string();
                start_paint_job(app.clone(), state.clone(), variant);
            }
        }
        return Ok(());
    }
    if let Some(presence) = app.get_webview_window("presence") {
        crate::windows::release_key(app, &presence);
    }
    let window = WebviewWindowBuilder::new(app, "canvas", WebviewUrl::App("canvas.html".into()))
        .title("Maki Paint")
        .inner_size(1120.0, 840.0)
        .min_inner_size(760.0, 580.0)
        .resizable(true)
        .center()
        .build()
        .map_err(|error| format!("Couldn't open Maki Paint: {error}"))?;
    let _ = window.set_focus();
    Ok(())
}


#[cfg(target_os = "macos")]
fn webview_origin(window: &tauri::WebviewWindow) -> Result<(f64, f64), String> {
    use objc2_app_kit::NSWindow;
    let ptr = window.ns_window().map_err(|error| error.to_string())?;
    let ns_window: &NSWindow = unsafe { &*(ptr as *const NSWindow) };
    let frame = ns_window.frame();
    let content = ns_window.contentRectForFrameRect(frame);
    let monitor = window
        .current_monitor()
        .map_err(|error| error.to_string())?
        .ok_or_else(|| "no monitor for paint window".to_string())?;
    let scale = monitor.scale_factor();
    let screen_height = monitor.size().height as f64 / scale;
    let monitor_top = monitor.position().y as f64 / scale;
    let x = content.origin.x;
    let mut y = monitor_top + screen_height - (content.origin.y + content.size.height);
    // Tauri uses a full-size content view on macOS; the webview itself starts
    // below the transparent titlebar's safe-area inset.
    if let Some(view) = ns_window.contentView() {
        y += view.safeAreaInsets().top;
    }
    Ok((x, y))
}

#[cfg(target_os = "windows")]
fn webview_origin(window: &tauri::WebviewWindow) -> Result<(f64, f64), String> {
    // Win32 SetCursorPos takes physical screen pixels, and Tauri's
    // inner_position() returns the exact physical client-area top-left.
    if let Ok(inner) = window.inner_position() {
        return Ok((inner.x as f64, inner.y as f64));
    }
    let outer_position = window.outer_position().map_err(|error| error.to_string())?;
    let outer_size = window.outer_size().map_err(|error| error.to_string())?;
    let inner_size = window.inner_size().map_err(|error| error.to_string())?;
    let x = outer_position.x as f64 + (outer_size.width as f64 - inner_size.width as f64) / 2.0;
    let y = outer_position.y as f64 + (outer_size.height as f64 - inner_size.height as f64);
    Ok((x, y))
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn webview_origin(window: &tauri::WebviewWindow) -> Result<(f64, f64), String> {
    let scale = window.scale_factor().map_err(|error| error.to_string())?;
    let outer_position = window.outer_position().map_err(|error| error.to_string())?;
    let outer_size = window.outer_size().map_err(|error| error.to_string())?;
    let inner_size = window.inner_size().map_err(|error| error.to_string())?;
    let x = (outer_position.x as f64 + (outer_size.width as f64 - inner_size.width as f64) / 2.0) / scale;
    let y = (outer_position.y as f64 + (outer_size.height as f64 - inner_size.height as f64)) / scale;
    Ok((x, y))
}

fn evaluate_plan(app: &AppHandle, variant: &str) -> Result<Vec<Value>, String> {
    let window = app.get_webview_window("canvas").ok_or_else(|| "paint window is not open".to_string())?;
    let (tx, rx) = mpsc::channel::<String>();
    let code = format!("window.__makiPlan ? window.__makiPlan('{variant}') : ''");
    window
        .eval_with_callback(code, move |value| {
            let _ = tx.send(value);
        })
        .map_err(|error| error.to_string())?;
    let raw = rx
        .recv_timeout(Duration::from_millis(1500))
        .map_err(|_| "paint tools did not answer".to_string())?;
    let mut value: Value = serde_json::from_str(&raw).unwrap_or(Value::String(raw.clone()));
    if let Value::String(inner) = value {
        value = serde_json::from_str(&inner).map_err(|_| "paint plan was not valid".to_string())?;
    }
    let mut actions = value
        .get("actions")
        .and_then(|entry| entry.as_array())
        .cloned()
        .ok_or_else(|| "paint plan was empty".to_string())?;
    if actions.is_empty() {
        return Err("paint plan was empty".to_string());
    }
    // Translate client-space plan coordinates into global screen points using
    // the webview's actual inner origin, not window.screenX (which WebKit
    // reports inconsistently for secondary windows).
    let scale = window.scale_factor().map_err(|error| error.to_string())?;
    let coord_scale = if cfg!(target_os = "windows") { scale } else { 1.0 };
    let (origin_x, origin_y) = webview_origin(&window)?;
    for action in &mut actions {
        let kind = action.get("kind").and_then(|v| v.as_str()).unwrap_or("click");
        if kind == "drag" {
            if let Some(points) = action.get_mut("points").and_then(|v| v.as_array_mut()) {
                for point in points {
                    if let Some(pair) = point.as_array_mut() {
                        if pair.len() >= 2 {
                            let x = pair[0].as_f64().unwrap_or(0.0);
                            let y = pair[1].as_f64().unwrap_or(0.0);
                            pair[0] = json!(origin_x + x * coord_scale);
                            pair[1] = json!(origin_y + y * coord_scale);
                        }
                    }
                }
            }
        } else if let Some(object) = action.as_object_mut() {
            let x = object.get("x").and_then(|v| v.as_f64()).unwrap_or(0.0);
            let y = object.get("y").and_then(|v| v.as_f64()).unwrap_or(0.0);
            object.insert("x".into(), json!(origin_x + x * coord_scale));
            object.insert("y".into(), json!(origin_y + y * coord_scale));
        }
    }
    if trace_enabled() {
        eprintln!(
            "[paint] plan variant={variant} actions={} origin=({origin_x:.1},{origin_y:.1}) scale={scale} stage={:?}",
            actions.len(),
            value.get("stage")
        );
    }
    Ok(actions)
}

fn run_paint_job(app: AppHandle, state: Arc<AppState>, variant: String) {
    let started = std::time::Instant::now();
    thread::sleep(Duration::from_millis(70));
    let result = evaluate_plan(&app, &variant).and_then(|actions| {
        let request = json!({"action": "paint_batch", "actions": actions});
        let restore_cursor = crate::native::cursor_position();
        let outcome = crate::native::run_input(&state, request, 45_000);
        if let Some((x, y)) = restore_cursor {
            crate::native::warp_cursor(x, y);
        }
        let status = outcome.get("outcome").and_then(|v| v.as_str()).unwrap_or("unavailable");
        if status == "ok" {
            let count = outcome.get("count").and_then(|v| v.as_u64()).unwrap_or(0);
            let elapsed = outcome.get("elapsedMs").and_then(|v| v.as_u64()).unwrap_or(0);
            if let Some(window) = app.get_webview_window("canvas") {
                let _ = window.eval(format!(
                    "window.__makiDone && window.__makiDone({count}, {elapsed});"
                ));
            }
            if trace_enabled() {
                eprintln!(
                    "[paint] finished variant={variant} actions={count} helper_ms={elapsed} total={:?}",
                    started.elapsed()
                );
            }
            Ok(())
        } else if status == "permission" {
            Err("Allow Accessibility for Maki to paint.".to_string())
        } else {
            Err("The paint tools did not respond.".to_string())
        }
    });
    let (text, failed) = match result {
        Ok(()) if variant == "castle3d" => ("Drew the castle.".to_string(), false),
        Ok(()) if variant == "dragon" => ("Drew the dragon.".to_string(), false),
        Ok(()) => ("Drew the chess board.".to_string(), false),
        Err(error) => (error, true),
    };
    let now = now_ms();
    {
        let mut core = state.core.lock().unwrap();
        core.last_reply = Some(LastReply { text: text.clone(), at: now, failed });
        core.notice = None;
        core.instant_busy = false;
        core.mark_hot(now, 2500);
    }
    crate::windows::emit_snapshot(&app, &state);
    if failed {
        crate::native::log(&state, &format!("paint failed: {text}"));
        let command = crate::placement::response_command(&app, &state, &text, true);
        crate::windows::send_overlay_command(&app, &state, command, true);
    }
    thread::sleep(Duration::from_millis(120));
    let should_collapse = {
        let core = state.core.lock().unwrap();
        (core.shell == "glance" || core.shell == "panel")
            && core.presence_view == "bar"
            && core.local_turn.is_none()
            && !core.desktop.delivering
    };
    if should_collapse {
        crate::windows::collapse_panel(&app, &state);
    }
}
