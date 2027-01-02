use crate::state::{AppState, Core};
use crate::windows::emit_snapshot;
use serde_json::{json, Value};
use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::io::{self, Write};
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

struct HashSink<'a, H: Hasher>(&'a mut H);

impl<H: Hasher> Write for HashSink<'_, H> {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.0.write(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

fn hash_json<T: serde::Serialize + ?Sized>(hasher: &mut DefaultHasher, value: &T) {
    let _ = serde_json::to_writer(HashSink(hasher), value);
    hasher.write_u8(0xff);
}

fn signature_hash(core: &Core) -> u64 {
    let mut hasher = DefaultHasher::new();
    hash_json(&mut hasher, &core.threads);
    hash_json(&mut hasher, &core.folders);
    hash_json(&mut hasher, &core.resident_thread);
    core.selected_thread_id.hash(&mut hasher);
    hash_json(&mut hasher, &core.open_thread);
    hash_json(&mut hasher, &core.home_thread);
    core.thread_unread.hash(&mut hasher);
    core.thread_active.hash(&mut hasher);
    core.shell.hash(&mut hasher);
    hasher.finish()
}

fn emit_if_changed(app: &AppHandle, state: &Arc<AppState>) {
    let changed = {
        let mut core = state.core.lock().unwrap();
        let next = signature_hash(&core);
        if core.thread_sig == Some(next) {
            false
        } else {
            core.thread_sig = Some(next);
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

fn thread_has_fetched_messages(thread: Option<&Value>, target_id: &str) -> bool {
    let Some(value) = thread else { return false };
    let id_matches = value.get("id").and_then(|v| v.as_str()) == Some(target_id);
    id_matches
        && value
            .get("messages")
            .and_then(|v| v.as_array())
            .is_some()
}

fn needs_thread_fetch(target_id: &str, meta: Option<&Value>, cached: Option<&Value>) -> bool {
    !thread_has_fetched_messages(cached, target_id) || thread_sig(meta) != thread_sig(cached)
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
    let should_fetch = {
        let core = state.core.lock().unwrap();
        let cached = if is_home { &core.home_thread } else { &core.open_thread };
        needs_thread_fetch(&target_id, meta.as_ref(), cached.as_ref())
    };
    if should_fetch {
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn sample_core_with_history() -> Core {
        let mut core = Core::new(&PathBuf::from("/tmp/maki-test-nonexistent"), "darwin");
        core.shell = "panel".into();
        for i in 0..60 {
            core.threads.push(json!({
                "id": format!("thread-{i}"),
                "title": format!("Task {i}: inspect and fix benchmark pipeline"),
                "status": if i == 0 { "working" } else { "done" },
                "updatedAt": format!("2027-01-01T00:00:{:02}Z", i % 60),
                "activeWorkers": if i == 0 { 1 } else { 0 },
                "workerCount": 1,
                "unread": i < 3,
                "agents": ["coder", "reviewer"],
            }));
        }
        let messages: Vec<Value> = (0..50)
            .map(|i| {
                json!({
                    "id": format!("msg-{i}"),
                    "role": if i % 2 == 0 { "user" } else { "assistant" },
                    "content": format!("Message {i}: detailed execution transcript and tool output summary for benchmark testing."),
                    "createdAt": format!("2027-01-01T00:00:{:02}Z", i % 60),
                })
            })
            .collect();
        core.home_thread = Some(json!({
            "id": "home-1",
            "title": "Maki",
            "status": "done",
            "updatedAt": "2027-01-01T00:00:59Z",
            "messages": messages,
        }));
        core.open_thread = core.home_thread.clone();
        core
    }

    #[test]
    fn thread_signature_throughput_bench() {
        let mut core = sample_core_with_history();
        let first = signature_hash(&core);
        assert_eq!(first, signature_hash(&core));
        core.thread_unread += 1;
        assert_ne!(first, signature_hash(&core));
        let started = std::time::Instant::now();
        let mut acc = 0u64;
        for _ in 0..200 {
            acc = acc.wrapping_add(signature_hash(&core));
        }
        let elapsed_us = started.elapsed().as_secs_f64() * 1_000_000.0 / 200.0;
        eprintln!("[BENCH] threads::signature_hash (60 threads + 2x50 msgs) = {:.1} us/call (acc={acc})", elapsed_us);
        assert!(acc != 0);
    }

    #[test]
    fn empty_fetched_thread_is_not_refetched_every_poll() {
        let meta = json!({
            "id": "home-1",
            "title": "Maki",
            "status": "done",
            "updatedAt": "2027-01-01T00:00:00Z",
            "activeWorkers": 0,
            "workerCount": 0,
            "unread": false,
            "agents": [],
        });
        // Unfetched (None) or stub without `messages` array must fetch.
        assert!(needs_thread_fetch("home-1", Some(&meta), None));
        assert!(needs_thread_fetch("home-1", Some(&meta), Some(&meta)));

        // Already-fetched empty thread (`messages: []`) with matching sig must NOT refetch.
        let mut fetched_empty = meta.clone();
        fetched_empty["messages"] = json!([]);
        assert!(!needs_thread_fetch("home-1", Some(&meta), Some(&fetched_empty)));

        // Different thread id or updated metadata MUST refetch.
        assert!(needs_thread_fetch("other-2", Some(&meta), Some(&fetched_empty)));
        let mut updated_meta = meta.clone();
        updated_meta["updatedAt"] = json!("2027-01-01T00:00:05Z");
        assert!(needs_thread_fetch("home-1", Some(&updated_meta), Some(&fetched_empty)));
    }
}
