use crate::state::{now_ms, snapshot_json, AppState, Core};
use serde_json::{json, Value};
use std::hash::Hasher;
use std::io::{self, Write};
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};

pub fn monitor_geometry(app: &AppHandle) -> (f64, f64, f64, f64, f64) {
    if let Ok(Some(monitor)) = app.primary_monitor() {
        let scale = monitor.scale_factor();
        let pos = monitor.position();
        let size = monitor.size();
        return (
            pos.x as f64 / scale,
            pos.y as f64 / scale,
            size.width as f64 / scale,
            size.height as f64 / scale,
            scale,
        );
    }
    (0.0, 0.0, 1440.0, 900.0, 1.0)
}

pub fn monitor_logical(app: &AppHandle) -> (f64, f64, f64, f64) {
    let (x, y, w, h, _) = monitor_geometry(app);
    (x, y, w, h)
}

pub fn shell_metrics(state: &AppState, core: &Core, work_width: f64, work_height: f64) -> Value {
    let is_win = state.platform == "win32";
    let notch_width = if is_win { 148.0 } else { core.notch.width.max(120.0) };
    let notch_height = if is_win { 34.0 } else { core.notch.height.max(24.0) };
    let notch_radius = if is_win { 17.0 } else { core.notch.radius.clamp(8.0, 20.0) };
    let notch_top_gap = if is_win { 7.0 } else { 0.0 };
    let surface_top = if is_win { 48.0 } else { notch_height + 4.0 };
    let bar_height = surface_top + 156.0;
    let glance_width = 460.0_f64.min(work_width - 16.0).max(300.0);
    let panel_width = 780.0_f64.min(work_width - 16.0).max(360.0);
    let compact_width = if is_win { 160.0 } else { notch_width };
    let compact_height = if is_win { 48.0 } else { notch_height };
    let panel_height = (work_height - 44.0).clamp(560.0, 760.0).max(520.0);
    json!({
        "platform": state.platform,
        "compactWidth": compact_width,
        "compactHeight": compact_height,
        "notchWidth": notch_width,
        "notchHeight": notch_height,
        "notchRadius": notch_radius,
        "notchTopGap": notch_top_gap,
        "surfaceTop": surface_top,
        "glanceWidth": glance_width,
        "glanceHeight": bar_height,
        "panelWidth": panel_width,
        "panelHeight": panel_height,
        "barHeight": bar_height,
    })
}

pub fn emit_shell(app: &AppHandle, state: &Arc<AppState>) {
    let (_, _, mw, mh) = monitor_logical(app);
    let payload = {
        let core = state.core.lock().unwrap();
        let metrics = shell_metrics(state, &core, mw, mh);
        json!({"state": core.shell, "platform": state.platform, "metrics": metrics})
    };
    let _ = app.emit_to("presence", "maki:shell", payload);
}

struct HashSink<'a, H: Hasher>(&'a mut H);

impl<H: Hasher> Write for HashSink<'_, H> {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.0.write(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

/// Send the presence snapshot only when its content changed. Status polls and
/// event polls run many times per second while hot; skipping identical
/// snapshots keeps the webview off the JSON parse and render path.
static SNAPSHOT_EMIT_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

pub fn emit_snapshot(app: &AppHandle, state: &Arc<AppState>) {
    // Serialize hash-check + emit so two threads cannot deliver an older
    // snapshot after a newer one (which would leave the UI stale until the
    // next state change).
    let _emit_guard = SNAPSHOT_EMIT_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let payload = {
        let core = state.core.lock().unwrap();
        snapshot_json(state, &core)
    };
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    if serde_json::to_writer(HashSink(&mut hasher), &payload).is_err() {
        return;
    }
    let hash = hasher.finish();
    {
        let mut core = state.core.lock().unwrap();
        if core.snapshot_hash == Some(hash) {
            return;
        }
        core.snapshot_hash = Some(hash);
    }
    let _ = app.emit_to("presence", "maki:state", payload);
}

pub fn effective_reduce_motion(core: &Core) -> bool {
    core.settings.reduce_motion || crate::native::system_reduce_motion()
}

pub fn top_position_y(_app: &AppHandle, logical_top: f64) -> f64 {
    logical_top
}

/// AppKit refuses to let standard windows sit above the menu bar, which on a
/// notch Mac means the window gets clamped to the safe-area line at y=40 and
/// can never cover the hardware cutout. Add an override to the shared Tao
/// window class that returns the requested frame unchanged, then raise the
/// window above the menu bar and let it join every Space.
#[cfg(target_os = "macos")]
pub fn allow_window_over_notch(window: &tauri::WebviewWindow, level: isize) {
    use objc2::encode::{Encode, EncodeArguments, EncodeReturn};
    use objc2::runtime::{AnyClass, AnyObject, Imp};
    use objc2::sel;
    use objc2_app_kit::{NSWindow, NSWindowCollectionBehavior};
    use objc2_foundation::NSRect;
    use std::ffi::CString;

    unsafe extern "C" fn constrain_frame_rect(
        _this: &NSWindow,
        _cmd: objc2::runtime::Sel,
        frame_rect: NSRect,
        _screen: *mut AnyObject,
    ) -> NSRect {
        frame_rect
    }

    let Ok(ptr) = window.ns_window() else { return };
    unsafe {
        let ns_window: &NSWindow = &*(ptr as *const NSWindow);
        let obj: &AnyObject = &*(ptr as *const AnyObject);
        let cls = obj.class() as *const AnyClass as *mut AnyClass;
        let ret = <NSRect as EncodeReturn>::ENCODING_RETURN;
        let args = <(NSRect, *mut AnyObject) as EncodeArguments>::ENCODINGS;
        let mut types = format!(
            "{ret}{}{}",
            <*mut AnyObject as Encode>::ENCODING,
            <objc2::runtime::Sel as Encode>::ENCODING
        );
        for enc in args {
            types.push_str(&format!("{enc}"));
        }
        let types = CString::new(types).unwrap();
        let imp: Imp = std::mem::transmute(
            constrain_frame_rect as unsafe extern "C" fn(&NSWindow, objc2::runtime::Sel, NSRect, *mut AnyObject) -> NSRect
                as *const (),
        );
        objc2::ffi::class_addMethod(cls, sel!(constrainFrameRect:toScreen:), imp, types.as_ptr());

        ns_window.setLevel(level);
        ns_window.setCollectionBehavior(
            NSWindowCollectionBehavior::CanJoinAllSpaces
                | NSWindowCollectionBehavior::FullScreenAuxiliary
                | NSWindowCollectionBehavior::Stationary,
        );
    }
}

#[cfg(not(target_os = "macos"))]
pub fn allow_window_over_notch(_window: &tauri::WebviewWindow, _level: isize) {}

/// WKWebView refuses the first click on an inactive window by default, which
/// would make the notch need two clicks whenever another app is frontmost.
#[cfg(target_os = "macos")]
pub fn allow_first_mouse(window: &tauri::WebviewWindow) {
    use objc2::encode::{Encode, EncodeArguments, EncodeReturn};
    use objc2::runtime::{AnyClass, AnyObject, Bool, Imp, Sel};
    use objc2::sel;
    use std::ffi::CString;

    unsafe extern "C" fn accepts_first_mouse(_this: &AnyObject, _cmd: Sel, _event: *mut AnyObject) -> Bool {
        Bool::YES
    }

    let _ = window.with_webview(|webview| {
        let ptr = webview.inner();
        if ptr.is_null() {
            return;
        }
        unsafe {
            let obj: &AnyObject = &*(ptr as *const AnyObject);
            let cls = obj.class() as *const AnyClass as *mut AnyClass;
            let ret = <Bool as EncodeReturn>::ENCODING_RETURN;
            let args = <(*mut AnyObject,) as EncodeArguments>::ENCODINGS;
            let mut types = format!(
                "{ret}{}{}",
                <*mut AnyObject as Encode>::ENCODING,
                <Sel as Encode>::ENCODING
            );
            for enc in args {
                types.push_str(&format!("{enc}"));
            }
            let types = CString::new(types).unwrap();
            let imp: Imp = std::mem::transmute(
                accepts_first_mouse as unsafe extern "C" fn(&AnyObject, Sel, *mut AnyObject) -> Bool as *const (),
            );
            objc2::ffi::class_addMethod(cls, sel!(acceptsFirstMouse:), imp, types.as_ptr());
        }
    });
}

#[cfg(not(target_os = "macos"))]
pub fn allow_first_mouse(_window: &tauri::WebviewWindow) {}

/// Show a window without activating the app. AppKit window ordering must run
/// on the main thread, so callers from worker threads are marshalled there.
pub fn show_inactive(app: &AppHandle, window: &tauri::WebviewWindow) {
    let window = window.clone();
    let _ = app.run_on_main_thread(move || {
        #[cfg(target_os = "macos")]
        {
            if let Ok(ptr) = window.ns_window() {
                unsafe {
                    let ns_window: &objc2_app_kit::NSWindow = &*(ptr as *const objc2_app_kit::NSWindow);
                    ns_window.orderFrontRegardless();
                }
                return;
            }
        }
        let _ = window.show();
    });
}

pub fn release_key(app: &AppHandle, window: &tauri::WebviewWindow) {
    #[cfg(target_os = "macos")]
    {
        let window = window.clone();
        let _ = app.run_on_main_thread(move || {
            if let Ok(ptr) = window.ns_window() {
                unsafe {
                    let ns_window: &objc2_app_kit::NSWindow = &*(ptr as *const objc2_app_kit::NSWindow);
                    ns_window.resignKeyWindow();
                }
            }
        });
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = (app, window);
    }
}

/// The presence window is a fixed-size transparent canvas centred at the top
/// of the display. The notch plate (and the open surface) live inside it. By
/// never resizing or moving the window on hover or collapse, the notch cannot
/// shift for a frame while WebKit catches up with a new viewport width.
pub fn presence_fixed_bounds(state: &AppState, core: &Core, mx: f64, my: f64, mw: f64, mh: f64) -> (f64, f64, f64, f64) {
    let metrics = shell_metrics(state, core, mw, mh);
    let width = metrics["panelWidth"].as_f64().unwrap_or(420.0).min(mw);
    let height = metrics["panelHeight"].as_f64().unwrap_or(680.0);
    let x = mx + (mw - width) / 2.0;
    let top = my + if state.platform == "win32" { 2.0 } else { 0.0 };
    (x, top, width, height)
}

fn bounds_already(window: &tauri::WebviewWindow, x: f64, y: f64, w: f64, h: f64) -> bool {
    let scale = window.scale_factor().unwrap_or(1.0).max(0.1);
    let Ok(size) = window.inner_size() else { return false };
    let Ok(pos) = window.outer_position() else { return false };
    let cur_w = size.width as f64 / scale;
    let cur_h = size.height as f64 / scale;
    let cur_x = pos.x as f64 / scale;
    let cur_y = pos.y as f64 / scale;
    (cur_w - w).abs() <= 0.25 && (cur_h - h).abs() <= 0.25 && (cur_x - x).abs() <= 0.75 && (cur_y - y).abs() <= 0.25
}

/// Change position and size in one AppKit frame update so the notch strip
/// never grows from its old origin (and appears to slide left) before moving.
#[cfg(target_os = "macos")]
fn set_window_frame_atomic(app: &AppHandle, window: &tauri::WebviewWindow, x: f64, top: f64, w: f64, h: f64) {
    use objc2_app_kit::NSWindow;
    use objc2_foundation::{NSPoint, NSRect, NSSize};
    let (_, _, _, screen_h) = monitor_logical(app);
    let frame = NSRect::new(NSPoint::new(x, screen_h - top - h), NSSize::new(w, h));
    let window = window.clone();
    let _ = app.run_on_main_thread(move || {
        if let Ok(ptr) = window.ns_window() {
            unsafe {
                let ns_window: &NSWindow = &*(ptr as *const NSWindow);
                ns_window.setFrame_display(frame, true);
                if let Some(content) = ns_window.contentView() {
                    let bounds = content.bounds();
                    content.setFrame(bounds);
                    let subviews = content.subviews();
                    for index in 0..subviews.count() {
                        let subview = subviews.objectAtIndex(index);
                        subview.setFrame(bounds);
                        subview.layoutSubtreeIfNeeded();
                        subview.setNeedsDisplay(true);
                    }
                    content.layoutSubtreeIfNeeded();
                    content.setNeedsDisplay(true);
                }
            }
        }
    });
}

#[cfg(not(target_os = "macos"))]
fn set_window_frame_atomic(app: &AppHandle, window: &tauri::WebviewWindow, x: f64, top: f64, w: f64, h: f64) {
    let _ = app;
    let _ = window.set_size(tauri::LogicalSize::new(w, h));
    let _ = window.set_position(tauri::LogicalPosition::new(x, top));
}

pub fn apply_shell_bounds(app: &AppHandle, state: &Arc<AppState>) {
    let Some(window) = app.get_webview_window("presence") else { return };
    let (mx, my, mw, mh) = monitor_logical(app);
    let (x, top, w, h) = {
        let core = state.core.lock().unwrap();
        presence_fixed_bounds(state, &core, mx, my, mw, mh)
    };
    let y = top_position_y(app, top);
    if bounds_already(&window, x, y, w, h) {
        return;
    }
    set_window_frame_atomic(app, &window, x, y, w, h);
}

/// Real pointer position converted into the overlay window's local canvas space.
pub fn cursor_on_overlay(app: &AppHandle) -> Option<(f64, f64)> {
    let (cursor_x, cursor_y) = crate::native::cursor_position()?;
    let (mx, my, _, _) = monitor_logical(app);
    Some((cursor_x - mx, cursor_y - my))
}

pub fn presence_local_pointer(app: &AppHandle, state: &Arc<AppState>) -> Option<(f64, f64)> {
    let (cursor_x, cursor_y) = crate::native::cursor_position()?;
    let (mx, my, mw, mh) = monitor_logical(app);
    let (x, top, _, _) = {
        let core = state.core.lock().unwrap();
        presence_fixed_bounds(state, &core, mx, my, mw, mh)
    };
    let y = top_position_y(app, top);
    Some((cursor_x - x, cursor_y - y))
}

pub fn overlay_display(app: &AppHandle) -> Value {
    let (x, y, w, h, scale) = monitor_geometry(app);
    json!({"x": x, "y": y, "width": w, "height": h, "scaleFactor": scale})
}

pub fn resize_presence(app: &AppHandle, state: &Arc<AppState>, height: f64) -> bool {
    let (_, _, mw, mh) = monitor_logical(app);
    let mut core = state.core.lock().unwrap();
    if core.shell != "glance" && core.shell != "panel" {
        return false;
    }
    let metrics = shell_metrics(state, &core, mw, mh);
    let bar_height = metrics["barHeight"].as_f64().unwrap_or(171.0);
    let panel_height = metrics["panelHeight"].as_f64().unwrap_or(680.0);
    let wanted = if height.is_finite() && height > 0.0 { height } else { bar_height };
    let clamped = wanted.round().clamp(bar_height, panel_height);
    core.presence_active_height = clamped;
    let _ = app;
    true
}

/// Make the presence surface key so the glance input can accept typing
/// without changing shells or pulling the full workspace open.
pub fn focus_presence(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("presence") {
        let _ = window.set_focus();
    }
}

pub fn open_panel(app: &AppHandle, state: &Arc<AppState>) {
    {
        let mut core = state.core.lock().unwrap();
        core.shell = "panel".into();
        core.presence_view = "bar".into();
        core.switching_until = now_ms() + 150;
        core.hover_inside = true;
        core.presence_active_height = 0.0;
    }
    if let Some(window) = app.get_webview_window("presence") {
        let _ = window.show();
        let _ = window.set_focus();
    }
    apply_shell_bounds(app, state);
    emit_shell(app, state);
    emit_snapshot(app, state);
    crate::threads::warm(app, state);
    crate::poller::nudge();
    crate::poller::nudge_knowledge();
}

pub fn collapse_panel(app: &AppHandle, state: &Arc<AppState>) {
    {
        let mut core = state.core.lock().unwrap();
        core.shell = "compact".into();
        core.presence_view = "bar".into();
        core.hover_cooldown_until = now_ms() + 700;
        core.hover_rearm = false;
        core.switching_until = now_ms() + 120;
        core.presence_active_height = 0.0;
    }
    apply_shell_bounds(app, state);
    emit_shell(app, state);
    emit_snapshot(app, state);
    if let Some(window) = app.get_webview_window("presence") {
        release_key(app, &window);
    }
}

pub fn show_glance(app: &AppHandle, state: &Arc<AppState>) {
    {
        let mut core = state.core.lock().unwrap();
        if core.shell != "compact" {
            return;
        }
        core.shell = "glance".into();
        core.presence_active_height = 0.0;
    }
    apply_shell_bounds(app, state);
    emit_shell(app, state);
    emit_snapshot(app, state);
    crate::threads::nudge();
}

pub fn handle_notch_hover(app: &AppHandle, state: &Arc<AppState>, hovering: bool) {
    let now = now_ms();
    let mut schedule_glance = false;
    let mut schedule_collapse = false;
    {
        let mut core = state.core.lock().unwrap();
        if hovering && core.shell == "compact" && now < core.hover_cooldown_until {
            return;
        }
        core.hover_inside = hovering;
        if hovering {
            if core.shell == "compact" {
                schedule_glance = true;
            }
        } else if core.shell == "glance" && !core.voice.active {
            schedule_collapse = true;
        }
    }
    if schedule_glance {
        let app = app.clone();
        let state = state.clone();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(310));
            let should = {
                let mut core = state.core.lock().unwrap();
                let ok = core.hover_inside && core.shell == "compact";
                if ok {
                    core.shell = "glance".into();
                    core.presence_active_height = 0.0;
                }
                ok
            };
            if should {
                apply_shell_bounds(&app, &state);
                emit_shell(&app, &state);
                emit_snapshot(&app, &state);
            }
        });
    }
    if schedule_collapse {
        let app = app.clone();
        let state = state.clone();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(320));
            let should = {
                let core = state.core.lock().unwrap();
                !core.hover_inside && core.shell == "glance" && !core.voice.active
            };
            if should {
                collapse_panel(&app, &state);
            }
        });
    }
}

/// Drive notch hover from the real pointer position. WKWebView stops sending
/// DOM hover events when Maki is not the active app, so hover-to-glance cannot
/// depend on renderer mouseenter/mouseleave alone.
pub fn poll_pointer_hover(app: &AppHandle, state: &Arc<AppState>, local_x: f64, local_y: f64) {
    let (_, _, mw, mh) = monitor_logical(app);
    let (
        shell,
        window_width,
        glance_width,
        notch_width,
        notch_height,
        surface_top,
        active_height,
    ) = {
        let core = state.core.lock().unwrap();
        let metrics = shell_metrics(state, &core, mw, mh);
        let notch_width = metrics["notchWidth"].as_f64().unwrap_or(209.0);
        let notch_height = metrics["notchHeight"].as_f64().unwrap_or(38.0);
        let surface_top = metrics["surfaceTop"].as_f64().unwrap_or(42.0);
        let bar_height = metrics["barHeight"].as_f64().unwrap_or(200.0);
        let panel_height = metrics["panelHeight"].as_f64().unwrap_or(720.0);
        let glance_width = metrics["glanceWidth"].as_f64().unwrap_or(460.0);
        let window_width = metrics["panelWidth"].as_f64().unwrap_or(780.0).min(mw);
        let active_height = if core.presence_active_height > 0.0 {
            core.presence_active_height.clamp(bar_height, panel_height)
        } else {
            bar_height
        };
        (
            core.shell.clone(),
            window_width,
            glance_width,
            notch_width,
            notch_height,
            surface_top,
            active_height,
        )
    };
    let _ = surface_top;
    let inside = match shell.as_str() {
        "compact" => {
            let left = (window_width - notch_width) / 2.0;
            local_x >= left - 1.0
                && local_x <= left + notch_width + 1.0
                && local_y >= -1.0
                && local_y <= notch_height + 1.0
        }
        "glance" => {
            let left = (window_width - glance_width) / 2.0;
            local_x >= left - 1.0
                && local_x <= left + glance_width + 1.0
                && local_y >= -1.0
                && local_y <= active_height + 1.0
        }
        "panel" => {
            local_x >= -1.0
                && local_x <= window_width + 1.0
                && local_y >= -1.0
                && local_y <= active_height + 1.0
        }
        _ => false,
    };

    // While an instant paint job or one of Maki's own desktop actions is
    // driving the pointer, the presence window stays click-through so it never
    // steals strokes or opens itself in the middle of the work.
    let (instant_busy, cursor_driving) = {
        let core = state.core.lock().unwrap();
        (core.instant_busy, core.cursor_active)
    };
    let suppress = instant_busy || cursor_driving;
    let want_capture = inside && !suppress;
    let toggle_capture = {
        let mut core = state.core.lock().unwrap();
        if core.accepts_pointer != want_capture {
            core.accepts_pointer = want_capture;
            true
        } else {
            false
        }
    };
    if toggle_capture {
        if let Some(window) = app.get_webview_window("presence") {
            let _ = window.set_ignore_cursor_events(!want_capture);
        }
    }
    if suppress {
        return;
    }

    let (go_true, go_false) = {
        let mut core = state.core.lock().unwrap();
        match shell.as_str() {
            "compact" => {
                if !inside {
                    core.hover_rearm = true;
                    if core.hover_inside { (false, true) } else { (false, false) }
                } else if core.hover_rearm && !core.hover_inside {
                    (true, false)
                } else {
                    (false, false)
                }
            }
            "glance" | "panel" => {
                if inside && !core.hover_inside {
                    (true, false)
                } else if !inside && core.hover_inside {
                    (false, true)
                } else {
                    (false, false)
                }
            }
            _ => (false, false),
        }
    };
    if go_true {
        // Warm the layout grid as soon as the user reaches for the notch so
        // the next reply already knows the current screen.
        crate::placement::prefetch(state);
        handle_notch_hover(app, state, true);
    }
    if go_false {
        handle_notch_hover(app, state, false);
    }
}

pub fn set_notice(app: &AppHandle, state: &Arc<AppState>, text: &str, duration_ms: u64) {
    let id = format!("n{}", now_ms());
    let now = now_ms();
    {
        let mut core = state.core.lock().unwrap();
        core.notice = Some((id.clone(), text.to_string(), now));
    }
    emit_snapshot(app, state);
    let app = app.clone();
    let state = state.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(duration_ms));
        let changed = {
            let mut core = state.core.lock().unwrap();
            if core.notice.as_ref().map(|(nid, _, _)| nid == &id).unwrap_or(false) {
                core.notice = None;
                true
            } else {
                false
            }
        };
        if changed {
            emit_snapshot(&app, &state);
        }
    });
}

pub fn send_overlay_command(app: &AppHandle, state: &Arc<AppState>, command: Value, visual: bool) {
    if visual {
        if let Some(window) = app.get_webview_window("overlay-main") {
            show_inactive(app, &window);
        }
        for _ in 0..80 {
            if state.core.lock().unwrap().overlay_ready {
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
    }
    let _ = app.emit_to("overlay-main", "maki:overlay", command);
}

pub fn hide_overlay(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("overlay-main") {
        let _ = window.hide();
    }
}
