use crate::state::{now_ms, AppState};
use crate::windows::{self, emit_snapshot, send_overlay_command};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager};

static POLL_NUDGE: AtomicBool = AtomicBool::new(false);
static KNOWLEDGE_NUDGE: AtomicBool = AtomicBool::new(false);
static KNOWLEDGE_IN_FLIGHT: AtomicBool = AtomicBool::new(false);
static SERVICE_RETRY_AT: AtomicU64 = AtomicU64::new(0);
static IO_WAKE: OnceLock<(Mutex<bool>, Condvar)> = OnceLock::new();

fn wake_io() {
    let (lock, cvar) = IO_WAKE.get_or_init(|| (Mutex::new(false), Condvar::new()));
    if let Ok(mut pending) = lock.lock() {
        *pending = true;
        cvar.notify_one();
    }
}

fn wait_io(max_wait: Duration) {
    let (lock, cvar) = IO_WAKE.get_or_init(|| (Mutex::new(false), Condvar::new()));
    if let Ok(mut pending) = lock.lock() {
        if !*pending {
            let result = cvar.wait_timeout(pending, max_wait);
            if let Ok((mut guard, _)) = result {
                *guard = false;
            }
        } else {
            *pending = false;
        }
    }
}

pub fn nudge() {
    POLL_NUDGE.store(true, Ordering::Relaxed);
    wake_io();
}

pub fn nudge_knowledge() {
    KNOWLEDGE_NUDGE.store(true, Ordering::Relaxed);
    wake_io();
}

fn event_id(event: &Value) -> Option<String> {
    event.get("id").map(|v| match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    })
}

fn call_safe(state: &AppState, method: &str, params: Value) -> Option<Value> {
    state.gateway.call(method, params).ok()
}

fn approval_summary(card: &Value) -> String {
    let operation = card
        .get("operation")
        .and_then(|v| v.as_str())
        .unwrap_or("approval");
    let target = card
        .get("target")
        .and_then(|v| v.as_str())
        .filter(|v| !v.trim().is_empty())
        .or_else(|| card.get("display").and_then(|v| v.as_str()))
        .unwrap_or("");
    let mut text = operation.to_string();
    if !target.trim().is_empty() {
        text.push_str(": ");
        text.extend(target.trim().chars().take(140));
    }
    text
}

/// Surface pending approval cards that need a human decision.
///
/// The Python permission broker resolves local auto-safe worker actions
/// in-process. Any card still pending in ``resident.status`` explicitly needs
/// human review (external sends, forced desktop confirmation, ask mode,
/// paused/foreign workers), so Maki must never auto-approve it. Remember it,
/// log it, and notify the operator once; approval happens in the Machina
/// approval surface.
fn surface_pending_approvals(app: &AppHandle, state: &Arc<AppState>, status: &Value) {
    let mut cards: Vec<Value> = status
        .get("approvalCards")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    if cards.is_empty()
        && status
            .get("pendingApprovals")
            .and_then(|v| v.as_u64())
            .unwrap_or(0)
            > 0
    {
        if let Some(listed) = call_safe(state, "resident.approval.list", json!({})) {
            if let Some(approvals) = listed.get("approvals").and_then(|v| v.as_array()) {
                cards = approvals.clone();
            }
        }
    }
    if cards.is_empty() {
        let mut core = state.core.lock().unwrap();
        if core.handled_approvals.len() > 40 {
            core.handled_approvals.clear();
        }
        return;
    }
    for approval in cards {
        let id = approval
            .get("request_id")
            .or_else(|| approval.get("requestId"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        if id.is_empty() {
            continue;
        }
        let notify_enabled = {
            let mut core = state.core.lock().unwrap();
            if core.handled_approvals.contains(&id) {
                continue;
            }
            if core.handled_approvals.len() > 60 {
                core.handled_approvals.clear();
            }
            core.handled_approvals.insert(id.clone());
            core.settings.notifications
        };
        let summary = approval_summary(&approval);
        crate::native::log(state, &format!("approval waiting for review: {}", summary));
        if notify_enabled {
            crate::native::notify(
                app,
                "Maki needs approval",
                &format!("Review {} in Machina before Maki continues.", summary),
            );
        }
    }
}

fn handle_new_questions(app: &AppHandle, state: &Arc<AppState>, status: &Value) {
    let Some(questions) = status.get("questions").and_then(|v| v.as_array()) else {
        state.core.lock().unwrap().questions_drawn.clear();
        return;
    };
    let mut fresh: Vec<(String, String)> = Vec::new();
    let notify_enabled;
    {
        let mut core = state.core.lock().unwrap();
        notify_enabled = core.settings.notifications;
        let mut active_ids = Vec::new();
        for question in questions {
            let Some(id) = question
                .get("requestId")
                .or_else(|| question.get("request_id"))
                .and_then(|v| v.as_str())
            else {
                continue;
            };
            active_ids.push(id.to_string());
            if !core.questions_drawn.contains(id) {
                core.questions_drawn.insert(id.to_string());
                let label = question
                    .get("question")
                    .and_then(|v| v.as_str())
                    .filter(|v| !v.trim().is_empty())
                    .unwrap_or("Maki has a question.")
                    .to_string();
                fresh.push((id.to_string(), label));
            }
        }
        core.questions_drawn.retain(|id| active_ids.contains(id));
        if !fresh.is_empty() {
            if core.events.len() > 120 {
                core.events.truncate(100);
            }
            for (id, _) in fresh.iter().rev() {
                let question_event = json!({
                    "id": format!("question-{id}"),
                    "source": "resident",
                    "kind": "question",
                    "status": "waiting",
                    "created_at": now_ms(),
                    "payload": {},
                });
                core.events.insert(0, question_event);
            }
        }
    }
    for (_, label) in fresh {
        if notify_enabled {
            crate::native::notify(app, "Maki has a question", &label);
        }
        let command = crate::placement::response_command(app, state, &label, false);
        send_overlay_command(app, state, command, true);
    }
}

fn refresh_knowledge(app: &AppHandle, state: &Arc<AppState>) {
    let now = now_ms();
    {
        let mut core = state.core.lock().unwrap();
        if core.last_knowledge_at > 0 && now.saturating_sub(core.last_knowledge_at) < 700 {
            return;
        }
        if KNOWLEDGE_IN_FLIGHT
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return;
        }
        core.last_knowledge_at = now;
    }
    let app = app.clone();
    let state = state.clone();
    // Run all 6 independent knowledge RPCs in parallel on a worker thread so
    // latency drops from sum(t_i) to max(t_i) and the main IO poller never
    // blocks status/event/prompt ticks while models or MCP connectors load.
    thread::spawn(move || {
        let (goals, memories, servers, catalog, model_info, batches) = thread::scope(|s| {
            let h_goals = s.spawn(|| call_safe(&state, "resident.goal.list", json!({})));
            let h_memories = s.spawn(|| call_safe(&state, "resident.memory.get", json!({"limit": 24})));
            let h_servers = s.spawn(|| call_safe(&state, "mcp.list", json!({})));
            let h_catalog = s.spawn(|| call_safe(&state, "mcp.catalog", json!({})));
            let h_models = s.spawn(|| call_safe(&state, "resident.models.list", json!({})));
            let h_batches = s.spawn(|| call_safe(&state, "resident.batch.list", json!({"limit": 8})));
            (
                h_goals.join().ok().flatten(),
                h_memories.join().ok().flatten(),
                h_servers.join().ok().flatten(),
                h_catalog.join().ok().flatten(),
                h_models.join().ok().flatten(),
                h_batches.join().ok().flatten(),
            )
        });
        {
            let mut core = state.core.lock().unwrap();
            if let Some(goals) = goals.and_then(|g| g.get("goals").and_then(|v| v.as_array()).cloned()) {
                core.goals = goals;
            }
            if let Some(memories) = memories.and_then(|m| m.get("memory").and_then(|v| v.as_array()).cloned()) {
                core.memories = memories;
            }
            if let Some(servers) = servers.and_then(|m| m.get("servers").and_then(|v| v.as_array()).cloned()) {
                core.mcp_servers = servers;
            }
            if let Some(entries) = catalog.and_then(|c| c.get("entries").and_then(|v| v.as_array()).cloned()) {
                core.mcp_catalog = entries;
            }
            if let Some(info) = model_info {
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
            if let Some(batches) = batches.and_then(|b| b.get("batches").and_then(|v| v.as_array()).cloned()) {
                core.batches = batches;
            }
        }
        KNOWLEDGE_IN_FLIGHT.store(false, Ordering::Release);
        emit_snapshot(&app, &state);
    });
}

fn poll_status(app: &AppHandle, state: &Arc<AppState>) {
    match state.gateway.call("resident.status", json!({"includeApprovals": true, "includeQuestions": true})) {
        Ok(status) => {
            let now = now_ms();
            let (was_offline, status_changed) = {
                let mut core = state.core.lock().unwrap();
                let was_offline = core.connection == "offline";
                core.connection = "live".into();
                core.connection_detail.clear();
                let active = status.get("turnRunning").and_then(|v| v.as_bool()).unwrap_or(false)
                    || core.local_turn.is_some();
                let status_changed = core.status.as_ref() != Some(&status);
                core.status = Some(status.clone());
                if let Some(mode) = status
                    .pointer("/profile/autonomyMode")
                    .and_then(|v| v.as_str())
                    .and_then(crate::state::normalize_autonomy_mode)
                {
                    if core.settings.autonomy_mode.as_deref() != Some(mode.as_str()) {
                        core.settings.autonomy_mode = Some(mode);
                        core.settings.save(&state.home);
                    }
                }
                let (acc, scr) = crate::native::os_permissions();
                if core.perms.record_os_probe(acc, scr) {
                    core.perms.save(&state.home);
                }
                let workers_active = core.active_workers() > 0;
                if active || workers_active {
                    core.mark_hot(now, 25_000);
                }
                (was_offline, status_changed)
            };
            if was_offline {
                crate::native::log(state, "gateway online");
            }
            SERVICE_RETRY_AT.store(0, Ordering::Relaxed);
            handle_new_questions(app, state, &status);
            surface_pending_approvals(app, state, &status);
            {
                let stale = {
                    let core = state.core.lock().unwrap();
                    core.last_knowledge_at == 0 || now.saturating_sub(core.last_knowledge_at) > 60_000
                };
                if stale {
                    refresh_knowledge(app, state);
                }
            }
            if was_offline || status_changed {
                emit_snapshot(app, state);
            }
            if let Some(window) = app.get_webview_window("presence") {
                if !window.is_visible().unwrap_or(true) {
                    windows::show_inactive(app, &window);
                }
            }
        }
        Err(error) => {
            let mut core = state.core.lock().unwrap();
            let was_offline = core.connection == "offline";
            core.connection = "offline".into();
            core.connection_detail = error.message.clone();
            drop(core);
            if !was_offline {
                crate::native::log(state, &format!("gateway offline {}", error.message));
            }
            let now = now_ms();
            let retry_at = SERVICE_RETRY_AT.load(Ordering::Relaxed);
            if now >= retry_at {
                SERVICE_RETRY_AT.store(now + 15_000, Ordering::Relaxed);
                if state.gateway.ensure_service() {
                    crate::native::log(state, "gateway offline; asking machina service to start");
                }
            }
            emit_snapshot(app, state);
        }
    }
}

fn poll_events(app: &AppHandle, state: &Arc<AppState>) {
    if state.core.lock().unwrap().connection != "live" {
        return;
    }
    let Ok(result) = state.gateway.call("resident.events", json!({"limit": 50})) else { return };
    let events: Vec<Value> = result.get("events").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let mut sketch_batches: Vec<Value> = Vec::new();
    {
        let mut core = state.core.lock().unwrap();
        if !core.events_seeded {
            core.events_seeded = true;
            for event in &events {
                if let Some(id) = event_id(event) {
                    core.seen_events.insert(id);
                }
            }
            core.events = events.clone();
            drop(core);
            emit_snapshot(app, state);
            return;
        }
        let mut fresh: Vec<Value> = Vec::new();
        for event in &events {
            let Some(id) = event_id(event) else { continue };
            if core.seen_events.contains(&id) {
                continue;
            }
            core.seen_events.insert(id);
            fresh.push(event.clone());
        }
        if core.seen_events.len() > 220 {
            core.seen_events.clear();
            for event in &events {
                if let Some(id) = event_id(event) {
                    core.seen_events.insert(id);
                }
            }
        }
        if fresh.is_empty() {
            return;
        }
        fresh.reverse();
        core.events = events
            .iter()
            .filter(|e| {
                !(e.get("source").and_then(|v| v.as_str()) == Some("overlay")
                    && e.get("kind").and_then(|v| v.as_str()) == Some("sketch"))
            })
            .cloned()
            .collect();
        for event in fresh {
            if event.get("source").and_then(|v| v.as_str()) == Some("overlay")
                && event.get("kind").and_then(|v| v.as_str()) == Some("sketch")
            {
                let steps = event.pointer("/payload/steps").cloned().unwrap_or(Value::Null);
                let normalized = crate::sketch::normalize_sketch_steps(&steps);
                if !normalized.is_empty() {
                    core.last_sketch_at = now_ms();
                    sketch_batches.push(Value::Array(normalized));
                }
            }
        }
    }
    for steps in sketch_batches {
        send_overlay_command(
            app,
            state,
            json!({"type": "sketch:run", "steps": steps, "replace": true}),
            true,
        );
    }
    crate::threads::nudge();
    emit_snapshot(app, state);
}

fn hot(state: &Arc<AppState>) -> bool {
    let now = now_ms();
    let core = state.core.lock().unwrap();
    core.is_hot(now)
}

fn shell_name(state: &Arc<AppState>) -> String {
    state.core.lock().unwrap().shell.clone()
}

fn live(state: &Arc<AppState>) -> bool {
    state.core.lock().unwrap().connection == "live"
}

pub fn spawn(app: AppHandle, state: Arc<AppState>) {
    // Gateway calls are blocking TCP requests (up to a 16s read timeout). Keep
    // them on a dedicated IO thread so pointer forwarding, hover tracking and
    // the voice tick stay responsive even when the service is slow or down.
    {
        let app = app.clone();
        let state = state.clone();
        thread::spawn(move || {
            let mut next_status: u64 = 0;
            let mut next_events: u64 = 0;
            let mut next_knowledge: u64 = 0;
            let mut next_control_perms: u64 = 0;
            let started_at = now_ms();
            let mut warmed = false;
            loop {
                let now = now_ms();
                if !warmed && now.saturating_sub(started_at) >= 1200 {
                    warmed = true;
                    // One background layout capture after launch so the first
                    // reply already has a current screen grid to work with.
                    if state.core.lock().unwrap().screen_grid.is_none() {
                        crate::placement::prefetch(&state);
                    }
                    // Silently probe OS + voice permissions without prompting.
                    crate::actions::refresh_permissions_async(app.clone(), state.clone(), false, false);
                }
                if POLL_NUDGE.swap(false, Ordering::Relaxed) {
                    next_status = 0;
                    next_events = 0;
                }
                if KNOWLEDGE_NUDGE.swap(false, Ordering::Relaxed) {
                    state.core.lock().unwrap().last_knowledge_at = 0;
                    next_knowledge = 0;
                }
                // While Control settings is visible, auto-refresh permissions
                // every 2.5s so toggling macOS TCC updates badges live.
                if now >= next_control_perms {
                    let in_control = {
                        let core = state.core.lock().unwrap();
                        core.shell == "panel" && core.presence_view == "control"
                    };
                    if in_control {
                        crate::actions::refresh_permissions_async(app.clone(), state.clone(), false, false);
                        next_control_perms = now + 2500;
                    } else {
                        next_control_perms = now + 1000;
                    }
                }
                if now >= next_status {
                    poll_status(&app, &state);
                    let now2 = now_ms();
                    let delay = if !live(&state) {
                        2500
                    } else if hot(&state) {
                        450
                    } else if shell_name(&state) == "panel" {
                        2600
                    } else {
                        6000
                    };
                    next_status = now2 + delay;
                }
                if now >= next_events {
                    poll_events(&app, &state);
                    let now2 = now_ms();
                    let delay = if !live(&state) {
                        3000
                    } else if hot(&state) {
                        220
                    } else if shell_name(&state) == "panel" {
                        2200
                    } else {
                        7000
                    };
                    next_events = now2 + delay;
                }
                if now >= next_knowledge && live(&state) {
                    refresh_knowledge(&app, &state);
                    next_knowledge = now + 60_000;
                }
                crate::threads::maybe_poll(&app, &state, now);
                if live(&state) {
                    crate::turns::process_queue(&app, &state);
                    if hot(&state) {
                        if state.core.lock().unwrap().local_turn.is_some() {
                            crate::placement::prefetch(&state);
                        }
                        crate::turns::poll_followups(&app, &state, now);
                        crate::desktop::poll_pending(&app, &state, now);
                    }
                }
                wait_io(Duration::from_millis(25));
            }
        });
    }

    // 120 Hz ProMotion UI tick: pointer gaze, hover hit-test, Maki cursor, voice.
    thread::spawn(move || {
        let mut next_voice: u64 = 0;
        let mut last_pointer = (f64::MIN, f64::MIN);
        let frame_step = Duration::from_millis(8);
        let mut next_frame = Instant::now();
        loop {
            let now = now_ms();
            if now >= next_voice {
                next_voice = now + 64;
                crate::voice::voice_tick(&app, &state);
            }
            if let Some((x, y, driving)) = windows::tick_pointer_and_hover(&app, &state) {
                if (x - last_pointer.0).abs() >= 0.4 || (y - last_pointer.1).abs() >= 0.4 {
                    last_pointer = (x, y);
                    let _ = app.emit_to("presence", "maki:pointer", json!({"x": x, "y": y}));
                }
                // Maki's own cursor follows the real pointer while Maki drives it.
                if driving {
                    let (first, hide_now) = {
                        let mut core = state.core.lock().unwrap();
                        let first = !core.cursor_overlay_shown;
                        core.cursor_overlay_shown = true;
                        let hide_now = !core.cursor_system_hidden;
                        core.cursor_system_hidden = true;
                        (first, hide_now)
                    };
                    if hide_now {
                        crate::native::hide_system_cursor(true);
                    }
                    if let Some(window) = app.get_webview_window("overlay-main") {
                        if first || !window.is_visible().unwrap_or(true) {
                            windows::show_inactive(&app, &window);
                        }
                    }
                    if let Some((ox, oy)) = windows::cursor_on_overlay(&app) {
                        let _ = app.emit_to(
                            "overlay-main",
                            "maki:overlay",
                            json!({"type": "cursor:track", "x": ox, "y": oy, "active": true}),
                        );
                    }
                } else {
                    let (was_shown, was_hidden) = {
                        let mut core = state.core.lock().unwrap();
                        (
                            std::mem::take(&mut core.cursor_overlay_shown),
                            std::mem::take(&mut core.cursor_system_hidden),
                        )
                    };
                    if was_hidden {
                        crate::native::hide_system_cursor(false);
                    }
                    if was_shown {
                        let _ = app.emit_to("overlay-main", "maki:overlay", json!({"type": "cursor:hide"}));
                    }
                }
            }
            next_frame += frame_step;
            let now_inst = Instant::now();
            if next_frame > now_inst {
                thread::sleep(next_frame - now_inst);
            } else {
                next_frame = now_inst;
            }
        }
    });
}
