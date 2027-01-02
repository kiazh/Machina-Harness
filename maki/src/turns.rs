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
static TURN_GENERATION: AtomicU64 = AtomicU64::new(1);

fn next_turn_generation() -> u64 {
    TURN_GENERATION.fetch_add(1, Ordering::Relaxed)
}

fn turn_is_current(core: &crate::state::Core, generation: u64) -> bool {
    core.local_turn
        .as_ref()
        .map(|turn| turn.generation == generation && !turn.cancelled)
        .unwrap_or(false)
}

fn splitmix64(mut value: u64) -> u64 {
    value = value.wrapping_add(0x9e3779b97f4a7c15);
    value = (value ^ (value >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    value = (value ^ (value >> 27)).wrapping_mul(0x94d049bb133111eb);
    value ^ (value >> 31)
}

fn request_id() -> String {
    let mut bytes = [0u8; 16];
    #[allow(unused_mut)]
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
        "Hold up, mid-task."
    } else if error.kind == "network" || error.kind == "auth" {
        "Can’t reach the backend right now. Try again."
    } else {
        "That blew up — check the log."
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
    known_assistant_ids: Option<&std::collections::HashSet<String>>,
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
    // When the pre-prompt history fetch failed we do not know the old ids, so
    // these identity-based fallbacks are unsafe and skipped: a stale reply
    // must never be presented as the answer to this prompt.
    let known_assistant_ids = known_assistant_ids?;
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

fn should_settle(
    shell: &str,
    presence_view: &str,
    hover_inside: bool,
    local_busy: bool,
    queue_empty: bool,
    voice_active: bool,
) -> bool {
    if presence_view != "bar" || local_busy || !queue_empty || voice_active {
        return false;
    }
    match shell {
        "panel" => true,
        // A quick ask stays up while the pointer/typing focus is still on the
        // glance; it collapses on leave or after the reply once focus moves on.
        "glance" => !hover_inside,
        _ => false,
    }
}

fn schedule_settle(app: AppHandle, state: Arc<AppState>, delay_ms: u64) {
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(delay_ms));
        let should = {
            let core = state.core.lock().unwrap();
            should_settle(
                &core.shell,
                &core.presence_view,
                core.hover_inside,
                core.local_turn.is_some(),
                core.prompt_queue.is_empty(),
                core.voice.active,
            )
        };
        if should {
            collapse_panel(&app, &state);
        }
    });
}

pub fn start_turn(app: &AppHandle, state: &Arc<AppState>, text: String) {
    let started_ms = now_ms();
    let generation = {
        let mut core = state.core.lock().unwrap();
        if core.local_turn.is_some() {
            if core.prompt_queue.len() < 6 {
                core.prompt_queue.push_back(text);
            }
            return;
        }
        let thread_id = core.selected_thread_id.clone();
        let generation = next_turn_generation();
        core.local_turn = Some(LocalTurn {
            text: text.clone(),
            turn_id: None,
            cancelled: false,
            thread_id,
            generation,
        });
        core.mark_hot(started_ms, 25_000);
        core.notice = None;
        generation
    };
    emit_snapshot(app, state);
    crate::threads::nudge();
    crate::poller::nudge();
    crate::placement::prefetch(state);
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || run_turn(app, state, text, started_ms, generation));
}

fn finish_turn_failure(
    app: &AppHandle,
    state: &Arc<AppState>,
    generation: u64,
    message: Option<&str>,
    busy_retry_text: Option<String>,
) {
    let now = now_ms();
    {
        let mut core = state.core.lock().unwrap();
        let ours = core
            .local_turn
            .as_ref()
            .map(|turn| turn.generation == generation)
            .unwrap_or(false);
        if !ours {
            // A newer turn (or an explicit stop) owns the slot now; the stale
            // worker must not clear or overwrite it.
            return;
        }
        if let Some(text) = busy_retry_text {
            core.local_turn = None;
            if core.prompt_queue.len() < 6 {
                core.prompt_queue.push_front(text);
            }
            drop(core);
            emit_snapshot(app, state);
            return;
        }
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
    crate::threads::nudge();
    emit_snapshot(app, state);
    schedule_settle(app.clone(), state.clone(), 460);
}

fn run_turn(app: AppHandle, state: Arc<AppState>, text: String, started_ms: u64, generation: u64) {
    if !turn_is_current(&state.core.lock().unwrap(), generation) {
        return;
    }
    let session_id = {
        let core = state.core.lock().unwrap();
        core.session_id()
    };
    let Some(session_id) = session_id else {
        finish_turn_failure(
            &app,
            &state,
            generation,
            Some("Can’t reach the brain from here. Try again."),
            None,
        );
        return;
    };
    let lookup_by_turn = {
        let core = state.core.lock().unwrap();
        core.status
            .as_ref()
            .and_then(|status| status.get("replyByTurn").and_then(|v| v.as_bool()))
            .unwrap_or(true)
    };
    // Only pre-fetch session.history when talking to a legacy gateway without
    // turn-keyed `resident.reply`. Skipping this on modern gateways removes an
    // entire blocking HTTP + Postgres round-trip before every user prompt.
    let known_assistant_ids: Option<std::collections::HashSet<String>> = if lookup_by_turn {
        None
    } else {
        match state
            .gateway
            .call("session.history", json!({"sessionId": session_id, "limit": 40}))
        {
            Ok(before) => before.get("entries").and_then(|v| v.as_array()).map(|entries| {
                entries
                    .iter()
                    .filter(|entry| entry_role(entry) == "assistant")
                    .filter_map(entry_id)
                    .collect()
            }),
            Err(_) => None,
        }
    };
    if !turn_is_current(&state.core.lock().unwrap(), generation) {
        return;
    }
    let image = if mentions_screen(&text) {
        crate::native::capture_screen_image(&state)
    } else {
        None
    };
    let mut params = json!({"sessionId": session_id, "text": text, "clientRequestId": request_id()});
    let thread_id = {
        let core = state.core.lock().unwrap();
        core.local_turn.as_ref().and_then(|turn| turn.thread_id.clone())
    };
    if let Some(thread_id) = thread_id {
        params["threadId"] = json!(thread_id);
    }
    if let Some(image) = image {
        params["images"] = json!([image]);
    }
    let receipt = match state.gateway.call("resident.prompt", params) {
        Ok(receipt) => receipt,
        Err(error) => {
            if error.is_busy() {
                finish_turn_failure(&app, &state, generation, None, Some(text));
            } else {
                crate::native::log(&state, &format!("turn prompt failed: {}", error.message));
                finish_turn_failure(
                    &app,
                    &state,
                    generation,
                    Some(friendly_error(&error)),
                    None,
                );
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
        finish_turn_failure(
            &app,
            &state,
            generation,
            Some("That didn’t work. I have notes."),
            None,
        );
        return;
    }
    crate::threads::nudge();
    let accepted_at = receipt
        .get("acceptedAt")
        .or_else(|| receipt.get("accepted_at"))
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let accepted_current = {
        let mut core = state.core.lock().unwrap();
        match core.local_turn.as_mut() {
            Some(turn) if turn.generation == generation && !turn.cancelled => {
                turn.turn_id = Some(turn_id.clone());
                true
            }
            _ => false,
        }
    };
    if !accepted_current {
        // The turn was stopped (or superseded) while the prompt request was in
        // flight. Cancel the server-side turn so it cannot keep running or
        // deliver into a newer conversation.
        let gateway = state.gateway.clone();
        let session = session_id.clone();
        let turn = turn_id.clone();
        thread::spawn(move || {
            let _ = gateway.call(
                "resident.prompt.cancel",
                json!({"sessionId": session, "turnId": turn}),
            );
        });
        return;
    }
    let mut reply_entry: Option<Value> = None;
    for attempt in 0..1600 {
        let wait_ms = if attempt < 40 {
            35
        } else if attempt < 160 {
            55
        } else {
            90
        };
        thread::sleep(Duration::from_millis(wait_ms));
        {
            let core = state.core.lock().unwrap();
            if !turn_is_current(&core, generation) {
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
                if let Some(found) = find_reply_entry(
                    entries,
                    &turn_id,
                    accepted_at.as_deref(),
                    known_assistant_ids.as_ref(),
                ) {
                    reply_entry = Some(found);
                    break;
                }
            }
        }
    }
    let Some(entry) = reply_entry else {
        finish_turn_failure(
            &app,
            &state,
            generation,
            Some("This is taking longer than expected. Check the log before asking again."),
            None,
        );
        return;
    };
    let content = entry_content(&entry);
    let failed = entry_failed(&entry);
    let reply_id = entry_id(&entry);
    let now = now_ms();
    let (sketch_happened, cancelled) = {
        let mut core = state.core.lock().unwrap();
        let cancelled = !turn_is_current(&core, generation);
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
        if !turn_is_current(&core, generation) {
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
    crate::threads::nudge();
    crate::poller::nudge();
    crate::poller::nudge_knowledge();
    schedule_settle(app.clone(), state.clone(), 260);
}

fn active_task_thread(core: &crate::state::Core) -> Option<String> {
    let id = core.selected_thread_id.clone()?;
    let active = core.threads.iter().any(|thread| {
        thread.get("id").and_then(|v| v.as_str()) == Some(id.as_str()) && {
            let status = thread.get("status").and_then(|v| v.as_str()).unwrap_or("");
            let workers = thread.get("activeWorkers").and_then(|v| v.as_u64()).unwrap_or(0);
            workers > 0 || status == "working" || status == "waiting"
        }
    });
    if active { Some(id) } else { None }
}

fn normalized_command(lower: &str) -> String {
    let trimmed = lower.trim().trim_matches(|c: char| {
        c.is_whitespace()
            || matches!(c, '.' | ',' | '!' | '?' | ';' | ':' | '"' | '\'' | '(' | ')')
    });
    let collapsed = trimmed.split_whitespace().collect::<Vec<_>>().join(" ");
    let without_please = collapsed
        .strip_prefix("please ")
        .unwrap_or(&collapsed)
        .to_string();
    without_please
        .strip_suffix(" please")
        .unwrap_or(&without_please)
        .to_string()
}

fn negates_stop(lower: &str) -> bool {
    const PHRASES: &[&str] = &[
        "don't stop",
        "do not stop",
        "never stop",
        "not stop",
        "dont stop",
        "don't cancel",
        "do not cancel",
        "never cancel",
        "dont cancel",
        "don't abort",
        "do not abort",
        "never abort",
        "dont abort",
        "no need to stop",
        "no need to cancel",
        "no need to abort",
        "without stopping",
        "without cancelling",
        "without canceling",
        "without aborting",
        "keep going",
        "keep working",
        "continue working",
        "carry on",
    ];
    PHRASES.iter().any(|phrase| lower.contains(phrase))
}

fn is_stop_text(lower: &str) -> bool {
    if negates_stop(lower) {
        return false;
    }
    let text = normalized_command(lower);
    const EXACT: &[&str] = &[
        "no",
        "nope",
        "stop",
        "wait",
        "hold on",
        "cancel",
        "enough",
        "quit",
        "abort",
        "halt",
        "leave it",
        "stop it",
        "stop now",
        "cancel it",
        "cancel now",
        "abort it",
        "halt now",
        "quit now",
        "stop that",
        "stop this",
        "stop everything",
        "cancel everything",
        "stop the worker",
        "stop the workers",
        "stop the task",
        "stop the turn",
        "cancel the worker",
        "cancel the workers",
        "cancel the task",
        "cancel the turn",
        "abort the task",
        "abort the worker",
        "stop working",
        "stop the work",
        "stop doing that",
        "don't",
        "do not",
        "don't do that",
        "do not do that",
        "don't do it",
        "do not do it",
        "don't continue",
        "do not continue",
    ];
    if EXACT.contains(&text.as_str()) {
        return true;
    }
    // A short imperative addressed at the running work. Objects like a
    // meeting, timer, or flight are task content ("cancel the meeting"),
    // not an order to stop the worker, so those are steered instead.
    let words: Vec<&str> = text.split(' ').collect();
    if !(1..=5).contains(&words.len())
        || !matches!(words[0], "stop" | "abort" | "halt" | "quit" | "cancel")
    {
        return false;
    }
    let rest = &words[1..];
    let addressed = rest.iter().any(|word| {
        matches!(
            *word,
            "it" | "that" | "this" | "now" | "everything" | "working" | "worker" | "workers" | "task" | "tasks" | "turn" | "job" | "run" | "all"
        )
    });
    let allowed = rest.iter().all(|word| {
        matches!(
            *word,
            "it" | "that" | "this" | "now" | "everything" | "working" | "worker" | "workers"
                | "task" | "tasks" | "turn" | "job" | "run" | "all" | "of" | "the"
        )
    });
    addressed && allowed
}

fn worker_stop_requested(lower: &str) -> bool {
    if lower.len() > 200 {
        return false;
    }
    is_stop_text(lower)
}

pub fn stop_current(app: &AppHandle, state: &Arc<AppState>) {
    let (turn_id, session_id, thread_id) = {
        let mut core = state.core.lock().unwrap();
        let turn_id = core.local_turn.as_mut().and_then(|turn| {
            turn.cancelled = true;
            turn.turn_id.clone()
        });
        core.local_turn = None;
        core.prompt_queue.clear();
        core.hot_until = 0;
        (
            turn_id,
            core.session_id(),
            active_task_thread(&core),
        )
    };
    if let Some(session_id) = session_id {
        let gateway = state.gateway.clone();
        let turn_id_clone = turn_id.clone();
        thread::spawn(move || {
            if let Some(turn_id) = turn_id_clone {
                let _ = gateway.call(
                    "resident.prompt.cancel",
                    json!({"sessionId": session_id, "turnId": turn_id}),
                );
            } else {
                let _ = gateway.call(
                    "resident.prompt.cancel",
                    json!({"sessionId": session_id}),
                );
            }
        });
    }
    if let Some(thread_id) = thread_id {
        let app = app.clone();
        let state = state.clone();
        thread::spawn(move || {
            let _ = state
                .gateway
                .call("resident.threads.stop", json!({"threadId": thread_id}));
            crate::threads::nudge();
            crate::poller::nudge();
            emit_snapshot(&app, &state);
        });
    }
    crate::desktop::cancel(app, state);
    emit_snapshot(app, state);
    schedule_settle(app.clone(), state.clone(), 450);
}

/// Stop one task chat's active workers (used by the live-row Stop control).
pub fn stop_thread(app: &AppHandle, state: &Arc<AppState>, thread_id: String) {
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        let stopped = state
            .gateway
            .call("resident.threads.stop", json!({"threadId": thread_id}))
            .ok()
            .and_then(|value| value.get("stopped").and_then(|v| v.as_u64()))
            .unwrap_or(0);
        if stopped > 0 {
            crate::windows::set_notice(&app, &state, "Stopped the worker.", 2600);
        }
        crate::threads::nudge();
        crate::poller::nudge();
        emit_snapshot(&app, &state);
    });
}

pub fn submit_prompt(app: &AppHandle, state: &Arc<AppState>, raw: String) {
    let text = raw.trim().to_string();
    if text.is_empty() {
        return;
    }
    if !text.starts_with('/') && crate::instant::try_run(app, state, &text) {
        return;
    }
    let mut clear_ink = false;
    let mut stop_now = false;
    let mut steer_thread: Option<String> = None;
    let mut steer_resident: Option<String> = None;
    let mut steer_text = String::new();
    let mut queued_fallback = false;
    {
        let mut core = state.core.lock().unwrap();
        let local_busy = core.local_turn.is_some();
        let task_thread = active_task_thread(&core);
        let resident_running = core.turn_running();
        let any_busy =
            local_busy || core.desktop.delivering || resident_running || task_thread.is_some();
        let lower = text.to_lowercase();
        let is_stop = is_stop_text(&lower);
        if text == "/clear" || text == "/clear-ink" {
            clear_ink = true;
            core.last_reply = None;
        } else if text == "/stop" {
            stop_now = true;
        } else if (is_stop && any_busy)
            || (task_thread.is_some() && worker_stop_requested(&lower))
        {
            stop_now = true;
        } else if let Some(thread_id) = task_thread {
            // A message typed in an active task chat steers that task's
            // running worker at its next safe boundary.
            steer_thread = Some(thread_id);
            steer_text = text.clone();
        } else if local_busy || resident_running {
            // A live Maki turn accepts mid-turn steering through the gateway's
            // steering inbox instead of waiting for the turn to finish.
            if let Some(session_id) = core.session_id() {
                steer_resident = Some(session_id);
                steer_text = text.clone();
            } else if core.prompt_queue.len() < 6 {
                core.prompt_queue.push_back(text.clone());
                queued_fallback = true;
            }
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
    if queued_fallback {
        emit_snapshot(app, state);
        return;
    }
    if let Some(thread_id) = steer_thread {
        let app = app.clone();
        let state = state.clone();
        thread::spawn(move || {
            let steered = state
                .gateway
                .call(
                    "resident.threads.steer",
                    json!({"threadId": thread_id, "text": steer_text}),
                )
                .ok()
                .and_then(|value| value.get("steered").and_then(|v| v.as_u64()))
                .unwrap_or(0);
            if steered > 0 {
                crate::windows::set_notice(&app, &state, "Steering the worker…", 2200);
                crate::threads::nudge();
                crate::poller::nudge();
            } else {
                // The worker finished just before the steer landed; send it
                // through the normal Maki turn path instead of dropping it.
                start_turn(&app, &state, steer_text);
            }
        });
        return;
    }
    if let Some(session_id) = steer_resident {
        let app = app.clone();
        let state = state.clone();
        thread::spawn(move || {
            let queued = state
                .gateway
                .call(
                    "prompt.steer",
                    json!({"sessionId": session_id, "text": steer_text}),
                )
                .ok()
                .and_then(|value| value.get("queued").and_then(|v| v.as_bool()))
                .unwrap_or(false);
            if queued {
                crate::windows::set_notice(
                    &app,
                    &state,
                    "Got it — steering Maki.",
                    2200,
                );
            } else {
                start_turn(&app, &state, steer_text);
            }
        });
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
    fn glance_settle_waits_while_pointer_is_inside() {
        assert!(!should_settle("glance", "bar", true, false, true, false));
        assert!(should_settle("glance", "bar", false, false, true, false));
        assert!(should_settle("panel", "bar", true, false, true, false));
        assert!(!should_settle("glance", "bar", false, true, true, false));
        assert!(!should_settle("glance", "bar", false, false, false, false));
        assert!(!should_settle("compact", "bar", false, false, true, false));
        // Live voice mode must never collapse the surface mid-conversation.
        assert!(!should_settle("glance", "bar", false, false, true, true));
        assert!(!should_settle("panel", "bar", false, false, true, true));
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
        assert!(find_reply_entry(&entries, "t-new", Some("2026-12-25T00:00:00Z"), Some(&known)).is_none());
    }

    #[test]
    fn stop_words_do_not_trigger_on_negation_or_task_content() {
        assert!(is_stop_text("stop"));
        assert!(is_stop_text("stop!"));
        assert!(is_stop_text("cancel the worker"));
        assert!(is_stop_text("please stop now"));
        assert!(!is_stop_text("don't stop"));
        assert!(!is_stop_text("do not cancel the worker"));
        assert!(!is_stop_text("keep going"));
        assert!(!is_stop_text("no, use the blue one"));
        assert!(!is_stop_text("wait, I meant the other file"));
        assert!(!worker_stop_requested("cancel my meeting at three"));
        assert!(!worker_stop_requested("stop the timer when it rings"));
        assert!(worker_stop_requested("stop the worker"));
        assert!(worker_stop_requested("please cancel the task now"));
    }

    #[test]
    fn reply_lookup_with_unknown_history_requires_turn_identity() {
        use std::collections::HashSet;
        let entries = vec![
            json!({"id": "old-1", "role": "assistant", "content": "stale reply"}),
            json!({"id": "new-1", "role": "assistant", "content": "fresh reply", "turnId": "t-new"}),
        ];
        // Without a pre-prompt snapshot the identity fallbacks are disabled.
        assert!(find_reply_entry(&entries[..1], "t-missing", None, None).is_none());
        let matched = find_reply_entry(&entries, "t-new", None, None).unwrap();
        assert_eq!(matched["content"], "fresh reply");
        let empty: HashSet<String> = HashSet::new();
        assert!(find_reply_entry(&entries, "t-missing", None, Some(&empty)).is_some());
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
        let with_turn = find_reply_entry(&entries, "t-new", Some("2026-12-25T00:00:00Z"), Some(&known)).unwrap();
        assert_eq!(with_turn["content"], "pong");
        let without_turn_id = find_reply_entry(&entries, "other", Some("2026-12-25T00:00:00Z"), Some(&known)).unwrap();
        assert_eq!(without_turn_id["content"], "pong");
        let no_accepted = find_reply_entry(&entries, "other", None, Some(&known)).unwrap();
        assert_eq!(no_accepted["content"], "pong");
    }
}
