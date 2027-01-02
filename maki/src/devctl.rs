#![cfg(debug_assertions)]

use crate::state::{snapshot_json, AppState};
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Manager};

fn window_info(app: &AppHandle, label: &str) -> Value {
    let Some(window) = app.get_webview_window(label) else { return Value::Null };
    let scale = window.scale_factor().unwrap_or(1.0);
    let pos = window.outer_position().ok();
    let size = window.inner_size().ok();
    #[allow(unused_mut)]
    let mut info = json!({
        "scale": scale,
        "position": pos.map(|p| json!({"x": p.x, "y": p.y, "logicalX": p.x as f64 / scale, "logicalY": p.y as f64 / scale})),
        "size": size.map(|s| json!({"width": s.width, "height": s.height, "logicalWidth": s.width as f64 / scale, "logicalHeight": s.height as f64 / scale})),
        "visible": window.is_visible().unwrap_or(false),
        "cursorIgnored": Value::Null
    });
    #[cfg(target_os = "macos")]
    {
        if let Ok(ptr) = window.ns_window() {
            unsafe {
                let ns_window: &objc2_app_kit::NSWindow = &*(ptr as *const objc2_app_kit::NSWindow);
                info["cursorIgnored"] = json!(ns_window.ignoresMouseEvents());
                info["isKeyWindow"] = json!(ns_window.isKeyWindow());
                info["level"] = json!(ns_window.level());
            }
        }
    }
    info
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn request_token(head: &str) -> Option<String> {
    for line in head.lines() {
        let Some((name, value)) = line.split_once(':') else { continue };
        let name = name.trim().to_ascii_lowercase();
        let value = value.trim();
        if name == "x-maki-dev-token" {
            return Some(value.to_string());
        }
        if name == "authorization" {
            if let Some(rest) = value.strip_prefix("Bearer ").or_else(|| value.strip_prefix("bearer ")) {
                return Some(rest.trim().to_string());
            }
        }
    }
    None
}

fn handle(mut stream: TcpStream, app: &AppHandle, state: &Arc<AppState>, token: &str) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let mut raw = Vec::new();
    let mut buf = [0u8; 4096];
    let mut header_end = None;
    let mut content_length: usize = 0;
    loop {
        let Ok(read) = stream.read(&mut buf) else { break };
        if read == 0 {
            break;
        }
        raw.extend_from_slice(&buf[..read]);
        if header_end.is_none() {
            if let Some(index) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
                header_end = Some(index + 4);
                let head = String::from_utf8_lossy(&raw[..index]).to_ascii_lowercase();
                for line in head.lines() {
                    if let Some(value) = line.strip_prefix("content-length:") {
                        content_length = value.trim().parse().unwrap_or(0);
                    }
                }
            }
        }
        if let Some(start) = header_end {
            if raw.len() >= start + content_length {
                break;
            }
        }
        if raw.len() > 2_000_000 {
            break;
        }
    }
    let head_text = match header_end {
        Some(start) => String::from_utf8_lossy(&raw[..start.saturating_sub(4)]).to_string(),
        None => String::new(),
    };
    let supplied = request_token(&head_text).unwrap_or_default();
    if !constant_time_eq(supplied.as_bytes(), token.as_bytes()) {
        let body = "{\"ok\":false,\"error\":\"unauthorized\"}";
        let reply = format!(
            "HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            body.len(),
            body
        );
        let _ = stream.write_all(reply.as_bytes());
        let _ = stream.flush();
        return;
    }
    let body_bytes = match header_end {
        Some(start) if raw.len() >= start => &raw[start..raw.len().min(start + content_length)],
        _ => &[][..],
    };
    let request: Value = serde_json::from_slice(body_bytes).unwrap_or(Value::Null);
    let cmd = request.get("cmd").and_then(|v| v.as_str()).unwrap_or("");
    let payload = request.get("payload").cloned().unwrap_or(Value::Null);
    let response = match cmd {
        "action" => {
            crate::actions::handle_action(app, state, &payload);
            json!({"ok": true})
        }
        "overlay" => {
            let visual = request.get("visual").and_then(|v| v.as_bool()).unwrap_or(true);
            crate::windows::send_overlay_command(app, state, payload, visual);
            json!({"ok": true})
        }
        "native" => {
            let timeout = request.get("timeoutMs").and_then(|v| v.as_u64()).unwrap_or(8000);
            crate::native::run_input(state, payload, timeout)
        }
        "place" => {
            let text = payload.get("text").and_then(|v| v.as_str()).unwrap_or("");
            json!({"placement": crate::placement::place(app, state, text)})
        }
        "grid" => match crate::placement::capture_grid(state) {
            Some(grid) => {
                let luma_min = grid.luma.iter().cloned().fold(f32::INFINITY, f32::min);
                let luma_max = grid.luma.iter().cloned().fold(f32::NEG_INFINITY, f32::max);
                let luma_mean = grid.luma.iter().sum::<f32>() / grid.luma.len().max(1) as f32;
                let detail_sum = grid.detail.iter().sum::<f32>() / grid.detail.len().max(1) as f32;
                json!({"ok": true, "luma_min": luma_min, "luma_max": luma_max, "luma_mean": luma_mean, "detail_mean": detail_sum})
            }
            None => json!({"ok": false})
        }
        "hover" => {
            let value = request.get("value").and_then(|v| v.as_bool()).unwrap_or(false);
            crate::windows::handle_notch_hover(app, state, value);
            json!({"ok": true})
        }
        "js" | "eval" => {
            let label = request.get("window").and_then(|v| v.as_str()).unwrap_or("presence");
            let code = request.get("code").and_then(|v| v.as_str()).unwrap_or("");
            match app.get_webview_window(label) {
                Some(window) => {
                    let (tx, rx) = std::sync::mpsc::channel::<String>();
                    match window.eval_with_callback(code.to_string(), move |value| {
                        let _ = tx.send(value);
                    }) {
                        Ok(_) => match rx.recv_timeout(Duration::from_secs(3)) {
                            Ok(value) => json!({"ok": true, "result": value}),
                            Err(_) => json!({"ok": true, "result": null, "timeout": true}),
                        },
                        Err(error) => json!({"ok": false, "error": error.to_string()}),
                    }
                }
                None => json!({"ok": false, "error": "no window"}),
            }
        }
        "state" => {
            let core = state.core.lock().unwrap();
            snapshot_json(state, &core)
        }
        "shell" => {
            let (_, _, mw, mh) = crate::windows::monitor_logical(app);
            let (state_name, presence_view, connection, overlay_ready, focused, hover_inside, metrics) = {
                let core = state.core.lock().unwrap();
                (
                    core.shell.clone(),
                    core.presence_view.clone(),
                    core.connection.clone(),
                    core.overlay_ready,
                    core.focused,
                    core.hover_inside,
                    crate::windows::shell_metrics(state, &core, mw, mh),
                )
            };
            json!({
                "state": state_name,
                "presenceView": presence_view,
                "connection": connection,
                "overlayReady": overlay_ready,
                "focused": focused,
                "hoverInside": hover_inside,
                "metrics": metrics,
                "presence": window_info(app, "presence"),
                "overlay": window_info(app, "overlay-main")
            })
        }
        "ping" => json!({"ok": true, "pid": std::process::id()}),
        _ => json!({"ok": false, "error": "unknown command"}),
    };
    let text = response.to_string();
    let reply = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        text.len(),
        text
    );
    let _ = stream.write_all(reply.as_bytes());
    let _ = stream.flush();
}

fn generate_token() -> String {
    let mut bytes = [0u8; 24];
    let mut filled = false;
    if let Ok(mut file) = std::fs::File::open("/dev/urandom") {
        if file.read_exact(&mut bytes).is_ok() {
            filled = true;
        }
    }
    if !filled {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0);
        let mut state = nanos ^ ((std::process::id() as u64) << 32);
        for byte in bytes.iter_mut() {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            *byte = (state & 0xff) as u8;
        }
    }
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

pub fn spawn(app: AppHandle, state: Arc<AppState>) {
    let Ok(port_text) = std::env::var("MAKI_DEV_PORT") else { return };
    let Ok(port) = port_text.parse::<u16>() else { return };
    if port == 0 {
        return;
    }
    let token = std::env::var("MAKI_DEV_TOKEN")
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .unwrap_or_else(generate_token);
    let token_path = state.home.join("maki-dev.token");
    if std::fs::create_dir_all(&state.home).is_ok() {
        let _ = std::fs::write(&token_path, format!("{token}\n"));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(
                &token_path,
                std::fs::Permissions::from_mode(0o600),
            );
        }
    }
    thread::spawn(move || {
        let Ok(listener) = TcpListener::bind(("127.0.0.1", port)) else { return };
        for stream in listener.incoming().flatten() {
            let app = app.clone();
            let state = state.clone();
            let token = token.clone();
            thread::spawn(move || handle(stream, &app, &state, &token));
        }
    });
}
