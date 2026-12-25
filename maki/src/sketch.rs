use serde_json::{json, Value};

fn num(value: Option<&Value>) -> Option<f64> {
    value.and_then(|v| v.as_f64())
}

fn evenly_spaced(values: &[f64]) -> bool {
    if values.len() < 2 {
        return true;
    }
    let span = values[values.len() - 1] - values[0];
    if span <= 0.0 {
        return false;
    }
    let step = span / (values.len() - 1) as f64;
    for pair in values.windows(2) {
        if (pair[1] - pair[0] - step).abs() > 0.03_f64.max(step * 0.3) {
            return false;
        }
    }
    true
}

struct VLine {
    x: f64,
    lo: f64,
    hi: f64,
}

struct HLine {
    y: f64,
    lo: f64,
    hi: f64,
}

fn board_from_raw_lines(steps: &[Value]) -> Option<Value> {
    if steps.is_empty() || !steps.iter().all(|s| s.get("op").and_then(|v| v.as_str()) == Some("line")) {
        return None;
    }
    let mut vertical: Vec<VLine> = Vec::new();
    let mut horizontal: Vec<HLine> = Vec::new();
    for step in steps {
        let x1 = num(step.get("x1"))?;
        let y1 = num(step.get("y1"))?;
        let x2 = num(step.get("x2"))?;
        let y2 = num(step.get("y2"))?;
        let dx = (x2 - x1).abs();
        let dy = (y2 - y1).abs();
        if dy > dx * 2.0 && (x1 - x2).abs() < 0.02 {
            vertical.push(VLine { x: (x1 + x2) / 2.0, lo: y1.min(y2), hi: y1.max(y2) });
        } else if dx > dy * 2.0 && (y1 - y2).abs() < 0.02 {
            horizontal.push(HLine { y: (y1 + y2) / 2.0, lo: x1.min(x2), hi: x1.max(x2) });
        } else {
            return None;
        }
    }
    if vertical.len() != horizontal.len() {
        return None;
    }
    let count = vertical.len();
    if count != 2 && count != 9 {
        return None;
    }
    vertical.sort_by(|a, b| a.x.total_cmp(&b.x));
    horizontal.sort_by(|a, b| a.y.total_cmp(&b.y));
    let xs: Vec<f64> = vertical.iter().map(|l| l.x).collect();
    let ys: Vec<f64> = horizontal.iter().map(|l| l.y).collect();
    if !evenly_spaced(&xs) || !evenly_spaced(&ys) {
        return None;
    }
    let v_lo = vertical.iter().map(|l| l.lo).fold(f64::INFINITY, f64::min);
    let v_hi = vertical.iter().map(|l| l.hi).fold(f64::NEG_INFINITY, f64::max);
    let h_lo = horizontal.iter().map(|l| l.lo).fold(f64::INFINITY, f64::min);
    let h_hi = horizontal.iter().map(|l| l.hi).fold(f64::NEG_INFINITY, f64::max);
    if v_hi - v_lo < 0.05 || h_hi - h_lo < 0.05 {
        return None;
    }
    if h_lo > xs[0] + 0.03 || h_hi < xs[xs.len() - 1] - 0.03 {
        return None;
    }
    if v_lo > ys[0] + 0.03 || v_hi < ys[ys.len() - 1] - 0.03 {
        return None;
    }
    let x = ((xs[0] + xs[xs.len() - 1]) / 2.0).clamp(0.18, 0.82);
    let y = ((ys[0] + ys[ys.len() - 1]) / 2.0).clamp(0.18, 0.82);
    if count == 2 {
        return Some(json!({"op": "tictactoe", "x": x, "y": y, "size": 0.46}));
    }
    Some(json!({"op": "chess", "x": x, "y": y, "size": 0.62}))
}

pub fn normalize_sketch_steps(input: &Value) -> Vec<Value> {
    let Some(array) = input.as_array() else { return Vec::new() };
    let clean: Vec<Value> = array
        .iter()
        .take(48)
        .filter(|s| s.is_object() && s.get("op").and_then(|v| v.as_str()).is_some())
        .cloned()
        .collect();
    if clean.len() == 1 && clean[0].get("op").and_then(|v| v.as_str()) == Some("grid") {
        let grid = &clean[0];
        let rows = grid.get("rows").and_then(|v| v.as_f64()).unwrap_or(2.0).round();
        let cols = grid.get("cols").and_then(|v| v.as_f64()).unwrap_or(2.0).round();
        if rows == 8.0 && cols == 8.0 {
            let x = (grid.get("x").and_then(|v| v.as_f64()).unwrap_or(0.2)
                + grid.get("w").and_then(|v| v.as_f64()).unwrap_or(0.6) / 2.0)
                .clamp(0.18, 0.82);
            let y = (grid.get("y").and_then(|v| v.as_f64()).unwrap_or(0.2)
                + grid.get("h").and_then(|v| v.as_f64()).unwrap_or(0.6) / 2.0)
                .clamp(0.18, 0.82);
            return vec![json!({"op": "chess", "x": x, "y": y, "size": 0.62})];
        }
    }
    if let Some(board) = board_from_raw_lines(&clean) {
        return vec![board];
    }
    clean
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(x1: f64, y1: f64, x2: f64, y2: f64) -> Value {
        json!({"op": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2})
    }

    #[test]
    fn normalizes_tic_tac_toe_raw_lines() {
        let steps = json!([
            line(0.35, 0.3, 0.35, 0.7),
            line(0.65, 0.3, 0.65, 0.7),
            line(0.3, 0.35, 0.7, 0.35),
            line(0.3, 0.65, 0.7, 0.65),
        ]);
        let out = normalize_sketch_steps(&steps);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0]["op"], "tictactoe");
        assert!((out[0]["x"].as_f64().unwrap() - 0.5).abs() < 1e-6);
        assert!((out[0]["y"].as_f64().unwrap() - 0.5).abs() < 1e-6);
        assert!((out[0]["size"].as_f64().unwrap() - 0.46).abs() < 1e-6);
    }

    #[test]
    fn normalizes_chess_grid_and_eight_by_eight_grid_op() {
        let mut lines = Vec::new();
        for i in 0..9 {
            let p = 0.2 + i as f64 * 0.6 / 8.0;
            lines.push(line(p, 0.2, p, 0.8));
            lines.push(line(0.2, p, 0.8, p));
        }
        let out = normalize_sketch_steps(&Value::Array(lines));
        assert_eq!(out.len(), 1);
        assert_eq!(out[0]["op"], "chess");
        assert!((out[0]["size"].as_f64().unwrap() - 0.62).abs() < 1e-6);

        let grid = json!([{"op": "grid", "rows": 8, "cols": 8, "x": 0.2, "y": 0.2, "w": 0.6, "h": 0.6}]);
        let out = normalize_sketch_steps(&grid);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0]["op"], "chess");
        assert!((out[0]["x"].as_f64().unwrap() - 0.5).abs() < 1e-6);
    }

    #[test]
    fn leaves_other_sketches_and_bad_input_alone() {
        assert!(normalize_sketch_steps(&Value::Null).is_empty());
        assert!(normalize_sketch_steps(&json!([])).is_empty());
        let steps = json!([
            {"op": "arrow", "x1": 0.1, "y1": 0.1, "x2": 0.4, "y2": 0.3},
            {"op": "circle", "x": 0.5, "y": 0.5, "r": 0.1},
            {"nope": true},
        ]);
        let out = normalize_sketch_steps(&steps);
        assert_eq!(out.len(), 2);
        assert_eq!(out[0]["op"], "arrow");
        assert_eq!(out[1]["op"], "circle");
        let short_lines = json!([
            line(0.20, 0.3, 0.20, 0.7),
            line(0.80, 0.3, 0.80, 0.7),
            line(0.3, 0.35, 0.7, 0.35),
            line(0.3, 0.65, 0.7, 0.65),
        ]);
        assert_eq!(normalize_sketch_steps(&short_lines), short_lines.as_array().unwrap().clone());
    }

    #[test]
    fn caps_sketch_steps_at_48() {
        let steps: Vec<Value> = (0..64).map(|i| json!({"op": "dot", "x": i as f64 / 64.0, "y": 0.5})).collect();
        let out = normalize_sketch_steps(&Value::Array(steps));
        assert_eq!(out.len(), 48);
    }
}
