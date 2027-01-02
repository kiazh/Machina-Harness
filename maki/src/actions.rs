use crate::state::{snapshot_json, AppState};
use crate::windows;
use serde_json::{json, Value};
#[cfg(any(target_os = "macos", target_os = "windows"))]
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

fn connect_mcp_server(app: AppHandle, state: Arc<AppState>, id: String) {
    thread::spawn(move || {
        let session_id = { state.core.lock().unwrap().session_id() };
        let Some(session_id) = session_id else {
            windows::set_notice(&app, &state, "Maki is still starting. Try again.", 4000);
            return;
        };
        let preview = match state.gateway.call("mcp.preview", json!({"id": id, "sessionId": session_id})) {
            Ok(p) => p,
            Err(error) => {
                windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
                return;
            }
        };
        let Some(digest) = preview.get("digest").and_then(|v| v.as_str()) else {
            windows::set_notice(&app, &state, "Could not prepare MCP connection.", 5000);
            return;
        };
        match state.gateway.call(
            "mcp.connect",
            json!({"id": id, "sessionId": session_id, "digest": digest}),
        ) {
            Ok(_) => windows::set_notice(&app, &state, &format!("Connected {id}."), 3500),
            Err(error) => windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000),
        }
        crate::poller::nudge_knowledge();
        windows::emit_snapshot(&app, &state);
    });
}

fn oauth_mcp_server(app: AppHandle, state: Arc<AppState>, id: String) {
    thread::spawn(move || {
        let session_id = { state.core.lock().unwrap().session_id() };
        let Some(session_id) = session_id else {
            windows::set_notice(&app, &state, "Maki is still starting. Try again.", 4000);
            return;
        };
        let preview = match state.gateway.call("mcp.oauth.preview", json!({"id": id, "sessionId": session_id})) {
            Ok(p) => p,
            Err(error) => {
                windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
                return;
            }
        };
        let Some(preview_id) = preview.get("previewId").and_then(|v| v.as_str()) else {
            windows::set_notice(&app, &state, "OAuth preview unavailable for this connector.", 5000);
            return;
        };
        let Some(digest) = preview.get("digest").and_then(|v| v.as_str()) else {
            windows::set_notice(&app, &state, "OAuth digest missing.", 5000);
            return;
        };
        let started = match state.gateway.call(
            "mcp.oauth.start",
            json!({"id": id, "sessionId": session_id, "previewId": preview_id, "digest": digest}),
        ) {
            Ok(s) => s,
            Err(error) => {
                windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
                return;
            }
        };
        if let Some(op_id) = started.get("operationId").and_then(|v| v.as_str()) {
            let _ = state.gateway.call(
                "mcp.oauth.open",
                json!({"id": id, "sessionId": session_id, "operationId": op_id}),
            );
            windows::set_notice(&app, &state, &format!("Opened sign-in for {id} in your browser."), 5000);
        }
        crate::poller::nudge_knowledge();
        windows::emit_snapshot(&app, &state);
    });
}

fn add_mcp_url(app: AppHandle, state: Arc<AppState>, endpoint: String, raw_name: String) {
    thread::spawn(move || {
        let session_id = { state.core.lock().unwrap().session_id() };
        let Some(session_id) = session_id else {
            windows::set_notice(&app, &state, "Maki is still starting. Try again.", 4000);
            return;
        };
        let trimmed = endpoint.trim();
        if !(trimmed.starts_with("https://") || trimmed.starts_with("http://")) {
            windows::set_notice(&app, &state, "Enter a full http:// or https:// MCP URL.", 5000);
            return;
        }
        let derived_id: String = if !raw_name.trim().is_empty() {
            raw_name
                .trim()
                .to_lowercase()
                .chars()
                .map(|c| if c.is_ascii_alphanumeric() || c == '-' || c == '_' { c } else { '-' })
                .collect::<String>()
                .trim_matches('-')
                .chars()
                .take(48)
                .collect()
        } else {
            let host = trimmed
                .split("://")
                .nth(1)
                .unwrap_or(trimmed)
                .split('/')
                .next()
                .unwrap_or("mcp")
                .split(':')
                .next()
                .unwrap_or("mcp");
            let label = host
                .trim_start_matches("mcp.")
                .trim_start_matches("www.")
                .split('.')
                .next()
                .unwrap_or("mcp");
            label
                .to_lowercase()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
                .take(48)
                .collect()
        };
        let id = if derived_id.is_empty() { "custom-mcp".to_string() } else { derived_id };
        let display_name = if raw_name.trim().is_empty() { id.clone() } else { raw_name.trim().to_string() };
        let config = json!({
            "id": id,
            "display_name": display_name,
            "kind": "mcp",
            "enabled": true,
            "transport": "streamable_http",
            "endpoint": trimmed,
            "trust": "untrusted",
            "connect_timeout": 15.0,
            "call_timeout": 60.0,
        });
        if let Err(error) = state.gateway.call("mcp.configure", json!({"config": config})) {
            windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
            return;
        }
        if let Ok(preview) = state.gateway.call("mcp.preview", json!({"id": id, "sessionId": session_id})) {
            if let Some(digest) = preview.get("digest").and_then(|v| v.as_str()) {
                match state.gateway.call(
                    "mcp.connect",
                    json!({"id": id, "sessionId": session_id, "digest": digest}),
                ) {
                    Ok(_) => windows::set_notice(&app, &state, &format!("Connected {display_name}."), 3500),
                    Err(error) => windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000),
                }
            }
        }
        crate::poller::nudge_knowledge();
        windows::emit_snapshot(&app, &state);
    });
}

fn add_catalog_mcp(app: AppHandle, state: Arc<AppState>, id: String) {
    if id == "context7" {
        add_context7(app, state);
        return;
    }
    thread::spawn(move || {
        let entry = {
            let core = state.core.lock().unwrap();
            core.mcp_catalog
                .iter()
                .find(|item| item.get("id").and_then(|v| v.as_str()) == Some(id.as_str()))
                .cloned()
        };
        let Some(entry) = entry else {
            windows::set_notice(&app, &state, "Starter connector not found in catalog.", 4500);
            return;
        };
        let setup_type = entry
            .pointer("/setup/type")
            .or_else(|| entry.get("setup_type"))
            .or_else(|| entry.get("setupType"))
            .and_then(|v| v.as_str())
            .unwrap_or("none");
        if matches!(setup_type, "secret" | "oauth_client" | "gateway_url") {
            windows::set_notice(
                &app,
                &state,
                "This connector needs an API key or gateway URL — set it up with /mcp in Machina.",
                6000,
            );
            return;
        }
        let config = entry.get("config").cloned().unwrap_or(Value::Null);
        if !config.is_object() {
            windows::set_notice(&app, &state, "Starter connector config unavailable.", 5000);
            return;
        }
        if let Err(error) = state.gateway.call("mcp.configure", json!({"config": config})) {
            windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
            return;
        }
        if setup_type == "oauth" {
            oauth_mcp_server(app, state, id);
        } else {
            connect_mcp_server(app, state, id);
        }
    });
}

fn fetch_models(app: AppHandle, state: Arc<AppState>, provider: String, refresh: bool) {
    thread::spawn(move || {
        let mut params = json!({"refresh": refresh});
        if !provider.trim().is_empty() {
            params["provider"] = json!(provider.trim());
        }
        match state.gateway.call("resident.models.list", params) {
            Ok(info) => {
                let mut core = state.core.lock().unwrap();
                if let Some(providers) = info.get("providers").and_then(|v| v.as_array()).cloned() {
                    core.providers = providers;
                }
                if let Some(models) = info.get("models").and_then(|v| v.as_array()).cloned() {
                    core.models = models;
                }
                if let Some(mp) = info.get("modelsProvider").and_then(|v| v.as_str()) {
                    core.models_provider = mp.to_string();
                }
                core.models_error = info
                    .get("fetchError")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
            }
            Err(error) => {
                windows::set_notice(&app, &state, &truncate(&error.message, 120), 5000);
            }
        }
        windows::emit_snapshot(&app, &state);
    });
}

fn set_model(
    app: AppHandle,
    state: Arc<AppState>,
    provider: String,
    model: String,
    inherit: bool,
    save_default: bool,
) {
    thread::spawn(move || {
        let mut params = json!({"saveDefault": save_default});
        if inherit {
            params["inherit"] = json!(true);
        } else {
            if !provider.trim().is_empty() {
                params["provider"] = json!(provider.trim());
            }
            if !model.trim().is_empty() {
                params["model"] = json!(model.trim());
            }
        }
        match state.gateway.call("resident.model.set", params) {
            Ok(result) => {
                let new_provider = result
                    .get("provider")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let new_model = result
                    .get("model")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                {
                    let mut core = state.core.lock().unwrap();
                    if let Some(status) = core.status.as_mut().and_then(|v| v.as_object_mut()) {
                        if !new_provider.is_empty() {
                            status.insert("provider".into(), json!(new_provider));
                        }
                        if !new_model.is_empty() {
                            status.insert("model".into(), json!(new_model));
                        }
                    }
                }
                let msg = if inherit {
                    format!("Following Machina default ({new_model}).")
                } else if save_default {
                    format!("Switched to {new_model} ({new_provider}) — saved as default.")
                } else {
                    format!("Switched Maki to {new_model} ({new_provider}).")
                };
                windows::set_notice(&app, &state, &msg, 3500);
            }
            Err(error) => {
                windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
            }
        }
        crate::poller::nudge();
        crate::poller::nudge_knowledge();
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

pub fn permissions_target(pane: &str, permissions: &Value, platform: &str) -> &'static str {
    if platform == "win32" {
        return match pane.trim().to_lowercase().as_str() {
            "microphone" | "mic" => "ms-settings:privacy-microphone",
            "speech" | "voice" => "ms-settings:privacy-speech",
            _ => "ms-settings:privacy",
        };
    }
    let mac_pane = match pane.trim().to_lowercase().as_str() {
        "accessibility" | "desktop" => "Privacy_Accessibility",
        "screen" | "screenrecording" | "screen-recording" | "capture" => "Privacy_ScreenCapture",
        "microphone" | "mic" => "Privacy_Microphone",
        "speech" | "speechrecognition" | "speech-recognition" => "Privacy_SpeechRecognition",
        _ => {
            if permissions.get("accessibility").and_then(|v| v.as_bool()) != Some(true) {
                "Privacy_Accessibility"
            } else if permissions.get("screenRecording").and_then(|v| v.as_bool()) != Some(true) {
                "Privacy_ScreenCapture"
            } else if permissions.get("microphoneReady").and_then(|v| v.as_bool()) != Some(true) {
                "Privacy_Microphone"
            } else if permissions.get("speechReady").and_then(|v| v.as_bool()) != Some(true) {
                "Privacy_SpeechRecognition"
            } else {
                "Privacy_Accessibility"
            }
        }
    };
    match mac_pane {
        "Privacy_ScreenCapture" => {
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        }
        "Privacy_Microphone" => {
            "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
        }
        "Privacy_SpeechRecognition" => {
            "x-apple.systempreferences:com.apple.preference.security?Privacy_SpeechRecognition"
        }
        _ => "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    }
}

fn open_system_permissions_pane(state: &AppState, pane: &str) {
    let permissions = {
        let core = state.core.lock().unwrap();
        crate::native::permissions_snapshot(state, &core)
    };
    let target = permissions_target(pane, &permissions, &state.platform);
    #[cfg(target_os = "macos")]
    {
        if let Ok(mut child) = Command::new("/usr/bin/open").arg(target).spawn() {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
    #[cfg(target_os = "windows")]
    {
        let _ = crate::native::shell_open(target);
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let _ = target;
    }
}

fn open_permissions(app: AppHandle, state: Arc<AppState>, pane: &str) {
    let norm = pane.trim().to_lowercase();
    if state.platform == "darwin" && matches!(norm.as_str(), "microphone" | "mic" | "speech" | "speechrecognition" | "speech-recognition") {
        let current = {
            let core = state.core.lock().unwrap();
            if norm.starts_with("mic") {
                core.perms.microphone_status.clone()
            } else {
                core.perms.speech_status.clone()
            }
        };
        if matches!(current.as_str(), "notDetermined" | "unknown" | "") {
            let app_clone = app.clone();
            let state_clone = state.clone();
            let pane_owned = norm.clone();
            thread::spawn(move || {
                if let Some((mic, speech)) = crate::voice::request_voice_permissions(&state_clone) {
                    let denied = {
                        let mut core = state_clone.core.lock().unwrap();
                        core.perms.record_voice_status(Some(&mic), Some(&speech));
                        core.perms.save(&state_clone.home);
                        if pane_owned.starts_with("mic") {
                            mic == "denied" || mic == "restricted"
                        } else {
                            speech == "denied" || speech == "restricted"
                        }
                    };
                    windows::emit_snapshot(&app_clone, &state_clone);
                    if denied {
                        open_system_permissions_pane(&state_clone, &pane_owned);
                    }
                    return;
                }
                open_system_permissions_pane(&state_clone, &pane_owned);
            });
            return;
        }
    }
    if state.platform == "darwin"
        && matches!(norm.as_str(), "screen" | "screenrecording" | "screen-recording" | "capture")
    {
        // Calling CGRequestScreenCaptureAccess() ensures macOS registers the
        // current `com.machina.maki` signature in System Settings before opening it.
        let _ = crate::native::request_screen_recording_access();
        crate::native::invalidate_screen_recording_cache();
        refresh_permissions_async(app, state.clone(), false, false);
    }
    open_system_permissions_pane(&state, &norm);
}

pub fn refresh_permissions_async(
    app: AppHandle,
    state: Arc<AppState>,
    notify: bool,
    build_voice: bool,
) {
    thread::spawn(move || {
        crate::native::invalidate_screen_recording_cache();
        let (acc, scr) = crate::native::os_permissions();
        let voice_probe = crate::voice::probe_voice_permissions(&state, build_voice);
        let (changed, snap) = {
            let mut core = state.core.lock().unwrap();
            let mut changed = core.perms.record_os_probe(acc, scr);
            if let Some((ref mic, ref speech)) = voice_probe {
                if core.perms.record_voice_status(Some(mic), Some(speech)) {
                    changed = true;
                }
            }
            if changed {
                core.perms.save(&state.home);
            }
            (changed, crate::native::permissions_snapshot(&state, &core))
        };
        if notify {
            let mut missing = Vec::new();
            if snap.get("accessibility").and_then(|v| v.as_bool()) != Some(true) {
                missing.push("Accessibility");
            }
            if snap.get("screenRecording").and_then(|v| v.as_bool()) != Some(true) {
                missing.push("Screen Recording");
            }
            if snap.get("microphone").and_then(|v| v.as_str()) == Some("denied") {
                missing.push("Microphone");
            }
            if snap.get("speech").and_then(|v| v.as_str()) == Some("denied") {
                missing.push("Speech Recognition");
            }
            let notice = if missing.is_empty() {
                "Permissions verified and remembered.".to_string()
            } else {
                format!("Still needs: {}.", missing.join(", "))
            };
            windows::set_notice(&app, &state, &notice, 4500);
        }
        if notify || changed {
            windows::emit_snapshot(&app, &state);
        }
    });
}

fn recheck_permissions(app: AppHandle, state: Arc<AppState>) {
    refresh_permissions_async(app, state, true, true);
}

fn relaunch_app(app: &AppHandle, state: &Arc<AppState>) {
    crate::native::stop_input_helper();
    crate::voice::shutdown(state);
    #[cfg(target_os = "macos")]
    {
        if let Ok(exe) = std::env::current_exe() {
            // Walk up from Maki.app/Contents/MacOS/maki -> Maki.app
            let bundle = exe
                .ancestors()
                .find(|p| p.extension().and_then(|e| e.to_str()) == Some("app"))
                .map(|p| p.to_path_buf());
            if let Some(app_bundle) = bundle {
                let _ = Command::new("/usr/bin/open")
                    .args(["-n", "-g", app_bundle.to_string_lossy().as_ref()])
                    .spawn();
                app.exit(0);
                return;
            }
        }
    }
    #[cfg(target_os = "windows")]
    {
        if let Ok(exe) = std::env::current_exe() {
            let _ = Command::new(exe).spawn();
            app.exit(0);
            return;
        }
    }
    windows::set_notice(app, state, "Quit and reopen Maki to apply macOS Screen Recording.", 5000);
}

fn set_autonomy_mode(app: AppHandle, state: Arc<AppState>, raw_mode: &str) {
    let Some(mode) = crate::state::normalize_autonomy_mode(raw_mode) else {
        windows::set_notice(&app, &state, "Access mode must be Ask, Auto-safe, or Full.", 4000);
        return;
    };
    {
        let mut core = state.core.lock().unwrap();
        core.settings.autonomy_mode = Some(mode.clone());
        core.settings.save(&state.home);
        if let Some(status) = core.status.as_mut() {
            if let Some(profile) = status.get_mut("profile").and_then(|v| v.as_object_mut()) {
                profile.insert("autonomyMode".into(), json!(mode));
            }
        }
    }
    windows::emit_snapshot(&app, &state);
    let label = match mode.as_str() {
        "full" => "Full",
        "auto-safe" => "Auto-safe",
        _ => "Ask",
    };
    thread::spawn(move || {
        match state.gateway.call("resident.profile.set", json!({"autonomyMode": mode})) {
            Ok(_) => {
                windows::set_notice(
                    &app,
                    &state,
                    &format!("Access set to {label} — remembered across restarts."),
                    3500,
                );
            }
            Err(error) => {
                windows::set_notice(&app, &state, &truncate(&error.message, 120), 6000);
            }
        }
        crate::poller::nudge();
        windows::emit_snapshot(&app, &state);
    });
}

fn string_list_field(payload: &Value, key: &str) -> Vec<String> {
    payload
        .get(key)
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(str::trim).filter(|s| !s.is_empty()).map(str::to_string))
                .collect()
        })
        .unwrap_or_default()
}

/// Build the RPC method and parameter payload for sidebar thread/folder mutations.
fn thread_mutation_request(action: &str, payload: &Value) -> Option<(&'static str, Value)> {
    let string_field = |key: &str| {
        payload
            .get(key)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    match action {
        "thread-delete" => {
            let ids = string_list_field(payload, "threadIds");
            if !ids.is_empty() {
                Some(("resident.threads.delete", json!({"threadIds": ids})))
            } else {
                let id = string_field("threadId");
                (!id.is_empty()).then(|| ("resident.threads.delete", json!({"threadId": id})))
            }
        }
        "thread-move" => {
            let folder = payload
                .get("folderId")
                .and_then(|v| v.as_str())
                .filter(|value| !value.is_empty())
                .map(|value| value.to_string());
            let ids = string_list_field(payload, "threadIds");
            if !ids.is_empty() {
                Some((
                    "resident.threads.move",
                    json!({"threadIds": ids, "folderId": folder}),
                ))
            } else {
                let id = string_field("threadId");
                (!id.is_empty()).then(|| {
                    (
                        "resident.threads.move",
                        json!({"threadId": id, "folderId": folder}),
                    )
                })
            }
        }
        "folder-create" => {
            let name = string_field("name").trim().to_string();
            if name.is_empty() {
                return None;
            }
            let mut params = json!({"name": name});
            let ids = string_list_field(payload, "threadIds");
            if !ids.is_empty() {
                params["threadIds"] = json!(ids);
            } else {
                let thread_id = string_field("threadId");
                if !thread_id.is_empty() {
                    params["threadId"] = json!(thread_id);
                }
            }
            Some(("resident.folders.create", params))
        }
        "folder-reorder" => {
            let ids = string_list_field(payload, "folderIds");
            (!ids.is_empty()).then(|| ("resident.folders.reorder", json!({"folderIds": ids})))
        }
        "folder-rename" => {
            let id = string_field("folderId");
            let name = string_field("name").trim().to_string();
            (!id.is_empty() && !name.is_empty()).then(|| {
                (
                    "resident.folders.rename",
                    json!({"folderId": id, "name": name}),
                )
            })
        }
        "folder-delete" => {
            let id = string_field("folderId");
            (!id.is_empty()).then(|| ("resident.folders.delete", json!({"folderId": id})))
        }
        _ => None,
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
        "thread-delete"
        | "thread-move"
        | "folder-create"
        | "folder-reorder"
        | "folder-rename"
        | "folder-delete" => {
            if let Some((method, params)) = thread_mutation_request(kind, payload) {
                crate::threads::mutate(app, state, method, params);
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
        "mcp-connect" => {
            let id = string_field("id");
            if !id.is_empty() {
                connect_mcp_server(app.clone(), state.clone(), id);
            }
        }
        "mcp-oauth" => {
            let id = string_field("id");
            if !id.is_empty() {
                oauth_mcp_server(app.clone(), state.clone(), id);
            }
        }
        "mcp-add-url" => {
            let endpoint = string_field("endpoint");
            if !endpoint.trim().is_empty() {
                add_mcp_url(app.clone(), state.clone(), endpoint, string_field("name"));
            }
        }
        "mcp-add-catalog" => {
            let id = string_field("id");
            if !id.is_empty() {
                add_catalog_mcp(app.clone(), state.clone(), id);
            }
        }
        "models-fetch" => fetch_models(
            app.clone(),
            state.clone(),
            string_field("provider"),
            bool_field("refresh"),
        ),
        "model-set" => set_model(
            app.clone(),
            state.clone(),
            string_field("provider"),
            string_field("model"),
            bool_field("inherit"),
            bool_field("saveDefault"),
        ),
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
        "open-permissions" => open_permissions(app.clone(), state.clone(), &string_field("pane")),
        "recheck-permissions" => recheck_permissions(app.clone(), state.clone()),
        "relaunch-app" => relaunch_app(app, state),
        "autonomy-mode" => set_autonomy_mode(app.clone(), state.clone(), &string_field("mode")),
        "grant-revoke" => {
            let id = string_field("id");
            if !id.is_empty() {
                rpc_async(
                    app.clone(),
                    state.clone(),
                    "resident.grant.revoke",
                    json!({"grantId": id}),
                    false,
                    true,
                );
            }
        }
        "approval-resolve" => {
            let request_id = string_field("requestId");
            let session_id = string_field("sessionId");
            let verdict = string_field("verdict");
            if !request_id.is_empty()
                && !session_id.is_empty()
                && matches!(verdict.as_str(), "approved" | "denied")
            {
                rpc_async(
                    app.clone(),
                    state.clone(),
                    "resident.approval.resolve",
                    json!({
                        "requestId": request_id,
                        "sessionId": session_id,
                        "verdict": verdict,
                    }),
                    false,
                    true,
                );
            }
        }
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn permissions_target_routes_explicit_panes_on_macos_and_windows() {
        let granted = json!({
            "accessibility": true,
            "screenRecording": true,
            "microphoneReady": true,
            "speechReady": true
        });
        assert!(permissions_target("accessibility", &granted, "darwin").ends_with("Privacy_Accessibility"));
        assert!(permissions_target("screen", &granted, "darwin").ends_with("Privacy_ScreenCapture"));
        assert!(permissions_target("microphone", &granted, "darwin").ends_with("Privacy_Microphone"));
        assert!(permissions_target("speech", &granted, "darwin").ends_with("Privacy_SpeechRecognition"));

        assert_eq!(permissions_target("microphone", &granted, "win32"), "ms-settings:privacy-microphone");
        assert_eq!(permissions_target("speech", &granted, "win32"), "ms-settings:privacy-speech");
        assert_eq!(permissions_target("", &granted, "win32"), "ms-settings:privacy");
    }

    #[test]
    fn permissions_target_auto_picks_first_missing_permission_on_macos() {
        let need_acc = json!({"accessibility": false, "screenRecording": false, "microphoneReady": false, "speechReady": false});
        assert!(permissions_target("", &need_acc, "darwin").ends_with("Privacy_Accessibility"));

        let need_screen = json!({"accessibility": true, "screenRecording": false, "microphoneReady": false, "speechReady": false});
        assert!(permissions_target("", &need_screen, "darwin").ends_with("Privacy_ScreenCapture"));

        let need_mic = json!({"accessibility": true, "screenRecording": true, "microphoneReady": false, "speechReady": false});
        assert!(permissions_target("", &need_mic, "darwin").ends_with("Privacy_Microphone"));

        let need_speech = json!({"accessibility": true, "screenRecording": true, "microphoneReady": true, "speechReady": false});
        assert!(permissions_target("", &need_speech, "darwin").ends_with("Privacy_SpeechRecognition"));
    }

    #[test]
    fn thread_mutation_request_supports_single_and_batch_folder_actions() {
        assert_eq!(
            thread_mutation_request(
                "thread-move",
                &json!({"threadIds": ["t1", "t2"], "folderId": "f1"})
            ),
            Some((
                "resident.threads.move",
                json!({"threadIds": ["t1", "t2"], "folderId": "f1"})
            ))
        );
        assert_eq!(
            thread_mutation_request(
                "thread-move",
                &json!({"threadId": "t1", "folderId": ""})
            ),
            Some((
                "resident.threads.move",
                json!({"threadId": "t1", "folderId": null})
            ))
        );
        assert_eq!(
            thread_mutation_request("thread-delete", &json!({"threadIds": ["t1", "t2"]})),
            Some(("resident.threads.delete", json!({"threadIds": ["t1", "t2"]})))
        );
        assert_eq!(
            thread_mutation_request(
                "folder-create",
                &json!({"name": "  Travel  ", "threadIds": ["t1", "t2"]})
            ),
            Some((
                "resident.folders.create",
                json!({"name": "Travel", "threadIds": ["t1", "t2"]})
            ))
        );
        assert_eq!(
            thread_mutation_request("folder-reorder", &json!({"folderIds": ["f3", "f1", "f2"]})),
            Some((
                "resident.folders.reorder",
                json!({"folderIds": ["f3", "f1", "f2"]})
            ))
        );
        assert_eq!(thread_mutation_request("folder-create", &json!({"name": "   "})), None);
        assert_eq!(thread_mutation_request("folder-reorder", &json!({"folderIds": []})), None);
    }
}
