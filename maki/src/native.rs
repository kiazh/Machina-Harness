use crate::state::{now_ms, AppState, NotchInfo};
use serde_json::{json, Value};
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, UNIX_EPOCH};
use tauri::AppHandle;

#[cfg(target_os = "macos")]
#[link(name = "ApplicationServices", kind = "framework")]
extern "C" {
    fn AXIsProcessTrusted() -> bool;
}

#[cfg(target_os = "macos")]
#[link(name = "CoreGraphics", kind = "framework")]
extern "C" {
    fn CGPreflightScreenCaptureAccess() -> bool;
    fn CGEventCreate(source: *const std::ffi::c_void) -> *mut std::ffi::c_void;
    fn CGEventGetLocation(event: *mut std::ffi::c_void) -> CGPoint;
    fn CFRelease(value: *const std::ffi::c_void);
    fn CGWarpMouseCursorPosition(new_cursor_position: CGPoint);
    fn CGAssociateMouseAndMouseCursorPosition(connected: i32);
    fn CGMainDisplayID() -> u32;
    fn CGDisplayHideCursor(display: u32) -> i32;
    fn CGDisplayShowCursor(display: u32) -> i32;
}

#[cfg(target_os = "macos")]
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct CGPoint {
    x: f64,
    y: f64,
}

#[cfg(target_os = "windows")]
#[repr(C)]
struct WinPoint {
    x: i32,
    y: i32,
}

#[cfg(target_os = "windows")]
#[link(name = "user32")]
extern "system" {
    fn GetCursorPos(point: *mut WinPoint) -> i32;
    fn SetCursorPos(x: i32, y: i32) -> i32;
    fn ShowCursor(show: i32) -> i32;
}

#[cfg(target_os = "macos")]
pub fn screen_recording_allowed() -> bool {
    unsafe { CGPreflightScreenCaptureAccess() }
}

#[cfg(not(target_os = "macos"))]
pub fn screen_recording_allowed() -> bool {
    true
}

pub fn permissions_json() -> Value {
    #[cfg(target_os = "macos")]
    {
        let accessibility = unsafe { AXIsProcessTrusted() };
        let screen_recording = screen_recording_allowed();
        json!({
            "accessibility": accessibility,
            "screenRecording": screen_recording,
            "desktopReady": accessibility
        })
    }
    #[cfg(target_os = "windows")]
    {
        json!({"accessibility": true, "screenRecording": true, "desktopReady": true})
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        json!({"accessibility": false, "screenRecording": false, "desktopReady": false})
    }
}

pub fn append_log(home: &Path, message: &str) {
    let dir = home.join("logs");
    let _ = fs::create_dir_all(&dir);
    let line = format!("[{}] {}\n", now_ms(), message);
    if let Ok(mut file) = fs::OpenOptions::new().create(true).append(true).open(dir.join("maki.log")) {
        let _ = file.write_all(line.as_bytes());
    }
}

pub fn log(state: &AppState, message: &str) {
    append_log(&state.home, message);
}

fn source_root(state: &AppState) -> PathBuf {
    state.source_root()
}

fn mtime_secs(path: &Path) -> u64 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn run_collect(command: &str, args: &[String], input: Option<&[u8]>, timeout: Duration) -> Result<(i32, String, String), String> {
    let mut child = Command::new(command)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| e.to_string())?;
    if let Some(input) = input {
        if let Some(mut stdin) = child.stdin.take() {
            let _ = stdin.write_all(input);
        }
    } else {
        drop(child.stdin.take());
    }
    let mut stdout_pipe = child.stdout.take();
    let mut stderr_pipe = child.stderr.take();
    let stdout_thread = thread::spawn(move || {
        let mut buffer = Vec::new();
        if let Some(pipe) = stdout_pipe.as_mut() {
            let _ = pipe.read_to_end(&mut buffer);
        }
        buffer
    });
    let stderr_thread = thread::spawn(move || {
        let mut buffer = Vec::new();
        if let Some(pipe) = stderr_pipe.as_mut() {
            let _ = pipe.read_to_end(&mut buffer);
        }
        buffer
    });
    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err("native helper timed out".into());
                }
                thread::sleep(Duration::from_millis(10));
            }
            Err(error) => {
                let _ = child.kill();
                return Err(error.to_string());
            }
        }
    };
    let stdout = stdout_thread.join().unwrap_or_default();
    let stderr = stderr_thread.join().unwrap_or_default();
    Ok((
        status.code().unwrap_or(1),
        String::from_utf8_lossy(&stdout).to_string(),
        String::from_utf8_lossy(&stderr).to_string(),
    ))
}

fn parse_helper_reply(stdout: &str) -> Option<Value> {
    for line in stdout.lines().rev() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        if let Ok(parsed) = serde_json::from_str::<Value>(trimmed) {
            if parsed.is_object() {
                return Some(parsed);
            }
        }
    }
    None
}

#[cfg(target_os = "macos")]
static INPUT_BUILD_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

#[cfg(target_os = "macos")]
pub fn ensure_input_helper(state: &AppState) -> Result<PathBuf, String> {
    // Serialize the check+build so parallel tool steps never compile the same
    // Swift helper into the same output file concurrently.
    let _build_guard = INPUT_BUILD_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let dir = state.home.join("maki-bin");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let target = dir.join("MakiInput");
    let source = source_root(state).join("native").join("macos").join("MakiInput.swift");
    if !source.exists() {
        return Err("MakiInput.swift is missing".into());
    }
    let mut rebuild = !target.exists() || fs::metadata(&target).map(|m| m.len() < 1000).unwrap_or(true);
    if !rebuild && mtime_secs(&target) < mtime_secs(&source) {
        rebuild = true;
    }
    if rebuild {
        let result = run_collect(
            "/usr/bin/swiftc",
            &[
                "-O".into(),
                "-swift-version".into(),
                "5".into(),
                source.to_string_lossy().to_string(),
                "-o".into(),
                target.to_string_lossy().to_string(),
            ],
            None,
            Duration::from_secs(120),
        )?;
        if result.0 != 0 {
            let tail: String = format!("{}{}", result.1, result.2).chars().rev().take(300).collect::<String>().chars().rev().collect();
            return Err(format!("swiftc failed: {tail}"));
        }
    }
    Ok(target)
}

#[cfg(target_os = "windows")]
fn windows_input_script(state: &AppState) -> Result<PathBuf, String> {
    let script = source_root(state).join("native").join("windows").join("MakiInput.ps1");
    if !script.exists() {
        return Err("MakiInput.ps1 is missing".into());
    }
    Ok(script)
}

#[cfg(target_os = "macos")]
pub fn run_input(state: &AppState, request: Value, timeout_ms: u64) -> Value {
    let binary = match ensure_input_helper(state) {
        Ok(binary) => binary,
        Err(error) => return json!({"outcome": "unavailable", "detail": error}),
    };
    let input = request.to_string();
    match run_collect(
        binary.to_string_lossy().as_ref(),
        &[],
        Some(input.as_bytes()),
        Duration::from_millis(timeout_ms),
    ) {
        Ok((code, stdout, stderr)) => {
            if let Some(parsed) = parse_helper_reply(&stdout) {
                return parsed;
            }
            let detail: String = if stderr.trim().is_empty() {
                format!("helper exit {code}")
            } else {
                stderr.trim().chars().rev().take(240).collect::<String>().chars().rev().collect()
            };
            json!({"outcome": "unavailable", "detail": detail})
        }
        Err(error) => json!({"outcome": "unknown", "detail": error}),
    }
}

#[cfg(target_os = "windows")]
mod win_input {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::process::{Child, ChildStdin};
    use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
    use std::sync::{Mutex, OnceLock};

    struct Server {
        child: Child,
        stdin: ChildStdin,
        rx: Receiver<Value>,
    }

    static SERVER: OnceLock<Mutex<Option<Server>>> = OnceLock::new();

    fn script_args(script: &Path, server: bool) -> Vec<String> {
        let mut args: Vec<String> = vec![
            "-NoProfile".into(),
            "-NonInteractive".into(),
            "-ExecutionPolicy".into(),
            "Bypass".into(),
            "-File".into(),
            script.to_string_lossy().to_string(),
        ];
        if server {
            args.push("-Server".into());
        }
        args
    }

    fn start_server(script: &Path) -> Option<Server> {
        let mut child = Command::new("powershell.exe")
            .args(script_args(script, true))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        let stdin = child.stdin.take()?;
        let stdout = child.stdout.take()?;
        let (tx, rx) = mpsc::channel::<Value>();
        thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let Ok(line) = line else { break };
                let trimmed = line.trim();
                if !trimmed.starts_with('{') {
                    continue;
                }
                if let Ok(parsed) = serde_json::from_str::<Value>(trimmed) {
                    if tx.send(parsed).is_err() {
                        break;
                    }
                }
            }
        });
        Some(Server { child, stdin, rx })
    }

    fn request_server(script: &Path, request: &Value, timeout: Duration) -> Result<Value, String> {
        let lock = SERVER.get_or_init(|| Mutex::new(None));
        let mut guard = lock.lock().unwrap();
        if guard.is_none() {
            *guard = start_server(script);
        }
        let result = {
            let Some(server) = guard.as_mut() else { return Err("windows helper unavailable".into()) };
            let line = format!("{}\n", request);
            if let Err(error) = server.stdin.write_all(line.as_bytes()) {
                return Err(error.to_string());
            }
            if let Err(error) = server.stdin.flush() {
                return Err(error.to_string());
            }
            server.rx.recv_timeout(timeout)
        };
        match result {
            Ok(value) => Ok(value),
            Err(RecvTimeoutError::Timeout) => {
                if let Some(mut dead) = guard.take() {
                    let _ = dead.child.kill();
                    let _ = dead.child.wait();
                }
                Err("native helper timed out".into())
            }
            Err(RecvTimeoutError::Disconnected) => {
                if let Some(mut dead) = guard.take() {
                    let _ = dead.child.kill();
                    let _ = dead.child.wait();
                }
                Err("windows helper exited".into())
            }
        }
    }

    pub fn run(state: &AppState, request: Value, timeout_ms: u64) -> Value {
        let script = match windows_input_script(state) {
            Ok(script) => script,
            Err(error) => return json!({"outcome": "unavailable", "detail": error}),
        };
        let timeout = Duration::from_millis(timeout_ms);
        match request_server(&script, &request, timeout) {
            Ok(reply) => return reply,
            Err(error) if error != "windows helper unavailable" => {
                // The request may already have reached the helper before the
                // timeout or pipe failure. Never replay an ambiguous action:
                // report unknown so the caller re-observes instead of
                // double-clicking or double-typing.
                return json!({"outcome": "unknown", "detail": error});
            }
            Err(_) => {}
        }
        let input = request.to_string();
        match run_collect(
            "powershell.exe",
            &script_args(&script, false),
            Some(input.as_bytes()),
            timeout,
        ) {
            Ok((code, stdout, stderr)) => {
                if let Some(parsed) = parse_helper_reply(&stdout) {
                    return parsed;
                }
                let detail: String = if stderr.trim().is_empty() {
                    if stdout.trim().is_empty() {
                        format!("helper exit {code}")
                    } else {
                        stdout.trim().chars().rev().take(240).collect::<String>().chars().rev().collect()
                    }
                } else {
                    stderr.trim().chars().rev().take(240).collect::<String>().chars().rev().collect()
                };
                json!({"outcome": "unavailable", "detail": detail})
            }
            Err(error) => json!({"outcome": "unknown", "detail": error}),
        }
    }

    pub fn stop() {
        if let Some(lock) = SERVER.get() {
            if let Ok(mut guard) = lock.lock() {
                if let Some(mut server) = guard.take() {
                    let _ = server.child.kill();
                }
            }
        }
    }
}

#[cfg(target_os = "windows")]
pub fn run_input(state: &AppState, request: Value, timeout_ms: u64) -> Value {
    win_input::run(state, request, timeout_ms)
}

#[cfg(target_os = "windows")]
pub fn stop_input_helper() {
    win_input::stop();
}

#[cfg(not(target_os = "windows"))]
pub fn stop_input_helper() {}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
pub fn run_input(_state: &AppState, _request: Value, _timeout_ms: u64) -> Value {
    json!({"outcome": "unavailable", "detail": "unsupported platform"})
}

#[cfg(target_os = "macos")]
pub fn frontmost_app_name() -> Option<String> {
    let front = Command::new("/usr/bin/lsappinfo").arg("front").output().ok()?;
    let asn = String::from_utf8_lossy(&front.stdout).trim().trim_end_matches(':').to_string();
    if asn.is_empty() {
        return None;
    }
    let info = Command::new("/usr/bin/lsappinfo")
        .args(["info", "-only", "name", &asn])
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&info.stdout);
    text.split('"').nth(3).map(|value| value.to_string()).filter(|value| !value.is_empty())
}

#[cfg(target_os = "macos")]
pub fn frontmost_app_bundle() -> Option<String> {
    let front = Command::new("/usr/bin/lsappinfo").arg("front").output().ok()?;
    let asn = String::from_utf8_lossy(&front.stdout).trim().trim_end_matches(':').to_string();
    if asn.is_empty() {
        return None;
    }
    let info = Command::new("/usr/bin/lsappinfo")
        .args(["info", "-only", "bundleID", &asn])
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&info.stdout);
    text.split('"').nth(3).map(|value| value.to_string()).filter(|value| !value.is_empty())
}

#[cfg(not(target_os = "macos"))]
pub fn frontmost_app_bundle() -> Option<String> {
    None
}

#[cfg(not(target_os = "macos"))]
pub fn frontmost_app_name() -> Option<String> {
    None
}

pub fn cursor_position() -> Option<(f64, f64)> {
    #[cfg(target_os = "macos")]
    unsafe {
        let event = CGEventCreate(std::ptr::null());
        if event.is_null() {
            return None;
        }
        let point = CGEventGetLocation(event);
        CFRelease(event);
        return Some((point.x, point.y));
    }
    #[cfg(target_os = "windows")]
    unsafe {
        let mut point = WinPoint { x: 0, y: 0 };
        if GetCursorPos(&mut point) != 0 {
            return Some((point.x as f64, point.y as f64));
        }
        return None;
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        None
    }
}

/// Put the system pointer back where the operator left it after Maki's own
/// cursor finished a desktop action.
pub fn warp_cursor(x: f64, y: f64) {
    #[cfg(target_os = "macos")]
    unsafe {
        CGAssociateMouseAndMouseCursorPosition(1);
        CGWarpMouseCursorPosition(CGPoint { x, y });
    }
    #[cfg(target_os = "windows")]
    unsafe {
        SetCursorPos(x.round() as i32, y.round() as i32);
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let _ = (x, y);
    }
}

/// Hide the operator's pointer while Maki's own cursor is on stage, then bring
/// it back exactly where it was. Every hide is paired with a show on the poller
/// transition and again on app exit.
pub fn hide_system_cursor(hidden: bool) {
    #[cfg(target_os = "macos")]
    unsafe {
        let display = CGMainDisplayID();
        if hidden {
            CGDisplayHideCursor(display);
        } else {
            CGDisplayShowCursor(display);
        }
    }
    #[cfg(target_os = "windows")]
    unsafe {
        ShowCursor(if hidden { 0 } else { 1 });
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let _ = hidden;
    }
}

pub fn system_reduce_motion() -> bool {
    #[cfg(target_os = "macos")]
    {
        if let Ok(output) = Command::new("/usr/bin/defaults")
            .args(["read", "com.apple.universalaccess", "reduceMotion"])
            .stderr(Stdio::null())
            .output()
        {
            return String::from_utf8_lossy(&output.stdout).trim() == "1";
        }
        false
    }
    #[cfg(not(target_os = "macos"))]
    {
        false
    }
}

pub fn base64_encode(data: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((data.len() + 2) / 3 * 4);
    for chunk in data.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((triple >> 6) & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(triple & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn applescript_literals_escape_backslashes_and_quotes() {
        assert_eq!(applescript_string("plain", 80), "plain");
        assert_eq!(applescript_string("a\\b", 80), "a\\\\b");
        assert_eq!(applescript_string("a\"b", 80), "a\\\"b");
        assert_eq!(applescript_string("line\nnext\u{7f}", 80), "line next ");
        assert_eq!(applescript_string("abcdef", 4), "abcd");
    }

    #[test]
    fn base64_matches_rfc_examples() {
        assert_eq!(base64_encode(b""), "");
        assert_eq!(base64_encode(b"f"), "Zg==");
        assert_eq!(base64_encode(b"fo"), "Zm8=");
        assert_eq!(base64_encode(b"foo"), "Zm9v");
        assert_eq!(base64_encode(b"foobar"), "Zm9vYmFy");
        assert_eq!(base64_encode(&[0xff, 0x00, 0x80]), "/wCA");
    }
}

#[cfg(target_os = "macos")]
pub fn capture_screen_image(state: &AppState) -> Option<Value> {
    let dir = state.home.join("cache").join("maki-capture");
    let _ = fs::create_dir_all(&dir);
    let stamp = now_ms();
    let raw = dir.join(format!("screen-{stamp}.jpg"));
    let resized = dir.join(format!("screen-{stamp}-small.jpg"));
    let status = Command::new("/usr/sbin/screencapture")
        .args(["-x", "-m", "-t", "jpg", raw.to_string_lossy().as_ref()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .ok()?;
    if !status.success() || !raw.exists() {
        let _ = fs::remove_file(&raw);
        return None;
    }
    let _ = Command::new("/usr/bin/sips")
        .args(["-Z", "1600", raw.to_string_lossy().as_ref(), "--out", resized.to_string_lossy().as_ref()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    let path = if resized.exists() { &resized } else { &raw };
    let bytes = fs::read(path).ok();
    let _ = fs::remove_file(&raw);
    let _ = fs::remove_file(&resized);
    let bytes = bytes?;
    if bytes.is_empty() || bytes.len() > 5 * 1024 * 1024 {
        return None;
    }
    Some(json!({
        "mediaType": "image/jpeg",
        "data": base64_encode(&bytes),
        "name": "screen.jpg"
    }))
}

#[cfg(not(target_os = "macos"))]
pub fn capture_screen_image(_state: &AppState) -> Option<Value> {
    None
}

fn applescript_string(text: &str, max_chars: usize) -> String {
    let mut out = String::new();
    for ch in text.chars().take(max_chars) {
        match ch {
            '\n' | '\r' | '\t' => out.push(' '),
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            c if (c as u32) < 0x20 || c == '\u{7f}' => out.push(' '),
            c => out.push(c),
        }
    }
    out
}

#[cfg(target_os = "windows")]
fn utf16le_bytes(text: &str) -> Vec<u8> {
    text.encode_utf16().flat_map(|unit| unit.to_le_bytes()).collect()
}

pub fn notify(_app: &AppHandle, title: &str, body: &str) {
    let clean_title: String = title
        .replace(['\n', '\r'], " ")
        .chars()
        .take(80)
        .collect();
    let clean_body: String = body
        .replace(['\n', '\r'], " ")
        .chars()
        .take(160)
        .collect();
    #[cfg(target_os = "macos")]
    {
        let title_literal = applescript_string(&clean_title, 80);
        let body_literal = applescript_string(&clean_body, 160);
        let script = format!(
            "display notification \"{body_literal}\" with title \"{title_literal}\""
        );
        if let Ok(mut child) = Command::new("/usr/bin/osascript")
            .args(["-e", &script])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            // Reap the helper: an unwaited notification child becomes a zombie
            // and hundreds of notifications exhaust the user's process table.
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
    #[cfg(target_os = "windows")]
    {
        // PowerShell -EncodedCommand avoids cmd quoting/injection entirely.
        let title_ps = clean_title.replace('\'', "''");
        let body_ps = clean_body.replace('\'', "''");
        let script = format!(
            "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; $n = New-Object System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Information; $n.BalloonTipTitle = '{title_ps}'; $n.BalloonTipText = '{body_ps}'; $n.Visible = $true; $n.ShowBalloonTip(5000); Start-Sleep -Milliseconds 5500; $n.Dispose()"
        );
        let encoded = base64_encode(&utf16le_bytes(&script));
        if let Ok(mut child) = Command::new("powershell.exe")
            .args(["-NoProfile", "-NonInteractive", "-EncodedCommand", &encoded])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let _ = (clean_title, clean_body);
    }
}

#[cfg(target_os = "windows")]
pub fn shell_open(target: &str) -> bool {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;

    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(
            hwnd: *mut std::ffi::c_void,
            operation: *const u16,
            file: *const u16,
            parameters: *const u16,
            directory: *const u16,
            show: i32,
        ) -> *mut std::ffi::c_void;
    }
    let wide = |text: &str| -> Vec<u16> {
        let mut units: Vec<u16> = OsStr::new(text).encode_wide().collect();
        units.push(0);
        units
    };
    let operation = wide("open");
    let file = wide(target);
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            operation.as_ptr(),
            file.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            1,
        )
    };
    (result as isize) > 32
}

fn xml_escape(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

pub fn set_launch_at_login(enabled: bool) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    {
        let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
        let agents = PathBuf::from(&home).join("Library").join("LaunchAgents");
        let plist_path = agents.join("com.machina.maki.plist");
        if !enabled {
            if plist_path.exists() {
                let uid = Command::new("/usr/bin/id").arg("-u").output().ok().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
                if !uid.is_empty() {
                    let _ = Command::new("/bin/launchctl")
                        .args(["bootout", &format!("gui/{uid}/com.machina.maki")])
                        .stdin(Stdio::null())
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .status();
                }
                fs::remove_file(&plist_path).map_err(|e| e.to_string())?;
            }
            return Ok(());
        }
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        fs::create_dir_all(&agents).map_err(|e| e.to_string())?;
        let plist = format!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n<plist version=\"1.0\">\n<dict>\n  <key>Label</key><string>com.machina.maki</string>\n  <key>ProgramArguments</key>\n  <array><string>{}</string></array>\n  <key>RunAtLoad</key><true/>\n  <key>ProcessType</key><string>Interactive</string>\n</dict>\n</plist>\n",
            xml_escape(&exe.to_string_lossy())
        );
        fs::write(&plist_path, plist).map_err(|e| e.to_string())?;
        Ok(())
    }
    #[cfg(target_os = "windows")]
    {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        if enabled {
            let status = Command::new("reg")
                .args([
                    "add",
                    "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run",
                    "/v",
                    "Maki",
                    "/t",
                    "REG_SZ",
                    "/d",
                    &format!("\"{}\"", exe.to_string_lossy()),
                    "/f",
                ])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .map_err(|e| e.to_string())?;
            if status.success() { Ok(()) } else { Err("could not update login item".into()) }
        } else {
            let _ = Command::new("reg")
                .args([
                    "delete",
                    "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run",
                    "/v",
                    "Maki",
                    "/f",
                ])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
            Ok(())
        }
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let _ = enabled;
        Ok(())
    }
}

pub fn refresh_notch_metrics(app: AppHandle, state: Arc<AppState>) {
    if state.platform != "darwin" {
        return;
    }
    let result = run_input(&state, json!({"action": "screen"}), 8000);
    if result.get("outcome").and_then(|v| v.as_str()) != Some("ok") {
        return;
    }
    let width = result.get("notchWidth").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let height = result.get("notchHeight").and_then(|v| v.as_f64()).unwrap_or(0.0);
    if !(120.0..=520.0).contains(&width) || !(24.0..=64.0).contains(&height) {
        return;
    }
    let has_notch = result.get("hasNotch").and_then(|v| v.as_bool()).unwrap_or(false);
    if std::env::var("MAKI_TRACE").ok().as_deref() == Some("1") {
        eprintln!("[maki] notch helper width={width} height={height} hasNotch={has_notch}");
    }
    let next = NotchInfo {
        has_notch,
        width: width.round(),
        height: height.round(),
        radius: if has_notch { (height * 0.34).round().clamp(10.0, 16.0) } else { 16.0 },
        top_gap: 0.0,
    };
    let changed = {
        let mut core = state.core.lock().unwrap();
        let differs = (core.notch.width - next.width).abs() > 0.5
            || (core.notch.height - next.height).abs() > 0.5
            || core.notch.has_notch != next.has_notch;
        if differs {
            core.notch = next.clone();
        }
        differs
    };
    if changed {
        next.save(&state.home);
        crate::windows::apply_shell_bounds(&app, &state);
        crate::windows::emit_shell(&app, &state);
        crate::windows::emit_snapshot(&app, &state);
    }
}
