use crate::gateway::Gateway;
use serde_json::{json, Value};
use std::collections::{HashSet, VecDeque};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

pub fn platform_name() -> &'static str {
    if cfg!(target_os = "macos") {
        "darwin"
    } else if cfg!(target_os = "windows") {
        "win32"
    } else {
        "linux"
    }
}

#[derive(Clone, Debug)]
pub struct Settings {
    pub notifications: bool,
    pub launch_at_login: bool,
    pub reduce_motion: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self { notifications: true, launch_at_login: false, reduce_motion: false }
    }
}

impl Settings {
    pub fn load(home: &PathBuf) -> Self {
        let mut s = Settings::default();
        if let Ok(text) = fs::read_to_string(home.join("maki-ui.json")) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                s.notifications = v.get("notifications").and_then(|x| x.as_bool()).unwrap_or(true);
                s.launch_at_login = v.get("launchAtLogin").and_then(|x| x.as_bool()).unwrap_or(false);
                s.reduce_motion = v.get("reduceMotion").and_then(|x| x.as_bool()).unwrap_or(false);
            }
        }
        s
    }

    pub fn save(&self, home: &PathBuf) {
        let value = json!({
            "notifications": self.notifications,
            "launchAtLogin": self.launch_at_login,
            "reduceMotion": self.reduce_motion,
        });
        let _ = fs::create_dir_all(home);
        let path = home.join("maki-ui.json");
        let tmp = home.join(format!("maki-ui.json.{}.tmp", std::process::id()));
        if fs::write(&tmp, format!("{}\n", serde_json::to_string_pretty(&value).unwrap_or_default())).is_ok() {
            let _ = fs::rename(tmp, path);
        }
    }

    pub fn json(&self) -> Value {
        json!({
            "notifications": self.notifications,
            "launchAtLogin": self.launch_at_login,
            "reduceMotion": self.reduce_motion,
        })
    }
}

#[derive(Clone, Debug)]
pub struct NotchInfo {
    pub has_notch: bool,
    pub width: f64,
    pub height: f64,
    pub radius: f64,
    pub top_gap: f64,
}

impl NotchInfo {
    pub fn default_for(platform: &str) -> Self {
        if platform == "win32" {
            Self { has_notch: false, width: 148.0, height: 34.0, radius: 17.0, top_gap: 7.0 }
        } else {
            Self { has_notch: false, width: 264.0, height: 32.0, radius: 16.0, top_gap: 0.0 }
        }
    }

    pub fn load(home: &PathBuf, platform: &str) -> Self {
        let mut info = Self::default_for(platform);
        if platform != "darwin" {
            return info;
        }
        if let Ok(text) = fs::read_to_string(home.join("maki-screen.json")) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                let width = v.get("width").and_then(|x| x.as_f64()).unwrap_or(0.0);
                let height = v.get("height").and_then(|x| x.as_f64()).unwrap_or(0.0);
                if (120.0..=520.0).contains(&width) && (24.0..=64.0).contains(&height) {
                    let has_notch = v.get("hasNotch").and_then(|x| x.as_bool()).unwrap_or(false);
                    info = Self {
                        has_notch,
                        width,
                        height,
                        radius: v
                            .get("radius")
                            .and_then(|x| x.as_f64())
                            .unwrap_or(if has_notch { height * 0.34 } else { 16.0 })
                            .clamp(8.0, 20.0),
                        top_gap: 0.0,
                    };
                }
            }
        }
        info
    }

    pub fn save(&self, home: &PathBuf) {
        let value = json!({
            "hasNotch": self.has_notch,
            "width": self.width.round(),
            "height": self.height.round(),
            "radius": self.radius.round(),
            "topGap": self.top_gap.round(),
        });
        let _ = fs::create_dir_all(home);
        let _ = fs::write(home.join("maki-screen.json"), format!("{}\n", serde_json::to_string_pretty(&value).unwrap_or_default()));
    }
}

#[derive(Clone, Debug)]
pub struct VoiceSession {
    pub dir: PathBuf,
    pub out_path: PathBuf,
    pub stop_path: PathBuf,
    pub started_ms: u64,
    pub stop_requested_ms: Option<u64>,
}

#[derive(Clone, Debug, Default)]
pub struct VoiceState {
    pub active: bool,
    pub starting: bool,
    pub finishing: bool,
    pub transcript: String,
    pub error: String,
    pub permission: String,
    pub cancel_start: bool,
    pub esc_shortcut: bool,
    pub session: Option<VoiceSession>,
    pub generation: u64,
}

#[derive(Clone, Debug)]
pub struct LocalTurn {
    pub text: String,
    pub turn_id: Option<String>,
    pub cancelled: bool,
    pub thread_id: Option<String>,
    pub generation: u64,
}

#[derive(Clone, Debug)]
pub struct LastReply {
    pub text: String,
    pub at: u64,
    pub failed: bool,
}

#[derive(Clone, Debug, Default)]
pub struct DesktopState {
    pub delivering: bool,
    pub label: String,
    pub step: u32,
    pub total: u32,
}

pub struct Core {
    pub settings: Settings,
    pub notch: NotchInfo,
    pub shell: String,
    pub presence_view: String,
    pub hover_inside: bool,
    pub hover_rearm: bool,
    pub hover_cooldown_until: u64,
    pub switching_until: u64,
    pub focused: bool,
    pub hot_until: u64,
    pub connection: String,
    pub connection_detail: String,
    pub status: Option<Value>,
    pub goals: Vec<Value>,
    pub memories: Vec<Value>,
    pub mcp_servers: Vec<Value>,
    pub batches: Vec<Value>,
    pub events: Vec<Value>,
    pub last_reply: Option<LastReply>,
    pub notice: Option<(String, String, u64)>,
    pub local_turn: Option<LocalTurn>,
    pub prompt_queue: VecDeque<String>,
    pub seen_events: HashSet<String>,
    pub events_seeded: bool,
    pub seen_followups: HashSet<String>,
    pub followups_seeded: bool,
    pub followup_session: Option<String>,
    pub last_followup_check: u64,
    pub last_sketch_at: u64,
    pub last_knowledge_at: u64,
    pub handled_approvals: HashSet<String>,
    pub questions_drawn: HashSet<String>,
    pub voice: VoiceState,
    pub desktop: DesktopState,
    pub desktop_cancelling: bool,
    pub overlay_ready: bool,
    pub presence_active_height: f64,
    pub accepts_pointer: bool,
    pub instant_busy: bool,
    pub canvas_ready: bool,
    pub canvas_pending: Option<Value>,
    pub screen_grid: Option<crate::placement::ScreenGrid>,
    pub threads: Vec<Value>,
    pub folders: Vec<Value>,
    pub resident_thread: Option<Value>,
    pub thread_unread: u64,
    pub thread_active: u64,
    pub selected_thread_id: Option<String>,
    pub open_thread: Option<Value>,
    pub home_thread: Option<Value>,
    pub thread_sig: String,
    pub snapshot_hash: Option<u64>,
    pub cursor_active: bool,
    pub cursor_token: u64,
    pub cursor_overlay_shown: bool,
    pub cursor_system_hidden: bool,
}

impl Core {
    pub fn new(home: &PathBuf, platform: &str) -> Self {
        Self {
            settings: Settings::load(home),
            notch: NotchInfo::load(home, platform),
            shell: "compact".into(),
            presence_view: "bar".into(),
            hover_inside: false,
            hover_rearm: true,
            hover_cooldown_until: 0,
            switching_until: 0,
            focused: false,
            hot_until: 0,
            connection: "connecting".into(),
            connection_detail: String::new(),
            status: None,
            goals: Vec::new(),
            memories: Vec::new(),
            mcp_servers: Vec::new(),
            batches: Vec::new(),
            events: Vec::new(),
            last_reply: None,
            notice: None,
            local_turn: None,
            prompt_queue: VecDeque::new(),
            seen_events: HashSet::new(),
            events_seeded: false,
            seen_followups: HashSet::new(),
            followups_seeded: false,
            followup_session: None,
            last_followup_check: 0,
            last_sketch_at: 0,
            last_knowledge_at: 0,
            handled_approvals: HashSet::new(),
            questions_drawn: HashSet::new(),
            voice: VoiceState::default(),
            desktop: DesktopState::default(),
            desktop_cancelling: false,
            overlay_ready: false,
            presence_active_height: 0.0,
            accepts_pointer: false,
            instant_busy: false,
            canvas_ready: false,
            canvas_pending: None,
            screen_grid: None,
            threads: Vec::new(),
            folders: Vec::new(),
            resident_thread: None,
            thread_unread: 0,
            thread_active: 0,
            selected_thread_id: None,
            open_thread: None,
            home_thread: None,
            thread_sig: String::new(),
            snapshot_hash: None,
            cursor_active: false,
            cursor_token: 0,
            cursor_overlay_shown: false,
            cursor_system_hidden: false,
        }
    }

    pub fn active_workers(&self) -> usize {
        self.status
            .as_ref()
            .and_then(|s| s.get("workers"))
            .and_then(|w| w.as_array())
            .map(|workers| {
                workers
                    .iter()
                    .filter(|w| {
                        matches!(
                            w.get("status").and_then(|v| v.as_str()).unwrap_or("").to_lowercase().as_str(),
                            "running" | "queued" | "pending" | "waiting_approval"
                        )
                    })
                    .count()
            })
            .unwrap_or(0)
    }

    pub fn turn_running(&self) -> bool {
        self.status.as_ref().and_then(|s| s.get("turnRunning")).and_then(|v| v.as_bool()).unwrap_or(false)
    }

    pub fn is_hot(&self, now: u64) -> bool {
        self.local_turn.is_some()
            || self.desktop.delivering
            || self.turn_running()
            || self.active_workers() > 0
            || now < self.hot_until
    }

    pub fn mark_hot(&mut self, now: u64, ms: u64) {
        self.hot_until = self.hot_until.max(now + ms);
    }

    pub fn session_id(&self) -> Option<String> {
        let status = self.status.as_ref()?;
        status
            .get("sessionId")
            .or_else(|| status.get("session_id"))
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
    }

}

pub struct AppState {
    pub core: Mutex<Core>,
    pub gateway: Gateway,
    pub home: PathBuf,
    pub source_root: Mutex<PathBuf>,
    pub platform: String,
    pub open_shortcut_ok: AtomicBool,
    pub voice_shortcut_ok: AtomicBool,
}

impl AppState {
    pub fn new(gateway: Gateway, home: PathBuf, source_root: PathBuf, platform: String) -> Self {
        let core = Core::new(&home, &platform);
        Self {
            core: Mutex::new(core),
            gateway,
            home,
            source_root: Mutex::new(source_root),
            platform,
            open_shortcut_ok: AtomicBool::new(false),
            voice_shortcut_ok: AtomicBool::new(false),
        }
    }

    pub fn source_root(&self) -> PathBuf {
        self.source_root.lock().unwrap().clone()
    }
}

pub fn voice_json(state: &AppState, core: &Core) -> Value {
    let supported = state.platform == "darwin" || state.platform == "win32";
    let shortcut = if state.platform == "darwin" { "⌘⇧M" } else { "Ctrl+Shift+M" };
    let accelerator = "CommandOrControl+Shift+M";
    let v = &core.voice;
    json!({
        "supported": supported,
        "accelerator": accelerator,
        "shortcut": shortcut,
        "shortcutRegistered": state.voice_shortcut_ok.load(Ordering::Relaxed),
        "active": v.active,
        "starting": v.starting,
        "finishing": v.finishing,
        "transcript": v.transcript,
        "error": v.error,
        "permission": v.permission,
    })
}

pub fn snapshot_json(state: &AppState, core: &Core) -> Value {
    let compact = core.shell == "compact" || core.shell == "glance";
    let status = core.status.clone();
    let status_value = if compact {
        match &status {
            Some(st) => json!({
                "profile": {
                    "paused": st.pointer("/profile/paused").and_then(|v| v.as_bool()).unwrap_or(false)
                },
                "turnRunning": st.get("turnRunning").and_then(|v| v.as_bool()).unwrap_or(false)
            }),
            None => Value::Null,
        }
    } else {
        status.clone().unwrap_or(Value::Null)
    };
    let busy = core.local_turn.is_some() || core.desktop.delivering || core.instant_busy;
    let last_reply = match &core.last_reply {
        Some(r) => json!({"text": r.text, "at": r.at, "failed": r.failed}),
        None => Value::Null,
    };
    let notice = match &core.notice {
        Some((id, text, at)) => json!({"id": id, "text": text, "at": at}),
        None => Value::Null,
    };
    let desktop = json!({
        "delivering": core.desktop.delivering,
        "label": core.desktop.label,
        "step": core.desktop.step,
        "total": core.desktop.total,
    });
    let mut map = serde_json::Map::new();
    map.insert("platform".into(), json!(state.platform));
    map.insert("version".into(), json!(env!("CARGO_PKG_VERSION")));
    map.insert("gatewayOrigin".into(), json!(state.gateway.origin));
    map.insert("connection".into(), json!(core.connection));
    map.insert("connectionDetail".into(), json!(core.connection_detail));
    map.insert("status".into(), status_value);
    map.insert("voice".into(), voice_json(state, core));
    map.insert("lastReply".into(), last_reply);
    map.insert("busy".into(), json!(busy));
    map.insert("localBusy".into(), json!(core.local_turn.is_some()));
    map.insert("turnRunning".into(), json!(core.turn_running()));
    map.insert("activePrompt".into(), json!(core.local_turn.as_ref().map(|t| t.text.clone()).unwrap_or_default()));
    map.insert("desktop".into(), desktop);
    map.insert("permissions".into(), crate::native::permissions_json());
    map.insert("settings".into(), core.settings.json());
    map.insert(
        "reduceMotion".into(),
        json!(crate::windows::effective_reduce_motion(core)),
    );
    let questions = status
        .as_ref()
        .and_then(|s| s.get("questions"))
        .cloned()
        .unwrap_or_else(|| json!([]));
    map.insert("questions".into(), questions);
    map.insert("notice".into(), notice);
    map.insert("queuedCount".into(), json!(core.prompt_queue.len()));
    let active_task = core
        .threads
        .iter()
        .find(|thread| {
            matches!(
                thread.get("status").and_then(|v| v.as_str()),
                Some("working") | Some("waiting")
            )
        })
        .cloned()
        .unwrap_or(Value::Null);
    map.insert("activeTask".into(), active_task);
    map.insert("threadUnread".into(), json!(core.thread_unread));
    map.insert("threadActive".into(), json!(core.thread_active));
    if !compact {
        map.insert("threads".into(), json!(core.threads));
        map.insert("folders".into(), json!(core.folders));
        map.insert(
            "residentThread".into(),
            core.resident_thread.clone().unwrap_or(Value::Null),
        );
        map.insert("selectedThreadId".into(), json!(core.selected_thread_id));
        map.insert("openThread".into(), core.open_thread.clone().unwrap_or(Value::Null));
        map.insert("homeThread".into(), core.home_thread.clone().unwrap_or(Value::Null));
        let workers = status
            .as_ref()
            .and_then(|s| s.get("workers"))
            .cloned()
            .unwrap_or_else(|| json!([]));
        let self_model = status
            .as_ref()
            .and_then(|s| s.get("self").or_else(|| s.pointer("/life/self")))
            .cloned()
            .unwrap_or_else(|| json!({}));
        let life = status
            .as_ref()
            .and_then(|s| s.get("life"))
            .cloned()
            .unwrap_or(Value::Null);
        let initiative = status
            .as_ref()
            .and_then(|s| s.get("initiative").or_else(|| s.pointer("/life/initiative")))
            .cloned()
            .unwrap_or_else(|| json!({}));
        let shortcut = if state.open_shortcut_ok.load(Ordering::Relaxed) { "CommandOrControl+Shift+Space" } else { "unavailable" };
        map.insert("goals".into(), json!(core.goals));
        map.insert("events".into(), json!(core.events));
        map.insert("memories".into(), json!(core.memories));
        map.insert("mcpServers".into(), json!(core.mcp_servers));
        map.insert("batches".into(), json!(core.batches));
        map.insert("workers".into(), workers);
        map.insert("selfModel".into(), self_model);
        map.insert("life".into(), life);
        map.insert("initiative".into(), initiative);
        map.insert("shortcut".into(), json!(shortcut));
    }
    Value::Object(map)
}
