use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime};

#[derive(Debug, Clone)]
pub struct GatewayError {
    pub kind: String,
    pub status: u16,
    pub message: String,
}

impl GatewayError {
    pub fn network(message: impl Into<String>) -> Self {
        Self { kind: "network".into(), status: 0, message: message.into() }
    }
    pub fn rpc(message: impl Into<String>) -> Self {
        Self { kind: "rpc".into(), status: 0, message: message.into() }
    }
    pub fn auth(message: impl Into<String>) -> Self {
        Self { kind: "auth".into(), status: 0, message: message.into() }
    }
    pub fn is_busy(&self) -> bool {
        self.status == 409 || self.kind == "busy"
    }
}

#[derive(Debug, Clone)]
pub struct Gateway {
    pub origin: String,
    pub host: String,
    pub port: u16,
    pub home: PathBuf,
}

pub fn home_dir() -> PathBuf {
    if let Ok(value) = std::env::var("MACHINA_HOME") {
        let trimmed = value.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    let home = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".to_string());
    PathBuf::from(home).join(".machina")
}

fn env_nonempty(name: &str) -> Option<String> {
    std::env::var(name)
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
}

struct CachedToken {
    path: PathBuf,
    mtime: Option<SystemTime>,
    checked_at: Instant,
    token: Option<String>,
}

static TOKEN_CACHE: OnceLock<Mutex<Option<CachedToken>>> = OnceLock::new();
static CONN_POOL: OnceLock<Mutex<HashMap<String, Vec<TcpStream>>>> = OnceLock::new();

fn invalidate_token_cache() {
    if let Some(lock) = TOKEN_CACHE.get() {
        if let Ok(mut guard) = lock.lock() {
            *guard = None;
        }
    }
}

fn read_token(home: &Path) -> Option<String> {
    if let Some(direct) = env_nonempty("MACHINA_NOTCH_TOKEN") {
        return Some(direct);
    }
    let path = match env_nonempty("MACHINA_NOTCH_TOKEN_FILE") {
        Some(custom) => PathBuf::from(custom),
        None => home.join("notch.token"),
    };
    let lock = TOKEN_CACHE.get_or_init(|| Mutex::new(None));
    if let Ok(guard) = lock.lock() {
        if let Some(ref cached) = *guard {
            if cached.path == path && cached.checked_at.elapsed() < Duration::from_secs(2) {
                return cached.token.clone();
            }
        }
    }
    let mtime = std::fs::metadata(&path).and_then(|m| m.modified()).ok();
    if let Ok(mut guard) = lock.lock() {
        if let Some(ref mut cached) = *guard {
            if cached.path == path && cached.mtime == mtime && mtime.is_some() {
                cached.checked_at = Instant::now();
                return cached.token.clone();
            }
        }
    }
    let token = std::fs::read_to_string(&path).ok().and_then(|text| {
        let trimmed = text.trim().to_string();
        if trimmed.is_empty() { None } else { Some(trimmed) }
    });
    if let Ok(mut guard) = lock.lock() {
        *guard = Some(CachedToken {
            path,
            mtime,
            checked_at: Instant::now(),
            token: token.clone(),
        });
    }
    token
}

fn checkout_stream(socket_addr: &str) -> Result<(TcpStream, bool), GatewayError> {
    let pool = CONN_POOL.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(mut guard) = pool.lock() {
        if let Some(list) = guard.get_mut(socket_addr) {
            if let Some(stream) = list.pop() {
                return Ok((stream, true));
            }
        }
    }
    let stream = TcpStream::connect(socket_addr)
        .map_err(|_| GatewayError::network("Machina is not answering."))?;
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(16)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    Ok((stream, false))
}

fn return_stream(socket_addr: &str, stream: TcpStream) {
    let pool = CONN_POOL.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(mut guard) = pool.lock() {
        let list = guard.entry(socket_addr.to_string()).or_default();
        if list.len() < 4 {
            list.push(stream);
        }
    }
}

fn find_header_end(buf: &[u8]) -> Option<usize> {
    buf.windows(4).position(|w| w == b"\r\n\r\n")
}

/// Read one complete HTTP/1.1 response from a persistent or closing socket.
/// Returns `(status, body_bytes, can_keep_alive)`.
fn read_http_response(stream: &mut TcpStream) -> Result<(u16, Vec<u8>, bool), std::io::Error> {
    let mut buf = Vec::with_capacity(4096);
    let mut tmp = [0u8; 4096];
    let header_end = loop {
        if let Some(pos) = find_header_end(&buf) {
            break pos;
        }
        let n = stream.read(&mut tmp)?;
        if n == 0 {
            if buf.is_empty() {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::UnexpectedEof,
                    "connection closed before headers",
                ));
            }
            break buf.len();
        }
        buf.extend_from_slice(&tmp[..n]);
        if buf.len() > 256 * 1024 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "HTTP response headers too large",
            ));
        }
    };
    let head = String::from_utf8_lossy(&buf[..header_end]).to_string();
    let body_start = (header_end + 4).min(buf.len());
    let status = head
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|code| code.parse::<u16>().ok())
        .unwrap_or(0);
    let mut content_length: Option<usize> = None;
    let mut chunked = false;
    let mut conn_close = false;
    for line in head.lines().skip(1) {
        if let Some((name, value)) = line.split_once(':') {
            let lname = name.trim().to_ascii_lowercase();
            let lval = value.trim().to_ascii_lowercase();
            if lname == "content-length" {
                content_length = lval.parse::<usize>().ok();
            } else if lname == "transfer-encoding" && lval.contains("chunked") {
                chunked = true;
            } else if lname == "connection" && lval.contains("close") {
                conn_close = true;
            }
        }
    }
    if let Some(expected) = content_length {
        let mut body = Vec::with_capacity(expected);
        body.extend_from_slice(&buf[body_start..]);
        while body.len() < expected {
            let remaining = expected - body.len();
            let to_read = remaining.min(tmp.len());
            let n = stream.read(&mut tmp[..to_read])?;
            if n == 0 {
                break;
            }
            body.extend_from_slice(&tmp[..n]);
        }
        let complete = body.len() >= expected;
        body.truncate(expected);
        return Ok((status, body, complete && !conn_close));
    }
    if chunked {
        let mut raw_body = buf[body_start..].to_vec();
        loop {
            if let Some(decoded) = try_decode_complete_chunked(&raw_body) {
                return Ok((status, decoded, !conn_close));
            }
            let n = stream.read(&mut tmp)?;
            if n == 0 {
                return Ok((status, decode_chunked(&raw_body), false));
            }
            raw_body.extend_from_slice(&tmp[..n]);
        }
    }
    let mut body = buf[body_start..].to_vec();
    stream.read_to_end(&mut body)?;
    Ok((status, body, false))
}

fn try_decode_complete_chunked(body: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    let mut rest = body;
    loop {
        let line_end = rest.windows(2).position(|w| w == b"\r\n")?;
        let size_line = String::from_utf8_lossy(&rest[..line_end]);
        let size_text = size_line.trim().split(';').next().unwrap_or("0").trim();
        let size = usize::from_str_radix(size_text, 16).ok()?;
        let start = line_end + 2;
        if size == 0 {
            let tail = &rest[start..];
            if tail.starts_with(b"\r\n") || tail.windows(4).any(|w| w == b"\r\n\r\n") {
                return Some(out);
            }
            return None;
        }
        let next = start.checked_add(size)?;
        if rest.len() < next + 2 {
            return None;
        }
        out.extend_from_slice(&rest[start..next]);
        rest = &rest[next + 2..];
    }
}

fn parse_loopback_origin(raw: Option<String>) -> (String, String, u16) {
    let value = raw
        .filter(|v| !v.trim().is_empty())
        .unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let trimmed = value.trim().trim_end_matches('/');
    let rest = trimmed
        .strip_prefix("http://")
        .or_else(|| trimmed.strip_prefix("https://"))
        .unwrap_or(trimmed);
    let host_port = rest.split('/').next().unwrap_or("127.0.0.1:8000");
    let (raw_host, port) = if let Some(bracketed) = host_port.strip_prefix('[') {
        if let Some((host, tail)) = bracketed.split_once(']') {
            let port = tail
                .strip_prefix(':')
                .and_then(|p| p.parse::<u16>().ok())
                .filter(|p| *p > 0)
                .unwrap_or(8000);
            (host.to_string(), port)
        } else {
            (host_port.to_string(), 8000)
        }
    } else {
        match host_port.rsplit_once(':') {
            Some((h, p)) if !h.contains(':') => (
                h.to_string(),
                p.parse::<u16>().ok().filter(|p| *p > 0).unwrap_or(8000),
            ),
            _ => (host_port.to_string(), 8000),
        }
    };
    let loopback = matches!(raw_host.as_str(), "127.0.0.1" | "localhost" | "::1");
    let host = if loopback { raw_host } else { "127.0.0.1".to_string() };
    let port = if loopback { port } else { 8000 };
    let origin = if host == "::1" {
        format!("http://[::1]:{}", port)
    } else {
        format!("http://{}:{}", host, port)
    };
    (origin, host, port)
}

impl Gateway {
    pub fn from_env(home: &PathBuf) -> Self {
        let (origin, host, port) = parse_loopback_origin(std::env::var("MACHINA_GATEWAY_URL").ok());
        Self { origin, host, port, home: home.clone() }
    }

    fn request(&self, method: &str, path: &str, body: Option<&[u8]>, auth: bool) -> Result<(u16, String), GatewayError> {
        let addr = if self.host == "::1" {
            format!("[::1]:{}", self.port)
        } else {
            format!("{}:{}", self.host, self.port)
        };
        let socket_addr = if self.host == "localhost" {
            format!("127.0.0.1:{}", self.port)
        } else {
            addr.clone()
        };
        let mut headers = format!(
            "{method} {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: keep-alive\r\nAccept: application/json\r\n"
        );
        if auth {
            if let Some(token) = read_token(&self.home) {
                headers.push_str(&format!("X-Machina-Notch: {token}\r\n"));
            } else if let Some(key) = env_nonempty("MACHINA_API_KEY") {
                headers.push_str(&format!("Authorization: Bearer {key}\r\n"));
            }
        }
        let payload = body.unwrap_or(&[]);
        if body.is_some() {
            headers.push_str("Content-Type: application/json\r\n");
            headers.push_str(&format!("Content-Length: {}\r\n", payload.len()));
        }
        headers.push_str("\r\n");

        for _attempt in 0..2 {
            let (mut stream, reused) = checkout_stream(&socket_addr)?;
            let write_ok = stream.write_all(headers.as_bytes()).is_ok()
                && (payload.is_empty() || stream.write_all(payload).is_ok())
                && stream.flush().is_ok();
            if !write_ok {
                if reused {
                    continue;
                }
                return Err(GatewayError::network("Machina is not answering."));
            }
            match read_http_response(&mut stream) {
                Ok((status, body_bytes, keep_alive)) => {
                    if keep_alive && status > 0 {
                        return_stream(&socket_addr, stream);
                    }
                    return Ok((status, String::from_utf8_lossy(&body_bytes).to_string()));
                }
                Err(_) if reused => continue,
                Err(_) => return Err(GatewayError::network("Machina is not answering.")),
            }
        }
        Err(GatewayError::network("Machina is not answering."))
    }

    pub fn call(&self, method: &str, params: Value) -> Result<Value, GatewayError> {
        if read_token(&self.home).is_none() && env_nonempty("MACHINA_API_KEY").is_none() {
            return Err(GatewayError::auth("No local Machina token is available."));
        }
        let body = json!({"method": method, "params": params}).to_string();
        let (status, text) = self.request("POST", "/rpc", Some(body.as_bytes()), true)?;
        let envelope: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
        if status == 409 {
            let message = envelope
                .pointer("/error/message")
                .and_then(|v| v.as_str())
                .unwrap_or("Maki is busy.")
                .to_string();
            return Err(GatewayError { kind: "busy".into(), status: 409, message });
        }
        if status == 401 || status == 403 {
            invalidate_token_cache();
            return Err(GatewayError { kind: "auth".into(), status, message: "The local token was refused.".into() });
        }
        if status == 0 || status >= 500 {
            return Err(GatewayError { kind: "network".into(), status, message: format!("Gateway HTTP {status}") });
        }
        if let Some(error) = envelope.get("error") {
            if !error.is_null() {
                let message = error.get("message").and_then(|v| v.as_str()).unwrap_or("RPC failed").to_string();
                return Err(GatewayError { kind: "rpc".into(), status, message });
            }
        }
        if !(200..300).contains(&status) {
            let detail = envelope
                .get("detail")
                .or_else(|| envelope.pointer("/error/message"))
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .unwrap_or_else(|| format!("Gateway HTTP {status}"));
            return Err(GatewayError { kind: "http".into(), status, message: detail });
        }
        match envelope.get("result") {
            Some(result) => Ok(result.clone()),
            None => Err(GatewayError::rpc("Gateway returned an invalid response.")),
        }
    }

    #[allow(dead_code)]
    pub fn health(&self) -> Result<Value, GatewayError> {
        let (status, text) = self.request("GET", "/health", None, false)?;
        if status != 200 {
            return Err(GatewayError { kind: "http".into(), status, message: format!("Gateway HTTP {status}") });
        }
        serde_json::from_str(&text).map_err(|e| GatewayError::rpc(e.to_string()))
    }

    pub fn find_machina_binary(&self) -> Option<PathBuf> {
        if let Some(configured) = env_nonempty("MACHINA_BIN") {
            let path = PathBuf::from(configured);
            if path.is_file() {
                return Some(path);
            }
        }
        let names: &[&str] = if cfg!(target_os = "windows") {
            &["machina.cmd", "machina.exe", "machina"]
        } else {
            &["machina"]
        };
        if let Ok(path_var) = std::env::var("PATH") {
            for folder in std::env::split_paths(&path_var) {
                for name in names {
                    let candidate = folder.join(name);
                    if candidate.is_file() {
                        return Some(candidate);
                    }
                }
            }
        }
        None
    }

    pub fn ensure_service(&self) -> bool {
        let Some(binary) = self.find_machina_binary() else { return false };
        let mut command = if cfg!(target_os = "windows")
            && binary
                .extension()
                .and_then(|ext| ext.to_str())
                .map(|ext| ext.eq_ignore_ascii_case("cmd"))
                .unwrap_or(false)
        {
            let mut command = Command::new("cmd");
            command.arg("/C").arg(&binary);
            command
        } else {
            Command::new(&binary)
        };
        let port_text = self.port.to_string();
        command
            .args(["service", "start", "--port", port_text.as_str()])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }
        match command.spawn() {
            Ok(mut child) => {
                std::thread::spawn(move || {
                    let _ = child.wait();
                });
                true
            }
            Err(_) => false,
        }
    }
}

fn decode_chunked(body: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut rest = body;
    loop {
        let Some(line_end) = rest.windows(2).position(|window| window == b"\r\n") else { break };
        let size_line = String::from_utf8_lossy(&rest[..line_end]);
        let size_text = size_line.trim().split(';').next().unwrap_or("0").trim();
        let size = usize::from_str_radix(size_text, 16).unwrap_or(0);
        if size == 0 {
            break;
        }
        let start = line_end + 2;
        let Some(next) = start.checked_add(size) else {
            break;
        };
        if rest.len() < next {
            break;
        }
        out.extend_from_slice(&rest[start..next]);
        rest = if rest.len() >= next + 2 && &rest[next..next + 2] == b"\r\n" {
            &rest[next + 2..]
        } else {
            &rest[next..]
        };
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_chunked_handles_multi_chunk_extensions_and_overflow_header() {
        let valid = b"5;ext=1\r\nhello\r\n6\r\n world\r\n0\r\n\r\n";
        assert_eq!(decode_chunked(valid), b"hello world");
        // Malformed huge chunk size must not panic with integer overflow.
        let overflow = b"ffffffffffffffff\r\nabc\r\n";
        assert_eq!(decode_chunked(overflow), b"");
    }

    #[test]
    fn parse_loopback_origin_rejects_remote_hosts_and_supports_ipv6() {
        let (origin, host, port) = parse_loopback_origin(Some("http://[::1]:9123/".into()));
        assert_eq!((origin.as_str(), host.as_str(), port), ("http://[::1]:9123", "::1", 9123));

        let (origin, host, port) = parse_loopback_origin(Some("https://evil.example:9999".into()));
        assert_eq!((origin.as_str(), host.as_str(), port), ("http://127.0.0.1:8000", "127.0.0.1", 8000));
    }

    #[test]
    fn try_decode_complete_chunked_distinguishes_partial_and_complete() {
        assert_eq!(try_decode_complete_chunked(b"5\r\nhello\r\n"), None);
        assert_eq!(
            try_decode_complete_chunked(b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"),
            Some(b"hello world".to_vec())
        );
    }

    #[test]
    fn keepalive_connection_pool_reuses_socket_and_recovers_from_eof() {
        use std::net::TcpListener;
        let Ok(probe_listener) = TcpListener::bind("127.0.0.1:0") else {
            return;
        };
        let probe_port = probe_listener.local_addr().unwrap().port();
        if let Err(err) = TcpStream::connect(format!("127.0.0.1:{probe_port}")) {
            if err.kind() == std::io::ErrorKind::PermissionDenied {
                return;
            }
        }
        drop(probe_listener);
        let Ok(listener) = TcpListener::bind("127.0.0.1:0") else {
            return;
        };
        let port = listener.local_addr().unwrap().port();
        let accepts = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let accepts_bg = accepts.clone();
        let server = std::thread::spawn(move || {
            for idx in 0..2 {
                let Ok((mut sock, _)) = listener.accept() else { break };
                accepts_bg.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                let _ = sock.set_read_timeout(Some(Duration::from_secs(2)));
                let requests_on_conn = if idx == 0 { 20 } else { 1 };
                for _ in 0..requests_on_conn {
                    let mut req = [0u8; 2048];
                    let Ok(n) = sock.read(&mut req) else { break };
                    if n == 0 {
                        break;
                    }
                    let body = br#"{"result":{"ok":true}}"#;
                    let resp = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: keep-alive\r\n\r\n",
                        body.len()
                    );
                    if sock.write_all(resp.as_bytes()).is_err() || sock.write_all(body).is_err() {
                        break;
                    }
                }
                // Drop socket after 20 requests to exercise stale-EOF reconnect.
            }
        });

        let gw = Gateway {
            origin: format!("http://127.0.0.1:{port}"),
            host: "127.0.0.1".into(),
            port,
            home: PathBuf::from("/tmp/maki-gw-bench-nonexistent"),
        };
        let t0 = Instant::now();
        for _ in 0..20 {
            let (status, text) = gw.request("GET", "/health", None, false).unwrap();
            assert_eq!(status, 200);
            assert!(text.contains("\"ok\":true"));
        }
        let elapsed_us = t0.elapsed().as_secs_f64() * 1_000_000.0 / 20.0;
        eprintln!("[BENCH] gateway keep-alive loopback avg = {:.1} us/req", elapsed_us);
        assert_eq!(accepts.load(std::sync::atomic::Ordering::SeqCst), 1);
        // 21st request hits closed socket and transparently reconnects once.
        let (status, _) = gw.request("GET", "/health", None, false).unwrap();
        assert_eq!(status, 200);
        assert_eq!(accepts.load(std::sync::atomic::Ordering::SeqCst), 2);
        let _ = server.join();
    }
}
