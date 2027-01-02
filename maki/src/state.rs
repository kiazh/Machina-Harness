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
    pub autonomy_mode: Option<String>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            notifications: true,
            launch_at_login: false,
            reduce_motion: false,
            autonomy_mode: None,
        }
    }
}

pub fn normalize_autonomy_mode(raw: &str) -> Option<String> {
    match raw.trim().to_lowercase().as_str() {
        "ask" => Some("ask".into()),
        "auto-safe" => Some("auto-safe".into()),
        "full" => Some("full".into()),
        _ => None,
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
                s.autonomy_mode = v
                    .get("autonomyMode")
                    .and_then(|x| x.as_str())
                    .and_then(normalize_autonomy_mode);
            }
        }
        s
    }

    pub fn save(&self, home: &PathBuf) {
        let value = json!({
            "notifications": self.notifications,
            "launchAtLogin": self.launch_at_login,
            "reduceMotion": self.reduce_motion,
            "autonomyMode": self.autonomy_mode,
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
            "autonomyMode": self.autonomy_mode,
        })
    }
}

#[derive(Clone, Debug)]
pub struct PermissionMemory {
    pub accessibility_granted: bool,
    pub screen_recording_granted: bool,
    pub microphone_status: String,
    pub speech_status: String,
    pub ever_accessibility: bool,
    pub ever_screen_recording: bool,
    pub ever_microphone: bool,
    pub ever_speech: bool,
    pub last_checked_at: u64,
}

impl Default for PermissionMemory {
    fn default() -> Self {
        Self {
            accessibility_granted: false,
            screen_recording_granted: false,
            microphone_status: "unknown".into(),
            speech_status: "unknown".into(),
            ever_accessibility: false,
            ever_screen_recording: false,
            ever_microphone: false,
            ever_speech: false,
            last_checked_at: 0,
        }
    }
}

fn normalize_perm_status(raw: &str) -> String {
    match raw.trim() {
        "authorized" | "denied" | "restricted" | "notDetermined" | "unavailable" => {
            raw.trim().to_string()
        }
        _ => "unknown".into(),
    }
}

impl PermissionMemory {
    pub fn load(home: &PathBuf) -> Self {
        let mut p = Self::default();
        if let Ok(text) = fs::read_to_string(home.join("maki-perms.json")) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                p.accessibility_granted =
                    v.get("accessibility").and_then(|x| x.as_bool()).unwrap_or(false);
                p.screen_recording_granted =
                    v.get("screenRecording").and_then(|x| x.as_bool()).unwrap_or(false);
                p.microphone_status = v
                    .get("microphone")
                    .and_then(|x| x.as_str())
                    .map(normalize_perm_status)
                    .unwrap_or_else(|| "unknown".into());
                p.speech_status = v
                    .get("speech")
                    .and_then(|x| x.as_str())
                    .map(normalize_perm_status)
                    .unwrap_or_else(|| "unknown".into());
                p.ever_accessibility = v
                    .pointer("/remembered/accessibility")
                    .and_then(|x| x.as_bool())
                    .unwrap_or(p.accessibility_granted);
                p.ever_screen_recording = v
                    .pointer("/remembered/screenRecording")
                    .and_then(|x| x.as_bool())
                    .unwrap_or(p.screen_recording_granted);
                p.ever_microphone = v
                    .pointer("/remembered/microphone")
                    .and_then(|x| x.as_bool())
                    .unwrap_or(p.microphone_status == "authorized");
                p.ever_speech = v
                    .pointer("/remembered/speech")
                    .and_then(|x| x.as_bool())
                    .unwrap_or(p.speech_status == "authorized");
                p.last_checked_at = v.get("lastCheckedAt").and_then(|x| x.as_u64()).unwrap_or(0);
            }
        }
        p
    }

    pub fn save(&self, home: &PathBuf) {
        let value = json!({
            "accessibility": self.accessibility_granted,
            "screenRecording": self.screen_recording_granted,
            "microphone": self.microphone_status,
            "speech": self.speech_status,
            "remembered": {
                "accessibility": self.ever_accessibility,
                "screenRecording": self.ever_screen_recording,
                "microphone": self.ever_microphone,
                "speech": self.ever_speech,
            },
            "lastCheckedAt": self.last_checked_at,
        });
        let _ = fs::create_dir_all(home);
        let path = home.join("maki-perms.json");
        let tmp = home.join(format!("maki-perms.json.{}.tmp", std::process::id()));
        if fs::write(
            &tmp,
            format!("{}\n", serde_json::to_string_pretty(&value).unwrap_or_default()),
        )
        .is_ok()
        {
            let _ = fs::rename(tmp, path);
        }
    }

    pub fn record_os_probe(&mut self, accessibility: bool, screen_recording: bool) -> bool {
        let mut changed = false;
        if self.accessibility_granted != accessibility {
            self.accessibility_granted = accessibility;
            changed = true;
        }
        if self.screen_recording_granted != screen_recording {
            self.screen_recording_granted = screen_recording;
            changed = true;
        }
        if accessibility && !self.ever_accessibility {
            self.ever_accessibility = true;
            changed = true;
        }
        if screen_recording && !self.ever_screen_recording {
            self.ever_screen_recording = true;
            changed = true;
        }
        if changed || self.last_checked_at == 0 {
            self.last_checked_at = now_ms();
        }
        changed
    }

    pub fn record_voice_status(
        &mut self,
        microphone: Option<&str>,
        speech: Option<&str>,
    ) -> bool {
        let mut changed = false;
        if let Some(raw) = microphone {
            let norm = normalize_perm_status(raw);
            if self.microphone_status != norm {
                self.microphone_status = norm.clone();
                changed = true;
            }
            if norm == "authorized" && !self.ever_microphone {
                self.ever_microphone = true;
                changed = true;
            }
        }
        if let Some(raw) = speech {
            let norm = normalize_perm_status(raw);
            if self.speech_status != norm {
                self.speech_status = norm.clone();
                changed = true;
            }
            if norm == "authorized" && !self.ever_speech {
                self.ever_speech = true;
                changed = true;
            }
        }
        if changed || self.last_checked_at == 0 {
            self.last_checked_at = now_ms();
        }
        changed
    }

    pub fn snapshot_value(
        &self,
        accessibility: bool,
        screen_recording: bool,
        platform: &str,
    ) -> Value {
        let mic = if self.microphone_status != "unknown" {
            self.microphone_status.as_str()
        } else if platform == "win32" {
            "authorized"
        } else if self.ever_microphone {
            "authorized"
        } else {
            "notDetermined"
        };
        let speech = if self.speech_status != "unknown" {
            self.speech_status.as_str()
        } else if platform == "win32" {
            "authorized"
        } else if self.ever_speech {
            "authorized"
        } else {
            "notDetermined"
        };
        let mic_ready = mic == "authorized";
        let speech_ready = speech == "authorized";
        let all_ready = accessibility && screen_recording && mic_ready && speech_ready;
        json!({
            "accessibility": accessibility,
            "screenRecording": screen_recording,
            "desktopReady": accessibility,
            "microphone": mic,
            "speech": speech,
            "microphoneReady": mic_ready,
            "speechReady": speech_ready,
            "allReady": all_ready,
            "remembered": {
                "accessibility": self.ever_accessibility || accessibility,
                "screenRecording": self.ever_screen_recording || screen_recording,
                "microphone": self.ever_microphone || mic_ready,
                "speech": self.ever_speech || speech_ready,
            },
            "needsReset": {
                "accessibility": self.ever_accessibility && !accessibility,
                "screenRecording": self.ever_screen_recording && !screen_recording,
                "microphone": self.ever_microphone && (mic == "denied" || mic == "restricted"),
                "speech": self.ever_speech && (speech == "denied" || speech == "restricted"),
            },
            "lastCheckedAt": self.last_checked_at,
        })
    }
}

pub const NOTCH_EAR_WIDTH: f64 = 36.0;

#[derive(Clone, Debug)]
pub struct NotchInfo {
    pub has_notch: bool,
    pub hardware_width: f64,
    pub ear_width: f64,
    pub width: f64,
    pub height: f64,
    pub radius: f64,
    pub top_gap: f64,
}

impl NotchInfo {
    pub fn default_for(platform: &str) -> Self {
        if platform == "win32" {
            Self {
                has_notch: false,
                hardware_width: 0.0,
                ear_width: 0.0,
                width: 148.0,
                height: 34.0,
                radius: 17.0,
                top_gap: 7.0,
            }
        } else {
            Self {
                has_notch: false,
                hardware_width: 0.0,
                ear_width: 0.0,
                width: 156.0,
                height: 32.0,
                radius: 16.0,
                top_gap: 0.0,
            }
        }
    }

    pub fn from_measurement(
        has_notch: bool,
        hardware_width: f64,
        height: f64,
        ear_width: f64,
    ) -> Self {
        let clamped_h = height.round().clamp(24.0, 64.0);
        if has_notch {
            let hw = hardware_width.round().clamp(140.0, 380.0);
            let ear = if ear_width >= 20.0 {
                ear_width.round().clamp(24.0, 56.0)
            } else {
                NOTCH_EAR_WIDTH
            };
            let total_w = (hw + ear * 2.0).clamp(212.0, 520.0);
            Self {
                has_notch: true,
                hardware_width: hw,
                ear_width: ear,
                width: total_w,
                height: clamped_h,
                radius: (clamped_h * 0.36).round().clamp(11.0, 16.0),
                top_gap: 0.0,
            }
        } else {
            Self {
                has_notch: false,
                hardware_width: 0.0,
                ear_width: 0.0,
                width: 156.0,
                height: clamped_h,
                radius: 16.0,
                top_gap: 0.0,
            }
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
                    if has_notch {
                        let ear = v
                            .get("earWidth")
                            .and_then(|x| x.as_f64())
                            .unwrap_or(NOTCH_EAR_WIDTH);
                        // Legacy maki-screen.json saved the raw physical cutout
                        // as `width` without `hardwareNotchWidth`; upgrade it
                        // immediately so eyes wrap around the Apple notch.
                        let hw = v
                            .get("hardwareNotchWidth")
                            .and_then(|x| x.as_f64())
                            .filter(|&w| w >= 120.0)
                            .unwrap_or(width);
                        info = Self::from_measurement(true, hw, height, ear);
                    } else {
                        info = Self::from_measurement(false, 0.0, height, 0.0);
                    }
                }
            }
        }
        info
    }

    pub fn save(&self, home: &PathBuf) {
        let value = json!({
            "hasNotch": self.has_notch,
            "hardwareNotchWidth": self.hardware_width.round(),
            "earWidth": self.ear_width.round(),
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
    pub continuous: bool,
    pub starting: bool,
    pub finishing: bool,
    pub transcript: String,
    pub last_utterance_seq: u64,
    pub last_sent_text: String,
    pub last_sent_at: u64,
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
    pub perms: PermissionMemory,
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
    pub mcp_catalog: Vec<Value>,
    pub providers: Vec<Value>,
    pub models: Vec<Value>,
    pub models_provider: String,
    pub models_error: String,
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
    pub thread_sig: Option<u64>,
    pub snapshot_hash: Option<u64>,
    pub cursor_active: bool,
    pub cursor_token: u64,
    pub cursor_overlay_shown: bool,
    pub cursor_system_hidden: bool,
}

impl Core {
    pub fn new(home: &PathBuf, platform: &str) -> Self {
        let mut perms = PermissionMemory::load(home);
        let (acc, scr) = crate::native::os_permissions();
        if perms.record_os_probe(acc, scr) {
            perms.save(home);
        }
        Self {
            settings: Settings::load(home),
            perms,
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
            mcp_catalog: Vec::new(),
            providers: Vec::new(),
            models: Vec::new(),
            models_provider: String::new(),
            models_error: String::new(),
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
            thread_sig: None,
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
        "continuous": v.continuous,
        "starting": v.starting,
        "finishing": v.finishing,
        "transcript": v.transcript,
        "lastUtteranceSeq": v.last_utterance_seq,
        "lastSentText": v.last_sent_text,
        "lastSentAt": v.last_sent_at,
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
    map.insert("permissions".into(), crate::native::permissions_snapshot(state, core));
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
        let grants = status
            .as_ref()
            .and_then(|s| s.get("grants"))
            .cloned()
            .unwrap_or_else(|| json!([]));
        let approval_cards = status
            .as_ref()
            .and_then(|s| s.get("approvalCards"))
            .cloned()
            .unwrap_or_else(|| json!([]));
        let shortcut = if state.open_shortcut_ok.load(Ordering::Relaxed) { "CommandOrControl+Shift+Space" } else { "unavailable" };
        map.insert("goals".into(), json!(core.goals));
        map.insert("events".into(), json!(core.events));
        map.insert("memories".into(), json!(core.memories));
        map.insert("mcpServers".into(), json!(core.mcp_servers));
        map.insert("mcpCatalog".into(), json!(core.mcp_catalog));
        map.insert("providers".into(), json!(core.providers));
        map.insert("models".into(), json!(core.models));
        map.insert("modelsProvider".into(), json!(core.models_provider));
        map.insert("modelsError".into(), json!(core.models_error));
        map.insert("batches".into(), json!(core.batches));
        map.insert("workers".into(), workers);
        map.insert("grants".into(), grants);
        map.insert("approvalCards".into(), approval_cards);
        map.insert("selfModel".into(), self_model);
        map.insert("life".into(), life);
        map.insert("initiative".into(), initiative);
        map.insert("shortcut".into(), json!(shortcut));
    }
    Value::Object(map)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_persist_autonomy_mode_across_reload() {
        let dir = std::env::temp_dir().join(format!(
            "maki-settings-test-{}-{}",
            std::process::id(),
            now_ms()
        ));
        let mut settings = Settings::default();
        settings.autonomy_mode = normalize_autonomy_mode("FULL");
        settings.notifications = false;
        settings.save(&dir);

        let loaded = Settings::load(&dir);
        assert_eq!(loaded.autonomy_mode.as_deref(), Some("full"));
        assert!(!loaded.notifications);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn permission_memory_persists_grants_and_flags_os_tcc_reset() {
        let dir = std::env::temp_dir().join(format!(
            "maki-perms-test-{}-{}",
            std::process::id(),
            now_ms()
        ));
        let mut mem = PermissionMemory::default();
        assert!(mem.record_os_probe(true, true));
        assert!(mem.record_voice_status(Some("authorized"), Some("authorized")));
        mem.save(&dir);

        // Reload simulates app restart: remembered permissions stay intact.
        let reloaded = PermissionMemory::load(&dir);
        let snap_ok = reloaded.snapshot_value(true, true, "darwin");
        assert_eq!(snap_ok["allReady"], json!(true));
        assert_eq!(snap_ok["microphone"], json!("authorized"));
        assert_eq!(snap_ok["speech"], json!("authorized"));
        assert_eq!(snap_ok["remembered"]["accessibility"], json!(true));
        assert_eq!(snap_ok["needsReset"]["accessibility"], json!(false));

        // If macOS later drops Accessibility, Maki flags needsReset instead of amnesia.
        let snap_reset = reloaded.snapshot_value(false, true, "darwin");
        assert_eq!(snap_reset["accessibility"], json!(false));
        assert_eq!(snap_reset["remembered"]["accessibility"], json!(true));
        assert_eq!(snap_reset["needsReset"]["accessibility"], json!(true));
        assert_eq!(snap_reset["allReady"], json!(false));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn notch_info_wraps_eye_wings_outside_physical_apple_notch() {
        let info = NotchInfo::from_measurement(true, 196.0, 38.0, NOTCH_EAR_WIDTH);
        assert!(info.has_notch);
        assert_eq!(info.hardware_width, 196.0);
        assert_eq!(info.ear_width, 36.0);
        // Total pill must extend outside BOTH sides of the physical cutout.
        assert_eq!(info.width, 268.0);
        let left_eye_x = info.ear_width * 0.5;
        let right_eye_x = info.width - info.ear_width * 0.5;
        let cutout_left = info.ear_width;
        let cutout_right = info.width - info.ear_width;
        assert!(left_eye_x < cutout_left - 10.0, "left eye must sit outside the physical notch");
        assert!(right_eye_x > cutout_right + 10.0, "right eye must sit outside the physical notch");
    }

    #[test]
    fn legacy_maki_screen_cache_upgrades_to_wrap_physical_notch() {
        let dir = std::env::temp_dir().join(format!(
            "maki-screen-upgrade-{}-{}",
            std::process::id(),
            now_ms()
        ));
        fs::create_dir_all(&dir).unwrap();
        // Legacy format wrote raw physical cutout width with no hardwareNotchWidth.
        fs::write(
            dir.join("maki-screen.json"),
            r#"{"hasNotch":true,"width":200,"height":37,"radius":13,"topGap":0}"#,
        )
        .unwrap();
        let loaded = NotchInfo::load(&dir, "darwin");
        assert!(loaded.has_notch);
        assert_eq!(loaded.hardware_width, 200.0);
        assert_eq!(loaded.ear_width, NOTCH_EAR_WIDTH);
        assert_eq!(loaded.width, 272.0);
        let _ = fs::remove_dir_all(&dir);
    }
}
