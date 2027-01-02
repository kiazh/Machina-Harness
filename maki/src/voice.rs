use crate::state::{now_ms, AppState, VoiceSession};
use crate::windows::{collapse_panel, emit_snapshot, set_notice, show_glance};
use serde_json::Value;
use std::fs;
use std::path::PathBuf;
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
  <key>CFBundleIconFile</key><string>Maki.icns</string>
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

pub fn ensure_voice_ready(state: &AppState) -> Result<PathBuf, String> {
    #[cfg(target_os = "macos")]
    let _build_guard = crate::native::SWIFT_BUILD_LOCK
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
    let resources_dir = contents.join("Resources");
    let icon_dest = resources_dir.join("Maki.icns");
    let signature = contents.join("_CodeSignature").join("CodeResources");
    let stamp = contents.join(".maki-source.sha256");
    fs::create_dir_all(binary.parent().unwrap()).map_err(|e| e.to_string())?;
    let icon_src = state.source_root().join("assets").join("Maki.icns");
    if icon_src.is_file() && !icon_dest.is_file() {
        let _ = fs::create_dir_all(&resources_dir);
        let _ = fs::copy(&icon_src, &icon_dest);
    }
    let wanted_plist = plist();
    let current_plist = fs::read_to_string(&plist_path).unwrap_or_default();
    let source = state.source_root().join("native").join("macos").join("MakiVoice.swift");
    let source_bytes = fs::read(&source).map_err(|_| "MakiVoice.swift is missing".to_string())?;
    let mut hash_input = Vec::with_capacity(source_bytes.len() + wanted_plist.len() + 24);
    hash_input.extend_from_slice(b"maki-voice-v2\0");
    hash_input.extend_from_slice(wanted_plist.as_bytes());
    hash_input.push(0);
    hash_input.extend_from_slice(&source_bytes);
    let expected_hash = crate::native::sha256_hex(&hash_input);
    let rebuild = current_plist != wanted_plist
        || crate::native::helper_needs_rebuild(
            &binary,
            &stamp,
            &expected_hash,
            10_000,
            Some(&signature),
        );
    if rebuild {
        if current_plist != wanted_plist {
            fs::write(&plist_path, wanted_plist).map_err(|e| e.to_string())?;
        }
        let mod_cache = state.home.join("cache").join("swift-module-cache");
        let _ = fs::create_dir_all(&mod_cache);
        let output = Command::new("/usr/bin/swiftc")
            .args([
                "-O",
                "-swift-version",
                "5",
                "-module-cache-path",
                mod_cache.to_string_lossy().as_ref(),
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
        // Stable identifier-based designated requirement keeps macOS TCC
        // Microphone & Speech Recognition grants intact across upgrades.
        let _ = Command::new("/usr/bin/codesign")
            .args([
                "--force",
                "--deep",
                "--sign",
                "-",
                "--identifier",
                "com.machina.maki.voice",
                "--requirements",
                "=designated => identifier \"com.machina.maki.voice\"",
                app_dir.to_string_lossy().as_ref(),
            ])
            .output();
        crate::native::write_stamp(&stamp, &expected_hash);
    }
    Ok(app_dir)
}

/// Read-only probe of Microphone and Speech Recognition authorization without
/// showing any system permission prompt.
pub fn probe_voice_permissions(state: &AppState, build_if_missing: bool) -> Option<(String, String)> {
    run_voice_permission_flag(state, "--check-permissions", build_if_missing)
}

/// Request native macOS Microphone + Speech Recognition authorization dialogs
/// when status is `notDetermined`, returning the updated statuses immediately.
pub fn request_voice_permissions(state: &AppState) -> Option<(String, String)> {
    if state.platform == "darwin" {
        run_voice_permission_flag(state, "--request-permissions", true)
    } else {
        probe_voice_permissions(state, false)
    }
}

fn run_voice_permission_flag(
    state: &AppState,
    mac_flag: &str,
    build_if_missing: bool,
) -> Option<(String, String)> {
    let output = if state.platform == "darwin" {
        let binary = state
            .home
            .join("maki-bin")
            .join("MakiVoice.app")
            .join("Contents")
            .join("MacOS")
            .join("MakiVoice");
        if build_if_missing {
            if ensure_voice_ready(state).is_err() || !binary.is_file() {
                return None;
            }
        } else if !binary.is_file() {
            return None;
        }
        Command::new(&binary)
            .arg(mac_flag)
            .output()
            .ok()?
    } else if state.platform == "win32" {
        let script = state.source_root().join("native").join("windows").join("MakiVoice.ps1");
        if !script.is_file() {
            return None;
        }
        let mut cmd = Command::new("powershell.exe");
        cmd.args([
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            script.to_string_lossy().as_ref(),
            "-CheckPermissions",
        ]);
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        cmd.output().ok()?
    } else {
        return None;
    };
    if !output.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&output.stdout);
    for line in text.lines().rev() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        if let Ok(parsed) = serde_json::from_str::<Value>(trimmed) {
            let mic = parsed.get("microphone").and_then(|v| v.as_str()).unwrap_or("unknown");
            let speech = parsed.get("speech").and_then(|v| v.as_str()).unwrap_or("unknown");
            return Some((mic.to_string(), speech.to_string()));
        }
    }
    None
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
        let mut cmd = Command::new("taskkill");
        cmd.args(["/PID", pid, "/T", "/F"])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        if let Ok(mut child) = cmd.spawn() {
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
    core.voice.continuous = false;
    core.voice.starting = false;
    core.voice.finishing = false;
    core.voice.transcript.clear();
    core.voice.last_utterance_seq = 0;
    core.voice.permission.clear();
}

fn is_voice_exit_phrase(text: &str) -> bool {
    let cleaned: String = text
        .trim()
        .to_lowercase()
        .chars()
        .map(|c| if c.is_alphanumeric() || c.is_whitespace() { c } else { ' ' })
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    matches!(
        cleaned.as_str(),
        "exit voice"
            | "exit voice mode"
            | "end voice"
            | "end voice mode"
            | "leave voice"
            | "leave voice mode"
            | "stop listening"
            | "turn off voice"
            | "turn off mic"
            | "close mic"
            | "mute mic"
            | "hang up"
            | "bye maki"
            | "goodbye maki"
    )
}

fn extract_committed_utterance(payload: &Value, last_seq: u64) -> Option<(u64, String)> {
    let seq = payload.get("utteranceSeq").and_then(|v| v.as_u64()).unwrap_or(0);
    if seq <= last_seq {
        return None;
    }
    let text = payload
        .get("utterance")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if text.is_empty() {
        return None;
    }
    Some((seq, text))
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
        core.voice.continuous = true;
        core.voice.starting = true;
        core.voice.last_utterance_seq = 0;
        core.voice.last_sent_text.clear();
        core.voice.last_sent_at = 0;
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
                    "1.1",
                    "--continuous",
                ])
                .spawn()
        } else {
            let mut cmd = Command::new("powershell.exe");
            cmd.args([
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
                "1.1",
                "-Continuous",
            ])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
            #[cfg(target_os = "windows")]
            {
                use std::os::windows::process::CommandExt;
                cmd.creation_flags(0x08000000);
            }
            cmd.spawn()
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
    let (active, has_pending_speech) = {
        let core = state.core.lock().unwrap();
        (core.voice.active, !core.voice.transcript.trim().is_empty())
    };
    if active {
        if has_pending_speech {
            voice_stop(app, state);
        } else {
            voice_cancel(app, state);
        }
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
    let (session, phase, continuous, last_seq) = {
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
            core.voice.continuous,
            core.voice.last_utterance_seq,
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
    let is_continuous = continuous
        || payload.get("continuous").and_then(|v| v.as_bool()).unwrap_or(false);
    if !is_continuous && now.saturating_sub(session.started_ms) > 55_000 {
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
    // In continuous conversational voice mode, committed utterances arrive via
    // utteranceSeq without closing the mic; dispatch immediately (or steer a
    // live turn/worker) and stay listening for the next sentence.
    if let Some((seq, utterance)) = extract_committed_utterance(&payload, last_seq) {
        if is_voice_exit_phrase(&utterance) {
            voice_cancel(app, state);
            set_notice(app, state, "Voice off.", 2200);
            return;
        }
        {
            let mut core = state.core.lock().unwrap();
            core.voice.last_utterance_seq = seq;
            core.voice.transcript = text.clone();
            core.voice.last_sent_text = utterance.clone();
            core.voice.last_sent_at = now;
            core.notice = None;
            core.mark_hot(now, 25_000);
        }
        emit_snapshot(app, state);
        crate::turns::submit_prompt(app, state, utterance);
        return;
    }
    match state_name {
        "done" => {
            if is_continuous && text.is_empty() {
                // Clean exit after user stopped live voice mode with nothing pending.
                voice_cancel(app, state);
                return;
            }
            let final_text = if text.is_empty() { phase.2 } else { text };
            finish_voice(app, state, Ok(final_text));
        }
        "error" => {
            let error = payload.get("error").and_then(|v| v.as_str()).unwrap_or("Voice input failed.").to_string();
            let permission = payload.get("permission").and_then(|v| v.as_str()).unwrap_or("").to_string();
            if permission == "microphone" || permission == "speech" {
                let mut core = state.core.lock().unwrap();
                let changed = if permission == "microphone" {
                    core.perms.record_voice_status(Some("denied"), None)
                } else {
                    core.perms.record_voice_status(None, Some("denied"))
                };
                if changed {
                    core.perms.save(&state.home);
                }
            }
            finish_voice(app, state, Err((error, permission)));
        }
        "starting" | "listening" | "finishing" => {
            let mut changed = false;
            {
                let mut core = state.core.lock().unwrap();
                if state_name == "listening" {
                    if core.perms.record_voice_status(Some("authorized"), Some("authorized")) {
                        core.perms.save(&state.home);
                        changed = true;
                    }
                }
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
                if core.voice.transcript != text {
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn voice_exit_phrases_match_explicit_commands_only() {
        assert!(is_voice_exit_phrase("exit voice mode"));
        assert!(is_voice_exit_phrase("Stop listening."));
        assert!(is_voice_exit_phrase("hang up!"));
        assert!(is_voice_exit_phrase("bye maki"));
        assert!(!is_voice_exit_phrase("play marvel rivals for me"));
        assert!(!is_voice_exit_phrase("oh lol idk if this is against tos"));
        assert!(!is_voice_exit_phrase("stop the worker"));
    }

    #[test]
    fn continuous_utterance_extraction_advances_monotonically() {
        let p1 = json!({"state": "listening", "continuous": true, "utteranceSeq": 1, "utterance": "play marvel rivals"});
        assert_eq!(extract_committed_utterance(&p1, 0), Some((1, "play marvel rivals".into())));
        // Polling the same seq again must not double-send.
        assert_eq!(extract_committed_utterance(&p1, 1), None);

        // Next conversational steer advances seq cleanly.
        let p2 = json!({"state": "listening", "continuous": true, "utteranceSeq": 2, "utterance": "oh lol idk if this is against tos"});
        assert_eq!(
            extract_committed_utterance(&p2, 1),
            Some((2, "oh lol idk if this is against tos".into()))
        );

        // Blank utterances are ignored.
        let blank = json!({"state": "listening", "continuous": true, "utteranceSeq": 3, "utterance": "   "});
        assert_eq!(extract_committed_utterance(&blank, 2), None);
    }
}
