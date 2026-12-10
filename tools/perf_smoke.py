#!/usr/bin/env python3
"""Repeatable local latency smoke benchmark (no provider, DB, or network).

Run from the repository root:

    PYTHONPATH=. .venv/bin/python tools/perf_smoke.py
    PYTHONPATH=. .venv/bin/python tools/perf_smoke.py --json-out /tmp/perf.json

The suite measures the local paths a terminal user feels before/around the
model call. It is deliberately not a claim about model quality or provider
latency: those are external and are discussed in ``docs/PERFORMANCE.md``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def median_ms(fn: Callable[[], Any], *, repeats: int = 5) -> float:
    values: list[float] = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        values.append((time.perf_counter() - started) * 1000)
    return round(statistics.median(values), 2)


def measure_redaction() -> float:
    from machina.memory.redaction import redact_secrets

    text = ("ordinary prompt text with code, words, and numbers 12345. " * 2000)[:100_000]
    return median_ms(lambda: redact_secrets(text))


def measure_rules() -> float:
    from machina.workspace import reviews

    lines = [f"value_{index} = {index}" for index in range(5_000)]
    lines += [
        "subprocess.run(cmd, shell=True)",
        'cursor.execute(f"SELECT * FROM users WHERE id={uid}")',
        "except Exception:",
    ]
    diff = f"--- a/src/app.py\n+++ b/src/app.py\n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(
        f"+{line}" for line in lines
    )
    files = [{"path": "src/app.py", "binary": False, "text": diff}]
    return median_ms(lambda: reviews.findings_from_files(files))


def measure_yaml_skills() -> float:
    from machina.skills.registry import skill_registry

    return median_ms(lambda: skill_registry.load_all(refresh=True), repeats=3)


def measure_preview() -> tuple[float, float]:
    import base64

    from machina.workspace.service import WorkspaceService

    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    )
    with tempfile.TemporaryDirectory(prefix="machina-perf-preview-") as directory:
        root = Path(directory)
        (root / "PLAN.md").write_text("# Plan\n\n$x^2$\n", encoding="utf-8")
        (root / "shot.png").write_bytes(png)
        service = WorkspaceService()
        service.open(str(root), trust=False)
        markdown_uri = (root / "PLAN.md").as_uri()
        image_uri = (root / "shot.png").as_uri()
        return (
            median_ms(lambda: service.preview(markdown_uri)),
            median_ms(lambda: service.preview(image_uri)),
        )


def measure_subprocess(command: list[str], *, cwd: Path) -> tuple[float, int]:
    started = time.perf_counter()
    result = subprocess.run(
        command,
        cwd=str(cwd),
        env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin:/usr/local/bin"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return round((time.perf_counter() - started) * 1000, 2), result.returncode


def measure_ui_render() -> float | None:
    ui = ROOT / "ui"
    if not (ui / "src" / "components" / "AssistantTurn.ts").exists():
        return None
    script = """
import { AssistantTurn } from './src/components/AssistantTurn.ts';
const text = Array.from({length: 400}, (_, i) => `## Section ${i}\\n\\nParagraph ${i} with **bold** and \\`code\\` and $x^2$.\\n`).join('\\n');
const values = [];
for (let run = 0; run < 5; run += 1) {
  const turn = new AssistantTurn(text);
  const started = performance.now();
  turn.render(100);
  values.push(performance.now() - started);
}
console.log(JSON.stringify(values));
"""
    try:
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=str(ui),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0:
            return None
        values = json.loads(result.stdout.strip().splitlines()[-1])
        return round(statistics.median(values), 2)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--markdown-out", default=None)
    args = parser.parse_args()

    markdown_preview, image_preview = measure_preview()
    version_ms, version_exit = measure_subprocess(
        [sys.executable, "-m", "machina", "--version"], cwd=ROOT
    )
    help_ms, help_exit = measure_subprocess([sys.executable, "-m", "machina", "--help"], cwd=ROOT)
    gateway_ms, gateway_exit = measure_subprocess(
        [sys.executable, "-c", "import machina.gateway.server"], cwd=ROOT
    )
    metrics: dict[str, float | int | None] = {
        "redaction_100k_ms": measure_redaction(),
        "rules_5k_lines_ms": measure_rules(),
        "skill_yaml_load_ms": measure_yaml_skills(),
        "preview_markdown_ms": markdown_preview,
        "preview_png_ms": image_preview,
        "cli_version_ms": version_ms,
        "cli_help_ms": help_ms,
        "gateway_import_ms": gateway_ms,
        "ui_transcript_render_1600_rows_ms": measure_ui_render(),
    }
    exit_codes = {
        "cli_version": version_exit,
        "cli_help": help_exit,
        "gateway_import": gateway_exit,
    }
    payload = {
        "schema": "machina.perf_smoke.v1",
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "metrics": metrics,
        "exit_codes": exit_codes,
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if args.markdown_out:
        rows = "\n".join(
            f"| `{name}` | {value} |" if value is not None else f"| `{name}` | n/a |"
            for name, value in metrics.items()
        )
        Path(args.markdown_out).write_text(
            "# Local latency smoke\n\n"
            "No provider, database, or network is used.\n\n"
            "| Metric | Median |\n| --- | ---: |\n" + rows + "\n",
            encoding="utf-8",
        )
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
