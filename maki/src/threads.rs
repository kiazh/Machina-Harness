use crate::state::{AppState, Core};
use crate::windows::emit_snapshot;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use tauri::AppHandle;

static NUDGE: AtomicBool = AtomicBool::new(false);
static LAST_POLL_MS: AtomicU64 = AtomicU64::new(0);
static REFRESH_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

pub fn nudge() {
    NUDGE.store(true, Ordering::Relaxed);
}

fn signature(core: &Core) -> String {
    json!({
        "threads": core.threads,
        "folders": core.folders,
        "resident": core.resident_thread,
        "selected": core.selected_thread_id,
        "open": core.open_thread,
        "home": core.home_thread,
        "unread": core.thread_unread,
        "active": core.thread_active,
        "shell": core.shell,
    })
    .to_string()
}

fn emit_if_changed(app: &AppHandle, state: &Arc<AppState>) {
    let changed = {
        let mut core = state.core.lock().unwrap();
        let next = signature(&core);
        if next == core.thread_sig {
            false
        } else {
            core.thread_sig = next;
            true
        }
    };
    if changed {
        emit_snapshot(app, state);
    }
}

fn thread_sig(thread: Option<&Value>) -> String {
    let Some(value) = thread else { return String::new() };
    let field = |name: &str| value.get(name).cloned().unwrap_or(Value::Null);
    json!([
        field("updatedAt"),
        field("status"),
        field("activeWorkers"),
        field("workerCount"),
        field("unread"),
        field("title"),
        field("agents"),
    ])
    .to_string()
}

fn thread_has_messages(thread: Option<&Value>) -> bool {
    thread
        .and_then(|value| value.get("messages"))
        .and_then(|value| value.as_array())
        .map(|messages| !messages.is_empty())
        .unwrap_or(false)
}

fn select_target(core: &Core, resident: Option<&Value>) -> Option<(String, bool)> {
    if let Some(id) = core.selected_thread_id.clone() {
        return Some((id, false));
    }
    resident
        .and_then(|value| value.get("id"))
        .and_then(|value| value.as_str())
        .map(|id| (id.to_string(), true))
}

/// Pull the task history and the messages of the chat currently on screen.
pub fn refresh(app: &AppHandle, state: &Arc<AppState>) {
    // Serialize refreshes so slow parallel calls (poller, select, mutate)
    // cannot apply an older list/get response over newer UI state.
    let _refresh_guard = REFRESH_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let Ok(payload) = state
        .gateway
        .call("resident.threads.list", json!({"limit": 60}))
    else {
        return;
    };
    let threads: Vec<Value> = payload
        .get("threads")
        .and_then(|value| value.as_array())
        .cloned()
        .unwrap_or_default();
    let folders: Vec<Value> = payload
        .get("folders")
        .and_then(|value| value.as_array())
        .cloned()
        .unwrap_or_default();
    let resident = payload.get("resident").cloned().filter(|value| value.is_object());
    let unread = payload.get("unread").and_then(|value| value.as_u64()).unwrap_or(0);
    let active = payload.get("active").and_then(|value| value.as_u64()).unwrap_or(0);
    {
        let mut core = state.core.lock().unwrap();
        // If the user switched chats while the list request was in flight,
        // respect the current selection instead of resurrecting a stale one.
        let selection_still_valid = match &core.selected_thread_id {
            Some(selected) => threads
                .iter()
                .any(|thread| thread.get("id").and_then(|v| v.as_str()) == Some(selected.as_str())),
            None => true,
        };
        if !selection_still_valid {
            core.selected_thread_id = None;
            core.open_thread = None;
        }
        core.threads = threads.clone();
        core.folders = folders;
        core.resident_thread = resident.clone();
        core.thread_unread = unread;
        core.thread_active = active;
    }
    let Some((target_id, is_home)) = ({
        let core = state.core.lock().unwrap();
        select_target(&core, resident.as_ref())
    }) else {
        emit_if_changed(app, state);
        return;
    };
    let meta = if is_home {
        resident.clone()
    } else {
        threads
            .iter()
            .find(|thread| thread.get("id").and_then(|v| v.as_str()) == Some(target_id.as_str()))
            .cloned()
    };
    let (cached_updated, cached_messages) = {
        let core = state.core.lock().unwrap();
        let cached = if is_home { &core.home_thread } else { &core.open_thread };
        (thread_sig(cached.as_ref()), thread_has_messages(cached.as_ref()))
    };
    if thread_sig(meta.as_ref()) != cached_updated || !cached_messages {
        if let Ok(fetched) = state
            .gateway
            .call("resident.threads.get", json!({"threadId": target_id}))
        {
            if let Some(thread) = fetched.get("thread").cloned().filter(|value| value.is_object()) {
                let mut core = state.core.lock().unwrap();
                // Discard a slow fetch if the user moved to another chat while
                // it was in flight.
                let still_target = if is_home {
                    core.selected_thread_id.is_none()
                } else {
                    core.selected_thread_id.as_deref() == Some(target_id.as_str())
                };
                if still_target {
                    if is_home {
                        core.home_thread = Some(thread);
                    } else {
                        core.open_thread = Some(thread);
                    }
                }
            }
        }
    }
    // The chat currently open in the workspace counts as read.
    let unread_on_screen = {
        let core = state.core.lock().unwrap();
        if core.shell != "panel" {
            false
        } else if is_home {
            resident
                .as_ref()
                .and_then(|value| value.get("unread"))
                .and_then(|value| value.as_bool())
                .unwrap_or(false)
        } else {
            threads.iter().any(|thread| {
                thread.get("id").and_then(|v| v.as_str()) == Some(target_id.as_str())
                    && thread.get("unread").and_then(|v| v.as_bool()).unwrap_or(false)
            })
        }
    };
    if unread_on_screen
        && state
            .gateway
            .call("resident.threads.read", json!({"threadId": target_id}))
            .is_ok()
    {
        let mut core = state.core.lock().unwrap();
        if is_home {
            if let Some(row) = core.resident_thread.as_mut() {
                row["unread"] = json!(false);
            }
            if let Some(row) = core.home_thread.as_mut() {
                row["unread"] = json!(false);
            }
        } else {
            let mut cleared_one = false;
            for thread in core.threads.iter_mut() {
                if thread.get("id").and_then(|v| v.as_str()) == Some(target_id.as_str())
                    && thread.get("unread").and_then(|v| v.as_bool()).unwrap_or(false)
                {
                    thread["unread"] = json!(false);
                    cleared_one = true;
                }
            }
            if cleared_one {
                core.thread_unread = core.thread_unread.saturating_sub(1);
            }
            if let Some(thread) = core.open_thread.as_mut() {
                thread["unread"] = json!(false);
            }
        }
    }
    emit_if_changed(app, state);
}

/// Poll task chats at a cadence that follows the current shell and activity.
pub fn maybe_poll(app: &AppHandle, state: &Arc<AppState>, now: u64) {
    let (live, shell, hot) = {
        let core = state.core.lock().unwrap();
        (core.connection == "live", core.shell.clone(), core.is_hot(now))
    };
    if !live {
        return;
    }
    let forced = NUDGE.swap(false, Ordering::Relaxed);
    let interval = if shell == "panel" {
        if hot { 600 } else { 1600 }
    } else if shell == "glance" || hot {
        900
    } else {
        // Idle compact mode does not need task history until the panel opens.
        return;
    };
    let last = LAST_POLL_MS.load(Ordering::Relaxed);
    if !forced && now.saturating_sub(last) < interval {
        return;
    }
    LAST_POLL_MS.store(now, Ordering::Relaxed);
    refresh(app, state);
}

/// Run one chat-history mutation (delete, move, folder edits), then refresh.
pub fn mutate(app: &AppHandle, state: &Arc<AppState>, method: &'static str, params: Value) {
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        if let Err(error) = state.gateway.call(method, params) {
            let mut text: String = error.message.chars().take(120).collect();
            if text.trim().is_empty() {
                text = "That change could not be saved.".into();
            }
            crate::windows::set_notice(&app, &state, &text, 6000);
        }
        refresh(&app, &state);
        crate::poller::nudge();
    });
}

/// Switch the workspace to the resident chat (None) or a task chat (Some(id)).
pub fn select(app: &AppHandle, state: &Arc<AppState>, thread_id: Option<String>) {
    {
        let mut core = state.core.lock().unwrap();
        core.selected_thread_id = thread_id.clone();
        if thread_id.is_none() {
            // Keep the cached home transcript so the switch is instant; refresh updates it.
        } else {
            let same = core
                .open_thread
                .as_ref()
                .and_then(|thread| thread.get("id"))
                .and_then(|value| value.as_str())
                .map(|id| Some(id) == thread_id.as_deref())
                .unwrap_or(false);
            if !same {
                core.open_thread = None;
            }
        }
    }
    NUDGE.store(true, Ordering::Relaxed);
    emit_if_changed(app, state);
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        refresh(&app, &state);
        crate::poller::nudge();
    });
}

/// Called when the panel opens so the chat list and transcript are warm.
pub fn warm(app: &AppHandle, state: &Arc<AppState>) {
    NUDGE.store(true, Ordering::Relaxed);
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        refresh(&app, &state);
        crate::poller::nudge();
    });
}
