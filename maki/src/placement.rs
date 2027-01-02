use crate::state::{now_ms, AppState};
use crate::windows;
use serde_json::{json, Value};
use std::fs;
#[cfg(target_os = "macos")]
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use tauri::AppHandle;

pub const COLS: usize = 128;
pub const ROWS: usize = 80;
static REFRESHING: AtomicBool = AtomicBool::new(false);
static TEMP_COUNTER: AtomicU64 = AtomicU64::new(1);

#[derive(Clone, Debug)]
pub struct ScreenGrid {
    pub luma: Vec<f32>,
    pub detail: Vec<f32>,
    pub at: u64,
}

fn trace_enabled() -> bool {
    std::env::var("MAKI_TRACE").ok().as_deref() == Some("1")
}

fn u32_le(bytes: &[u8], offset: usize) -> Option<u32> {
    bytes.get(offset..offset + 4).map(|slice| u32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]]))
}

fn i32_le(bytes: &[u8], offset: usize) -> Option<i32> {
    bytes.get(offset..offset + 4).map(|slice| i32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]]))
}

/// Downsample the uncompressed 32-bit BGRA BMP written by `screencapture -t bmp`
/// into a COLS x ROWS luminance grid. BMP capture returns in ~0.14s on a 5K
/// display, far quicker than JPEG-encoding a full screenshot and shelling out
/// to `sips`; the whole 30 MB frame is reduced in-process.
fn luma_from_bmp(bytes: &[u8]) -> Option<Vec<f32>> {
    if bytes.len() < 70 || &bytes[0..2] != b"BM" {
        return None;
    }
    let offset = u32_le(bytes, 10)? as usize;
    let dib_size = u32_le(bytes, 14)?;
    let width = i32_le(bytes, 18)?;
    let height = i32_le(bytes, 22)?;
    let bpp = u16::from_le_bytes([*bytes.get(28)?, *bytes.get(29)?]);
    let compression = u32_le(bytes, 30)?;
    if bpp != 32 || width <= 0 || height == 0 || height == i32::MIN {
        return None;
    }
    let (r_mask, g_mask, b_mask) = if dib_size >= 56 || compression == 3 {
        (u32_le(bytes, 54)?, u32_le(bytes, 58)?, u32_le(bytes, 62)?)
    } else {
        (0x00ff_0000, 0x0000_ff00, 0x0000_00ff)
    };
    if r_mask != 0x00ff_0000 || g_mask != 0x0000_ff00 || b_mask != 0x0000_00ff {
        return None;
    }
    if compression != 0 && compression != 3 {
        return None;
    }
    let w = width as usize;
    let h = height.unsigned_abs() as usize;
    let top_down = height < 0;
    let stride = w.checked_mul(4)?;
    if offset.checked_add(stride.checked_mul(h)?)? > bytes.len() {
        return None;
    }
    let mut luma = vec![0.0_f32; COLS * ROWS];
    let pixels = &bytes[offset..];
    let mut x_bounds = [(0usize, 0usize); COLS];
    for gx in 0..COLS {
        let x0 = gx * w / COLS;
        let x1 = (((gx + 1) * w / COLS).max(x0 + 1)).min(w);
        x_bounds[gx] = (x0, x1);
    }
    let mut col_sums = [0_u64; COLS];
    let mut col_counts = [0_u64; COLS];
    for gy in 0..ROWS {
        let y0 = gy * h / ROWS;
        let y1 = (((gy + 1) * h / ROWS).max(y0 + 1)).min(h);
        col_sums.fill(0);
        col_counts.fill(0);
        for y in y0..y1 {
            let row = if top_down { y } else { h - 1 - y };
            let row_slice = &pixels[row * stride..(row + 1) * stride];
            for gx in 0..COLS {
                let (x0, x1) = x_bounds[gx];
                let mut s = 0_u64;
                for px in row_slice[x0 * 4..x1 * 4].chunks_exact(4) {
                    s += 54 * (px[2] as u64) + 183 * (px[1] as u64) + 19 * (px[0] as u64);
                }
                col_sums[gx] += s;
                col_counts[gx] += (x1 - x0) as u64;
            }
        }
        let out_row = &mut luma[gy * COLS..(gy + 1) * COLS];
        for gx in 0..COLS {
            out_row[gx] =
                (col_sums[gx] as f64 / (col_counts[gx].max(1) as f64 * 256.0 * 255.0)) as f32;
        }
    }
    Some(luma)
}

#[cfg(target_os = "macos")]
fn luma_from_scaled_png(dir: &std::path::Path, id: u64) -> Option<Vec<f32>> {
    let jpg = dir.join(format!("layout-{}-{id}.jpg", std::process::id()));
    let png = dir.join(format!("layout-{}-{id}.png", std::process::id()));
    let status = Command::new("/usr/sbin/screencapture")
        .args(["-x", "-m", "-t", "jpg", jpg.to_string_lossy().as_ref()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .ok();
    if status.map(|s| !s.success()).unwrap_or(true) || !jpg.exists() {
        let _ = fs::remove_file(&jpg);
        return None;
    }
    let _ = Command::new("/usr/bin/sips")
        .args([
            "-s",
            "format",
            "png",
            "-z",
            &ROWS.to_string(),
            &COLS.to_string(),
            jpg.to_string_lossy().as_ref(),
            "--out",
            png.to_string_lossy().as_ref(),
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    let image = image::open(&png).ok();
    let _ = fs::remove_file(&jpg);
    let _ = fs::remove_file(&png);
    let rgb = image?.to_rgb8();
    if rgb.width() as usize != COLS || rgb.height() as usize != ROWS {
        return None;
    }
    let mut luma = Vec::with_capacity(COLS * ROWS);
    for pixel in rgb.pixels() {
        let r = pixel[0] as f32 / 255.0;
        let g = pixel[1] as f32 / 255.0;
        let b = pixel[2] as f32 / 255.0;
        luma.push(0.2126 * r + 0.7152 * g + 0.0722 * b);
    }
    Some(luma)
}

#[cfg(not(target_os = "macos"))]
fn luma_from_scaled_png(_dir: &std::path::Path, _id: u64) -> Option<Vec<f32>> {
    None
}

static SCREEN_PERMISSION_LOGGED: std::sync::OnceLock<()> = std::sync::OnceLock::new();

fn screen_capture_available(state: &AppState) -> bool {
    if crate::native::screen_recording_allowed() {
        return true;
    }
    if SCREEN_PERMISSION_LOGGED.set(()).is_ok() {
        crate::native::log(
            state,
            "screen recording permission unavailable; layout capture skipped (grant Screen Recording in System Settings)",
        );
    }
    false
}

pub fn capture_grid(state: &AppState) -> Option<ScreenGrid> {
    if !screen_capture_available(state) {
        return None;
    }
    let started = std::time::Instant::now();
    let dir = state.home.join("cache").join("maki-layout");
    let _ = fs::create_dir_all(&dir);
    let id = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let bmp = dir.join(format!("layout-{}-{id}.bmp", std::process::id()));
    let trace = trace_enabled();
    let mut luma: Option<Vec<f32>> = None;
    #[cfg(target_os = "macos")]
    {
        let status = Command::new("/usr/sbin/screencapture")
            .args(["-x", "-m", "-t", "bmp", bmp.to_string_lossy().as_ref()])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .ok();
        let captured = started.elapsed();
        if status.map(|s| s.success()).unwrap_or(false) && bmp.exists() {
            if let Ok(bytes) = fs::read(&bmp) {
                luma = luma_from_bmp(&bytes);
            }
        }
        let _ = fs::remove_file(&bmp);
        if trace {
            eprintln!("[placement] bmp captured in {captured:?}, parsed={} total={:?}", luma.is_some(), started.elapsed());
        }
    }
    #[cfg(target_os = "windows")]
    {
        let result = crate::native::run_input(
            state,
            json!({"action": "capture_bmp", "path": bmp.to_string_lossy()}),
            5000,
        );
        let captured = started.elapsed();
        if result.get("outcome").and_then(|v| v.as_str()) == Some("ok") && bmp.exists() {
            if let Ok(bytes) = fs::read(&bmp) {
                luma = luma_from_bmp(&bytes);
            }
        }
        let _ = fs::remove_file(&bmp);
        if trace {
            eprintln!("[placement] win bmp captured in {captured:?}, parsed={} total={:?}", luma.is_some(), started.elapsed());
        }
    }
    if luma.is_none() {
        luma = luma_from_scaled_png(&dir, id);
        if trace {
            eprintln!("[placement] fallback grid parsed={} total={:?}", luma.is_some(), started.elapsed());
        }
    }
    let luma = luma?;
    let mut detail = vec![0.0_f32; COLS * ROWS];
    for y in 0..ROWS {
        for x in 0..COLS {
            let index = y * COLS + x;
            let center = luma[index];
            let right = luma[y * COLS + (x + 1).min(COLS - 1)];
            let down = luma[(y + 1).min(ROWS - 1) * COLS + x];
            let left = luma[y * COLS + x.saturating_sub(1)];
            let up = luma[y.saturating_sub(1) * COLS + x];
            let gradient = (center - right).abs() + (center - down).abs() + (center - left).abs() + (center - up).abs();
            detail[index] = gradient * 0.5;
        }
    }
    Some(ScreenGrid { luma, detail, at: now_ms() })
}

/// Refresh the screen-detail grid in the background. Cheap enough to call
/// repeatedly: skipped while fresh or while another capture is running.
pub fn prefetch(state: &Arc<AppState>) {
    if !crate::native::screen_recording_allowed() {
        return;
    }
    let fresh = {
        let core = state.core.lock().unwrap();
        core.screen_grid
            .as_ref()
            .map(|grid| now_ms().saturating_sub(grid.at) < 550)
            .unwrap_or(false)
    };
    if fresh || REFRESHING.swap(true, Ordering::SeqCst) {
        return;
    }
    let state = state.clone();
    thread::spawn(move || {
        let grid = capture_grid(&state);
        if let Some(grid) = grid {
            state.core.lock().unwrap().screen_grid = Some(grid);
        }
        REFRESHING.store(false, Ordering::SeqCst);
    });
}

fn fallback_grid() -> ScreenGrid {
    ScreenGrid { luma: vec![0.12; COLS * ROWS], detail: vec![0.0; COLS * ROWS], at: now_ms() }
}

/// Start a fresh screen capture and wait up to `wait_ms` for it. The capture
/// continues in the background if it takes longer, so the next reply has a
/// warm grid. Never blocks longer than `wait_ms`.
pub fn refresh_within(state: &Arc<AppState>, wait_ms: u64) -> Option<ScreenGrid> {
    let target = now_ms();
    if REFRESHING.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst).is_ok() {
        let state = state.clone();
        thread::spawn(move || {
            let grid = capture_grid(&state);
            if let Some(grid) = grid {
                state.core.lock().unwrap().screen_grid = Some(grid);
            }
            REFRESHING.store(false, Ordering::SeqCst);
        });
    }
    let deadline = std::time::Instant::now() + std::time::Duration::from_millis(wait_ms);
    loop {
        {
            let core = state.core.lock().unwrap();
            if let Some(grid) = &core.screen_grid {
                if grid.at >= target {
                    return Some(grid.clone());
                }
            }
        }
        if std::time::Instant::now() >= deadline {
            return None;
        }
        thread::sleep(std::time::Duration::from_millis(5));
    }
}

/// Grid to use for an "open ..." confirmation: prefer a capture of the new
/// screen if it arrives promptly; otherwise fall back to the latest cached
/// grid (or the neutral fallback) so the reply is never held hostage by a slow
/// screen capture during a launch animation.
pub fn snapshot_for_open(state: &Arc<AppState>, wait_ms: u64) -> ScreenGrid {
    if let Some(grid) = refresh_within(state, wait_ms) {
        return grid;
    }
    state.core.lock().unwrap().screen_grid.clone().unwrap_or_else(fallback_grid)
}

/// Return a screen grid no older than `max_age_ms`. If the cached grid is
/// missing or stale, a background capture is started and this waits for it
/// (up to `wait_ms`) instead of silently falling back to a blank grid.
fn fresh_grid(state: &Arc<AppState>, max_age_ms: u64, wait_ms: u64) -> Option<ScreenGrid> {
    let existing = state.core.lock().unwrap().screen_grid.clone();
    let now = now_ms();
    if let Some(grid) = &existing {
        if now.saturating_sub(grid.at) <= max_age_ms {
            return Some(grid.clone());
        }
    }
    if !crate::native::screen_recording_allowed() {
        // No capture can arrive without permission; use the cached grid (or
        // the neutral fallback) immediately instead of holding the reply for
        // the full wait window.
        return existing;
    }
    let mark = existing.as_ref().map(|grid| grid.at).unwrap_or(0);
    prefetch(state);
    let deadline = std::time::Instant::now() + std::time::Duration::from_millis(wait_ms);
    loop {
        {
            let core = state.core.lock().unwrap();
            if let Some(grid) = &core.screen_grid {
                if grid.at != mark && now_ms().saturating_sub(grid.at) <= max_age_ms + 1500 {
                    return Some(grid.clone());
                }
                if std::time::Instant::now() >= deadline {
                    return Some(grid.clone());
                }
            }
        }
        if std::time::Instant::now() >= deadline {
            break;
        }
        thread::sleep(std::time::Duration::from_millis(8));
    }
    state.core.lock().unwrap().screen_grid.clone()
}

/// Relative advance widths for printable ASCII at weight 600, measured from
/// the same system font stack `overlay.js` draws with (0.42em average for
/// mixed-case prose). Used only for deterministic placement; the renderer
/// still does the authoritative wrapping.
const ASCII_WIDTHS: [f32; 95] = [
    0.213, 0.312, 0.451, 0.640, 0.646, 0.875, 0.703, 0.277, 0.375, 0.375, 0.446, 0.646, 0.245, 0.450, 0.245, 0.308,
    0.652, 0.480, 0.603, 0.630, 0.646, 0.624, 0.653, 0.576, 0.645, 0.653, 0.245, 0.245, 0.646, 0.646, 0.646, 0.532,
    0.896, 0.686, 0.641, 0.716, 0.706, 0.579, 0.554, 0.733, 0.732, 0.264, 0.550, 0.648, 0.549, 0.864, 0.722, 0.758,
    0.617, 0.758, 0.639, 0.631, 0.607, 0.716, 0.675, 0.964, 0.681, 0.660, 0.639, 0.375, 0.308, 0.375, 0.646, 0.572,
    0.513, 0.545, 0.595, 0.543, 0.594, 0.553, 0.351, 0.591, 0.582, 0.242, 0.241, 0.533, 0.242, 0.856, 0.572, 0.571,
    0.591, 0.591, 0.358, 0.511, 0.350, 0.572, 0.526, 0.778, 0.521, 0.534, 0.505, 0.375, 0.246, 0.375, 0.646,
];

fn char_width_em(c: char) -> f32 {
    let code = c as u32;
    if (32..=126).contains(&code) {
        return ASCII_WIDTHS[(code - 32) as usize];
    }
    if c == '\t' {
        return 0.3;
    }
    if c.is_control()
        || (0x0300..=0x036f).contains(&code)
        || (0x200b..=0x200f).contains(&code)
        || (0xfe00..=0xfe0f).contains(&code)
        || code == 0xfeff
    {
        return 0.0;
    }
    if (0x1100..=0x115f).contains(&code)
        || (0x2e80..=0xa4cf).contains(&code)
        || (0xac00..=0xd7a3).contains(&code)
        || (0xf900..=0xfaff).contains(&code)
        || (0xfe30..=0xfe4f).contains(&code)
        || (0xff00..=0xff60).contains(&code)
        || (0xffe0..=0xffe6).contains(&code)
    {
        return 1.0;
    }
    if (0x1f000..=0x1faff).contains(&code) || (0x2600..=0x27bf).contains(&code) {
        return 1.05;
    }
    if (0x00c0..=0x024f).contains(&code) {
        return 0.58;
    }
    0.62
}

fn measure_line(line: &str, font_size: f64) -> f64 {
    line.chars().map(char_width_em).sum::<f32>() as f64 * font_size
}

struct TextBox {
    width: f64,
    height: f64,
    max_width: f64,
}

/// Mirror the wrapping in `overlay.js` (`estimateTextLayout` + the font sizes
/// chosen by `buildArtworks`) so placement reserves the true text footprint.
fn estimate_box(text: &str, width: f64, height: f64) -> TextBox {
    let trimmed = text.trim();
    let units = trimmed.encode_utf16().count();
    let font_size = if units > 480 {
        20.0
    } else if units > 260 {
        23.0
    } else if units > 120 {
        27.0
    } else {
        32.0
    };
    let max_width = (width - 160.0).min(640.0).max(200.0);
    let line_height = font_size * 1.3;
    let max_height = (height - 180.0).max(160.0);
    let max_lines = ((max_height / line_height).floor() as usize).max(1);
    let mut lines: Vec<String> = Vec::new();
    for paragraph in trimmed.replace("\r\n", "\n").split('\n') {
        if paragraph.trim().is_empty() {
            lines.push(String::new());
            continue;
        }
        let mut current = String::new();
        for word in paragraph.split_whitespace() {
            let candidate = if current.is_empty() {
                word.to_string()
            } else {
                format!("{current} {word}")
            };
            if current.is_empty() || measure_line(&candidate, font_size) <= max_width {
                current = candidate;
            } else {
                lines.push(std::mem::take(&mut current));
                current = word.to_string();
            }
        }
        if !current.is_empty() {
            lines.push(current);
        }
    }
    if lines.is_empty() {
        lines.push(String::new());
    }
    let visible = lines.len().min(max_lines);
    let widest = lines
        .iter()
        .take(visible)
        .map(|line| measure_line(line, font_size))
        .fold(0.0_f64, f64::max);
    let box_width = widest.clamp(64.0, max_width);
    let box_height = (visible.max(1) as f64 * line_height).max(line_height);
    TextBox { width: box_width, height: box_height, max_width }
}

struct RegionScore {
    clutter: f32,
    tone: f32,
}

/// Score a candidate rectangle. Mean detail alone lets a mostly-empty region
/// with one line of UI text score well, so high percentiles, the maximum, and
/// the fraction of busy cells are weighted in too.
fn region_score(grid: &ScreenGrid, rect: (f64, f64, f64, f64), width: f64, height: f64) -> RegionScore {
    let (x0, y0, x1, y1) = rect;
    let gx0 = ((x0 / width).clamp(0.0, 1.0) * COLS as f64).floor() as usize;
    let gx1 = (((x1 / width).clamp(0.0, 1.0) * COLS as f64).ceil() as usize).min(COLS);
    let gy0 = ((y0 / height).clamp(0.0, 1.0) * ROWS as f64).floor() as usize;
    let gy1 = (((y1 / height).clamp(0.0, 1.0) * ROWS as f64).ceil() as usize).min(ROWS);
    if gx0 >= gx1 || gy0 >= gy1 {
        return RegionScore { clutter: 0.8, tone: 0.6 };
    }
    let mut details: Vec<f32> = Vec::with_capacity((gx1 - gx0) * (gy1 - gy0));
    let mut luma_sum = 0.0_f32;
    let mut luma_sq = 0.0_f32;
    let mut bright = 0.0_f32;
    let mut count = 0.0_f32;
    for gy in gy0..gy1 {
        for gx in gx0..gx1 {
            let index = gy * COLS + gx;
            let detail = grid.detail[index];
            details.push(detail);
            let l = grid.luma[index];
            luma_sum += l;
            luma_sq += l * l;
            if l > 0.60 {
                bright += 1.0;
            }
            count += 1.0;
        }
    }
    let count = count.max(1.0);
    details.sort_by(f32::total_cmp);
    let cells = details.len().max(1);
    let detail_mean = details.iter().sum::<f32>() / cells as f32;
    let p90 = details[((cells * 90) / 100).min(cells - 1)];
    let p95 = details[((cells * 95) / 100).min(cells - 1)];
    let max_detail = details[cells - 1];
    let busy = details.iter().filter(|value| **value > 0.06).count() as f32 / cells as f32;
    let busy2 = details.iter().filter(|value| **value > 0.12).count() as f32 / cells as f32;
    let clutter = detail_mean * 2.2
        + p95 * 2.6
        + p90 * 1.8
        + max_detail * 0.5
        + busy * 1.4
        + busy2 * 1.8;
    let luma = luma_sum / count;
    let variance = (luma_sq / count - luma * luma).max(0.0);
    let tone = luma * 0.30 + variance * 1.7 + (bright / count) * 0.55;
    RegionScore { clutter, tone }
}

/// Search the coarse screen grid for the quietest box position. Pure and
/// deterministic for a given grid, text layout, and reserved regions.
fn choose_anchor(
    grid: &ScreenGrid,
    width: f64,
    height: f64,
    text_box: &TextBox,
    top_limit: f64,
    bottom_reserve: f64,
    reserve_open_bar: f64,
    cursor: Option<(f64, f64)>,
) -> (f64, f64) {
    let box_w = text_box.width;
    let box_h = text_box.height;
    let left_margin = 34.0;
    let right_margin = 34.0;
    let usable_w = (width - left_margin - right_margin - box_w).max(0.0);
    let usable_h = (height - top_limit - bottom_reserve - box_h).max(0.0);
    let pad_x = 28.0;
    let pad_y = 20.0;
    let steps_x = 14usize;
    let steps_y = 12usize;
    let mut best = (width * 0.5, height * 0.42, f32::INFINITY);
    for iy in 0..=steps_y {
        let cy = top_limit + box_h * 0.5 + usable_h * (iy as f64 / steps_y as f64);
        for ix in 0..=steps_x {
            let cx = left_margin + box_w * 0.5 + usable_w * (ix as f64 / steps_x as f64);
            let left = cx - box_w * 0.5 - pad_x;
            let right = cx + box_w * 0.5 + pad_x;
            let top = cy - box_h * 0.5 - pad_y;
            let bottom = cy + box_h * 0.5 + pad_y;
            let region = region_score(grid, (left, top, right, bottom), width, height);
            let mut score = region.clutter + region.tone;
            // Small prior toward the upper-middle so blank screens keep a calm composition.
            let nx = ((cx / width - 0.5) * 2.0) as f32;
            let ny = ((cy / height - 0.4) * 2.0) as f32;
            score += 0.035 * (nx * nx * 0.5 + ny * ny);
            if let Some((cursor_x, cursor_y)) = cursor {
                if cursor_x >= left - 40.0
                    && cursor_x <= right + 40.0
                    && cursor_y >= top - 40.0
                    && cursor_y <= bottom + 40.0
                {
                    score += 0.45;
                }
            }
            if reserve_open_bar > 0.0 {
                let bar_left = width * 0.5 - 222.0;
                let bar_right = width * 0.5 + 222.0;
                if left < bar_right && right > bar_left && top < reserve_open_bar {
                    score += 1.5;
                }
            }
            if score < best.2 {
                best = (cx, cy, score);
            }
        }
    }
    let min_x = (box_w * 0.5 + 16.0).min(width * 0.5);
    let max_x = (width - box_w * 0.5 - 16.0).max(min_x);
    let anchor_x = best.0.round().clamp(min_x, max_x);
    let min_y = top_limit + box_h * 0.5;
    let max_y = (height - bottom_reserve - box_h * 0.5).max(min_y);
    let anchor_y = best.1.round().clamp(min_y, max_y);
    (anchor_x, anchor_y)
}

/// Pick a deterministic, quiet screen region for a reply. This is entirely
/// local geometry: a low-resolution luminance/detail grid of the current
/// screen is scored on the fly, with no model call or token usage. Prefers
/// dark, uniform areas; avoids text, UI edges, the cursor, the notch/command
/// bar, the Dock/taskbar, and screen edges. Different content on screen leads
/// to different placement.
#[cfg_attr(not(debug_assertions), allow(dead_code))]
pub fn place(app: &AppHandle, state: &Arc<AppState>, text: &str) -> Value {
    place_with_grid(app, state, text, None)
}

fn place_with_grid(app: &AppHandle, state: &Arc<AppState>, text: &str, provided: Option<ScreenGrid>) -> Value {
    let (_, _, width, height) = windows::monitor_logical(app);
    let (width, height) = if width > 200.0 && height > 200.0 { (width, height) } else { (1710.0, 1112.0) };
    let (shell, active_height, notch_height) = {
        let core = state.core.lock().unwrap();
        (core.shell.clone(), core.presence_active_height, core.notch.height.max(24.0))
    };

    let grid = provided.unwrap_or_else(|| fresh_grid(state, 650, 1100).unwrap_or_else(fallback_grid));
    let text_box = estimate_box(text, width, height);
    let top_reserve = if shell == "compact" { notch_height + 26.0 } else { 64.0 };
    let reserve_open_bar = if shell == "compact" { 0.0 } else { active_height.max(171.0) + 14.0 };
    let bottom_reserve = 100.0;
    let top_limit = top_reserve.max(reserve_open_bar);
    let cursor = crate::native::cursor_position();
    let (anchor_x, anchor_y) = choose_anchor(
        &grid,
        width,
        height,
        &text_box,
        top_limit,
        bottom_reserve,
        reserve_open_bar,
        cursor,
    );
    json!({
        "anchorX": anchor_x,
        "anchorY": anchor_y,
        "maxWidth": text_box.max_width
    })
}

/// Build the overlay command that draws a reply at the chosen quiet region.
pub fn response_command(app: &AppHandle, state: &Arc<AppState>, text: &str, failed: bool) -> Value {
    response_command_with_grid(app, state, text, failed, None)
}

pub fn response_command_with_grid(
    app: &AppHandle,
    state: &Arc<AppState>,
    text: &str,
    failed: bool,
    grid: Option<ScreenGrid>,
) -> Value {
    let placement = place_with_grid(app, state, text, grid);
    json!({
        "type": "response:draw",
        "text": text,
        "failed": failed,
        "placement": placement
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_box_matches_renderer_metrics() {
        let short = estimate_box("Hello there. This is a reply placed on screen.", 1710.0, 1112.0);
        assert_eq!(short.max_width, 640.0);
        assert_eq!(short.width.round() as i32, 632);
        assert_eq!(short.height.round() as i32, 42);
        let long_text = "This is a much longer reply that should wrap across multiple lines. It needs a quiet region that keeps all of the words readable and away from the cursor, the notch, and any busy text or controls. Let us see where the deterministic layout engine chooses to put it on this screen.";
        let long = estimate_box(long_text, 1710.0, 1112.0);
        assert_eq!(long.width.round() as i32, 620);
        assert_eq!(long.height.round() as i32, 150);
        let tiny = estimate_box("pong", 1710.0, 1112.0);
        assert_eq!(tiny.width.round() as i32, 74);
        assert_eq!(tiny.height.round() as i32, 42);
    }

    #[test]
    fn placement_prefers_the_quiet_region_and_is_deterministic() {
        let (width, height) = (1710.0, 1112.0);
        let box_short = estimate_box("Opened YouTube.", width, height);
        let mut grid = ScreenGrid {
            luma: vec![0.82; COLS * ROWS],
            detail: vec![0.0; COLS * ROWS],
            at: 0,
        };
        // Busy text-like edges across the top and middle, leaving one quiet
        // rectangle in the lower-left.
        for gy in 8..60 {
            for gx in 0..COLS {
                if gx % 3 == 0 || gy % 4 == 0 {
                    grid.detail[gy * COLS + gx] = 0.22;
                }
            }
        }
        for gy in 58..72 {
            for gx in 6..30 {
                grid.detail[gy * COLS + gx] = 0.0;
                grid.luma[gy * COLS + gx] = 0.06;
            }
        }
        let first = choose_anchor(&grid, width, height, &box_short, 64.0, 100.0, 0.0, None);
        let second = choose_anchor(&grid, width, height, &box_short, 64.0, 100.0, 0.0, None);
        assert_eq!(first, second);
        assert!(first.0 > 70.0 && first.0 < 430.0, "unexpected x {}", first.0);
        assert!(first.1 > 760.0 && first.1 < 970.0, "unexpected y {}", first.1);

        // Move the calm rectangle to the upper-right; placement must follow.
        let clean = ScreenGrid {
            luma: vec![0.82; COLS * ROWS],
            detail: vec![0.12; COLS * ROWS],
            at: 0,
        };
        let mut moved = clean;
        for gy in 14..28 {
            for gx in 96..124 {
                moved.detail[gy * COLS + gx] = 0.0;
                moved.luma[gy * COLS + gx] = 0.05;
            }
        }
        let third = choose_anchor(&moved, width, height, &box_short, 64.0, 100.0, 0.0, None);
        assert!(third.0 > 1250.0, "unexpected x {}", third.0);
        assert!(third.1 > 150.0 && third.1 < 430.0, "unexpected y {}", third.1);
        assert_ne!(first, third);
    }

    #[test]
    fn placement_avoids_the_open_bar_and_cursor() {
        let (width, height) = (1710.0, 1112.0);
        let text_box = estimate_box("Done.", width, height);
        // Uniform dark grid sits around the default upper-middle. With the
        // panel open its reserved height pushes the text below the surface.
        let grid = ScreenGrid {
            luma: vec![0.08; COLS * ROWS],
            detail: vec![0.0; COLS * ROWS],
            at: 0,
        };
        let (_, closed_y) = choose_anchor(&grid, width, height, &text_box, 64.0, 100.0, 0.0, None);
        let (_, open_y) = choose_anchor(&grid, width, height, &text_box, 594.0, 100.0, 580.0, None);
        assert!(open_y > 594.0, "open bar y {}", open_y);
        assert!(closed_y < open_y);
        let center_cursor = Some((width * 0.5, height * 0.42));
        let avoided = choose_anchor(&grid, width, height, &text_box, 64.0, 100.0, 0.0, center_cursor);
        let plain = choose_anchor(&grid, width, height, &text_box, 64.0, 100.0, 0.0, None);
        assert_ne!(avoided, plain);
    }

    #[test]
    fn bmp_parser_downamples_standard_bgra() {
        // 256x160 top-down 32-bit BMP: left half dark, right half light.
        let (w, h) = (256usize, 160usize);
        let offset = 138usize;
        let stride = w * 4;
        let mut bytes = vec![0u8; offset + stride * h];
        bytes[0..2].copy_from_slice(b"BM");
        bytes[10..14].copy_from_slice(&(offset as u32).to_le_bytes());
        bytes[14..18].copy_from_slice(&124u32.to_le_bytes());
        bytes[18..22].copy_from_slice(&(w as i32).to_le_bytes());
        bytes[22..26].copy_from_slice(&(-(h as i32)).to_le_bytes());
        bytes[28..30].copy_from_slice(&32u16.to_le_bytes());
        bytes[30..34].copy_from_slice(&3u32.to_le_bytes());
        bytes[54..58].copy_from_slice(&0x00ff_0000u32.to_le_bytes());
        bytes[58..62].copy_from_slice(&0x0000_ff00u32.to_le_bytes());
        bytes[62..66].copy_from_slice(&0x0000_00ffu32.to_le_bytes());
        for y in 0..h {
            for x in 0..w {
                let p = offset + y * stride + x * 4;
                let value: u8 = if x < w / 2 { 20 } else { 230 };
                bytes[p] = value;
                bytes[p + 1] = value;
                bytes[p + 2] = value;
                bytes[p + 3] = 255;
            }
        }
        let luma = luma_from_bmp(&bytes).expect("bmp should parse");
        assert_eq!(luma.len(), COLS * ROWS);
        let left = luma[10 * COLS + 10];
        let right = luma[10 * COLS + COLS - 10];
        assert!((left - 20.0 / 255.0).abs() < 0.01, "left {left}");
        assert!((right - 230.0 / 255.0).abs() < 0.01, "right {right}");
        // Bad headers are rejected rather than producing nonsense.
        bytes[28] = 24;
        assert!(luma_from_bmp(&bytes).is_none());
    }

    #[test]
    fn bmp_parser_4k_throughput_and_exactness() {
        let (w, h) = (3840usize, 2160usize);
        let offset = 138usize;
        let stride = w * 4;
        let mut bytes = vec![0u8; offset + stride * h];
        bytes[0..2].copy_from_slice(b"BM");
        bytes[10..14].copy_from_slice(&(offset as u32).to_le_bytes());
        bytes[14..18].copy_from_slice(&124u32.to_le_bytes());
        bytes[18..22].copy_from_slice(&(w as i32).to_le_bytes());
        bytes[22..26].copy_from_slice(&(h as i32).to_le_bytes()); // bottom-up
        bytes[28..30].copy_from_slice(&32u16.to_le_bytes());
        bytes[30..34].copy_from_slice(&3u32.to_le_bytes());
        bytes[54..58].copy_from_slice(&0x00ff_0000u32.to_le_bytes());
        bytes[58..62].copy_from_slice(&0x0000_ff00u32.to_le_bytes());
        bytes[62..66].copy_from_slice(&0x0000_00ffu32.to_le_bytes());
        // Fill with a deterministic gradient pattern.
        for y in 0..h {
            let row_base = offset + y * stride;
            let gv = ((y * 255) / h) as u8;
            for x in 0..w {
                let p = row_base + x * 4;
                bytes[p] = ((x * 255) / w) as u8;
                bytes[p + 1] = gv;
                bytes[p + 2] = (((x + y) * 255) / (w + h)) as u8;
                bytes[p + 3] = 255;
            }
        }
        let started = std::time::Instant::now();
        let mut last = Vec::new();
        for _ in 0..5 {
            last = luma_from_bmp(&bytes).expect("4K bmp should parse");
        }
        let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0 / 5.0;
        eprintln!("[BENCH] placement::luma_from_bmp 3840x2160 = {:.2} ms/frame", elapsed_ms);
        assert_eq!(last.len(), COLS * ROWS);
        // Bottom-up BMP: top of screen (gy=0) is y=h-1 (gv≈255), bottom (gy=ROWS-1) is y=0 (gv≈0).
        assert!(last[0] > last[(ROWS - 1) * COLS], "top should be brighter than bottom");
    }

    #[test]
    fn bmp_parser_handles_windows_gdi_40_byte_header() {
        // Exact GDI+ Format32bppArgb + ImageFormat.Bmp layout: 40-byte
        // BITMAPINFOHEADER, offset=54, compression=0 (BI_RGB), bottom-up.
        let (w, h) = (128usize, 80usize);
        let offset = 54usize;
        let stride = w * 4;
        let mut bytes = vec![0u8; offset + stride * h];
        bytes[0..2].copy_from_slice(b"BM");
        bytes[10..14].copy_from_slice(&(offset as u32).to_le_bytes());
        bytes[14..18].copy_from_slice(&40u32.to_le_bytes());
        bytes[18..22].copy_from_slice(&(w as i32).to_le_bytes());
        bytes[22..26].copy_from_slice(&(h as i32).to_le_bytes());
        bytes[28..30].copy_from_slice(&32u16.to_le_bytes());
        bytes[30..34].copy_from_slice(&0u32.to_le_bytes());
        for y in 0..h {
            for x in 0..w {
                let p = offset + y * stride + x * 4;
                let v: u8 = if y >= h / 2 { 220 } else { 30 };
                bytes[p] = v;
                bytes[p + 1] = v;
                bytes[p + 2] = v;
                bytes[p + 3] = 255;
            }
        }
        let luma = luma_from_bmp(&bytes).expect("GDI+ 40-byte BMP header should parse");
        assert_eq!(luma.len(), COLS * ROWS);
        // Bottom-up: y >= h/2 maps to top half of screen (gy < ROWS/2).
        assert!((luma[5 * COLS + 5] - 220.0 / 255.0).abs() < 0.01);
        assert!((luma[(ROWS - 5) * COLS + 5] - 30.0 / 255.0).abs() < 0.01);
    }
}
