use crate::state::{snapshot_json, AppState};
use crate::windows;
use serde_json::{json, Value};
use std::process::Command;
use std::sync::Arc;
use std::thread;
use tauri::{AppHandle, Manager, State};

fn truncate(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        text.to_string()
    } else {
        let mut out: String = text.chars().take(max.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

fn shell_payload(app: &AppHandle, state: &Arc<AppState>) -> Value {
    let (_, _, mw, mh) = windows::monitor_logical(app);
    let core = state.core.lock().unwrap();
    let metrics = windows::shell_metrics(state, &core, mw, mh);
    json!({"state": core.shell, "platform": state.platform, "metrics": metrics})
}

fn rpc_async(
    app: AppHandle,
    state: Arc<AppState>,
    method: &'static str,
    params: Value,
    knowledge: bool,
    poll_now: bool,
) {
    thread::spawn(move || {
        if let Err(error) = state.gateway.call(method, params) {
            windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
        }
        if poll_now {
            crate::poller::nudge();
        }
        if knowledge {
            crate::poller::nudge_knowledge();
        }
        windows::emit_snapshot(&app, &state);
    });
}

fn add_context7(app: AppHandle, state: Arc<AppState>) {
    thread::spawn(move || {
        let session_id = { state.core.lock().unwrap().session_id() };
        let Some(session_id) = session_id else {
            windows::set_notice(&app, &state, "Maki is still starting. Try again.", 4000);
            return;
        };
        let config = json!({
            "id": "context7",
            "display_name": "Context7",
            "kind": "mcp",
            "enabled": true,
            "transport": "streamable_http",
            "endpoint": "https://mcp.context7.com/mcp",
            "trust": "trusted_read",
            "connect_timeout": 15.0,
            "call_timeout": 60.0,
        });
        if let Err(error) = state.gateway.call("mcp.configure", json!({"config": config})) {
            windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
            return;
        }
        if let Ok(preview) = state.gateway.call("mcp.preview", json!({"id": "context7", "sessionId": session_id})) {
            if let Some(digest) = preview.get("digest").and_then(|v| v.as_str()) {
                if let Err(error) = state.gateway.call(
                    "mcp.connect",
                    json!({"id": "context7", "sessionId": session_id, "digest": digest}),
                ) {
                    windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
                }
            }
        }
        crate::poller::nudge_knowledge();
        windows::emit_snapshot(&app, &state);
    });
}

fn open_permissions() {
    if cfg!(target_os = "macos") {
        let permissions = crate::native::permissions_json();
        let pane = if permissions.get("accessibility").and_then(|v| v.as_bool()) == Some(true) {
            "Privacy_ScreenCapture"
        } else {
            "Privacy_Accessibility"
        };
        if let Ok(mut child) = Command::new("/usr/bin/open")
            .arg(format!(
                "x-apple.systempreferences:com.apple.preference.security?{pane}"
            ))
            .spawn()
        {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    } else if cfg!(target_os = "windows") {
        if let Ok(mut child) = Command::new("cmd").args(["/C", "start", "ms-settings:privacy"]).spawn() {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
}

pub fn handle_action(app: &AppHandle, state: &Arc<AppState>, payload: &Value) {
    let kind = payload.get("type").and_then(|v| v.as_str()).unwrap_or("");
    let string_field = |name: &str| payload.get(name).and_then(|v| v.as_str()).unwrap_or("").to_string();
    let bool_field = |name: &str| payload.get(name).and_then(|v| v.as_bool()).unwrap_or(false);
    match kind {
        "open" => windows::open_panel(app, state),
        "focus" => windows::focus_presence(app),
        "collapse" => windows::collapse_panel(app, state),
        "refresh" | "retry" => {
            crate::poller::nudge();
            crate::threads::nudge();
            crate::poller::nudge_knowledge();
        }
        "prompt" => crate::turns::submit_prompt(app, state, string_field("text")),
        "stop" => crate::turns::stop_current(app, state),
        "voice-toggle" => crate::voice::toggle_voice(app, state),
        "voice-cancel" => crate::voice::voice_cancel(app, state),
        "view" => {
            let view = match string_field("view").as_str() {
                "bar" => "bar",
                "control" => "control",
                _ => "workspace",
            };
            state.core.lock().unwrap().presence_view = view.to_string();
        }
        "thread-open" => {
            let id = string_field("threadId");
            if !id.is_empty() {
                crate::threads::select(app, state, Some(id));
            }
        }
        "thread-home" => crate::threads::select(app, state, None),
        "thread-refresh" => {
            crate::threads::nudge();
            crate::poller::nudge();
        }
        "thread-stop" => {
            let id = string_field("threadId");
            if !id.is_empty() {
                crate::turns::stop_thread(app, state, id);
            }
        }
        "thread-delete" => {
            let id = string_field("threadId");
            if !id.is_empty() {
                crate::threads::mutate(app, state, "resident.threads.delete", json!({"threadId": id}));
            }
        }
        "thread-move" => {
            let id = string_field("threadId");
            if !id.is_empty() {
                let folder = payload
                    .get("folderId")
                    .and_then(|v| v.as_str())
                    .filter(|value| !value.is_empty())
                    .map(|value| value.to_string());
                crate::threads::mutate(
                    app,
                    state,
                    "resident.threads.move",
                    json!({"threadId": id, "folderId": folder}),
                );
            }
        }
        "folder-create" => {
            let name = string_field("name").trim().to_string();
            if !name.is_empty() {
                let mut params = json!({"name": name});
                let thread_id = string_field("threadId");
                if !thread_id.is_empty() {
                    params["threadId"] = json!(thread_id);
                }
                crate::threads::mutate(app, state, "resident.folders.create", params);
            }
        }
        "folder-rename" => {
            let id = string_field("folderId");
            let name = string_field("name").trim().to_string();
            if !id.is_empty() && !name.is_empty() {
                crate::threads::mutate(
                    app,
                    state,
                    "resident.folders.rename",
                    json!({"folderId": id, "name": name}),
                );
            }
        }
        "folder-delete" => {
            let id = string_field("folderId");
            if !id.is_empty() {
                crate::threads::mutate(app, state, "resident.folders.delete", json!({"folderId": id}));
            }
        }
        "profile-paused" => rpc_async(
            app.clone(),
            state.clone(),
            "resident.profile.set",
            json!({"paused": bool_field("paused")}),
            false,
            true,
        ),
        "goal-create" => {
            let title = string_field("title").trim().to_string();
            if !title.is_empty() {
                rpc_async(app.clone(), state.clone(), "resident.goal.create", json!({"title": title, "detail": ""}), true, false);
            }
        }
        "goal-status" => {
            let id = string_field("id");
            if !id.is_empty() {
                rpc_async(
                    app.clone(),
                    state.clone(),
                    "resident.goal.set",
                    json!({"goalId": id, "status": string_field("status")}),
                    true,
                    false,
                );
            }
        }
        "life-toggle" => rpc_async(
            app.clone(),
            state.clone(),
            "resident.profile.set",
            json!({"personalLife": {"enabled": bool_field("enabled")}}),
            false,
            true,
        ),
        "project-status" => {
            let id = string_field("id");
            if !id.is_empty() {
                rpc_async(
                    app.clone(),
                    state.clone(),
                    "resident.profile.set",
                    json!({"personalProject": {"id": id, "status": string_field("status")}}),
                    false,
                    true,
                );
            }
        }
        "memory-add" => {
            let value = string_field("value").trim().to_string();
            if !value.is_empty() {
                rpc_async(
                    app.clone(),
                    state.clone(),
                    "resident.memory.add",
                    json!({"value": value, "category": "fact", "pinned": false}),
                    true,
                    false,
                );
            }
        }
        "memory-forget" => {
            let key = string_field("key");
            if !key.is_empty() {
                rpc_async(app.clone(), state.clone(), "resident.memory.forget", json!({"key": key}), true, false);
            }
        }
        "initiative-resolve" => {
            let id = string_field("id");
            if !id.is_empty() {
                let mut params = json!({"id": id, "status": string_field("status")});
                if let Some(defer) = payload.get("deferMinutes").and_then(|v| v.as_u64()) {
                    params["deferMinutes"] = json!(defer);
                }
                rpc_async(app.clone(), state.clone(), "resident.initiative.resolve", params, false, true);
            }
        }
        "answer-question" => {
            let request_id = string_field("requestId");
            let session_id = string_field("sessionId");
            if !request_id.is_empty() && !session_id.is_empty() {
                let params = if bool_field("cancelled") {
                    json!({"sessionId": session_id, "requestId": request_id, "cancelled": true})
                } else {
                    json!({"sessionId": session_id, "requestId": request_id, "answer": string_field("answer")})
                };
                rpc_async(app.clone(), state.clone(), "question.answer", params, false, true);
            }
        }
        "setting" => {
            let key = string_field("key");
            let value = bool_field("value");
            if !matches!(key.as_str(), "notifications" | "launchAtLogin" | "reduceMotion") {
                return;
            }
            let reduced = {
                let mut core = state.core.lock().unwrap();
                match key.as_str() {
                    "notifications" => core.settings.notifications = value,
                    "launchAtLogin" => core.settings.launch_at_login = value,
                    "reduceMotion" => core.settings.reduce_motion = value,
                    _ => return,
                }
                core.settings.save(&state.home);
                windows::effective_reduce_motion(&core)
            };
            if key == "launchAtLogin" {
                if let Err(error) = crate::native::set_launch_at_login(value) {
                    // The native login item could not be changed: roll the
                    // persisted setting back so the UI matches reality.
                    {
                        let mut core = state.core.lock().unwrap();
                        core.settings.launch_at_login = !value;
                        core.settings.save(&state.home);
                    }
                    windows::set_notice(app, state, &truncate(&error, 120), 5000);
                }
            }
            if key == "reduceMotion" {
                windows::send_overlay_command(app, state, json!({"type": "settings", "reducedMotion": reduced}), false);
            }
            crate::rebuild_tray_menu(app);
            windows::emit_snapshot(app, state);
        }
        "clear-ink" => {
            windows::send_overlay_command(app, state, json!({"type": "clear"}), false);
            state.core.lock().unwrap().last_reply = None;
            windows::emit_snapshot(app, state);
        }
        "redraw-last" => {
            let reply = state.core.lock().unwrap().last_reply.clone();
            if let Some(reply) = reply {
                let command = crate::placement::response_command(app, state, &reply.text, reply.failed);
                windows::send_overlay_command(app, state, command, true);
            }
        }
        "mcp-disconnect" => {
            let id = string_field("id");
            if !id.is_empty() {
                rpc_async(app.clone(), state.clone(), "mcp.disconnect", json!({"id": id}), true, false);
            }
        }
        "mcp-remove" => {
            let id = string_field("id");
            if !id.is_empty() {
                rpc_async(app.clone(), state.clone(), "mcp.remove", json!({"id": id}), true, false);
            }
        }
        "mcp-add-context7" => add_context7(app.clone(), state.clone()),
        "open-permissions" => open_permissions(),
        _ => {}
    }
}

#[tauri::command]
pub fn maki_invoke(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<AppState>>,
    channel: String,
    payload: Option<Value>,
) -> Value {
    let state = state.inner().clone();
    let app = window.app_handle().clone();
    let payload = payload.unwrap_or(Value::Null);
    match channel.as_str() {
        "maki:hello" => {
            let label = window.label().to_string();
            if label == "presence" {
                let shell = shell_payload(&app, &state);
                let snapshot = {
                    let core = state.core.lock().unwrap();
                    snapshot_json(&state, &core)
                };
                let pointer = match windows::presence_local_pointer(&app, &state) {
                    Some((x, y)) => json!({"x": x, "y": y}),
                    None => json!({"x": 0, "y": 0}),
                };
                json!({
                    "role": "presence",
                    "shell": shell,
                    "snapshot": snapshot,
                    "pointer": pointer
                })
            } else {
                let reduced = {
                    let mut core = state.core.lock().unwrap();
                    core.overlay_ready = true;
                    windows::effective_reduce_motion(&core)
                };
                json!({
                    "role": "overlay",
                    "platform": state.platform,
                    "display": windows::overlay_display(&app),
                    "reducedMotion": reduced
                })
            }
        }
        "maki:resize" => {
            if window.label() != "presence" {
                return json!(false);
            }
            let height = payload.get("height").and_then(|v| v.as_f64()).unwrap_or(0.0);
            json!(windows::resize_presence(&app, &state, height))
        }
        "maki:canvas-ready" => {
            if window.label() != "canvas" {
                return json!(false);
            }
            crate::canvas::canvas_ready(&app, &state);
            json!({"ok": true})
        }
        "maki:overlay-ack" => json!(true),
        "maki:overlay-idle" => {
            if window.label() != "overlay-main" {
                return json!(false);
            }
            windows::hide_overlay(&app);
            json!(true)
        }
        "maki:action" => {
            handle_action(&app, &state, &payload);
            json!({"ok": true})
        }
        _ => Value::Null,
    }
}

#[tauri::command]
pub fn maki_send(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<AppState>>,
    channel: String,
    payload: Option<Value>,
) -> Value {
    let state = state.inner().clone();
    let app = window.app_handle().clone();
    let payload = payload.unwrap_or(Value::Null);
    if channel == "maki:notch-hover" && window.label() == "presence" {
        windows::handle_notch_hover(&app, &state, payload.as_bool().unwrap_or(false));
    }
    json!(true)
}

#[tauri::command]
pub fn maki_log(state: State<'_, Arc<AppState>>, message: String) {
    let state = state.inner();
    let text: String = message.chars().take(800).collect();
    crate::native::log(state, &format!("renderer: {text}"));
}
