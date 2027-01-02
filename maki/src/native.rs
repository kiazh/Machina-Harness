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
    fn CGRequestScreenCaptureAccess() -> bool;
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
pub fn preflight_screen_recording_direct() -> bool {
    unsafe { CGPreflightScreenCaptureAccess() }
}

#[cfg(not(target_os = "macos"))]
pub fn preflight_screen_recording_direct() -> bool {
    true
}

#[cfg(target_os = "macos")]
pub fn request_screen_recording_access() -> bool {
    unsafe { CGRequestScreenCaptureAccess() }
}

#[cfg(not(target_os = "macos"))]
pub fn request_screen_recording_access() -> bool {
    true
}

#[cfg(target_os = "macos")]
static LIVE_SCREEN_PROBE: std::sync::Mutex<(u64, bool)> = std::sync::Mutex::new((0, false));

/// macOS caches `CGPreflightScreenCaptureAccess() == false` for the entire
/// lifetime of a running process even after the user toggles Screen Recording
/// ON in System Settings. When the in-process preflight says false, run a fast
/// (~4ms, throttled to 1.5s) self-probe subprocess to get the live OS answer.
#[cfg(target_os = "macos")]
pub fn screen_recording_allowed() -> bool {
    if preflight_screen_recording_direct() {
        return true;
    }
    #[cfg(test)]
    {
        return false;
    }
    #[cfg(not(test))]
    {
        let now = now_ms();
        {
            let guard = LIVE_SCREEN_PROBE
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            if guard.0 > 0 && now.saturating_sub(guard.0) < 1500 {
                return guard.1;
            }
        }
        let fresh = std::env::current_exe()
            .ok()
            .and_then(|exe| {
                Command::new(exe)
                    .arg("--check-screen-recording")
                    .stdin(Stdio::null())
                    .stderr(Stdio::null())
                    .output()
                    .ok()
            })
            .map(|out| out.status.success() && String::from_utf8_lossy(&out.stdout).trim() == "1")
            .unwrap_or(false);
        let mut guard = LIVE_SCREEN_PROBE
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        *guard = (now_ms(), fresh);
        fresh
    }
}

#[cfg(not(target_os = "macos"))]
pub fn screen_recording_allowed() -> bool {
    true
}

/// Invalidate the throttled Screen Recording probe cache (e.g. on explicit Re-check).
pub fn invalidate_screen_recording_cache() {
    #[cfg(target_os = "macos")]
    {
        let mut guard = LIVE_SCREEN_PROBE
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        *guard = (0, false);
    }
}

pub fn os_permissions() -> (bool, bool) {
    #[cfg(target_os = "macos")]
    {
        let accessibility = unsafe { AXIsProcessTrusted() };
        let screen_recording = screen_recording_allowed();
        (accessibility, screen_recording)
    }
    #[cfg(target_os = "windows")]
    {
        (true, true)
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        (false, false)
    }
}

pub fn permissions_snapshot(state: &AppState, core: &crate::state::Core) -> Value {
    let (accessibility, screen_recording) = os_permissions();
    core.perms
        .snapshot_value(accessibility, screen_recording, &state.platform)
}

/// Pure-Rust SHA-256 hex digest (FIPS 180-4) used to fingerprint native helper
/// sources so unchanged sources never trigger redundant rebuilds that invalidate
/// macOS TCC grants.
pub fn sha256_hex(data: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut msg = Vec::with_capacity(((data.len() + 9 + 63) / 64) * 64);
    msg.extend_from_slice(data);
    msg.push(0x80);
    while (msg.len() % 64) != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());
    for chunk in msg.chunks_exact(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh.wrapping_add(s1).wrapping_add(ch).wrapping_add(K[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }
    let mut out = String::with_capacity(64);
    for word in h {
        use std::fmt::Write;
        let _ = write!(&mut out, "{word:08x}");
    }
    out
}

/// Content-hash rebuild decision: returns false when a valid built helper and
/// matching source hash already exist, regardless of filesystem mtime drift.
pub fn helper_needs_rebuild(
    binary: &Path,
    stamp_path: &Path,
    expected_hash: &str,
    min_bytes: u64,
    extra_required: Option<&Path>,
) -> bool {
    if !binary.is_file() {
        return true;
    }
    if fs::metadata(binary).map(|m| m.len() < min_bytes).unwrap_or(true) {
        return true;
    }
    if let Some(req) = extra_required {
        if !req.exists() {
            return true;
        }
    }
    match fs::read_to_string(stamp_path) {
        Ok(stored) => stored.trim() != expected_hash,
        Err(_) => true,
    }
}

pub fn write_stamp(stamp_path: &Path, hash: &str) {
    if let Some(parent) = stamp_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = stamp_path.with_extension(format!("sha256.{}.tmp", std::process::id()));
    if fs::write(&tmp, format!("{hash}\n")).is_ok() {
        let _ = fs::rename(tmp, stamp_path);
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
    let mut cmd = Command::new(command);
    cmd.args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let mut child = cmd.spawn().map_err(|e| e.to_string())?;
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
    let stdin_thread = if let Some(input) = input {
        let payload = input.to_vec();
        child.stdin.take().map(|mut stdin| {
            thread::spawn(move || {
                let _ = stdin.write_all(&payload);
            })
        })
    } else {
        drop(child.stdin.take());
        None
    };
    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    if let Some(handle) = stdin_thread {
                        let _ = handle.join();
                    }
                    let _ = stdout_thread.join();
                    let _ = stderr_thread.join();
                    return Err("native helper timed out".into());
                }
                thread::sleep(Duration::from_millis(10));
            }
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                if let Some(handle) = stdin_thread {
                    let _ = handle.join();
                }
                let _ = stdout_thread.join();
                let _ = stderr_thread.join();
                return Err(error.to_string());
            }
        }
    };
    if let Some(handle) = stdin_thread {
        let _ = handle.join();
    }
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

/// Shared Swift compiler lock: serializes `MakiInput.swift` and
/// `MakiVoice.swift` builds so they warm and reuse ONE shared
/// `swift-module-cache` without Apple Clang module-cache lock contention.
#[cfg(target_os = "macos")]
pub static SWIFT_BUILD_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

#[cfg(target_os = "macos")]
pub fn ensure_input_helper(state: &AppState) -> Result<PathBuf, String> {
    let _build_guard = SWIFT_BUILD_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let dir = state.home.join("maki-bin");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let target = dir.join("MakiInput");
    let stamp = dir.join("MakiInput.sha256");
    let source = source_root(state).join("native").join("macos").join("MakiInput.swift");
    let source_bytes = fs::read(&source).map_err(|_| "MakiInput.swift is missing".to_string())?;
    let mut hash_input = Vec::with_capacity(source_bytes.len() + 24);
    hash_input.extend_from_slice(b"maki-input-v2\0");
    hash_input.extend_from_slice(&source_bytes);
    let expected_hash = sha256_hex(&hash_input);
    if helper_needs_rebuild(&target, &stamp, &expected_hash, 1000, None) {
        let mod_cache = state.home.join("cache").join("swift-module-cache");
        let _ = fs::create_dir_all(&mod_cache);
        let result = run_collect(
            "/usr/bin/swiftc",
            &[
                "-O".into(),
                "-swift-version".into(),
                "5".into(),
                "-module-cache-path".into(),
                mod_cache.to_string_lossy().to_string(),
                source.to_string_lossy().to_string(),
                "-o".into(),
                target.to_string_lossy().to_string(),
            ],
            None,
            Duration::from_secs(300),
        )?;
        if result.0 != 0 {
            let tail: String = format!("{}{}", result.1, result.2).chars().rev().take(300).collect::<String>().chars().rev().collect();
            return Err(format!("swiftc failed: {tail}"));
        }
        // Sign with a stable identifier-based designated requirement so macOS
        // TCC retains Accessibility & Screen Recording grants across rebuilds.
        let _ = run_collect(
            "/usr/bin/codesign",
            &[
                "--force".into(),
                "--sign".into(),
                "-".into(),
                "--identifier".into(),
                "com.machina.maki.input".into(),
                "--requirements".into(),
                "=designated => identifier \"com.machina.maki.input\"".into(),
                target.to_string_lossy().to_string(),
            ],
            None,
            Duration::from_secs(30),
        );
        write_stamp(&stamp, &expected_hash);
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
mod mac_input {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::process::{Child, ChildStdin};
    use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
    use std::sync::{Mutex, OnceLock};

    struct Server {
        binary: PathBuf,
        mtime: u64,
        child: Child,
        stdin: ChildStdin,
        rx: Receiver<Value>,
    }

    static SERVER: OnceLock<Mutex<Option<Server>>> = OnceLock::new();

    pub(crate) fn supports_server(action: &str) -> bool {
        matches!(
            action,
            "global_move"
                | "global_click"
                | "global_scroll"
                | "global_key"
                | "global_key_down"
                | "global_key_up"
                | "global_type"
                | "frontmost"
        )
    }

    fn start_server(binary: &Path, mtime: u64) -> Option<Server> {
        let mut child = Command::new(binary)
            .arg("--server")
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
        Some(Server { binary: binary.to_path_buf(), mtime, child, stdin, rx })
    }

    pub(crate) fn request_server(
        binary: &Path,
        request: &Value,
        timeout: Duration,
    ) -> Result<Value, String> {
        let mtime = mtime_secs(binary);
        let lock = SERVER.get_or_init(|| Mutex::new(None));
        let mut guard = lock.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let stale = guard
            .as_ref()
            .map(|s| s.binary != binary || s.mtime != mtime)
            .unwrap_or(false);
        if stale {
            if let Some(mut old) = guard.take() {
                let _ = old.child.kill();
                let _ = old.child.wait();
            }
        }
        if guard.is_none() {
            *guard = start_server(binary, mtime);
        }
        let write_result = {
            let Some(server) = guard.as_mut() else {
                return Err("macos helper server unavailable".into());
            };
            let line = format!("{request}\n");
            server
                .stdin
                .write_all(line.as_bytes())
                .and_then(|_| server.stdin.flush())
        };
        if let Err(error) = write_result {
            if let Some(mut dead) = guard.take() {
                let _ = dead.child.kill();
                let _ = dead.child.wait();
            }
            return Err(error.to_string());
        }
        let result = {
            let Some(server) = guard.as_mut() else {
                return Err("macos helper server unavailable".into());
            };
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
                Err("macos helper server exited".into())
            }
        }
    }

    pub fn stop() {
        if let Some(lock) = SERVER.get() {
            if let Ok(mut guard) = lock.lock() {
                if let Some(mut server) = guard.take() {
                    let _ = server.child.kill();
                    let _ = server.child.wait();
                }
            }
        }
    }
}

#[cfg(target_os = "macos")]
pub fn run_input(state: &AppState, request: Value, timeout_ms: u64) -> Value {
    let binary = match ensure_input_helper(state) {
        Ok(binary) => binary,
        Err(error) => return json!({"outcome": "unavailable", "detail": error}),
    };
    let action = request.get("action").and_then(|v| v.as_str()).unwrap_or("");
    if mac_input::supports_server(action) {
        if let Ok(parsed) =
            mac_input::request_server(&binary, &request, Duration::from_millis(timeout_ms))
        {
            return parsed;
        }
    }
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
        use std::os::windows::process::CommandExt;
        let mut cmd = Command::new("powershell.exe");
        cmd.args(script_args(script, true))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .creation_flags(0x08000000);
        let mut child = cmd.spawn().ok()?;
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
        let write_result = {
            let Some(server) = guard.as_mut() else { return Err("windows helper unavailable".into()) };
            let line = format!("{}\n", request);
            server
                .stdin
                .write_all(line.as_bytes())
                .and_then(|_| server.stdin.flush())
        };
        if let Err(error) = write_result {
            if let Some(mut dead) = guard.take() {
                let _ = dead.child.kill();
                let _ = dead.child.wait();
            }
            return Err(error.to_string());
        }
        let result = {
            let Some(server) = guard.as_mut() else { return Err("windows helper unavailable".into()) };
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
                    let _ = server.child.wait();
                }
            }
        }
    }
}

#[cfg(target_os = "windows")]
pub fn run_input(state: &AppState, request: Value, timeout_ms: u64) -> Value {
    win_input::run(state, request, timeout_ms)
}

#[cfg(target_os = "macos")]
pub fn stop_input_helper() {
    mac_input::stop();
}

#[cfg(target_os = "windows")]
pub fn stop_input_helper() {
    win_input::stop();
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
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

#[cfg(target_os = "windows")]
pub fn frontmost_app_bundle() -> Option<String> {
    frontmost_app_name().map(|name| format!("{name}.exe"))
}

#[cfg(target_os = "windows")]
pub fn frontmost_app_name() -> Option<String> {
    #[link(name = "user32")]
    extern "system" {
        fn GetForegroundWindow() -> *mut std::ffi::c_void;
        fn GetWindowThreadProcessId(hwnd: *mut std::ffi::c_void, pid: *mut u32) -> u32;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut std::ffi::c_void;
        fn QueryFullProcessImageNameW(
            process: *mut std::ffi::c_void,
            flags: u32,
            name: *mut u16,
            size: *mut u32,
        ) -> i32;
        fn CloseHandle(handle: *mut std::ffi::c_void) -> i32;
    }
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.is_null() {
            return None;
        }
        let mut pid: u32 = 0;
        GetWindowThreadProcessId(hwnd, &mut pid);
        if pid == 0 {
            return None;
        }
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            return None;
        }
        let mut buf = [0u16; 512];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(handle, 0, buf.as_mut_ptr(), &mut len);
        CloseHandle(handle);
        if ok == 0 || len == 0 {
            return None;
        }
        let full = String::from_utf16_lossy(&buf[..len as usize]);
        Path::new(&full)
            .file_stem()
            .and_then(|s| s.to_str())
            .map(|s| s.to_string())
            .filter(|s| !s.is_empty())
    }
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
pub fn frontmost_app_bundle() -> Option<String> {
    None
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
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
    #[cfg(target_os = "windows")]
    {
        #[link(name = "user32")]
        extern "system" {
            fn SystemParametersInfoW(
                action: u32,
                param: u32,
                pv_param: *mut i32,
                win_ini: u32,
            ) -> i32;
        }
        const SPI_GETCLIENTAREAANIMATION: u32 = 0x1042;
        let mut animations_enabled: i32 = 1;
        let ok = unsafe {
            SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, &mut animations_enabled, 0)
        };
        ok != 0 && animations_enabled == 0
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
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

#[cfg(target_os = "windows")]
pub fn capture_screen_image(state: &AppState) -> Option<Value> {
    let dir = state.home.join("cache").join("maki-capture");
    let _ = fs::create_dir_all(&dir);
    let stamp = now_ms();
    let target = dir.join(format!("screen-{stamp}.jpg"));
    let result = run_input(
        state,
        json!({"action": "capture_jpeg", "path": target.to_string_lossy(), "maxDim": 1600}),
        8000,
    );
    let bytes = if result.get("outcome").and_then(|v| v.as_str()) == Some("ok") && target.exists() {
        fs::read(&target).ok()
    } else {
        None
    };
    let _ = fs::remove_file(&target);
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

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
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
        let mut cmd = Command::new("powershell.exe");
        cmd.args(["-NoProfile", "-NonInteractive", "-EncodedCommand", &encoded])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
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
        use std::os::windows::process::CommandExt;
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
                .creation_flags(0x08000000)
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
                .creation_flags(0x08000000)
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
    let has_notch = result.get("hasNotch").and_then(|v| v.as_bool()).unwrap_or(false);
    let height = result.get("notchHeight").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let hw_width = result
        .get("hardwareNotchWidth")
        .and_then(|v| v.as_f64())
        .filter(|&w| w >= 120.0)
        .or_else(|| result.get("notchWidth").and_then(|v| v.as_f64()))
        .unwrap_or(0.0);
    let ear_width = result
        .get("earWidth")
        .and_then(|v| v.as_f64())
        .unwrap_or(crate::state::NOTCH_EAR_WIDTH);
    if !(24.0..=64.0).contains(&height) || (has_notch && !(120.0..=520.0).contains(&hw_width)) {
        return;
    }
    let next = NotchInfo::from_measurement(has_notch, hw_width, height, ear_width);
    if std::env::var("MAKI_TRACE").ok().as_deref() == Some("1") {
        eprintln!(
            "[maki] notch helper hw={} ear={} total={} height={} hasNotch={}",
            next.hardware_width, next.ear_width, next.width, next.height, next.has_notch
        );
    }
    let changed = {
        let mut core = state.core.lock().unwrap();
        let differs = (core.notch.width - next.width).abs() > 0.5
            || (core.notch.hardware_width - next.hardware_width).abs() > 0.5
            || (core.notch.ear_width - next.ear_width).abs() > 0.5
            || (core.notch.height - next.height).abs() > 0.5
            || core.notch.has_notch != next.has_notch;
        if differs {
            core.notch = next.clone();
        }
        differs
    };
    let needs_file_upgrade = fs::read_to_string(state.home.join("maki-screen.json"))
        .map(|text| !text.contains("\"hardwareNotchWidth\""))
        .unwrap_or(true);
    if changed || needs_file_upgrade {
        next.save(&state.home);
    }
    if changed {
        crate::windows::apply_shell_bounds(&app, &state);
        crate::windows::emit_shell(&app, &state);
        crate::windows::emit_snapshot(&app, &state);
    }
}

#[cfg(test)]
mod fingerprint_tests {
    use super::*;

    #[test]
    fn sha256_matches_nist_vectors() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[test]
    fn content_hash_skips_rebuild_when_source_bytes_unchanged() {
        let dir = std::env::temp_dir().join(format!(
            "maki-hash-test-{}-{}",
            std::process::id(),
            now_ms()
        ));
        fs::create_dir_all(&dir).unwrap();
        let binary = dir.join("MakiInput");
        let stamp = dir.join("MakiInput.sha256");
        let hash = sha256_hex(b"maki-input-v2\0// source");

        // Missing binary requires build.
        assert!(helper_needs_rebuild(&binary, &stamp, &hash, 100, None));

        // Valid binary + matching hash skips rebuild even without relying on mtime.
        fs::write(&binary, vec![0u8; 256]).unwrap();
        write_stamp(&stamp, &hash);
        assert!(!helper_needs_rebuild(&binary, &stamp, &hash, 100, None));

        // Changed source bytes force rebuild.
        let changed = sha256_hex(b"maki-input-v2\0// edited source");
        assert!(helper_needs_rebuild(&binary, &stamp, &changed, 100, None));

        // Truncated/corrupt binary forces rebuild.
        fs::write(&binary, vec![0u8; 16]).unwrap();
        assert!(helper_needs_rebuild(&binary, &stamp, &hash, 100, None));

        let _ = fs::remove_dir_all(&dir);
    }
}

#[cfg(all(test, unix))]
mod process_tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn run_collect_does_not_deadlock_on_large_bidirectional_pipe_payload() {
        // 256 KB exceeds the 64 KB macOS/Linux pipe buffer; `cat` echoes stdin
        // to stdout while reading, which deadlocks if stdout is not drained
        // concurrently with stdin writing.
        let payload = vec![b'x'; 256 * 1024];
        let (code, stdout, stderr) =
            run_collect("/bin/cat", &[], Some(&payload), Duration::from_secs(3))
                .expect("run_collect should not deadlock or time out on 256 KB pipe payload");
        assert_eq!(code, 0, "stderr: {stderr}");
        assert_eq!(stdout.len(), payload.len());
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn mac_input_persistent_server_reuses_pid_and_recovers_after_crash() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("maki-mac-srv-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let script = dir.join("fake-maki-input");
        let body = "#!/bin/sh\nwhile IFS= read -r line; do\n  case \"$line\" in\n    *crash*) exit 1 ;;\n    *) printf '{\"outcome\":\"ok\",\"pid\":%d}\\n' \"$$\" ;;\n  esac\ndone\n";
        fs::write(&script, body).unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();

        let r1 = mac_input::request_server(&script, &json!({"action": "global_move"}), Duration::from_secs(2))
            .expect("first server call should succeed");
        let r2 = mac_input::request_server(&script, &json!({"action": "global_click"}), Duration::from_secs(2))
            .expect("second server call should reuse server");
        let pid1 = r1.get("pid").and_then(|v| v.as_u64()).unwrap();
        let pid2 = r2.get("pid").and_then(|v| v.as_u64()).unwrap();
        assert_eq!(pid1, pid2, "persistent server must reuse one process across calls");

        // Trigger a crash; server must be reaped and respawned cleanly on next call.
        assert!(
            mac_input::request_server(&script, &json!({"action": "crash"}), Duration::from_secs(2)).is_err()
        );
        let r3 = mac_input::request_server(&script, &json!({"action": "frontmost"}), Duration::from_secs(2))
            .expect("server must automatically respawn after crash");
        let pid3 = r3.get("pid").and_then(|v| v.as_u64()).unwrap();
        assert_ne!(pid1, pid3, "respawned server should have a fresh pid");

        mac_input::stop();
        let _ = fs::remove_dir_all(&dir);
    }
}
