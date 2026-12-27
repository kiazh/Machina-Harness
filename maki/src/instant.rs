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
    ChessBoard { variant: &'static str },
    CastlePaint,
    DragonPaint,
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

/// "draw a dragon", "paint me a dragon", typo variants, etc. Runs locally
/// on Maki Paint's brush-only emerald dragon scene.
fn dragon_request(low: &str) -> bool {
    let tokens: Vec<&str> = low.split(|c: char| !c.is_alphanumeric()).filter(|t| !t.is_empty()).collect();
    let verb = tokens.iter().any(|t| {
        (t.starts_with("draw") && !t.starts_with("drawing")) || matches!(*t, "make" | "create" | "sketch" | "paint" | "put")
    });
    let dragon = tokens.iter().any(|t| t.starts_with("dragon") || t.starts_with("dragn") || t.starts_with("draggon") || t.starts_with("dargon"));
    verb && dragon
}

/// "draw a 3D castle", "paint a castle with brush strokes only", etc.
/// Lands on Maki Paint's brush-only castle scene; no model call and no shapes.
fn castle_request(low: &str) -> bool {
    let tokens: Vec<&str> = low.split(|c: char| !c.is_alphanumeric()).filter(|t| !t.is_empty()).collect();
    let verb = tokens.iter().any(|t| {
        (t.starts_with("draw") && !t.starts_with("drawing")) || matches!(*t, "make" | "create" | "sketch" | "paint" | "put")
    });
    let castle = tokens.iter().any(|t| {
        t.starts_with("castl") || t.starts_with("castel") || t.starts_with("caslte") || t.starts_with("casttle")
    });
    verb && castle
}

/// Recognise drawing requests for a chess board in any phrasing, e.g.
/// "open Google Drawings and draw a realistic chess board", "sketch a 3D
/// chessboard", "draw a flat chess board" or typo variants like "goggle
/// drawing ... realistuic chess baord". Returns "3d" by default and "2d" for
/// explicit flat/2D/non-3D wording. None means let the model handle it.
fn chess_board_request(low: &str) -> Option<&'static str> {
    let tokens: Vec<&str> = low.split(|c: char| !c.is_alphanumeric()).filter(|t| !t.is_empty()).collect();
    let verb = tokens.iter().any(|t| {
        (t.starts_with("draw") && !t.starts_with("drawing")) || matches!(*t, "make" | "create" | "sketch" | "paint" | "put")
    });
    let chess = tokens.iter().any(|t| t.starts_with("chess") || t.starts_with("ches") || t.contains("chess"));
    let board = tokens.iter().any(|t| {
        t.starts_with("board") || t.contains("board") || t.starts_with("baord") || t.starts_with("bord")
    });
    if !(verb && chess && board) {
        return None;
    }
    let flat_word = tokens.iter().any(|t| matches!(*t, "2d" | "flat" | "planar" | "orthographic" | "topdown" | "overhead"));
    let top_down = tokens.windows(2).any(|pair| pair[0] == "top" && pair[1] == "down");
    let non_3d = tokens.windows(2).any(|pair| (pair[0] == "non" || pair[0] == "no") && pair[1] == "3d");
    Some(if flat_word || top_down || non_3d { "2d" } else { "3d" })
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

fn site_entry(value: &str) -> Option<(&'static str, &'static str)> {
    let lower = value.trim().trim_end_matches('/').to_lowercase();
    let cleaned = lower
        .strip_prefix("https://")
        .or_else(|| lower.strip_prefix("http://"))
        .unwrap_or(&lower)
        .trim_start_matches("www.");
    let sites: &[(&str, &str, &str)] = &[
        ("youtube", "YouTube", "https://www.youtube.com"),
        ("you tube", "YouTube", "https://www.youtube.com"),
        ("youtube.com", "YouTube", "https://www.youtube.com"),
        ("youtu.be", "YouTube", "https://www.youtube.com"),
        ("google", "Google", "https://www.google.com"),
        ("google.com", "Google", "https://www.google.com"),
        ("gmail", "Gmail", "https://mail.google.com"),
        ("gmail.com", "Gmail", "https://mail.google.com"),
        ("mail.google.com", "Gmail", "https://mail.google.com"),
        ("github", "GitHub", "https://github.com"),
        ("github.com", "GitHub", "https://github.com"),
        ("reddit", "Reddit", "https://www.reddit.com"),
        ("reddit.com", "Reddit", "https://www.reddit.com"),
        ("twitter", "X", "https://x.com"),
        ("x", "X", "https://x.com"),
        ("x.com", "X", "https://x.com"),
        ("twitter.com", "X", "https://x.com"),
        ("netflix", "Netflix", "https://www.netflix.com"),
        ("netflix.com", "Netflix", "https://www.netflix.com"),
        ("spotify", "Spotify", "https://open.spotify.com"),
        ("open.spotify.com", "Spotify", "https://open.spotify.com"),
        ("amazon", "Amazon", "https://www.amazon.com"),
        ("amazon.com", "Amazon", "https://www.amazon.com"),
        ("wikipedia", "Wikipedia", "https://www.wikipedia.org"),
        ("wikipedia.org", "Wikipedia", "https://www.wikipedia.org"),
        ("chatgpt", "ChatGPT", "https://chatgpt.com"),
        ("chatgpt.com", "ChatGPT", "https://chatgpt.com"),
        ("claude", "Claude", "https://claude.ai"),
        ("claude.ai", "Claude", "https://claude.ai"),
        ("linkedin", "LinkedIn", "https://www.linkedin.com"),
        ("linkedin.com", "LinkedIn", "https://www.linkedin.com"),
        ("instagram", "Instagram", "https://www.instagram.com"),
        ("instagram.com", "Instagram", "https://www.instagram.com"),
        ("facebook", "Facebook", "https://www.facebook.com"),
        ("facebook.com", "Facebook", "https://www.facebook.com"),
        ("twitch", "Twitch", "https://www.twitch.tv"),
        ("twitch.tv", "Twitch", "https://www.twitch.tv"),
        ("maps", "Google Maps", "https://maps.google.com"),
        ("google maps", "Google Maps", "https://maps.google.com"),
        ("maps.google.com", "Google Maps", "https://maps.google.com"),
        ("drive", "Google Drive", "https://drive.google.com"),
        ("google drive", "Google Drive", "https://drive.google.com"),
        ("docs", "Google Docs", "https://docs.google.com"),
        ("google docs", "Google Docs", "https://docs.google.com"),
        ("google drawings", "Google Drawings", "https://docs.google.com/drawings/"),
        ("google drawing", "Google Drawings", "https://docs.google.com/drawings/"),
        ("drawings", "Google Drawings", "https://docs.google.com/drawings/"),
        ("docs.google.com/drawings", "Google Drawings", "https://docs.google.com/drawings/"),
        ("drawings.google.com", "Google Drawings", "https://docs.google.com/drawings/"),
        ("google sheets", "Google Sheets", "https://docs.google.com/spreadsheets/"),
        ("sheets", "Google Sheets", "https://docs.google.com/spreadsheets/"),
        ("google slides", "Google Slides", "https://docs.google.com/presentation/"),
        ("slides", "Google Slides", "https://docs.google.com/presentation/"),
        ("calendar", "Google Calendar", "https://calendar.google.com"),
        ("translate", "Google Translate", "https://translate.google.com"),
        ("news", "Google News", "https://news.google.com"),
        ("stackoverflow", "Stack Overflow", "https://stackoverflow.com"),
        ("stack overflow", "Stack Overflow", "https://stackoverflow.com"),
        ("notion", "Notion", "https://www.notion.so"),
        ("figma", "Figma", "https://www.figma.com"),
        ("vercel", "Vercel", "https://vercel.com"),
        ("discord", "Discord", "https://discord.com/app"),
        ("whatsapp", "WhatsApp", "https://web.whatsapp.com"),
    ];
    for (key, label, url) in sites {
        if lower == *key || cleaned == *key {
            return Some((label, url));
        }
    }
    None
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

fn encode_query(value: &str) -> String {
    let mut out = String::new();
    for byte in value.as_bytes() {
        match *byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(*byte as char);
            }
            b' ' => out.push('+'),
            other => out.push_str(&format!("%{:02X}", other)),
        }
    }
    out
}

fn strip_ascii_prefix<'a>(text: &'a str, prefix: &str) -> Option<&'a str> {
    let lower = text.to_ascii_lowercase();
    let boundary = prefix.len();
    if lower.starts_with(prefix) && text.len() >= boundary && text.is_char_boundary(boundary) {
        Some(text[boundary..].trim_start())
    } else {
        None
    }
}

fn normalize_clauses(raw: &str) -> String {
    let mut cleaned = String::with_capacity(raw.len());
    for ch in raw.chars() {
        if matches!(ch, ',' | ';') {
            cleaned.push(' ');
        } else {
            cleaned.push(ch);
        }
    }
    cleaned.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn strip_connectors(mut text: &str) -> &str {
    loop {
        let mut changed = false;
        for connector in ["and then ", "then ", "and ", "to "] {
            if let Some(rest) = strip_ascii_prefix(text, connector) {
                text = rest;
                changed = true;
                break;
            }
        }
        if !changed {
            break;
        }
    }
    text
}

fn clean_search_query(raw: &str) -> Option<String> {
    let mut query = raw.trim().trim_end_matches(['.', '!', '?']).trim();
    loop {
        let mut stripped = false;
        for prefix in ["for ", "and ", "about ", "to "] {
            if let Some(rest) = strip_ascii_prefix(query, prefix) {
                query = rest.trim();
                stripped = true;
                break;
            }
        }
        if !stripped {
            break;
        }
    }
    let query = query
        .trim_matches(|c| c == '"' || c == '\'' || c == '“' || c == '”')
        .trim();
    if query.is_empty() || query.chars().count() > 200 || query.chars().any(|c| c.is_control()) {
        return None;
    }
    let lowered = query.to_lowercase();
    if [" then ", " and then "].iter().any(|marker| lowered.contains(marker)) {
        return None;
    }
    Some(query.to_string())
}

fn site_search_target(site: &str, query: &str) -> String {
    match site {
        "youtube" => format!(
            "https://www.youtube.com/results?search_query={}",
            encode_query(query)
        ),
        _ => format!("https://www.google.com/search?q={}", encode_query(query)),
    }
}

fn leading_site(text: &str) -> Option<(&'static str, &str)> {
    for (word, site) in [("youtube", "youtube"), ("you tube", "youtube"), ("google", "google")] {
        if let Some(rest) = strip_ascii_prefix(text, &format!("{word} ")) {
            return Some((site, rest));
        }
    }
    None
}

fn trailing_site(text: &str) -> Option<(&'static str, &str)> {
    let lower = text.to_ascii_lowercase();
    for (suffix, site) in [(" on youtube", "youtube"), (" on google", "google")] {
        if lower.ends_with(suffix) && text.len() > suffix.len() {
            let cut = text.len() - suffix.len();
            if text.is_char_boundary(cut) {
                return Some((site, text[..cut].trim_end()));
            }
        }
    }
    None
}

/// Strip a leading search verb and report whether a leading site name should
/// be treated as the target site (true for "search youtube ...") instead of
/// query text (false for "search for ...", "look up ...", "find ...").
fn strip_search_verb(text: &str) -> Option<(bool, &str)> {
    for (prefix, direct_site) in [
        ("search for ", false),
        ("search up ", false),
        ("search ", true),
        ("look up ", false),
        ("look for ", false),
        ("find ", false),
    ] {
        if let Some(rest) = strip_ascii_prefix(text, prefix) {
            return Some((direct_site, rest.trim_start()));
        }
    }
    None
}

fn query_for_site(site: &str, rest: &str, extra_connectors: bool) -> Option<String> {
    let mut rest = rest.trim();
    if extra_connectors {
        rest = strip_connectors(rest);
    }
    if let Some((trail_site, before)) = trailing_site(rest) {
        if let Some(query) = clean_search_query(before) {
            return Some(site_search_target(trail_site, &query));
        }
    }
    let query = clean_search_query(rest)?;
    Some(site_search_target(site, &query))
}

fn search_request(raw: &str) -> Option<String> {
    let normalized = normalize_clauses(raw);
    let mut text = normalized.trim().trim_end_matches(['.', '!', '?']).trim().to_string();
    let mut chrome_wrapped = false;
    for wrapper in [
        "open google chrome and then ",
        "open google chrome and ",
        "open google chrome ",
        "open chrome and then ",
        "open chrome and ",
        "open chrome then ",
        "open chrome ",
        "go to chrome and ",
        "go to chrome ",
        "in chrome ",
    ] {
        if let Some(rest) = strip_ascii_prefix(&text, wrapper) {
            text = strip_connectors(rest).to_string();
            chrome_wrapped = true;
            break;
        }
    }
    if text.is_empty() {
        return None;
    }

    // "open youtube and search for mc mod" / "open google search cats".
    // Require an explicit search verb after the site so multi-step requests
    // such as "open Google Drawings and write a poem" still reach the model.
    if let Some(after_open) = strip_ascii_prefix(&text, "open ") {
        let after_open = strip_connectors(after_open);
        if let Some((site, rest)) = leading_site(after_open) {
            let rest = strip_connectors(rest);
            if let Some((_, query_rest)) = strip_search_verb(rest) {
                return query_for_site(site, query_rest, false);
            }
            return None;
        }
    }

    // Direct leading site: "youtube mc mod", "google search rust async".
    if let Some((site, rest)) = leading_site(&text) {
        if let Some((_, query_rest)) = strip_search_verb(rest) {
            return query_for_site(site, query_rest, false);
        }
        if !rest.trim().is_empty() {
            return query_for_site(site, rest, true);
        }
        return None;
    }

    // Direct search verb: "search youtube and mc mod", "find cats on youtube".
    if let Some((direct_site, rest)) = strip_search_verb(&text) {
        if direct_site {
            if let Some((site, after_site)) = leading_site(rest) {
                return query_for_site(site, after_site, true);
            }
        }
        if let Some((trail_site, before)) = trailing_site(rest) {
            if let Some(query) = clean_search_query(before) {
                return Some(site_search_target(trail_site, &query));
            }
        }
        if chrome_wrapped {
            if let Some(query) = clean_search_query(rest) {
                return Some(site_search_target("google", &query));
            }
        }
    }
    None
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

    if dragon_request(&low) {
        return Some(Instant::DragonPaint);
    }
    if castle_request(&low) {
        return Some(Instant::CastlePaint);
    }
    if let Some(variant) = chess_board_request(&low) {
        return Some(Instant::ChessBoard { variant });
    }

    if let Some(target) = search_request(&request) {
        return Some(Instant::Open { target });
    }
    if matches!(
        low.as_str(),
        "open google search" | "search google" | "google search"
    ) {
        return None;
    }

    let open_rest: Option<&str> = if low.starts_with("open up ") {
        Some(trimmed[8..].trim())
    } else if low.starts_with("open ") {
        Some(trimmed[5..].trim())
    } else if low.starts_with("launch ") {
        Some(trimmed[7..].trim())
    } else if low.starts_with("go to ") {
        Some(trimmed[6..].trim())
    } else {
        None
    };
    if let Some(rest) = open_rest {
        let mut name = rest.to_string();
        if let Some(quoted) = unquote(&name) {
            name = quoted;
        }
        if let Some((_, url)) = site_entry(&name) {
            return Some(Instant::Open { target: url.to_string() });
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
        if let Some((_, url)) = site_entry(&name) {
            return Some(Instant::Open { target: url.to_string() });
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

#[cfg(target_os = "macos")]
fn default_browser_bundle() -> Option<String> {
    let output = Command::new("/usr/bin/defaults")
        .args(["export", "com.apple.LaunchServices/com.apple.launchservices.secure", "-"])
        .output()
        .ok()?;
    let value = plist::from_bytes::<plist::Value>(&output.stdout).ok()?;
    let handlers = value.as_dictionary()?.get("LSHandlers")?.as_array()?;
    let mut fallback: Option<String> = None;
    for handler in handlers {
        let Some(dict) = handler.as_dictionary() else { continue };
        let Some(role) = dict.get("LSHandlerRoleAll").and_then(|v| v.as_string()) else { continue };
        let content_type = dict.get("LSHandlerContentType").and_then(|v| v.as_string()).unwrap_or("");
        let scheme = dict.get("LSHandlerURLScheme").and_then(|v| v.as_string()).unwrap_or("");
        if content_type == "com.apple.default-app.web-browser" {
            return Some(role.to_string());
        }
        if content_type == "public.html" {
            fallback = Some(role.to_string());
        } else if scheme == "https" && fallback.is_none() {
            fallback = Some(role.to_string());
        }
    }
    fallback
}

#[cfg(target_os = "macos")]
fn is_chromium_bundle(bundle: &str) -> bool {
    matches!(
        bundle.to_lowercase().as_str(),
        "com.google.chrome"
            | "org.chromium.chromium"
            | "com.microsoft.edgemac"
            | "com.brave.browser"
            | "company.thebrowser.browser"
            | "com.vivaldi.vivaldi"
            | "com.operasoftware.opera"
    )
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
            let label = site_entry(target).map(|(label, _)| label.to_string()).unwrap_or_else(|| target.to_string());
            let browser = default_browser_bundle().map(|bundle| bundle.to_lowercase());
            let mut opened = false;
            if let Some(bundle) = browser.as_deref() {
                if is_chromium_bundle(bundle) {
                    opened = try_open(&["-n", "-b", bundle, "--args", "--new-tab", &url]);
                }
            }
            if !opened {
                opened = try_open(&[&url]);
            }
            if !opened {
                if let Some(bundle) = browser.as_deref() {
                    opened = try_open(&["-b", bundle, &url]);
                }
            }
            if !opened {
                return Err(format!("Couldn't open {target}."));
            }
            // Wait briefly for the browser to come forward so the confirmation
            // is drawn after the page has actually been handed off.
            let deadline = std::time::Instant::now() + std::time::Duration::from_millis(900);
            while std::time::Instant::now() < deadline {
                if let Some(current) = crate::native::frontmost_app_bundle() {
                    let current = current.to_lowercase();
                    if browser.as_deref().map(|b| b == current).unwrap_or(true) {
                        break;
                    }
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            return Ok(label);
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
            return Ok(site_entry(target).map(|(label, _)| label.to_string()).unwrap_or_else(|| target.to_string()));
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
            Ok(site_entry(target).map(|(label, _)| label.to_string()).unwrap_or_else(|| target.to_string()))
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
        Instant::ChessBoard { .. } => Ok("Drew the chess board.".into()),
        Instant::CastlePaint => Ok("Drew the castle.".into()),
        Instant::DragonPaint => Ok("Drew the dragon.".into()),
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
    let paint_variant = match &command {
        Instant::ChessBoard { variant } => Some(*variant),
        Instant::CastlePaint => Some("castle3d"),
        Instant::DragonPaint => Some("dragon"),
        _ => None,
    };
    let is_open = matches!(command, Instant::Open { .. });
    let trace = std::env::var("MAKI_TRACE").ok().as_deref() == Some("1");
    {
        let now = now_ms();
        let mut core = state.core.lock().unwrap();
        core.instant_busy = true;
        core.mark_hot(now, 2500);
    }
    emit_snapshot(&app, &state);
    thread::spawn(move || {
        let t0 = std::time::Instant::now();
        if let Some(variant) = paint_variant {
            // Maki Paint is the surface: the real cursor clicks its tools,
            // colors, fills and brush sizes while the bar stays open. The
            // paint job finishes the turn and collapses the bar itself.
            let result = crate::canvas::show_and_draw(&app, &state, variant);
            if trace {
                eprintln!("[instant] paint start variant={variant} result={:?} at {:?}", result.as_ref().map(|_| "ok"), t0.elapsed());
            }
            if let Err(error) = result {
                let now = now_ms();
                {
                    let mut core = state.core.lock().unwrap();
                    core.last_reply = Some(LastReply { text: error.clone(), at: now, failed: true });
                    core.notice = None;
                    core.instant_busy = false;
                    core.mark_hot(now, 2500);
                }
                let command = crate::placement::response_command(&app, &state, &error, true);
                send_overlay_command(&app, &state, command, true);
                emit_snapshot(&app, &state);
                thread::sleep(Duration::from_millis(180));
                let should_collapse = {
                    let core = state.core.lock().unwrap();
                    (core.shell == "glance" || core.shell == "panel")
                        && core.presence_view == "bar"
                        && core.local_turn.is_none()
                        && !core.desktop.delivering
                };
                if should_collapse {
                    collapse_panel(&app, &state);
                }
            }
            return;
        }
        if !is_open {
            crate::placement::prefetch(&state);
        }
        let result = execute(&state, &command);
        if trace { eprintln!("[instant] execute took {:?} open={is_open}", t0.elapsed()); }
        let grid = if is_open {
            // The screen changed (new app, new tab): prefer a fresh snapshot
            // for placement, but never hold the reply for a slow capture.
            let grid = crate::placement::snapshot_for_open(&state, 280);
            if trace { eprintln!("[instant] grid snapshot ready at {:?}", t0.elapsed()); }
            Some(grid)
        } else {
            None
        };
        let (text, failed) = match result {
            Ok(text) => (text, false),
            Err(text) => (text, true),
        };
        let now = now_ms();
        {
            let mut core = state.core.lock().unwrap();
            core.last_reply = Some(LastReply { text: text.clone(), at: now, failed });
            core.notice = None;
            core.instant_busy = false;
            core.mark_hot(now, 2500);
        }
        let command = crate::placement::response_command_with_grid(&app, &state, &text, failed, grid);
        if trace { eprintln!("[instant] command ready at {:?}: {command:?}", t0.elapsed()); }
        send_overlay_command(&app, &state, command, true);
        emit_snapshot(&app, &state);
        thread::sleep(Duration::from_millis(260));
        let should_collapse = {
            let core = state.core.lock().unwrap();
            (core.shell == "glance" || core.shell == "panel")
                && core.presence_view == "bar"
                && core.local_turn.is_none()
                && !core.desktop.delivering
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
        assert_eq!(parse("open YouTube", "darwin"), Some(Instant::Open { target: "https://www.youtube.com".into() }));
        assert_eq!(parse("go to youtube", "darwin"), Some(Instant::Open { target: "https://www.youtube.com".into() }));
        assert_eq!(parse("launch GitHub", "darwin"), Some(Instant::Open { target: "https://github.com".into() }));
        assert_eq!(parse("open Google Drawings", "darwin"), Some(Instant::Open { target: "https://docs.google.com/drawings/".into() }));
        assert_eq!(parse("open google search youtube", "darwin"), Some(Instant::Open { target: "https://www.google.com/search?q=youtube".into() }));
        assert_eq!(parse("google search rust async", "darwin"), Some(Instant::Open { target: "https://www.google.com/search?q=rust+async".into() }));
        assert_eq!(parse("search google for \"maki app\"", "darwin"), Some(Instant::Open { target: "https://www.google.com/search?q=maki+app".into() }));
        assert_eq!(parse("open google search", "darwin"), None);
        assert_eq!(
            parse("open chrome and search youtube and mc mod", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=mc+mod".into() })
        );
        assert_eq!(
            parse("open youtube and search for minecraft mods", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=minecraft+mods".into() })
        );
        assert_eq!(
            parse("search youtube for mc mod", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=mc+mod".into() })
        );
        assert_eq!(
            parse("search for cats on youtube", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=cats".into() })
        );
        assert_eq!(
            parse("open chrome and search google for rust async", "darwin"),
            Some(Instant::Open { target: "https://www.google.com/search?q=rust+async".into() })
        );
        assert_eq!(
            parse("open chrome and search for cats", "darwin"),
            Some(Instant::Open { target: "https://www.google.com/search?q=cats".into() })
        );
        assert_eq!(
            parse("open chrome, search youtube, mc mod", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=mc+mod".into() })
        );
        assert_eq!(
            parse("open chrome search youtube mc mod", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=mc+mod".into() })
        );
        assert_eq!(
            parse("open chrome and search mc mod on youtube", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=mc+mod".into() })
        );
        assert_eq!(
            parse("open chrome and find minecraft mods on youtube", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=minecraft+mods".into() })
        );
        assert_eq!(
            parse("open chrome and look up cats on youtube", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=cats".into() })
        );
        assert_eq!(
            parse("youtube mc mod", "darwin"),
            Some(Instant::Open { target: "https://www.youtube.com/results?search_query=mc+mod".into() })
        );
        assert_eq!(
            parse("open google drawings and write a poem", "darwin"),
            None
        );
        // Drawing a chessboard is a deterministic local workflow on Maki
        // Canvas, not a browser-use worker task or a pasted image.
        assert_eq!(parse("open Google Drawings and draw a realistic chess board", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("open google drawing and draw a realistic chessboard", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("please open goggle drawing and draw a realistuic chess baord", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("draw a realistic chess board in Google Drawings", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("draw a realistic chess board", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("sketch a chessboard", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("draw a 3d chess board", "darwin"), Some(Instant::ChessBoard { variant: "3d" }));
        assert_eq!(parse("draw a 2d chess board", "darwin"), Some(Instant::ChessBoard { variant: "2d" }));
        assert_eq!(parse("paint a flat chess board", "darwin"), Some(Instant::ChessBoard { variant: "2d" }));
        assert_eq!(parse("draw a non-3d chess board", "darwin"), Some(Instant::ChessBoard { variant: "2d" }));
        assert_eq!(parse("draw a top-down chess board", "darwin"), Some(Instant::ChessBoard { variant: "2d" }));
        assert_eq!(parse("draw a 3d castle", "darwin"), Some(Instant::CastlePaint));
        assert_eq!(parse("paint a castle with brush strokes only", "darwin"), Some(Instant::CastlePaint));
        assert_eq!(parse("get it to draw a 3d castle", "darwin"), Some(Instant::CastlePaint));
        assert_eq!(parse("sketch a castel", "darwin"), Some(Instant::CastlePaint));
        assert_eq!(parse("draw a dragon", "darwin"), Some(Instant::DragonPaint));
        assert_eq!(parse("paint me a dragon", "darwin"), Some(Instant::DragonPaint));
        assert_eq!(parse("make a dragn", "darwin"), Some(Instant::DragonPaint));
        // Other multi-step requests must still reach the model rather than
        // being mistaken for a single app open.
        assert_eq!(parse("open Google Drawings and write a poem", "darwin"), None);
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
