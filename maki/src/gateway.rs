use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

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

fn read_token(home: &Path) -> Option<String> {
    if let Some(direct) = env_nonempty("MACHINA_NOTCH_TOKEN") {
        return Some(direct);
    }
    let path = match env_nonempty("MACHINA_NOTCH_TOKEN_FILE") {
        Some(custom) => PathBuf::from(custom),
        None => home.join("notch.token"),
    };
    std::fs::read_to_string(path).ok().and_then(|text| {
        let trimmed = text.trim().to_string();
        if trimmed.is_empty() { None } else { Some(trimmed) }
    })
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
        let mut stream = TcpStream::connect(&socket_addr)
            .map_err(|_| GatewayError::network("Machina is not answering."))?;
        let _ = stream.set_read_timeout(Some(Duration::from_secs(16)));
        let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
        let mut headers = format!(
            "{method} {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\nAccept: application/json\r\n"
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
        stream
            .write_all(headers.as_bytes())
            .map_err(|_| GatewayError::network("Machina is not answering."))?;
        if !payload.is_empty() {
            stream
                .write_all(payload)
                .map_err(|_| GatewayError::network("Machina is not answering."))?;
        }
        stream
            .flush()
            .map_err(|_| GatewayError::network("Machina is not answering."))?;
        let mut raw = Vec::new();
        stream
            .read_to_end(&mut raw)
            .map_err(|_| GatewayError::network("Machina is not answering."))?;
        let split = raw
            .windows(4)
            .position(|window| window == b"\r\n\r\n")
            .map(|index| (index, index + 4))
            .unwrap_or((raw.len(), raw.len()));
        let head = String::from_utf8_lossy(&raw[..split.0]).to_string();
        let body_raw = &raw[split.1..];
        let status = head
            .lines()
            .next()
            .and_then(|line| line.split_whitespace().nth(1))
            .and_then(|code| code.parse::<u16>().ok())
            .unwrap_or(0);
        let lower_head = head.to_ascii_lowercase();
        let decoded = if lower_head.contains("transfer-encoding: chunked") {
            decode_chunked(body_raw)
        } else {
            body_raw.to_vec()
        };
        Ok((status, String::from_utf8_lossy(&decoded).to_string()))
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
        if rest.len() < start + size {
            break;
        }
        out.extend_from_slice(&rest[start..start + size]);
        let next = start + size;
        rest = if rest.len() >= next + 2 && &rest[next..next + 2] == b"\r\n" {
            &rest[next + 2..]
        } else {
            &rest[next..]
        };
    }
    out
}
