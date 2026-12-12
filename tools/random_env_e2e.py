#!/usr/bin/env python3
"""Run Machina's ten playbooks in random, real host directories."""

from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools.bench_playbooks import (  # noqa: E402
    _machina_env,
    _run_usage,
    _selected_playbook,
    _tasks,
)

DEFAULT_MODEL = "muse-ember-1.1-free"
DEFAULT_PROVIDER = "opencode-go"
_PATH_WORDS = (
    "rändom project",
    "with spaces",
    "café-Ünicode",
    "deep/nested/tree",
    "seed-42",
    "team workspace",
    "scratch area",
)
_AGENTS = """# Local conventions

- Keep the existing style and comments.
- Run the focused check after a change.
- Do not touch unrelated files.
"""


def _random_root(base: Path, playbook: str, rng: random.Random) -> Path:
    path = base / playbook
    for _ in range(2):
        path = path / rng.choice(_PATH_WORDS)
    path = path / f"run-{rng.randrange(10_000):04d}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _prepare(task, root: Path, rng: random.Random) -> None:
    for name, content in task.fixture.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (root / "AGENTS.md").write_text(_AGENTS, encoding="utf-8")
    noise = root / "notes" / "scratch.md"
    noise.parent.mkdir(parents=True, exist_ok=True)
    noise.write_text("# Scratch\n\nUnrelated notes.\n", encoding="utf-8")
    if rng.random() < 0.5:
        (root / "README.md").write_text("# Workspace\n", encoding="utf-8")


def _audit_tools(session_id: str, env: dict[str, str]) -> dict[str, int]:
    try:
        import asyncio

        import asyncpg

        async def query() -> Counter[str]:
            conn = await asyncpg.connect(env["DATABASE_URL"])
            try:
                rows = await conn.fetch(
                    "SELECT payload FROM audit_events "
                    "WHERE event = 'tool_call_complete' ORDER BY id DESC LIMIT 3000"
                )
            finally:
                await conn.close()
            counts: Counter[str] = Counter()
            for row in rows:
                payload = row["payload"]
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("session_id") or "") != session_id:
                    continue
                name = str(payload.get("tool_name") or "")
                if name:
                    counts[name] += 1
            return counts

        return dict(asyncio.run(query()))
    except Exception:
        return {}


def _run(task, root: Path, args) -> dict:
    env = _machina_env(args.effort)
    env["MACHINA_REASONING_EFFORT"] = args.effort
    env["PWD"] = str(root)
    env["OLDPWD"] = str(root)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "machina",
                "run",
                task.prompt,
                "--mode",
                "full",
                "--provider",
                args.provider,
                "--model",
                args.model,
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=args.timeout,
        )
        seconds = time.monotonic() - started
    except subprocess.TimeoutExpired:
        return {
            "playbook": task.playbook,
            "passed": False,
            "seconds": args.timeout,
            "detail": "timeout",
            "root": str(root),
        }
    output = proc.stdout + "\n" + proc.stderr
    match = re.search(r"(?:New session|Session ID):\s*([0-9a-f-]{36})", output)
    session_id = match.group(1) if match else ""
    usage = _run_usage(session_id, env) if session_id else {}
    selected = _selected_playbook(session_id, env) if session_id else ""
    try:
        ok, detail = task.check(root)
    except Exception as error:
        ok, detail = False, f"{type(error).__name__}: {error}"
    (root / "run.out").write_text(proc.stdout, encoding="utf-8")
    (root / "run.err").write_text(proc.stderr, encoding="utf-8")
    return {
        "playbook": task.playbook,
        "selected_playbook": selected,
        "routing_ok": selected == task.playbook,
        "passed": bool(proc.returncode == 0 and ok and selected == task.playbook),
        "seconds": round(seconds, 1),
        "detail": str(detail),
        "returncode": proc.returncode,
        "session_id": session_id,
        "root": str(root),
        "tokens": {
            "prompt": int(usage.get("knownPromptTokens") or 0),
            "completion": int(usage.get("knownCompletionTokens") or 0),
            "cache_read": int(usage.get("cacheReadTokens") or 0),
            "billed": int(usage.get("chargedTokens") or 0),
            "requests": int(usage.get("requests") or 0),
        },
        "tools": _audit_tools(session_id, env) if session_id else {},
        "error": "" if proc.returncode == 0 else (proc.stderr or proc.stdout)[-1200:],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", default="all")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default="max")
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--base", type=Path, default=Path.home() / "MachinaRandomEnv")
    parser.add_argument("--seed", type=int, default=20261212)
    args = parser.parse_args()
    wanted = {name.strip() for name in args.tasks.split(",") if name.strip()}
    tasks = [task for task in _tasks() if "all" in wanted or task.playbook in wanted]
    if not tasks:
        print("no tasks selected", file=sys.stderr)
        return 2
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = args.out or (Path(__file__).resolve().parents[1] / "random-env-e2e" / stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    args.base.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)
    results = []
    try:
        for task in tasks:
            root = _random_root(args.base, task.playbook, rng)
            _prepare(task, root, rng)
            print(f"[{task.playbook}] {root}", file=sys.stderr, flush=True)
            result = _run(task, root, args)
            results.append(result)
            print(
                f"  pass={result['passed']} route={result.get('selected_playbook') or '-'} "
                f"time={result['seconds']}s tokens={result['tokens'].get('billed', 0) if result.get('tokens') else 0}",
                file=sys.stderr,
                flush=True,
            )
    finally:
        for task in tasks:
            if task.server:
                task.server.shutdown()
    payload = {
        "provider": args.provider,
        "model": args.model,
        "effort": args.effort,
        "seed": args.seed,
        "base": str(args.base),
        "results": results,
    }
    (out_dir / "results.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Random-environment end-to-end",
        "",
        f"- Model: `{args.provider}/{args.model}` at `{args.effort}`",
        f"- Base: `{args.base}`",
        "",
        "| Playbook | Route | Pass | Time | Tokens | Root |",
        "|---|---|---|---:|---:|---|",
    ]
    for result in results:
        tokens = result.get("tokens") or {}
        lines.append(
            f"| `{result['playbook']}` | `{result.get('selected_playbook') or '-'}` | "
            f"{'PASS' if result['passed'] else 'FAIL'} | {result['seconds']}s | "
            f"{tokens.get('billed', 0):,} | `{result['root']}` |"
        )
    lines += ["", f"Raw results: `{out_dir / 'results.json'}`"]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
