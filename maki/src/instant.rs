use crate::state::{now_ms, AppState, LastReply};
use crate::windows::{collapse_panel, emit_snapshot, send_overlay_command};
use serde_json::json;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::AppHandle;

#[derive(Clone, Debug, PartialEq)]
enum Instant {
    Open { target: String },
    Click { button: &'static str, count: u32, x: Option<f64>, y: Option<f64> },
    Type { text: String },
    Press { chord: String },
    Scroll { dy: i32, dx: i32 },
}

fn is_tasky(word: &str) -> bool {
    matches!(
        word,
        "and" | "then" | "in" | "into" | "on" | "onto" | "to" | "with" | "for" | "from" | "at" | "about" | "after" | "before" | "until" | "so" | "that" | "which" | "if"
    )
}

fn has_tasky(text: &str) -> bool {
    text.split_whitespace().any(|word| {
        let clean: String = word.chars().filter(|c| c.is_alphanumeric()).collect::<String>().to_lowercase();
        is_tasky(&clean)
    }) || text.chars().any(|c| matches!(c, ',' | ';' | ':' | '!' | '?'))
}

fn strip_polite(text: &str) -> String {
    let mut value = text.trim().to_string();
    loop {
        let lower = value.to_lowercase();
        let mut stripped = false;
        for prefix in [
            "please ", "hey maki, ", "hey maki ", "maki, ", "maki ", "can you ", "could you ", "would you ",
        ] {
            if lower.starts_with(prefix) {
                value = value[prefix.len()..].trim_start().to_string();
                stripped = true;
                break;
            }
        }
        if !stripped {
            break;
        }
    }
    let lower = value.to_lowercase();
    for suffix in [" please.", " please", ", please", " please!"] {
        if lower.ends_with(suffix) {
            value = value[..value.len() - suffix.len()].trim_end_matches(',').trim().to_string();
            break;
        }
    }
    value
}

fn unquote(text: &str) -> Option<String> {
    let trimmed = text.trim();
    let pairs = [('"', '"'), ('\'', '\''), ('“', '”')];
    for (open, close) in pairs {
        if trimmed.starts_with(open) && trimmed.ends_with(close) && trimmed.len() >= 2 {
            return Some(trimmed[open.len_utf8()..trimmed.len() - close.len_utf8()].to_string());
        }
    }
    None
}

fn looks_like_url(name: &str) -> bool {
    let lower = name.to_lowercase();
    if lower.starts_with("http://") || lower.starts_with("https://") || lower.starts_with("www.") {
        return true;
    }
    if lower.ends_with(".app") || name.contains(char::is_whitespace) || name.contains('/') {
        return false;
    }
    if let Some((host, tld)) = lower.rsplit_once('.') {
        return !host.is_empty()
            && !host.ends_with(".app")
            && (2..=24).contains(&tld.len())
            && tld.chars().all(|c| c.is_ascii_alphabetic());
    }
    false
}

fn page_lines(count: f64) -> i32 {
    ((count * 22.0).round() as i32).clamp(1, 120)
}

fn parse_scroll(low: &str) -> Option<Instant> {
    let tokens: Vec<&str> = low.split_whitespace().collect();
    if tokens.is_empty() {
        return None;
    }
    if tokens.len() == 2 && tokens[0] == "page" {
        return match tokens[1] {
            "down" => Some(Instant::Scroll { dy: -page_lines(1.0), dx: 0 }),
            "up" => Some(Instant::Scroll { dy: page_lines(1.0), dx: 0 }),
            _ => None,
        };
    }
    if tokens[0] != "scroll" && tokens[0] != "go" && tokens[0] != "move" {
        return None;
    }
    let dir_index = if tokens[0] == "scroll" { 1 } else if tokens.len() > 1 && tokens[1] == "scroll" { 2 } else { return None };
    if tokens.len() <= dir_index {
        return None;
    }
    let sign = match tokens[dir_index] {
        "down" => -1,
        "up" => 1,
        _ => return None,
    };
    let rest = &tokens[dir_index + 1..];
    if rest.is_empty() {
        return Some(Instant::Scroll { dy: sign * 12, dx: 0 });
    }
    let joined = rest.join(" ");
    if joined.contains("page") || joined.contains("screen") {
        if joined.contains("half") {
            return Some(Instant::Scroll { dy: sign * page_lines(0.5), dx: 0 });
        }
        let mut pages = 1.0_f64;
        for token in rest {
            if let Ok(number) = token.parse::<f64>() {
                if (1.0..=10.0).contains(&number) {
                    pages = number;
                }
            } else if let Some(word) = match *token {
                "one" => Some(1.0),
                "two" => Some(2.0),
                "three" => Some(3.0),
                "four" => Some(4.0),
                "five" => Some(5.0),
                _ => None,
            } {
                pages = word;
            }
        }
        return Some(Instant::Scroll { dy: sign * page_lines(pages), dx: 0 });
    }
    if rest.len() == 1 {
        if let Ok(notches) = rest[0].parse::<i32>() {
            if (1..=30).contains(&notches) {
                return Some(Instant::Scroll { dy: sign * notches * 4, dx: 0 });
            }
            return None;
        }
        return match rest[0] {
            "a" | "bit" | "little" => Some(Instant::Scroll { dy: sign * 4, dx: 0 }),
            "lot" => Some(Instant::Scroll { dy: sign * 30, dx: 0 }),
            _ => None,
        };
    }
    if rest == ["a", "little"] || rest == ["a", "little", "bit"] || rest == ["a", "bit"] {
        return Some(Instant::Scroll { dy: sign * 6, dx: 0 });
    }
    if rest == ["a", "lot"] {
        return Some(Instant::Scroll { dy: sign * 30, dx: 0 });
    }
    None
}

fn normalize_chord(text: &str) -> Option<String> {
    let mut chord = text.trim().to_string();
    let lower = chord.to_lowercase();
    if lower.starts_with("the ") {
        chord = chord[4..].trim().to_string();
    }
    let lower = chord.to_lowercase();
    for suffix in [" keys", " key"] {
        if lower.ends_with(suffix) {
            chord = chord[..chord.len() - suffix.len()].trim().to_string();
            break;
        }
    }
    let parts: Vec<String> = chord
        .split(|c: char| c.is_whitespace() || c == '+')
        .filter(|part| !part.is_empty())
        .map(|part| match part.to_lowercase().as_str() {
            "command" | "cmd" | "meta" => "cmd".to_string(),
            "option" | "alt" | "opt" => "alt".to_string(),
            "control" | "ctrl" => "ctrl".to_string(),
            "shift" => "shift".to_string(),
            other => other.to_string(),
        })
        .collect();
    if parts.is_empty() || parts.len() > 5 {
        return None;
    }
    let last = parts.last().unwrap().to_lowercase();
    if ["the", "a", "an", "it", "that", "this", "button", "key"].contains(&last.as_str()) {
        return None;
    }
    if parts.len() > 1 && !["cmd", "alt", "ctrl", "shift"].iter().any(|m| parts[..parts.len() - 1].iter().any(|p| p == m)) {
        return None;
    }
    Some(parts.join("+"))
}

fn parse(raw: &str, platform: &str) -> Option<Instant> {
    if raw.trim().is_empty() || raw.contains('\n') || raw.chars().count() > 2000 {
        return None;
    }
    let original = raw.trim();
    let lower_original = original.to_lowercase();
    // "type ..." keeps the literal text (quotes optional)
    if lower_original.starts_with("type ") || lower_original.starts_with("type:") {
        let body_raw = original[4..].trim_start_matches(':').trim();
        if body_raw.is_empty() {
            return None;
        }
        let body = match unquote(body_raw) {
            Some(quoted) => quoted,
            None => {
                let lower = body_raw.to_lowercase();
                let first = lower.split_whitespace().next().unwrap_or("");
                if ["a", "an", "the", "my", "some", "this", "that", "new"].contains(&first) || has_tasky(body_raw) {
                    return None;
                }
                body_raw.to_string()
            }
        };
        if body.is_empty() || body.chars().count() > 2000 || body.chars().any(|c| c.is_control() && c != ' ') {
            return None;
        }
        return Some(Instant::Type { text: body });
    }

    let request = strip_polite(original);
    if request.is_empty() {
        return None;
    }
    let trimmed = request.trim_end_matches([' ', '.', '!']);
    let low = trimmed.to_lowercase();
    let lower_chars = low.to_lowercase();

    if let Some(rest) = low.strip_prefix("open ") {
        let _ = rest;
        let mut name = trimmed[5..].trim().to_string();
        if let Some(quoted) = unquote(&name) {
            name = quoted;
        }
        let lower_name = name.to_lowercase();
        if lower_name.starts_with("the ") || lower_name.starts_with("my ") {
            name = name[4..].trim().to_string();
        }
        for suffix in [" application", " app", " folder"] {
            if name.to_lowercase().ends_with(suffix) {
                name = name[..name.len() - suffix.len()].trim().to_string();
                break;
            }
        }
        if name.to_lowercase().ends_with(".app") && name.len() > 4 {
            name = name[..name.len() - 4].trim().to_string();
        }
        if name.is_empty() || name.chars().count() > 120 || name.chars().any(|c| c.is_control()) {
            return None;
        }
        if looks_like_url(&name) || name.contains('/') || name.starts_with('~') {
            return Some(Instant::Open { target: name });
        }
        if name.split_whitespace().count() > 4 {
            return None;
        }
        let first = name.split_whitespace().next().unwrap_or("").to_lowercase();
        if ["a", "an", "the", "my", "some", "this", "that", "new"].contains(&first.as_str()) || has_tasky(&name) {
            return None;
        }
        if !name.chars().all(|c| c.is_alphanumeric() || " .'&+~/-_".contains(c)) {
            return None;
        }
        if ["tab", "window", "it", "this", "that", "up", "a new tab", "new tab"].contains(&lower_name.as_str()) {
            return None;
        }
        return Some(Instant::Open { target: name });
    }

    if let Some(scroll) = parse_scroll(&lower_chars) {
        return Some(scroll);
    }

    match lower_chars.as_str() {
        "next tab" | "go to next tab" | "switch to next tab" => {
            return Some(Instant::Press { chord: "ctrl+tab".into() });
        }
        "previous tab" | "prev tab" | "go to previous tab" | "switch to previous tab" => {
            return Some(Instant::Press { chord: "ctrl+shift+tab".into() });
        }
        "zoom in" => {
            let modifier = if platform == "darwin" { "cmd" } else { "ctrl" };
            return Some(Instant::Press { chord: format!("{modifier}+=") });
        }
        "zoom out" => {
            let modifier = if platform == "darwin" { "cmd" } else { "ctrl" };
            return Some(Instant::Press { chord: format!("{modifier}+-") });
        }
        "undo" | "undo that" | "undo it" => {
            let modifier = if platform == "darwin" { "cmd" } else { "ctrl" };
            return Some(Instant::Press { chord: format!("{modifier}+z") });
        }
        "click" | "click here" | "click there" | "click it" | "click that" => {
            return Some(Instant::Click { button: "left", count: 1, x: None, y: None });
        }
        "double click" | "double-click" => {
            return Some(Instant::Click { button: "left", count: 2, x: None, y: None });
        }
        "right click" | "right-click" => {
            return Some(Instant::Click { button: "right", count: 1, x: None, y: None });
        }
        _ => {}
    }

    if let Some(rest) = low.strip_prefix("click ") {
        let parts: Vec<&str> = rest.split_whitespace().collect();
        if parts.len() == 2 {
            if let (Ok(x), Ok(y)) = (parts[0].parse::<f64>(), parts[1].parse::<f64>()) {
                return Some(Instant::Click { button: "left", count: 1, x: Some(x), y: Some(y) });
            }
        }
        // "double click here" etc.
        return match rest {
            "here" | "there" | "it" | "that" => Some(Instant::Click { button: "left", count: 1, x: None, y: None }),
            _ => None,
        };
    }

    if low.starts_with("press ") {
        let chord = normalize_chord(&request[6..])?;
        return Some(Instant::Press { chord });
    }

    None
}

#[cfg(target_os = "macos")]
fn resolve_mac_app(name: &str) -> Option<PathBuf> {
    let lower = name.trim().trim_end_matches(".app").to_lowercase();
    if lower.is_empty() {
        return None;
    }
    let alias = match lower.as_str() {
        "chrome" | "google chrome" => Some("Google Chrome"),
        "vscode" | "vs code" | "code" => Some("Visual Studio Code"),
        "edge" | "microsoft edge" => Some("Microsoft Edge"),
        "word" => Some("Microsoft Word"),
        "excel" => Some("Microsoft Excel"),
        "powerpoint" => Some("Microsoft PowerPoint"),
        "settings" | "system preferences" => Some("System Settings"),
        "textedit" | "text edit" => Some("TextEdit"),
        "activity" => Some("Activity Monitor"),
        "appstore" => Some("App Store"),
        "quicktime" => Some("QuickTime Player"),
        _ => None,
    };
    let wanted: Vec<String> = if let Some(alias) = alias {
        vec![lower.clone(), alias.to_lowercase()]
    } else {
        vec![lower.clone()]
    };
    let mut dirs: Vec<PathBuf> = vec![
        PathBuf::from("/Applications"),
        PathBuf::from("/System/Applications"),
        PathBuf::from("/System/Applications/Utilities"),
        PathBuf::from("/Applications/Utilities"),
    ];
    if let Ok(home) = std::env::var("HOME") {
        dirs.push(PathBuf::from(&home).join("Applications"));
    }
    let mut apps: Vec<(String, PathBuf)> = Vec::new();
    for dir in &dirs {
        let Ok(entries) = std::fs::read_dir(dir) else { continue };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().and_then(|e| e.to_str()).map(|e| e.eq_ignore_ascii_case("app")).unwrap_or(false) {
                if let Some(stem) = path.file_stem().and_then(|s| s.to_str()) {
                    apps.push((stem.to_lowercase(), path));
                }
            } else if path.is_dir() {
                // One nested level for vendor folders such as /Applications/Utilities
                if let Ok(children) = std::fs::read_dir(&path) {
                    for child in children.flatten() {
                        let child_path = child.path();
                        if child_path.extension().and_then(|e| e.to_str()).map(|e| e.eq_ignore_ascii_case("app")).unwrap_or(false) {
                            if let Some(stem) = child_path.file_stem().and_then(|s| s.to_str()) {
                                apps.push((stem.to_lowercase(), child_path));
                            }
                        }
                    }
                }
            }
        }
    }
    for (stem, path) in &apps {
        if wanted.iter().any(|target| stem == target) {
            return Some(path.clone());
        }
    }
    for (stem, path) in &apps {
        if wanted.iter().any(|target| stem.ends_with(&format!(" {target}")) || target.ends_with(&format!(" {stem}"))) {
            return Some(path.clone());
        }
    }
    None
}

fn run_open(target: &str) -> Result<String, String> {
    let mut url = target.to_string();
    let is_url = looks_like_url(target);
    if is_url && !url.contains("://") {
        url = format!("https://{url}");
    }
    #[cfg(target_os = "macos")]
    {
        let try_open = |args: &[&str]| {
            Command::new("/usr/bin/open")
                .args(args)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .map(|s| s.success())
                .unwrap_or(false)
        };
        if is_url {
            if try_open(&[&url]) {
                return Ok(target.to_string());
            }
            return Err(format!("Couldn't open {target}."));
        }
        let mut opened_names: Vec<String> = vec![target.trim_end_matches(".app").to_lowercase()];
        let mut opened = try_open(&["-a", target]);
        if !opened {
            if let Some(app) = resolve_mac_app(target) {
                if let Some(stem) = app.file_stem().and_then(|s| s.to_str()) {
                    opened_names.push(stem.to_lowercase());
                }
                opened = try_open(&[app.to_string_lossy().as_ref()]);
            }
        }
        if opened {
            // Give LaunchServices a moment to bring the app forward so the
            // confirmation is drawn after the app is actually on screen.
            let deadline = std::time::Instant::now() + std::time::Duration::from_millis(1800);
            while std::time::Instant::now() < deadline {
                if let Some(front) = crate::native::frontmost_app_name() {
                    let front_lower = front.to_lowercase();
                    if opened_names.iter().any(|name| *name == front_lower || front_lower.ends_with(name) || name.ends_with(&front_lower)) {
                        break;
                    }
                }
                std::thread::sleep(std::time::Duration::from_millis(70));
            }
            return Ok(target.to_string());
        }
        // Folders or documents by path/name
        let home = std::env::var("HOME").unwrap_or_default();
        let expanded = if let Some(rest) = target.strip_prefix("~/") {
            PathBuf::from(&home).join(rest)
        } else {
            PathBuf::from(target)
        };
        for candidate in [expanded, PathBuf::from(&home).join(target)] {
            if candidate.exists() && try_open(&[candidate.to_string_lossy().as_ref()]) {
                return Ok(target.to_string());
            }
        }
        return Err(format!("Couldn't open {target}."));
    }
    #[cfg(target_os = "windows")]
    {
        let _ = is_url;
        let status = Command::new("cmd")
            .args(["/C", "start", "", &url])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        return if status.map(|s| s.success()).unwrap_or(false) {
            Ok(target.to_string())
        } else {
            Err(format!("Couldn't open {target}."))
        };
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    {
        let _ = (url, is_url);
        Err(format!("Couldn't open {target}."))
    }
}

fn execute(state: &AppState, command: &Instant) -> Result<String, String> {
    match command {
        Instant::Open { target } => run_open(target).map(|name| format!("Opened {}.", name)),
        Instant::Click { button, count, x, y } => {
            let mut request = json!({"action": "global_click", "button": button, "count": count});
            if let (Some(x), Some(y)) = (x, y) {
                request["x"] = json!(x);
                request["y"] = json!(y);
            }
            let result = crate::native::run_input(state, request, 4000);
            let outcome = result.get("outcome").and_then(|v| v.as_str()).unwrap_or("unavailable");
            if outcome == "ok" {
                Ok(match (*button, *count) {
                    ("right", _) => "Right-clicked.".into(),
                    (_, 2) => "Double-clicked.".into(),
                    _ => "Clicked.".into(),
                })
            } else if outcome == "permission" {
                Err("Allow Accessibility for Maki to control the cursor.".into())
            } else {
                Err("Couldn't click there.".into())
            }
        }
        Instant::Type { text } => {
            let result = crate::native::run_input(state, json!({"action": "global_type", "text": text}), 8000);
            let outcome = result.get("outcome").and_then(|v| v.as_str()).unwrap_or("unavailable");
            if outcome == "ok" {
                Ok("Typed.".into())
            } else if outcome == "permission" {
                Err("Allow Accessibility for Maki to type.".into())
            } else {
                Err("Couldn't type that.".into())
            }
        }
        Instant::Press { chord } => {
            let result = crate::native::run_input(state, json!({"action": "global_key", "chord": chord}), 4000);
            let outcome = result.get("outcome").and_then(|v| v.as_str()).unwrap_or("unavailable");
            if outcome == "ok" {
                Ok(format!("Pressed {chord}."))
            } else if outcome == "permission" {
                Err("Allow Accessibility for Maki to press keys.".into())
            } else {
                Err(format!("Unknown key: {chord}."))
            }
        }
        Instant::Scroll { dy, dx } => {
            let result = crate::native::run_input(state, json!({"action": "global_scroll", "dy": dy, "dx": dx}), 4000);
            let outcome = result.get("outcome").and_then(|v| v.as_str()).unwrap_or("unavailable");
            if outcome == "ok" {
                Ok(if *dy < 0 { "Scrolled down.".into() } else { "Scrolled up.".into() })
            } else if outcome == "permission" {
                Err("Allow Accessibility for Maki to scroll.".into())
            } else {
                Err("Couldn't scroll.".into())
            }
        }
    }
}

/// Run a short local desktop command without waking the model. Returns true
/// when the text matched the instant grammar and was handled here.
pub fn try_run(app: &AppHandle, state: &Arc<AppState>, raw: &str) -> bool {
    let Some(command) = parse(raw, &state.platform) else { return false };
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        let result = execute(&state, &command);
        let (text, failed) = match result {
            Ok(text) => (text, false),
            Err(text) => (text, true),
        };
        let now = now_ms();
        {
            let mut core = state.core.lock().unwrap();
            core.last_reply = Some(LastReply { text: text.clone(), at: now, failed });
            core.notice = None;
            core.mark_hot(now, 2500);
        }
        send_overlay_command(
            &app,
            &state,
            json!({"type": "response:draw", "text": text, "failed": failed}),
            true,
        );
        emit_snapshot(&app, &state);
        thread::sleep(Duration::from_millis(300));
        let should_collapse = {
            let core = state.core.lock().unwrap();
            (core.shell == "glance" || core.shell == "panel")
                && core.presence_view == "bar"
                && core.local_turn.is_none()
        };
        if should_collapse {
            collapse_panel(&app, &state);
        }
    });
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn open_apps_and_urls_match() {
        assert_eq!(parse("open TextEdit", "darwin"), Some(Instant::Open { target: "TextEdit".into() }));
        assert_eq!(parse("Please open Safari.", "darwin"), Some(Instant::Open { target: "Safari".into() }));
        assert_eq!(parse("open https://example.com", "darwin"), Some(Instant::Open { target: "https://example.com".into() }));
        assert_eq!(parse("open Chrome.app", "darwin"), Some(Instant::Open { target: "Chrome".into() }));
        assert_eq!(parse("open example.com", "darwin"), Some(Instant::Open { target: "example.com".into() }));
        assert_eq!(parse("open the settings and turn on dark mode", "darwin"), None);
        assert_eq!(parse("open a new tab", "darwin"), None);
    }

    #[test]
    fn click_scroll_press_and_type_match() {
        assert_eq!(parse("click", "darwin"), Some(Instant::Click { button: "left", count: 1, x: None, y: None }));
        assert_eq!(parse("double click", "darwin"), Some(Instant::Click { button: "left", count: 2, x: None, y: None }));
        assert_eq!(parse("right-click", "darwin"), Some(Instant::Click { button: "right", count: 1, x: None, y: None }));
        assert_eq!(parse("click 100 200", "darwin"), Some(Instant::Click { button: "left", count: 1, x: Some(100.0), y: Some(200.0) }));
        assert_eq!(parse("scroll down", "darwin"), Some(Instant::Scroll { dy: -12, dx: 0 }));
        assert_eq!(parse("scroll down 2 pages", "darwin"), Some(Instant::Scroll { dy: -44, dx: 0 }));
        assert_eq!(parse("press cmd+t", "darwin"), Some(Instant::Press { chord: "cmd+t".into() }));
        assert_eq!(parse("type \"hello there\"", "darwin"), Some(Instant::Type { text: "hello there".into() }));
        assert_eq!(parse("type a reply to Anna", "darwin"), None);
        assert_eq!(parse("undo that", "darwin"), Some(Instant::Press { chord: "cmd+z".into() }));
    }
}
