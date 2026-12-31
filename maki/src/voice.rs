use crate::state::{now_ms, AppState, VoiceSession};
use crate::windows::{collapse_panel, emit_snapshot, set_notice, show_glance};
use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Manager};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

fn plist() -> &'static str {
    r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleExecutable</key><string>MakiVoice</string>
  <key>CFBundleIdentifier</key><string>com.machina.maki.voice</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>Maki Voice</string>
  <key>CFBundleDisplayName</key><string>Maki Voice</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Maki listens only while you use the voice shortcut.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Maki turns your speech into text on this Mac.</string>
</dict>
</plist>
"#
}

fn mtime_secs(path: &Path) -> u64 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

static VOICE_BUILD_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

pub fn ensure_voice_ready(state: &AppState) -> Result<PathBuf, String> {
    let _build_guard = VOICE_BUILD_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    if state.platform == "win32" {
        let script = state.source_root().join("native").join("windows").join("MakiVoice.ps1");
        if !script.exists() {
            return Err("MakiVoice.ps1 is missing".into());
        }
        return Ok(script);
    }
    if state.platform != "darwin" {
        return Err("Voice input is not supported on this platform.".into());
    }
    let app_dir = state.home.join("maki-bin").join("MakiVoice.app");
    let contents = app_dir.join("Contents");
    let binary = contents.join("MacOS").join("MakiVoice");
    let plist_path = contents.join("Info.plist");
    let signature = contents.join("_CodeSignature").join("CodeResources");
    fs::create_dir_all(binary.parent().unwrap()).map_err(|e| e.to_string())?;
    let wanted_plist = plist();
    let current_plist = fs::read_to_string(&plist_path).unwrap_or_default();
    if current_plist != wanted_plist {
        fs::write(&plist_path, wanted_plist).map_err(|e| e.to_string())?;
    }
    let source = state.source_root().join("native").join("macos").join("MakiVoice.swift");
    let mut rebuild = current_plist != wanted_plist || !signature.exists() || !binary.exists();
    if !rebuild {
        if mtime_secs(&binary) < mtime_secs(&source) || fs::metadata(&binary).map(|m| m.len() < 10_000).unwrap_or(true) {
            rebuild = true;
        }
    }
    if rebuild {
        let output = Command::new("/usr/bin/swiftc")
            .args([
                "-O",
                "-swift-version",
                "5",
                "-framework",
                "Speech",
                "-framework",
                "AVFoundation",
                "-framework",
                "AppKit",
                source.to_string_lossy().as_ref(),
                "-o",
                binary.to_string_lossy().as_ref(),
            ])
            .output()
            .map_err(|e| format!("swiftc failed to start: {e}"))?;
        if !output.status.success() {
            return Err(format!(
                "swiftc failed: {}",
                String::from_utf8_lossy(&output.stderr).chars().rev().take(300).collect::<String>().chars().rev().collect::<String>()
            ));
        }
        let _ = Command::new("/usr/bin/codesign")
            .args(["--force", "--sign", "-", app_dir.to_string_lossy().as_ref()])
            .output();
    }
    Ok(app_dir)
}

fn cleanup_session(session: &VoiceSession) {
    let _ = fs::remove_dir_all(&session.dir);
}

fn kill_helper(session: &VoiceSession, platform: &str) {
    if platform == "darwin" {
        if let Ok(mut child) = Command::new("/usr/bin/pkill")
            .args(["-f", session.out_path.to_string_lossy().as_ref()])
            .spawn()
        {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    } else if platform == "win32" {
        // The PowerShell helper records its own PID next to the out file
        // (``<out>.pid``). Killing by PID avoids CommandLine wildcard patterns
        // that broke on backslashes, brackets, or quotes in user paths.
        let mut pid_os = session.out_path.as_os_str().to_os_string();
        pid_os.push(".pid");
        let pid_path = PathBuf::from(pid_os);
        let Ok(raw) = fs::read_to_string(&pid_path) else { return };
        let pid = raw.trim();
        if pid.is_empty() || pid.len() > 10 || !pid.chars().all(|ch| ch.is_ascii_digit()) {
            return;
        }
        if let Ok(mut child) = Command::new("taskkill")
            .args(["/PID", pid, "/T", "/F"])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn()
        {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
}

fn register_escape(app: &AppHandle, state: &Arc<AppState>) {
    if state.core.lock().unwrap().voice.esc_shortcut {
        return;
    }
    let result = app.global_shortcut().on_shortcut("Escape", |app, _shortcut, event| {
        if event.state() != ShortcutState::Pressed {
            return;
        }
        let state = app.state::<Arc<AppState>>().inner().clone();
        voice_cancel(app, &state);
    });
    match result {
        Ok(_) => {
            state.core.lock().unwrap().voice.esc_shortcut = true;
        }
        Err(error) => crate::native::log(state, &format!("voice escape shortcut failed: {error}")),
    }
}

fn unregister_escape(app: &AppHandle, state: &Arc<AppState>) {
    let registered = {
        let mut core = state.core.lock().unwrap();
        let registered = core.voice.esc_shortcut;
        core.voice.esc_shortcut = false;
        registered
    };
    if registered {
        let _ = app.global_shortcut().unregister("Escape");
    }
}

fn reset_voice(core: &mut crate::state::Core) {
    core.voice.active = false;
    core.voice.starting = false;
    core.voice.finishing = false;
    core.voice.transcript.clear();
    core.voice.permission.clear();
}

pub fn voice_start(app: &AppHandle, state: &Arc<AppState>) {
    let supported = state.platform == "darwin" || state.platform == "win32";
    if !supported {
        set_notice(app, state, "Voice input is not available on this platform.", 5000);
        return;
    }
    let generation = {
        let mut core = state.core.lock().unwrap();
        if core.voice.active {
            return;
        }
        reset_voice(&mut core);
        let generation = core.voice.generation.wrapping_add(1).max(1);
        core.voice.generation = generation;
        core.voice.active = true;
        core.voice.starting = true;
        core.voice.error.clear();
        core.voice.cancel_start = false;
        core.voice.session = None;
        generation
    };
    register_escape(app, state);
    crate::placement::prefetch(state);
    show_glance(app, state);
    emit_snapshot(app, state);
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        let current = |state: &AppState| -> bool {
            let core = state.core.lock().unwrap();
            core.voice.generation == generation && core.voice.active && !core.voice.cancel_start
        };
        let helper = match ensure_voice_ready(&state) {
            Ok(path) => path,
            Err(error) => {
                if !current(&state) {
                    return;
                }
                crate::native::log(&state, &format!("voice build failed: {error}"));
                finish_voice(&app, &state, Err(("Voice input is not available on this device.".into(), String::new())));
                return;
            }
        };
        if !current(&state) {
            return;
        }
        let dir = state.home.join("voice").join(format!("{}-{}-{}", now_ms(), std::process::id(), generation));
        if fs::create_dir_all(&dir).is_err() {
            if current(&state) {
                finish_voice(&app, &state, Err(("Could not start voice input.".into(), String::new())));
            }
            return;
        }
        if !current(&state) {
            let _ = fs::remove_dir_all(&dir);
            return;
        }
        let out_path = dir.join("out.json");
        let stop_path = dir.join("stop.flag");
        let spawned = if state.platform == "darwin" {
            Command::new("/usr/bin/open")
                .args([
                    "-n",
                    "-a",
                    helper.to_string_lossy().as_ref(),
                    "--args",
                    "--out",
                    out_path.to_string_lossy().as_ref(),
                    "--stop",
                    stop_path.to_string_lossy().as_ref(),
                    "--max-seconds",
                    "30",
                    "--silence",
                    "1.5",
                ])
                .spawn()
        } else {
            Command::new("powershell.exe")
                .args([
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    helper.to_string_lossy().as_ref(),
                    "-Out",
                    out_path.to_string_lossy().as_ref(),
                    "-Stop",
                    stop_path.to_string_lossy().as_ref(),
                    "-MaxSeconds",
                    "30",
                    "-SilenceSeconds",
                    "1.5",
                ])
                .spawn()
        };
        match spawned {
            Ok(mut child) => {
                std::thread::spawn(move || {
                    let _ = child.wait();
                });
            }
            Err(error) => {
                let _ = fs::remove_dir_all(&dir);
                if current(&state) {
                    finish_voice(&app, &state, Err((format!("Could not start voice input: {error}"), String::new())));
                }
                return;
            }
        }
        let session = VoiceSession { dir, out_path, stop_path, started_ms: now_ms(), stop_requested_ms: None };
        let registered = {
            let mut core = state.core.lock().unwrap();
            if core.voice.generation == generation && core.voice.active && !core.voice.cancel_start {
                core.voice.session = Some(session.clone());
                true
            } else {
                false
            }
        };
        if !registered {
            // Stopped while the helper was starting: never let a stale start
            // overwrite or run beside a newer voice session.
            kill_helper(&session, &state.platform);
            cleanup_session(&session);
            return;
        }
        emit_snapshot(&app, &state);
    });
}

pub fn voice_stop(app: &AppHandle, state: &Arc<AppState>) {
    let mut finish_now_cancel = false;
    {
        let mut core = state.core.lock().unwrap();
        if !core.voice.active {
            return;
        }
        if core.voice.starting && core.voice.session.is_none() {
            core.voice.cancel_start = true;
            reset_voice(&mut core);
            finish_now_cancel = true;
        } else if let Some(session) = core.voice.session.as_mut() {
            let _ = fs::write(&session.stop_path, "stop\n");
            session.stop_requested_ms = Some(now_ms());
            core.voice.finishing = true;
        }
    }
    if finish_now_cancel {
        unregister_escape(app, state);
        emit_snapshot(app, state);
        if state.core.lock().unwrap().shell == "glance" {
            collapse_panel(app, state);
        }
    } else {
        emit_snapshot(app, state);
    }
}

pub fn voice_cancel(app: &AppHandle, state: &Arc<AppState>) {
    unregister_escape(app, state);
    let session = {
        let mut core = state.core.lock().unwrap();
        core.voice.cancel_start = true;
        let session = core.voice.session.take();
        reset_voice(&mut core);
        core.voice.error.clear();
        session
    };
    if let Some(session) = session {
        kill_helper(&session, &state.platform);
        cleanup_session(&session);
    }
    emit_snapshot(app, state);
    if state.core.lock().unwrap().shell == "glance" {
        collapse_panel(app, state);
    }
}

pub fn toggle_voice(app: &AppHandle, state: &Arc<AppState>) {
    let active = state.core.lock().unwrap().voice.active;
    if active {
        voice_stop(app, state);
    } else {
        voice_start(app, state);
    }
}

fn finish_voice(app: &AppHandle, state: &Arc<AppState>, result: Result<String, (String, String)>) {
    unregister_escape(app, state);
    let session = {
        let mut core = state.core.lock().unwrap();
        let session = core.voice.session.take();
        reset_voice(&mut core);
        match &result {
            Err((error, permission)) => {
                core.voice.error = error.clone();
                core.voice.permission = permission.clone();
            }
            Ok(_) => core.voice.error.clear(),
        }
        session
    };
    if let Some(session) = session {
        cleanup_session(&session);
    }
    match result {
        Err((error, permission)) => {
            let suffix = if permission.is_empty() { "" } else { " Allow it in System Settings." };
            let text = format!("{}{}", truncate(&error, 130), suffix);
            set_notice(app, state, &text, 9000);
            emit_snapshot(app, state);
            let app = app.clone();
            let state = state.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(6500));
                if state.core.lock().unwrap().shell == "glance" {
                    collapse_panel(&app, &state);
                }
            });
        }
        Ok(transcript) => {
            let trimmed = transcript.trim().to_string();
            if trimmed.is_empty() {
                set_notice(app, state, "Didn’t catch that. Try again.", 3500);
                emit_snapshot(app, state);
                let app = app.clone();
                let state = state.clone();
                thread::spawn(move || {
                    thread::sleep(Duration::from_millis(3000));
                    if state.core.lock().unwrap().shell == "glance" {
                        collapse_panel(&app, &state);
                    }
                });
            } else {
                {
                    let mut core = state.core.lock().unwrap();
                    core.notice = None;
                }
                show_glance(app, state);
                emit_snapshot(app, state);
                crate::turns::submit_prompt(app, state, trimmed);
            }
        }
    }
}

pub fn shutdown(state: &Arc<AppState>) {
    let session = {
        let mut core = state.core.lock().unwrap();
        core.voice.cancel_start = true;
        let session = core.voice.session.take();
        reset_voice(&mut core);
        session
    };
    if let Some(session) = session {
        kill_helper(&session, &state.platform);
        cleanup_session(&session);
    }
}

fn truncate(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        text.to_string()
    } else {
        let mut out: String = text.chars().take(max.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

pub fn voice_tick(app: &AppHandle, state: &Arc<AppState>) {
    let now = now_ms();
    let (session, phase) = {
        let core = state.core.lock().unwrap();
        let Some(session) = core.voice.session.clone() else { return };
        (
            session,
            (
                core.voice.starting,
                core.voice.finishing,
                core.voice.transcript.clone(),
                core.voice.session.as_ref().and_then(|s| s.stop_requested_ms),
            ),
        )
    };
    let payload = fs::read_to_string(&session.out_path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    let Some(payload) = payload else {
        if let Some(stop_at) = phase.3 {
            if now.saturating_sub(stop_at) > 4200 {
                kill_helper(&session, &state.platform);
                let transcript = phase.2.clone();
                if transcript.is_empty() {
                    finish_voice(app, state, Err(("Voice input timed out.".into(), String::new())));
                } else {
                    finish_voice(app, state, Ok(transcript));
                }
                return;
            }
        }
        if now.saturating_sub(session.started_ms) > 45_000 {
            kill_helper(&session, &state.platform);
            finish_voice(app, state, Err(("Voice helper did not start.".into(), String::new())));
        }
        return;
    };
    let state_name = payload.get("state").and_then(|v| v.as_str()).unwrap_or("");
    let text = payload.get("transcript").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if now.saturating_sub(session.started_ms) > 55_000 {
        kill_helper(&session, &state.platform);
        let transcript = if text.is_empty() { phase.2.clone() } else { text };
        if transcript.is_empty() {
            finish_voice(app, state, Err(("Voice input timed out.".into(), String::new())));
        } else {
            finish_voice(app, state, Ok(transcript));
        }
        return;
    }
    if let Some(stop_at) = phase.3 {
        if now.saturating_sub(stop_at) > 4200 {
            kill_helper(&session, &state.platform);
            let transcript = if text.is_empty() { phase.2.clone() } else { text };
            if transcript.is_empty() {
                finish_voice(app, state, Err(("Voice input timed out.".into(), String::new())));
            } else {
                finish_voice(app, state, Ok(transcript));
            }
            return;
        }
    }
    match state_name {
        "done" => {
            let final_text = if text.is_empty() { phase.2 } else { text };
            finish_voice(app, state, Ok(final_text));
        }
        "error" => {
            let error = payload.get("error").and_then(|v| v.as_str()).unwrap_or("Voice input failed.").to_string();
            let permission = payload.get("permission").and_then(|v| v.as_str()).unwrap_or("").to_string();
            finish_voice(app, state, Err((error, permission)));
        }
        "starting" | "listening" | "finishing" => {
            let mut changed = false;
            {
                let mut core = state.core.lock().unwrap();
                let starting = state_name == "starting";
                let finishing = state_name == "finishing";
                if core.voice.starting != starting {
                    core.voice.starting = starting;
                    changed = true;
                }
                if core.voice.finishing != finishing {
                    core.voice.finishing = finishing;
                    changed = true;
                }
                if !text.is_empty() && core.voice.transcript != text {
                    core.voice.transcript = text;
                    changed = true;
                }
            }
            if changed {
                emit_snapshot(app, state);
            }
        }
        _ => {}
    }
}
