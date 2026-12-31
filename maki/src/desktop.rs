use crate::state::{now_ms, AppState};
use crate::windows::{self, emit_snapshot, send_overlay_command};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::AppHandle;

static NEXT_PENDING_POLL_MS: AtomicU64 = AtomicU64::new(0);

fn sleep(ms: u64) {
    thread::sleep(Duration::from_millis(ms));
}

fn step_label(step: &Value) -> String {
    match step.get("action").and_then(|v| v.as_str()).unwrap_or("") {
        "open" => "opening the app".into(),
        "navigate" => "opening the link".into(),
        "key" => format!(
            "pressing {}",
            step.get("key").and_then(|v| v.as_str()).filter(|v| !v.is_empty()).unwrap_or("a key")
        ),
        "type" => "typing".into(),
        "click" => "clicking".into(),
        "move" => "moving the pointer".into(),
        "scroll" => "scrolling".into(),
        "read" => "reading the window".into(),
        other => {
            if other.is_empty() {
                "acting".into()
            } else {
                other.to_string()
            }
        }
    }
}

fn normalize_outcome(value: Option<&str>, fallback: &str) -> String {
    match value.unwrap_or("").trim() {
        "ok" | "pressed" | "changed" | "permission" | "screen-permission" | "unavailable" | "unknown" => {
            value.unwrap_or(fallback).trim().to_string()
        }
        _ => fallback.to_string(),
    }
}

fn finish_action(state: &AppState, action_id: &str, token: &str, outcome: &str, steps_done: Option<u32>, observation: Option<&str>) {
    let mut params = json!({"id": action_id, "token": token, "outcome": outcome});
    if let Some(steps) = steps_done {
        params["stepsDone"] = json!(steps);
    }
    if let Some(observation) = observation {
        let limited: String = observation.chars().take(3000).collect();
        if !limited.is_empty() {
            params["observation"] = json!(limited);
        }
    }
    match state.gateway.call("resident.desktop.finish", params) {
        Ok(receipt) => {
            if receipt.get("accepted").and_then(|v| v.as_bool()) != Some(true) {
                crate::native::log(state, "desktop receipt was not accepted");
            }
        }
        Err(error) => crate::native::log(state, &format!("desktop finish failed: {}", error.message)),
    }
}

fn local_cursor(app: &AppHandle, global_x: f64, global_y: f64) -> (f64, f64) {
    let (mx, my, _, _) = windows::monitor_logical(app);
    (global_x - mx, global_y - my)
}

fn deliver_sequence(app: &AppHandle, state: &Arc<AppState>, action: &Value, token: &str, steps: &[Value]) -> (String, u32, Option<String>) {
    let mut steps_done: u32 = 0;
    let mut observation: Option<String> = None;
    let mut outcome = "pressed".to_string();
    let action_id = action.get("id").and_then(|v| v.as_str()).unwrap_or("");
    let bundle = action.get("bundle").cloned();
    for (index, step) in steps.iter().enumerate() {
        if state.core.lock().unwrap().desktop_cancelling {
            outcome = "changed".into();
            break;
        }
        let check = state.gateway.call("resident.desktop.active", json!({"id": action_id, "token": token}));
        let active = check
            .ok()
            .and_then(|v| v.get("active").and_then(|x| x.as_bool()))
            .unwrap_or(false);
        if !active {
            outcome = "changed".into();
            break;
        }
        let label = step_label(step);
        {
            let mut core = state.core.lock().unwrap();
            core.desktop.step = (index + 1) as u32;
            core.desktop.label = label;
        }
        emit_snapshot(app, state);

        let action_name = step.get("action").and_then(|v| v.as_str()).unwrap_or("");
        let mut request = step.clone();
        if let Some(object) = request.as_object_mut() {
            if let Some(bundle) = &bundle {
                object.insert("bundle".into(), bundle.clone());
            }
        }
        let timeout_ms = match action_name {
            "type" => {
                let chars = step.get("text").and_then(|v| v.as_str()).map(|t| t.chars().count()).unwrap_or(0);
                ((chars as u64).saturating_mul(25).saturating_add(15_000)).clamp(20_000, 180_000)
            }
            "read" => 15_000,
            _ => 15_000,
        };
        let result = crate::native::run_input(state, request, timeout_ms);
        let step_outcome = normalize_outcome(result.get("outcome").and_then(|v| v.as_str()), "unknown");
        if step_outcome == "ok" || step_outcome == "pressed" {
            steps_done += 1;
            if action_name == "click" {
                if let (Some(x), Some(y)) = (
                    step.get("x").and_then(|v| v.as_f64()),
                    step.get("y").and_then(|v| v.as_f64()),
                ) {
                    let (lx, ly) = local_cursor(app, x, y);
                    send_overlay_command(
                        app,
                        state,
                        json!({"type": "cursor:click", "x": lx, "y": ly}),
                        false,
                    );
                }
            }
            if action_name == "read" {
                if let Some(text) = result.get("observation").and_then(|v| v.as_str()) {
                    observation = Some(text.to_string());
                }
            }
            if index + 1 < steps.len() {
                sleep(55);
            }
        } else {
            outcome = if step_outcome == "unknown" { "unknown".into() } else { step_outcome };
            break;
        }
    }
    (outcome, steps_done, observation)
}

fn deliver_single(state: &AppState, action: &Value, _token: &str) -> String {
    let request = json!({
        "action": "press_control",
        "bundle": action.get("bundle").cloned().unwrap_or(Value::Null),
        "label": action.get("label").cloned().unwrap_or(Value::Null),
    });
    let result = crate::native::run_input(state, request, 30000);
    let outcome = normalize_outcome(result.get("outcome").and_then(|v| v.as_str()), "unavailable");
    if outcome == "ok" { "pressed".into() } else { outcome }
}

fn deliver(app: AppHandle, state: Arc<AppState>, action: Value) {
    let action_id = action.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let steps = action.get("steps").and_then(|v| v.as_array()).cloned();
    let total = steps.as_ref().map(|s| s.len() as u32).unwrap_or(0);
    let restore_cursor = crate::native::cursor_position();
    let cursor_token = {
        let mut core = state.core.lock().unwrap();
        core.desktop.delivering = true;
        core.desktop_cancelling = false;
        core.cursor_token = core.cursor_token.wrapping_add(1).max(1);
        core.cursor_active = true;
        let token = core.cursor_token;
        core.desktop.step = 0;
        core.desktop.total = total;
        core.desktop.label = steps
            .as_ref()
            .and_then(|s| s.first())
            .map(step_label)
            .or_else(|| action.get("label").and_then(|v| v.as_str()).map(|v| v.to_string()))
            .unwrap_or_else(|| "the desktop".into());
        core.mark_hot(now_ms(), 25_000);
        token
    };
    emit_snapshot(&app, &state);

    let claimed = state.gateway.call("resident.desktop.claim", json!({"id": action_id}));
    let token = claimed
        .ok()
        .and_then(|v| v.get("token").and_then(|t| t.as_str()).map(|t| t.to_string()))
        .unwrap_or_default();
    if !token.is_empty() {
        match &steps {
            Some(steps) => {
                let (outcome, steps_done, observation) = deliver_sequence(&app, &state, &action, &token, steps);
                finish_action(&state, &action_id, &token, &outcome, Some(steps_done), observation.as_deref());
            }
            None => {
                let outcome = deliver_single(&state, &action, &token);
                finish_action(&state, &action_id, &token, &outcome, None, None);
            }
        }
    }

    let owns_cursor = {
        let mut core = state.core.lock().unwrap();
        core.desktop.delivering = false;
        core.desktop_cancelling = false;
        core.desktop.step = 0;
        core.desktop.total = 0;
        core.desktop.label.clear();
        if core.cursor_token == cursor_token {
            core.cursor_active = false;
            true
        } else {
            false
        }
    };
    if owns_cursor {
        send_overlay_command(&app, &state, json!({"type": "cursor:hide"}), false);
        if let Some((x, y)) = restore_cursor {
            crate::native::warp_cursor(x, y);
        }
    }
    crate::threads::nudge();
    emit_snapshot(&app, &state);
}

pub fn cancel(app: &AppHandle, state: &Arc<AppState>) {
    {
        let mut core = state.core.lock().unwrap();
        if core.desktop.delivering {
            core.desktop_cancelling = true;
        }
    }
    send_overlay_command(app, state, json!({"type": "stop"}), false);
}

pub fn poll_pending(app: &AppHandle, state: &Arc<AppState>, now: u64) {
    let delivering = state.core.lock().unwrap().desktop.delivering;
    if delivering {
        return;
    }
    let next = NEXT_PENDING_POLL_MS.load(Ordering::Relaxed);
    if now < next {
        return;
    }
    NEXT_PENDING_POLL_MS.store(now + 140, Ordering::Relaxed);
    let Ok(pending) = state.gateway.call("resident.desktop.pending", json!({})) else { return };
    let Some(actions) = pending.get("actions").and_then(|v| v.as_array()) else { return };
    let Some(action) = actions.first().cloned() else { return };
    {
        let mut core = state.core.lock().unwrap();
        if core.desktop.delivering {
            return;
        }
        core.desktop.delivering = true;
    }
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        deliver(app, state, action);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels_desktop_steps_like_the_renderer_copy() {
        assert_eq!(step_label(&json!({"action": "open"})), "opening the app");
        assert_eq!(step_label(&json!({"action": "navigate"})), "opening the link");
        assert_eq!(step_label(&json!({"action": "key", "key": "enter"})), "pressing enter");
        assert_eq!(step_label(&json!({"action": "key"})), "pressing a key");
        assert_eq!(step_label(&json!({"action": "type"})), "typing");
        assert_eq!(step_label(&json!({"action": "click"})), "clicking");
        assert_eq!(step_label(&json!({"action": "move"})), "moving the pointer");
        assert_eq!(step_label(&json!({"action": "scroll"})), "scrolling");
        assert_eq!(step_label(&json!({"action": "read"})), "reading the window");
        assert_eq!(step_label(&json!({"action": "press"})), "press");
        assert_eq!(step_label(&json!({})), "acting");
    }

    #[test]
    fn normalizes_helper_outcomes() {
        assert_eq!(normalize_outcome(Some("ok"), "unknown"), "ok");
        assert_eq!(normalize_outcome(Some("pressed"), "unknown"), "pressed");
        assert_eq!(normalize_outcome(Some("changed"), "unknown"), "changed");
        assert_eq!(normalize_outcome(Some("permission"), "unknown"), "permission");
        assert_eq!(normalize_outcome(Some("screen-permission"), "unknown"), "screen-permission");
        assert_eq!(normalize_outcome(Some("unavailable"), "unknown"), "unavailable");
        assert_eq!(normalize_outcome(Some("bogus"), "unknown"), "unknown");
        assert_eq!(normalize_outcome(None, "unavailable"), "unavailable");
    }
}
