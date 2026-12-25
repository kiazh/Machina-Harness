use crate::gateway::GatewayError;
use crate::state::{now_ms, AppState, LastReply, LocalTurn};
use crate::windows::{collapse_panel, emit_snapshot, send_overlay_command};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::AppHandle;

static REQUEST_COUNTER: AtomicU64 = AtomicU64::new(1);

fn splitmix64(mut value: u64) -> u64 {
    value = value.wrapping_add(0x9e3779b97f4a7c15);
    value = (value ^ (value >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    value = (value ^ (value >> 27)).wrapping_mul(0x94d049bb133111eb);
    value ^ (value >> 31)
}

fn request_id() -> String {
    let mut bytes = [0u8; 16];
    let mut filled = false;
    #[cfg(unix)]
    {
        use std::io::Read;
        if let Ok(mut file) = std::fs::File::open("/dev/urandom") {
            if file.read_exact(&mut bytes).is_ok() {
                filled = true;
            }
        }
    }
    if !filled {
        let counter = REQUEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0);
        let mut seed = nanos ^ (std::process::id() as u64).rotate_left(32) ^ counter.wrapping_mul(0x9e3779b97f4a7c15);
        for chunk in bytes.chunks_mut(8) {
            seed = splitmix64(seed);
            let word = seed.to_le_bytes();
            chunk.copy_from_slice(&word[..chunk.len()]);
        }
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    format!(
        "{:02x}{:02x}{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
        bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]
    )
}

fn friendly_error(error: &GatewayError) -> &'static str {
    if error.is_busy() {
        "Give me a second. I’m in the middle of something."
    } else if error.kind == "network" || error.kind == "auth" {
        "Can’t reach the brain from here. Try again."
    } else {
        "That didn’t work. I have notes."
    }
}

fn entry_id(entry: &Value) -> Option<String> {
    entry.get("id").and_then(|v| v.as_str()).map(|s| s.to_string())
}

fn entry_content(entry: &Value) -> String {
    entry.get("content").and_then(|v| v.as_str()).unwrap_or("").trim().to_string()
}

fn entry_role(entry: &Value) -> &str {
    entry.get("role").and_then(|v| v.as_str()).unwrap_or("")
}

fn mentions_screen(text: &str) -> bool {
    let lower = text.to_lowercase();
    lower.contains("screen")
        || lower.contains("what do you see")
        || lower.contains("what can you see")
        || lower.contains("what's on")
        || lower.contains("what is on")
        || lower.contains("look at")
        || lower.contains("read the window")
        || lower.contains("read this")
}

fn entry_failed(entry: &Value) -> bool {
    entry.get("failed").and_then(|v| v.as_bool()).unwrap_or(false)
}

fn find_reply_entry(
    entries: &[Value],
    turn_id: &str,
    accepted_at: Option<&str>,
    known_assistant_ids: &std::collections::HashSet<String>,
) -> Option<Value> {
    let assistant_nonempty = |entry: &&Value| {
        entry_role(entry) == "assistant" && !entry_content(entry).is_empty()
    };
    // 1. Matching turn id.
    if let Some(found) = entries.iter().find(|entry| {
        assistant_nonempty(entry)
            && entry
                .get("turnId")
                .or_else(|| entry.get("turn_id"))
                .and_then(|v| v.as_str())
                .map(|id| id == turn_id)
                .unwrap_or(false)
    }) {
        return Some(found.clone());
    }
    // 2. Created at or after the accepted time.
    if let Some(accepted) = accepted_at {
        if let Some(found) = entries.iter().find(|entry| {
            assistant_nonempty(entry)
                && entry
                    .get("createdAt")
                    .or_else(|| entry.get("created_at"))
                    .and_then(|v| v.as_str())
                    .map(|created| created >= accepted)
                    .unwrap_or(false)
        }) {
            return Some(found.clone());
        }
    }
    // 3. Any assistant entry whose id was not present before the prompt.
    if let Some(found) = entries.iter().find(|entry| {
        assistant_nonempty(entry)
            && entry_id(entry)
                .map(|id| !known_assistant_ids.contains(&id))
                .unwrap_or(false)
    }) {
        return Some(found.clone());
    }
    // Only when no prior assistant history existed at all may we take the newest.
    if known_assistant_ids.is_empty() {
        return entries.iter().find(assistant_nonempty).cloned();
    }
    None
}

fn schedule_settle(app: AppHandle, state: Arc<AppState>, delay_ms: u64) {
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(delay_ms));
        let should = {
            let core = state.core.lock().unwrap();
            core.presence_view == "bar"
                && (core.shell == "panel" || core.shell == "glance")
                && core.local_turn.is_none()
                && core.prompt_queue.is_empty()
        };
        if should {
            collapse_panel(&app, &state);
        }
    });
}

pub fn start_turn(app: &AppHandle, state: &Arc<AppState>, text: String) {
    let started_ms = now_ms();
    {
        let mut core = state.core.lock().unwrap();
        if core.local_turn.is_some() {
            if core.prompt_queue.len() < 6 {
                core.prompt_queue.push_back(text);
            }
            return;
        }
        core.local_turn = Some(LocalTurn { text: text.clone(), turn_id: None, cancelled: false });
        core.mark_hot(started_ms, 25_000);
        core.notice = None;
    }
    emit_snapshot(app, state);
    crate::poller::nudge();
    crate::placement::prefetch(state);
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || run_turn(app, state, text, started_ms));
}

fn finish_turn_failure(app: &AppHandle, state: &Arc<AppState>, message: Option<&str>, busy_retry_text: Option<String>) {
    let now = now_ms();
    if let Some(text) = busy_retry_text {
        let mut core = state.core.lock().unwrap();
        core.local_turn = None;
        core.prompt_queue.push_front(text);
        drop(core);
        emit_snapshot(app, state);
        return;
    }
    {
        let mut core = state.core.lock().unwrap();
        core.local_turn = None;
        core.mark_hot(now, 25_000);
        if let Some(message) = message {
            core.last_reply = Some(LastReply { text: message.to_string(), at: now, failed: true });
        }
    }
    if let Some(message) = message {
        let command = crate::placement::response_command(app, state, message, true);
        send_overlay_command(app, state, command, true);
    }
    emit_snapshot(app, state);
    schedule_settle(app.clone(), state.clone(), 460);
}

fn run_turn(app: AppHandle, state: Arc<AppState>, text: String, started_ms: u64) {
    let session_id = {
        let core = state.core.lock().unwrap();
        core.session_id()
    };
    let Some(session_id) = session_id else {
        finish_turn_failure(&app, &state, Some("Can’t reach the brain from here. Try again."), None);
        return;
    };
    let before = state
        .gateway
        .call("session.history", json!({"sessionId": session_id, "limit": 40}))
        .unwrap_or(Value::Null);
    let known_assistant_ids: std::collections::HashSet<String> = before
        .get("entries")
        .and_then(|v| v.as_array())
        .map(|entries| {
            entries
                .iter()
                .filter(|entry| entry_role(entry) == "assistant")
                .filter_map(entry_id)
                .collect()
        })
        .unwrap_or_default();
    let image = if mentions_screen(&text) {
        crate::native::capture_screen_image(&state)
    } else {
        None
    };
    let mut params = json!({"sessionId": session_id, "text": text, "clientRequestId": request_id()});
    if let Some(image) = image {
        params["images"] = json!([image]);
    }
    let receipt = match state.gateway.call("resident.prompt", params) {
        Ok(receipt) => receipt,
        Err(error) => {
            if error.is_busy() {
                finish_turn_failure(&app, &state, None, Some(text));
            } else {
                crate::native::log(&state, &format!("turn prompt failed: {}", error.message));
                finish_turn_failure(&app, &state, Some(friendly_error(&error)), None);
            }
            return;
        }
    };
    let turn_id = receipt
        .get("turnId")
        .or_else(|| receipt.get("turn_id"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    if turn_id.is_empty() {
        finish_turn_failure(&app, &state, Some("That didn’t work. I have notes."), None);
        return;
    }
    let accepted_at = receipt
        .get("acceptedAt")
        .or_else(|| receipt.get("accepted_at"))
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    {
        let mut core = state.core.lock().unwrap();
        if let Some(turn) = core.local_turn.as_mut() {
            turn.turn_id = Some(turn_id.clone());
        }
    }
    let lookup_by_turn = {
        let core = state.core.lock().unwrap();
        core.status
            .as_ref()
            .and_then(|status| status.get("replyByTurn").and_then(|v| v.as_bool()))
            .unwrap_or(true)
    };
    let mut reply_entry: Option<Value> = None;
    for attempt in 0..1400 {
        thread::sleep(Duration::from_millis(if attempt == 0 { 70 } else { 110 }));
        {
            let core = state.core.lock().unwrap();
            let cancelled = core.local_turn.as_ref().map(|t| t.cancelled).unwrap_or(true);
            if cancelled {
                return;
            }
        }
        let mut query_history = !lookup_by_turn;
        if lookup_by_turn {
            match state.gateway.call("resident.reply", json!({"sessionId": session_id, "turnId": turn_id})) {
                Ok(reply) => {
                    let reply_state = reply.get("state").and_then(|v| v.as_str()).unwrap_or("");
                    if reply_state == "finished" {
                        if let Some(entry) = reply.get("entry").filter(|v| v.is_object()) {
                            reply_entry = Some(entry.clone());
                            break;
                        }
                        query_history = true;
                    } else if reply_state != "running" {
                        query_history = true;
                    }
                }
                Err(error) => {
                    if error.kind == "network" || error.kind == "auth" {
                        continue;
                    }
                    query_history = true;
                }
            }
        }
        if !query_history || attempt % 3 != 0 {
            continue;
        }
        if let Ok(history) = state.gateway.call("session.history", json!({"sessionId": session_id, "limit": 40})) {
            if let Some(entries) = history.get("entries").and_then(|v| v.as_array()) {
                if let Some(found) = find_reply_entry(entries, &turn_id, accepted_at.as_deref(), &known_assistant_ids) {
                    reply_entry = Some(found);
                    break;
                }
            }
        }
    }
    let Some(entry) = reply_entry else {
        finish_turn_failure(&app, &state, Some("This is taking longer than expected. Check the log before asking again."), None);
        return;
    };
    let content = entry_content(&entry);
    let failed = entry_failed(&entry);
    let reply_id = entry_id(&entry);
    let now = now_ms();
    let (sketch_happened, cancelled) = {
        let mut core = state.core.lock().unwrap();
        let cancelled = core.local_turn.as_ref().map(|t| t.cancelled).unwrap_or(true);
        let sketch = core.last_sketch_at >= started_ms;
        if let Some(id) = &reply_id {
            core.seen_followups.insert(id.clone());
        }
        (sketch, cancelled)
    };
    if cancelled {
        return;
    }
    {
        let mut core = state.core.lock().unwrap();
        if core.local_turn.is_none() {
            return;
        }
        core.local_turn = None;
        core.mark_hot(now, 25_000);
        core.last_reply = Some(LastReply { text: content.clone(), at: now, failed });
    }
    if !sketch_happened {
        let command = crate::placement::response_command(&app, &state, &content, failed);
        send_overlay_command(&app, &state, command, true);
    }
    {
        let should_notify = {
            let core = state.core.lock().unwrap();
            core.shell != "panel" && core.settings.notifications && !content.is_empty() && !failed
        };
        if should_notify {
            crate::native::notify(&app, "Maki", &content);
        }
    }
    emit_snapshot(&app, &state);
    crate::poller::nudge();
    crate::poller::nudge_knowledge();
    schedule_settle(app.clone(), state.clone(), 260);
}

pub fn stop_current(app: &AppHandle, state: &Arc<AppState>) {
    let (turn_id, session_id) = {
        let mut core = state.core.lock().unwrap();
        let turn_id = core.local_turn.as_mut().and_then(|turn| {
            turn.cancelled = true;
            turn.turn_id.clone()
        });
        core.local_turn = None;
        core.prompt_queue.clear();
        core.hot_until = 0;
        (turn_id, core.session_id())
    };
    if let Some(session_id) = session_id {
        let gateway = state.gateway.clone();
        let turn_id_clone = turn_id.clone();
        thread::spawn(move || {
            if let Some(turn_id) = turn_id_clone {
                let _ = gateway.call("resident.prompt.cancel", json!({"sessionId": session_id, "turnId": turn_id}));
            } else {
                let _ = gateway.call("resident.prompt.cancel", json!({"sessionId": session_id}));
            }
        });
    }
    crate::desktop::cancel(app, state);
    emit_snapshot(app, state);
    schedule_settle(app.clone(), state.clone(), 450);
}

pub fn submit_prompt(app: &AppHandle, state: &Arc<AppState>, raw: String) {
    let text = raw.trim().to_string();
    if text.is_empty() {
        return;
    }
    if !text.starts_with('/') && crate::instant::try_run(app, state, &text) {
        return;
    }
    let now = now_ms();
    let mut clear_ink = false;
    let mut stop_now = false;
    let mut queued_after_busy = false;
    {
        let mut core = state.core.lock().unwrap();
        let local_busy = core.local_turn.is_some();
        let any_busy = local_busy || core.desktop.delivering || core.turn_running();
        let lower = text.to_lowercase();
        let is_stop = lower.len() <= 80
            && ["no", "nope", "stop", "wait", "hold on", "don't", "do not", "cancel", "enough", "quit", "abort", "leave it", "stop it"]
                .iter()
                .any(|prefix| lower == *prefix || lower.starts_with(&format!("{prefix} ")) || lower.starts_with(&format!("{prefix},")) || lower.starts_with(&format!("{prefix}.")));
        if text == "/clear" || text == "/clear-ink" {
            clear_ink = true;
            core.last_reply = None;
        } else if text == "/stop" {
            stop_now = true;
        } else if is_stop && any_busy {
            stop_now = true;
        } else if local_busy {
            if core.prompt_queue.len() < 6 {
                core.prompt_queue.push_back(text.clone());
                core.notice = Some((format!("q{}", now), "Queued. He’ll hear it when this is done.".into(), now));
            }
            queued_after_busy = true;
        } else if core.turn_running() {
            if core.prompt_queue.len() < 6 {
                core.prompt_queue.push_front(text.clone());
            }
            queued_after_busy = true;
            crate::poller::nudge();
        }
    }
    if clear_ink {
        send_overlay_command(app, state, json!({"type": "clear"}), false);
        emit_snapshot(app, state);
        return;
    }
    if stop_now {
        stop_current(app, state);
        return;
    }
    if queued_after_busy {
        emit_snapshot(app, state);
        return;
    }
    start_turn(app, state, text);
}

pub fn process_queue(app: &AppHandle, state: &Arc<AppState>) {
    let next = {
        let mut core = state.core.lock().unwrap();
        if core.local_turn.is_some() || core.turn_running() {
            return;
        }
        core.prompt_queue.pop_front()
    };
    if let Some(next) = next {
        start_turn(app, state, next);
    }
}

pub fn poll_followups(app: &AppHandle, state: &Arc<AppState>, now: u64) {
    {
        let mut core = state.core.lock().unwrap();
        if core.local_turn.is_some() {
            return;
        }
        if now.saturating_sub(core.last_followup_check) < 1600 {
            return;
        }
        core.last_followup_check = now;
    }
    let session_id = {
        let core = state.core.lock().unwrap();
        core.session_id()
    };
    let Some(session_id) = session_id else { return };
    {
        let mut core = state.core.lock().unwrap();
        if core.followup_session.as_deref() != Some(session_id.as_str()) {
            core.followup_session = Some(session_id.clone());
            core.followups_seeded = false;
            core.seen_followups.clear();
        }
    }
    let Ok(history) = state.gateway.call("session.history", json!({"sessionId": session_id, "limit": 14})) else { return };
    let Some(entries) = history.get("entries").and_then(|v| v.as_array()) else { return };
    let mut fresh: Vec<Value> = Vec::new();
    {
        let mut core = state.core.lock().unwrap();
        if !core.followups_seeded {
            core.followups_seeded = true;
            for entry in entries {
                if let Some(id) = entry_id(entry) {
                    core.seen_followups.insert(id);
                }
            }
            return;
        }
        for entry in entries {
            let Some(id) = entry_id(entry) else { continue };
            if core.seen_followups.contains(&id) {
                continue;
            }
            if entry_role(entry) == "assistant" && !entry_content(entry).is_empty() && !entry_failed(entry) {
                core.seen_followups.insert(id);
                fresh.push(entry.clone());
            }
        }
        if core.seen_followups.len() > 300 {
            core.seen_followups.clear();
            for entry in entries {
                if let Some(id) = entry_id(entry) {
                    core.seen_followups.insert(id);
                }
            }
        }
    }
    if fresh.is_empty() {
        return;
    }
    fresh.sort_by(|a, b| {
        let ka = a.get("createdAt").or_else(|| a.get("created_at")).and_then(|v| v.as_str()).unwrap_or("");
        let kb = b.get("createdAt").or_else(|| b.get("created_at")).and_then(|v| v.as_str()).unwrap_or("");
        ka.cmp(kb)
    });
    for entry in fresh {
        let content = entry_content(&entry);
        let failed = entry_failed(&entry);
        let suppress_draw = {
            let mut core = state.core.lock().unwrap();
            core.last_reply = Some(LastReply { text: content.clone(), at: now_ms(), failed });
            now_ms().saturating_sub(core.last_sketch_at) < 120_000
        };
        if !suppress_draw {
            let command = crate::placement::response_command(app, state, &content, failed);
            send_overlay_command(app, state, command, true);
        }
        {
            let should_notify = {
                let core = state.core.lock().unwrap();
                core.shell != "panel" && core.settings.notifications && !content.is_empty() && !failed
            };
            if should_notify {
                crate::native::notify(app, "Maki", &content);
            }
        }
        emit_snapshot(app, state);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn client_request_ids_are_uuid_v4() {
        let first = request_id();
        let second = request_id();
        assert_ne!(first, second);
        for id in [first, second] {
            let bytes = id.as_bytes();
            assert_eq!(bytes.len(), 36);
            for (index, byte) in bytes.iter().enumerate() {
                match index {
                    8 | 13 | 18 | 23 => assert_eq!(*byte, b'-'),
                    _ => assert!(byte.is_ascii_hexdigit()),
                }
            }
            assert_eq!(bytes[14], b'4');
            assert!(matches!(bytes[19], b'8' | b'9' | b'a' | b'b'));
        }
    }

    #[test]
    fn reply_lookup_never_returns_a_known_stale_assistant_entry() {
        use std::collections::HashSet;
        let mut known = HashSet::new();
        known.insert("old-1".to_string());
        known.insert("old-2".to_string());
        let entries = vec![
            json!({"id": "user-new", "role": "user", "content": "Reply with exactly: pong"}),
            json!({"id": "old-1", "role": "assistant", "content": "stale reply", "turnId": "t-old"}),
            json!({"id": "old-2", "role": "assistant", "content": "older reply", "turnId": "t-older"}),
        ];
        assert!(find_reply_entry(&entries, "t-new", Some("2026-12-25T00:00:00Z"), &known).is_none());
    }

    #[test]
    fn reply_lookup_prefers_turn_id_then_new_assistant_id() {
        use std::collections::HashSet;
        let mut known = HashSet::new();
        known.insert("old-1".to_string());
        let entries = vec![
            json!({"id": "new-1", "role": "assistant", "content": "pong", "turnId": "t-new"}),
            json!({"id": "old-1", "role": "assistant", "content": "stale", "turnId": "t-old"}),
        ];
        let with_turn = find_reply_entry(&entries, "t-new", Some("2026-12-25T00:00:00Z"), &known).unwrap();
        assert_eq!(with_turn["content"], "pong");
        let without_turn_id = find_reply_entry(&entries, "other", Some("2026-12-25T00:00:00Z"), &known).unwrap();
        assert_eq!(without_turn_id["content"], "pong");
        let no_accepted = find_reply_entry(&entries, "other", None, &known).unwrap();
        assert_eq!(no_accepted["content"], "pong");
    }
}
