#!/usr/bin/env python3
"""Zero-cost head-to-head first-request benchmark: Machina vs OpenCode.

Both harnesses run the same short task in the same fresh workspace against the
same local OpenAI-compatible mock provider. The benchmark captures the first
main chat-completions request each harness sends, counts its input tokens with
Machina's canonical counter (``tiktoken`` ``cl100k_base``), records the
system/tool/message breakdown and tool count, and writes JSON plus Markdown.

It never calls a paid provider and never reads a developer's live OpenCode or
Machina credential files: both processes get a fresh temporary HOME, config
directory, state directory, and (for Machina) an isolated PostgreSQL database.

Run from the repository root:

    P=/path/to/.venv/bin/python
    PYTHONPATH=. $P tools/bench_head_to_head.py

Exit status is ``0`` only when both harnesses yielded a measurable first
request. ``--json-out`` and ``--markdown-out`` choose the report paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.mock_openai_provider import MockProviderServer  # noqa: E402  (path bootstrap)

REPORT_SCHEMA = "machina.head_to_head.first_request.v1"
TASK_PROMPT = "Read README.md and reply with its first heading"
README_TEXT = """# Head-to-Head Benchmark Fixture

This file exists only so both harnesses see an identical tiny workspace.
"""
MOCK_MODEL = "mock"
DEFAULT_JSON_OUT = Path("docs/platform/HEAD_TO_HEAD.json")
DEFAULT_MARKDOWN_OUT = Path("docs/platform/HEAD_TO_HEAD.md")
DEFAULT_OPENCODE = Path.home() / ".opencode" / "bin" / "opencode"
# Keep output bounded; full subprocess output stays in the raw request log and
# the preserved temp directory on failure.
OUTPUT_TAIL_CHARS = 4_000

_SAFE_DB_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


# ---------------------------------------------------------------------------
# Token counting and request analysis
# ---------------------------------------------------------------------------


def _token_count() -> tuple[Any, str]:
    """Return the canonical counter and a human-readable tokenizer basis."""
    from machina.core.assembler import get_token_count

    try:
        import tiktoken

        tiktoken.get_encoding("cl100k_base")
        basis = "tiktoken:cl100k_base"
    except Exception:
        basis = "machina:documented-fallback"
    return get_token_count, basis


def _flatten_content(content: Any) -> str:
    """Flatten a string or OpenAI content-part list to its text."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict):
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
                continue
            nested = part.get("content")
            if isinstance(nested, str):
                parts.append(nested)
    return "".join(parts)


def _body_from_record(record: dict[str, Any]) -> dict[str, Any]:
    body = record.get("body")
    if isinstance(body, dict):
        return body
    text = record.get("body_text")
    if isinstance(text, str) and text:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _body_text(record: dict[str, Any], body: dict[str, Any]) -> str:
    text = record.get("body_text")
    if isinstance(text, str) and text:
        return text
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def _tool_names(body: dict[str, Any]) -> list[str]:
    tools = body.get("tools")
    if not isinstance(tools, list):
        return []
    names: list[str] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            names.append(function["name"])
        elif isinstance(tool.get("name"), str):
            names.append(tool["name"])
    return names


def _message_parts(body: dict[str, Any]) -> list[tuple[str, str]]:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return []
    parts: list[tuple[str, str]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "unknown")
        parts.append((role, _flatten_content(message.get("content"))))
    return parts


def _contains_task_prompt(parts: list[tuple[str, str]]) -> bool:
    text = "\n".join(value for _, value in parts)
    return TASK_PROMPT in text or "Read README.md" in text


def analyze_request(record: dict[str, Any], count: Any) -> dict[str, Any]:
    """Count one request body and split it into named components.

    ``input_tokens`` counts the exact raw wire body. The component counts are
    independently tokenized text/tool slices, and ``envelope_tokens`` is the
    non-negative residual (role keys, JSON punctuation, stream flags, model
    id, and escaping). Components therefore sum exactly to ``input_tokens``
    whenever the residual is non-negative.
    """
    body = _body_from_record(record)
    raw = _body_text(record, body)
    parts = _message_parts(body)
    system_texts = [value for role, value in parts if role == "system"]
    other_texts = [value for role, value in parts if role != "system"]
    tools = body.get("tools")
    tools_payload = tools if isinstance(tools, list) else []

    total = int(count(raw))
    system_tokens = int(count("\n\n".join(system_texts))) if system_texts else 0
    message_tokens = int(count("\n\n".join(other_texts))) if other_texts else 0
    tools_text = (
        json.dumps(tools_payload, separators=(",", ":"), ensure_ascii=False)
        if tools_payload
        else ""
    )
    tools_tokens = int(count(tools_text)) if tools_text else 0
    residual = total - system_tokens - message_tokens - tools_tokens
    roles: dict[str, int] = {}
    for role, _ in parts:
        roles[role] = roles.get(role, 0) + 1

    return {
        "sequence": record.get("sequence"),
        "request_id": record.get("request_id"),
        "stream": bool(body.get("stream")),
        "model": body.get("model"),
        "message_count": len(parts),
        "system_message_count": roles.get("system", 0),
        "roles": roles,
        "tool_count": len(tools_payload),
        "tool_names": _tool_names(body),
        "contains_task_prompt": _contains_task_prompt(parts),
        "input_tokens": total,
        "breakdown": {
            "system_tokens": system_tokens,
            "tools_tokens": tools_tokens,
            "messages_tokens": message_tokens,
            "envelope_tokens": max(0, residual),
            "additive": residual >= 0,
        },
        "system_chars": sum(len(value) for value in system_texts),
        "messages_chars": sum(len(value) for value in other_texts),
        "tools_chars": len(tools_text),
        "request_bytes": len(raw.encode("utf-8")),
        "request_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    }


def _request_score(record: dict[str, Any]) -> int:
    """Rank chat requests: tool-bearing task requests win over auxiliary calls."""
    body = _body_from_record(record)
    if record.get("path", "").rstrip("/") != "/v1/chat/completions":
        return -1
    if not body:
        return -1
    tools = body.get("tools")
    has_tools = isinstance(tools, list) and bool(tools)
    parts = _message_parts(body)
    has_prompt = _contains_task_prompt(parts)
    if has_tools and has_prompt:
        return 3
    if has_tools:
        return 2
    if has_prompt and len(parts) > 1:
        return 1
    return 0


def select_main_request(
    records: list[dict[str, Any]], count: Any
) -> tuple[dict[str, Any] | None, str]:
    """Pick the first main chat request and explain the choice.

    Harnesses may emit auxiliary model calls (session titles, memory
    extraction). The main turn is the first chat request that carries tools
    and the task prompt; fallbacks are recorded explicitly rather than
    silently measuring an auxiliary call.
    """
    candidates = [
        record for record in records if record.get("path", "").rstrip("/") == "/v1/chat/completions"
    ]
    if not candidates:
        return None, "no POST /v1/chat/completions request was observed"

    best: dict[str, Any] | None = None
    best_score = -2
    best_reason = ""
    for record in candidates:
        score = _request_score(record)
        if score > best_score:
            best = record
            best_score = score
            if score == 3:
                best_reason = "first chat request carrying tools and the task prompt"
            elif score == 2:
                best_reason = "first chat request carrying tools (task prompt not found verbatim)"
            elif score == 1:
                best_reason = (
                    "first chat request containing the task prompt but no tools "
                    "(fallback: the harness advertised no tools)"
                )
            else:
                best_reason = "first chat request (fallback: no tool-bearing request found)"
    if best is None:
        return None, "no usable chat request was observed"
    return analyze_request(best, count), best_reason


def _request_summaries(
    records: list[dict[str, Any]], count: Any, selected_sequence: Any
) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for record in records:
        body = _body_from_record(record)
        if not body:
            continue
        parts = _message_parts(body)
        raw = _body_text(record, body)
        summaries.append(
            {
                "sequence": record.get("sequence"),
                "stream": bool(body.get("stream")),
                "model": body.get("model"),
                "message_count": len(parts),
                "tool_count": len(_tool_names(body)),
                "contains_task_prompt": _contains_task_prompt(parts),
                "input_tokens": int(count(raw)),
                "selected": record.get("sequence") == selected_sequence,
            }
        )
    return summaries


# ---------------------------------------------------------------------------
# Isolated processes
# ---------------------------------------------------------------------------


def _base_env(root: Path, workspace: Path) -> dict[str, str]:
    """A clean environment that cannot inherit a developer's credentials."""
    home = root / "home"
    tmp = root / "tmp"
    home.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    language = os.environ.get("LANG") or "en_US.UTF-8"
    env = {
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "TMP": str(tmp),
        "TEMP": str(tmp),
        "LANG": language,
        "TERM": "dumb",
        "NO_COLOR": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PWD": str(workspace),
        "USER": os.environ.get("USER") or "bench",
        "LOGNAME": os.environ.get("LOGNAME") or os.environ.get("USER") or "bench",
        "SHELL": "/bin/sh",
        "XDG_CONFIG_HOME": str(root / "xdg" / "config"),
        "XDG_DATA_HOME": str(root / "xdg" / "data"),
        "XDG_STATE_HOME": str(root / "xdg" / "state"),
        "XDG_CACHE_HOME": str(root / "xdg" / "cache"),
    }
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        Path(env[key]).mkdir(parents=True, exist_ok=True)
    return env


def _run_capture(
    cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: float
) -> dict[str, Any]:
    """Run a child in its own process group, with bounded output and a timeout."""
    start = time.monotonic()
    proc = subprocess.Popen(
        [str(part) for part in cmd],
        cwd=str(cwd),
        env={**env, "PWD": str(cwd)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                stdout, stderr = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                for stream in (proc.stdout, proc.stderr):
                    try:
                        stream.close()
                    except Exception:
                        pass
                stdout, stderr = "", ""
    return {
        "command": [str(part) for part in cmd],
        "exit_code": proc.returncode,
        "timed_out": timed_out,
        "wall_seconds": round(time.monotonic() - start, 3),
        "stdout": stdout,
        "stderr": stderr,
    }


def _tail(text: str, limit: int = OUTPUT_TAIL_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"…[{len(text) - limit} chars omitted]…\n{text[-limit:]}"


def _git_value(*args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _environment_info(
    opencode_bin: Path, *, root: Path, workspace: Path, mock_url: str
) -> dict[str, Any]:
    try:
        from machina import __version__ as machina_version
    except Exception:
        machina_version = "unknown"
    opencode_version = "unknown"
    if opencode_bin.exists():
        env = _base_env(root, workspace)
        result = _run_capture([str(opencode_bin), "--version"], cwd=workspace, env=env, timeout=30)
        if result["exit_code"] == 0:
            opencode_version = result["stdout"].strip() or result["stderr"].strip()
    status = _git_value("status", "--porcelain") or ""
    return {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "machina_version": machina_version,
        "machina_git_head": _git_value("rev-parse", "--short", "HEAD"),
        "machina_git_revision": _git_value("describe", "--always"),
        "machina_git_dirty": bool(status.strip()),
        "opencode_version": opencode_version,
        "opencode_binary": str(opencode_bin),
        "mock_provider_url": mock_url,
        "workspace": str(workspace),
    }


# ---------------------------------------------------------------------------
# Isolated database
# ---------------------------------------------------------------------------


def _db_env(root: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(root / "home"),
        "LANG": os.environ.get("LANG") or "en_US.UTF-8",
        "TMPDIR": str(root / "tmp"),
    }


def _run_db_command(
    cmd: list[str], *, root: Path, timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        env=_db_env(root),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _provision_database(
    root: Path,
    *,
    python: Path,
    custom_url: str | None,
    workspace: Path,
    env: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    """Create a throwaway database (unless one was supplied) and init schema."""
    created = False
    name: str | None = None
    dsn = custom_url or ""
    if not dsn:
        createdb = shutil.which("createdb")
        if not createdb:
            return {
                "ok": False,
                "error": "createdb not found; install PostgreSQL or pass --database-url",
            }
        name = f"machina_h2h_{os.getpid()}_{secrets.token_hex(4)}"
        if not _SAFE_DB_NAME.fullmatch(name):
            return {"ok": False, "error": "generated database name is not safe"}
        created_result = _run_db_command([createdb, name], root=root)
        if created_result.returncode != 0:
            return {
                "ok": False,
                "error": "createdb failed: "
                + (created_result.stderr.strip() or created_result.stdout.strip()),
            }
        created = True
        dsn = f"postgresql:///{name}"

    init_env = {**env, "DATABASE_URL": dsn}
    init_result = _run_capture(
        [str(python), "-m", "machina", "init", "--db-url", dsn],
        cwd=workspace,
        env=init_env,
        timeout=timeout,
    )
    if init_result["exit_code"] != 0:
        return {
            "ok": False,
            "created": created,
            "name": name,
            "dsn": dsn,
            "error": "machina init failed",
            "init_output": {
                "exit_code": init_result["exit_code"],
                "timed_out": init_result["timed_out"],
                "stdout": _tail(init_result["stdout"]),
                "stderr": _tail(init_result["stderr"]),
            },
        }
    return {
        "ok": True,
        "created": created,
        "name": name,
        "dsn": dsn,
        "init_seconds": init_result["wall_seconds"],
    }


def _drop_database(root: Path, database: dict[str, Any]) -> dict[str, Any]:
    name = database.get("name")
    if not database.get("created") or not name or not _SAFE_DB_NAME.fullmatch(str(name)):
        return {"dropped": False, "reason": "not a benchmark-created database"}
    psql = shutil.which("psql")
    dropdb = shutil.which("dropdb")
    if not psql or not dropdb:
        return {"dropped": False, "reason": "psql/dropdb not found"}
    _run_db_command(
        [
            psql,
            "-d",
            "postgres",
            "-c",
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{name}'",
        ],
        root=root,
    )
    result = _run_db_command([dropdb, "--if-exists", str(name)], root=root)
    if result.returncode != 0:
        return {
            "dropped": False,
            "reason": (result.stderr.strip() or result.stdout.strip() or "dropdb failed"),
        }
    return {"dropped": True, "reason": None}


# ---------------------------------------------------------------------------
# Harness adapters
# ---------------------------------------------------------------------------


def _opencode_config(base_url: str) -> dict[str, Any]:
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{MOCK_MODEL}/{MOCK_MODEL}",
        "update": "disable",
        "providers": {
            MOCK_MODEL: {
                "name": "Mock",
                "env": ["MOCK_API_KEY"],
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": f"{base_url}/v1",
                    "apiKey": "dummy",
                    "encoding": "none",
                },
                "models": {
                    MOCK_MODEL: {
                        "name": "Mock",
                        "modelID": MOCK_MODEL,
                        "capabilities": {
                            "tools": True,
                            "input": ["text"],
                            "output": ["text"],
                        },
                        "limit": {"context": 128_000, "output": 4_096},
                    }
                },
            }
        },
    }


def _write_opencode_config(root: Path, base_url: str) -> Path:
    config_dir = root / "xdg" / "config" / "opencode"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "opencode.json"
    config_path.write_text(
        json.dumps(_opencode_config(base_url), indent=2) + "\n", encoding="utf-8"
    )
    return config_path


def _measure_harness(
    *,
    name: str,
    result: dict[str, Any],
    records: list[dict[str, Any]],
    count: Any,
    reasons: dict[str, str],
) -> dict[str, Any]:
    selected, reason = select_main_request(records, count)
    if selected is None:
        reason = f"{reason}; process exit={result['exit_code']} timed_out={result['timed_out']}"
        return {
            "status": "not_measured",
            "measured": False,
            "reason": reason,
            "command": result["command"],
            "exit_code": result["exit_code"],
            "timed_out": result["timed_out"],
            "wall_seconds": result["wall_seconds"],
            "requests_observed": len(records),
            "stdout_tail": _tail(result["stdout"]),
            "stderr_tail": _tail(result["stderr"]),
            "notes": reasons,
        }
    sequence = selected["sequence"]
    return {
        "status": "measured",
        "measured": True,
        "selection_reason": reason,
        "command": result["command"],
        "exit_code": result["exit_code"],
        "timed_out": result["timed_out"],
        "wall_seconds": result["wall_seconds"],
        "requests_observed": len(records),
        "requests": _request_summaries(records, count, sequence),
        "selected_request": selected,
        "stdout_tail": _tail(result["stdout"]),
        "stderr_tail": _tail(result["stderr"]),
        "notes": reasons,
    }


def _not_measured(name: str, reason: str, *, command: list[str] | None = None) -> dict[str, Any]:
    return {
        "status": "not_measured",
        "measured": False,
        "reason": reason,
        "command": command or [],
        "exit_code": None,
        "timed_out": False,
        "wall_seconds": None,
        "requests_observed": 0,
        "stdout_tail": "",
        "stderr_tail": "",
        "notes": {},
        "harness": name,
    }


def run_benchmark(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.time()
    generated_at = datetime.now(UTC).isoformat()
    root = (
        Path(args.workdir).expanduser().resolve()
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="machina-h2h-")).resolve()
    )
    if args.workdir:
        if root.exists() and any(root.iterdir()):
            raise SystemExit(f"--workdir must be empty (or absent): {root}")
        root.mkdir(parents=True, exist_ok=True)
    workspace = (root / "workspace").resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "README.md").write_text(README_TEXT, encoding="utf-8")
    readme_sha = hashlib.sha256(README_TEXT.encode("utf-8")).hexdigest()

    mock = MockProviderServer(
        root / "requests.jsonl",
        model=MOCK_MODEL,
        delay_seconds=float(os.environ.get("MACHINA_PERF_MOCK_DELAY", "0") or 0),
    ).start()
    base_env = _base_env(root, workspace)
    opencode_bin = Path(args.opencode_bin).expanduser()
    opencode_config = _write_opencode_config(root, mock.base_url)
    machina_env = {
        **base_env,
        "MACHINA_HOME": str(root / "machina-home"),
        "MACHINA_ENV_FILE": str(root / "empty.env"),
        "MACHINA_DB_MANAGE": "0",
        "MACHINA_DB_BACKEND": "existing",
        "MACHINA_AUTO_UPDATE": "0",
        "MACHINA_DISABLE_CONNECTOR_AUTOCONNECT": "1",
        "CUSTOM_BASE_URL": f"{mock.base_url}/v1",
        "CUSTOM_API_KEY": "dummy",
        "PYTHONPATH": str(REPO_ROOT),
    }
    (root / "empty.env").write_text("", encoding="utf-8")
    (root / "machina-home").mkdir(parents=True, exist_ok=True)
    opencode_env = {
        **base_env,
        "MOCK_API_KEY": "dummy",
        "OPENCODE_CONFIG": str(opencode_config),
        "OPENCODE_CONFIG_DIR": str(opencode_config.parent),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
    }

    environment = _environment_info(
        opencode_bin, root=root, workspace=workspace, mock_url=mock.base_url
    )
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "status": "failed",
        "generated_at": generated_at,
        "duration_seconds": None,
        "task": {
            "prompt": TASK_PROMPT,
            "workspace_file": "README.md",
            "workspace_file_sha256": readme_sha,
            "workspace_files": ["README.md"],
        },
        "method": {
            "scope": "first main model request only",
            "provider": "local OpenAI-compatible mock (loopback only)",
            "fixed_response": "# Head-to-Head Benchmark Fixture",
            "streaming": "SSE when the harness requests it",
            "tokenizer": None,
            "request_selection": "first chat request carrying tools and the task prompt",
            "database": "throwaway PostgreSQL database per run",
        },
        "environment": environment,
        "harnesses": {},
        "comparison": None,
        "caveats": [
            "Only the first model request is measured; later steps, tool results, "
            "retries, and completions are out of scope.",
            "The mock returns the same fixed assistant message to both harnesses, "
            "so this says nothing about model quality, task success, or tool use.",
            "Token counts use cl100k_base as a shared proxy, not either provider's "
            "native tokenizer.",
            "Harness system prompts, tool schemas, built-in skills, and runtime "
            "metadata are part of the measured surface by design.",
            "The random temp workspace path and runtime identifiers differ per run, "
            "so absolute counts can move by a few tokens; compare rows within one report.",
        ],
    }

    database = _provision_database(
        root,
        python=Path(args.python),
        custom_url=args.database_url,
        workspace=workspace,
        env=machina_env,
        timeout=args.timeout,
    )
    report["environment"]["database"] = {
        "mode": "supplied" if args.database_url else "throwaway",
        "created": bool(database.get("created")),
        "name": database.get("name"),
        "init_seconds": database.get("init_seconds"),
        "ok": bool(database.get("ok")),
        "error": database.get("error"),
    }

    try:
        if args.skip_machina:
            report["harnesses"]["machina"] = _not_measured("machina", "skipped by --skip-machina")
        elif not database.get("ok"):
            report["harnesses"]["machina"] = _not_measured(
                "machina",
                "database unavailable: " + str(database.get("error") or "unknown error"),
            )
        else:
            mark = mock.mark()
            machina_result = _run_capture(
                [
                    str(Path(args.python)),
                    "-m",
                    "machina",
                    "chat",
                    "--provider",
                    "custom",
                    "--model",
                    MOCK_MODEL,
                    "--quiet",
                    TASK_PROMPT,
                ],
                cwd=workspace,
                env={**machina_env, "DATABASE_URL": str(database["dsn"])},
                timeout=args.timeout,
            )
            report["harnesses"]["machina"] = _measure_harness(
                name="machina",
                result=machina_result,
                records=mock.records_since(mark),
                count=args._count,  # type: ignore[attr-defined]
                reasons={"provider": "custom", "model": MOCK_MODEL},
            )

        if args.skip_opencode:
            report["harnesses"]["opencode"] = _not_measured(
                "opencode", "skipped by --skip-opencode"
            )
        elif not opencode_bin.exists():
            report["harnesses"]["opencode"] = _not_measured(
                "opencode", f"OpenCode binary not found: {opencode_bin}"
            )
        else:
            mark = mock.mark()
            opencode_result = _run_capture(
                [
                    str(opencode_bin),
                    "run",
                    "--standalone",
                    "--format",
                    "json",
                    "--model",
                    f"{MOCK_MODEL}/{MOCK_MODEL}",
                    "--title",
                    "Head-to-head benchmark",
                    "--log-level",
                    "warn",
                    TASK_PROMPT,
                ],
                cwd=workspace,
                env=opencode_env,
                timeout=args.timeout,
            )
            report["harnesses"]["opencode"] = _measure_harness(
                name="opencode",
                result=opencode_result,
                records=mock.records_since(mark),
                count=args._count,  # type: ignore[attr-defined]
                reasons={"provider": "mock", "model": MOCK_MODEL},
            )
    finally:
        mock.stop()

    measured = {
        name: bool(harness.get("measured")) for name, harness in report["harnesses"].items()
    }
    report["status"] = "ok" if len(measured) == 2 and all(measured.values()) else "failed"
    report["duration_seconds"] = round(time.time() - started, 3)
    report["comparison"] = _comparison(report["harnesses"])
    report["method"]["tokenizer"] = args._tokenizer_basis  # type: ignore[attr-defined]

    keep = bool(args.keep_temp) or report["status"] != "ok"
    db_cleanup: dict[str, Any] = {"dropped": False, "reason": "not attempted"}
    if keep:
        db_cleanup = {"dropped": False, "reason": "kept with --keep-temp"}
    else:
        db_cleanup = _drop_database(root, database)
    report["artifacts"] = {
        "temp_root": str(root) if keep else None,
        "request_log": str(root / "requests.jsonl") if keep else None,
        "database_cleanup": db_cleanup,
    }
    if not keep:
        shutil.rmtree(root, ignore_errors=True)
    return report, {"json_out": Path(args.json_out), "markdown_out": Path(args.markdown_out)}


def _comparison(harnesses: dict[str, Any]) -> dict[str, Any] | None:
    machina = harnesses.get("machina") or {}
    opencode = harnesses.get("opencode") or {}
    if not (machina.get("measured") and opencode.get("measured")):
        return None
    m = machina["selected_request"]
    o = opencode["selected_request"]
    delta = int(m["input_tokens"]) - int(o["input_tokens"])
    ratio = (int(m["input_tokens"]) / int(o["input_tokens"])) if o["input_tokens"] else None
    return {
        "input_tokens_delta_machina_minus_opencode": delta,
        "input_tokens_ratio_machina_to_opencode": round(ratio, 4) if ratio else None,
        "system_tokens_delta": int(m["breakdown"]["system_tokens"])
        - int(o["breakdown"]["system_tokens"]),
        "tools_tokens_delta": int(m["breakdown"]["tools_tokens"])
        - int(o["breakdown"]["tools_tokens"]),
        "tool_count_delta": int(m["tool_count"]) - int(o["tool_count"]),
        "interpretation": "descriptive only; not a quality or success score",
    }


# ---------------------------------------------------------------------------
# Report renderers
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _harness_row(name: str, harness: dict[str, Any]) -> str:
    if not harness.get("measured"):
        return f"| {name} | — | — | — | — | — | — | — | not measured |"
    request = harness["selected_request"]
    breakdown = request["breakdown"]
    return (
        f"| {name} | {_fmt(request['input_tokens'])} | "
        f"{_fmt(breakdown['system_tokens'])} | {_fmt(breakdown['tools_tokens'])} | "
        f"{_fmt(breakdown['messages_tokens'])} | {_fmt(breakdown['envelope_tokens'])} | "
        f"{_fmt(request['tool_count'])} | {_fmt(request['request_bytes'])} | measured |"
    )


def render_markdown(report: dict[str, Any], *, json_path: Path, markdown_path: Path) -> str:
    env = report["environment"]
    harnesses = report["harnesses"]
    machina = harnesses.get("machina") or {}
    opencode = harnesses.get("opencode") or {}
    lines: list[str] = [
        "# Head-to-head: first model request overhead",
        "",
        "This page records a reproducible, zero-cost comparison of the **first model "
        "request** each harness sends for one short task. Both harnesses run in an "
        "identical fresh workspace against the same local OpenAI-compatible mock "
        "provider. The mock returns a fixed assistant message; no paid provider is "
        "contacted.",
        "",
        f"Status: **{report['status']}**. Generated {report['generated_at']}.",
        "",
        "For a multi-step suite that records task success, total tokens, request "
        "count, and wall time, see "
        '[HEAD_TO_HEAD_SUITE.md](HEAD_TO_HEAD_SUITE.md). In that suite, "success" '
        "means only that the harness executed the expected scripted tool call, "
        "surfaced the expected tool result or workspace change, and printed the "
        "expected final-answer marker. It is a harness/tool-loop fidelity check, "
        "**not** a measure of model quality, answer quality, general cost savings, "
        "or a win/loss ranking.",
        "",
        "## Task and method",
        "",
        f"- Prompt: `{report['task']['prompt']}`",
        "- Workspace: one file, `README.md`, identical bytes for both runs.",
        "- Provider: loopback-only mock at `"
        + env["mock_provider_url"]
        + "`; both harnesses use model id `mock`.",
        "- Fixed assistant reply: `# Head-to-Head Benchmark Fixture`.",
        "- Selection: the first chat-completions request that carries tools and the "
        "task prompt. Auxiliary calls (for example, session-title or memory-"
        "extraction requests) are ignored and listed separately.",
        "- Token basis: `"
        + str(report["method"]["tokenizer"])
        + "` via `machina.core.assembler.get_token_count`; this is a shared proxy, not "
        "a native tokenizer for either provider.",
        "",
        "### Environment",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Platform | {env['platform']} |",
        f"| Python | {env['python']} |",
        f"| Machina | {env['machina_version']} (git `{_fmt(env['machina_git_revision'])}`) |",
        f"| OpenCode | {env['opencode_version']} |",
        f"| OpenCode binary | `{env['opencode_binary']}` |",
        f"| Isolated database | {report['environment']['database']['mode']} |",
        "",
        "## Result",
        "",
        "| Harness | Input tokens | System | Tools | Messages | Envelope | Tools advertised | Request bytes | Status |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        _harness_row("Machina", machina),
        _harness_row("OpenCode", opencode),
        "",
        "`System`, `Tools`, and `Messages` are independently tokenized slices; "
        "`Envelope` is the residual (role keys, JSON punctuation, model id, stream "
        "flags, and escaping). They sum to the input total when `Envelope` is "
        "non-negative.",
        "",
    ]

    if report.get("comparison"):
        comparison = report["comparison"]
        ratio = comparison.get("input_tokens_ratio_machina_to_opencode")
        delta = comparison["input_tokens_delta_machina_minus_opencode"]
        direction = "larger" if delta > 0 else "smaller" if delta < 0 else "equal"
        lines += [
            "### Difference (descriptive only)",
            "",
            f"- Machina's first request is **{_fmt(abs(delta))} tokens {direction}** "
            f"than OpenCode's" + (f" ({ratio:.2f}×)." if ratio else "."),
            f"- Tool count difference: {_fmt(comparison['tool_count_delta'])}; "
            f"tools-text difference: {_fmt(comparison['tools_tokens_delta'])} tokens; "
            f"system-prompt difference: {_fmt(comparison['system_tokens_delta'])} tokens.",
            "",
            "This is an input-size measurement, not a ranking. A larger first request "
            "is not necessarily worse: it may carry more instructions or tools.",
            "",
        ]

    lines += [
        "## Request shape",
        "",
        "| Harness | Stream | Model sent | Messages | System msgs | Tools | Selected sequence | Selection |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for name, harness in (("Machina", machina), ("OpenCode", opencode)):
        if not harness.get("measured"):
            lines.append(f"| {name} | — | — | — | — | — | — | not measured |")
            continue
        request = harness["selected_request"]
        lines.append(
            f"| {name} | {_fmt(request['stream'])} | `{request['model']}` | "
            f"{_fmt(request['message_count'])} | {_fmt(request['system_message_count'])} | "
            f"{_fmt(request['tool_count'])} | {_fmt(request['sequence'])} | "
            f"{harness['selection_reason']} |"
        )
    lines += [
        "",
        "Tool names in the selected request:",
        "",
    ]
    for name, harness in (("Machina", machina), ("OpenCode", opencode)):
        if harness.get("measured"):
            names = harness["selected_request"]["tool_names"]
            lines.append(f"- **{name}** ({len(names)}): " + ", ".join(f"`{n}`" for n in names))
        else:
            lines.append(f"- **{name}**: not measured")
    lines += [
        "",
        "## Observed requests",
        "",
        "Harnesses may make more than one model request. The table shows every chat "
        "request observed during the run; only the selected one is measured. "
        "Sequence numbers are global to the shared mock log across both harnesses.",
        "",
        "| Harness | Sequence | Stream | Model | Messages | Tools | Prompt present | Input tokens | Selected |",
        "| --- | ---: | --- | --- | ---: | ---: | --- | ---: | --- |",
    ]
    for name, harness in (("Machina", machina), ("OpenCode", opencode)):
        if not harness.get("measured"):
            lines.append(f"| {name} | — | — | — | — | — | — | — | — |")
            continue
        for request in harness.get("requests") or []:
            lines.append(
                f"| {name} | {_fmt(request['sequence'])} | {_fmt(request['stream'])} | "
                f"`{request['model']}` | {_fmt(request['message_count'])} | "
                f"{_fmt(request['tool_count'])} | {_fmt(request['contains_task_prompt'])} | "
                f"{_fmt(request['input_tokens'])} | {_fmt(request['selected'])} |"
            )
    lines += [
        "",
        "## What is and is not comparable",
        "",
        "Comparable:",
        "",
        "- The task prompt, workspace bytes, working directory, model id, mock "
        "response, and tokenizer are identical across the two runs.",
        "- Both numbers describe the first model request in a fresh process with no "
        "prior conversation, prompt cache, or tool result.",
        "- The request bodies are captured before the response, so the numbers are "
        "the actual model-facing payloads, not estimates from harness output.",
        "",
        "Not comparable (and not claimed):",
        "",
        "- Model quality, answer correctness, task success, tool-call accuracy, "
        "latency, throughput, cost, or conversation quality.",
        "- The multi-step suite's success column as evidence of model quality. It "
        "is a harness/tool-loop fidelity check against a scripted mock, not a model "
        "or product ranking.",
        "- Later-turn behavior, compaction, retries, cache hits, or tool-result "
        "tokens; only the first request is in scope.",
        "- Native provider token accounting. `cl100k_base` is a stable shared proxy; "
        "a real provider may tokenize the same bytes differently.",
        "- Different OpenCode or Machina versions, user configurations, installed "
        "skills/plugins/MCP servers, or a repository workspace with `AGENTS.md` or "
        "project instructions. Each of those changes the measured surface.",
        "- Cross-machine absolutes: the harness versions and platform are recorded "
        "above; rerun on the target machine for a like-for-like number.",
        "",
        "## Caveats",
        "",
        "- The mock's fixed response means no tool executes and no second-step "
        "reasoning occurs. Machina may still issue an auxiliary memory-extraction "
        "request after the turn; it is deliberately excluded from the first-request "
        "figure and listed in the observed-request table.",
        "- OpenCode loads built-in agent instructions, skills, and tool definitions "
        "from its installation. Machina loads its own system prompt, capability "
        "context, and default tool set. Those differences are the object of the "
        "measurement, not a controlled-constant violation.",
        "- The database is a throwaway PostgreSQL database created for the run; it "
        "contains only the benchmark session. No developer database is read or "
        "modified.",
        "- The random temp workspace path and runtime identifiers differ per run, so "
        "absolute counts can move by a few tokens; compare the two rows within one "
        "report rather than across reports.",
        "- The benchmark fails closed: a missing harness, missing binary, missing "
        "database, or unobserved chat request leaves that row unmeasured and makes "
        "the command exit nonzero.",
        "",
        "## Reproduce",
        "",
        "```sh",
        "cd <machina checkout>",
        "P=/path/to/.venv/bin/python",
        "PYTHONPATH=. $P tools/bench_head_to_head.py",
        "```",
        "",
        f"Artifacts: `{json_path}` (machine-readable) and `{markdown_path}` (this page).",
        "",
    ]

    if report["status"] != "ok":
        lines += [
            "## Failure detail",
            "",
        ]
        for name, harness in (("Machina", machina), ("OpenCode", opencode)):
            if not harness.get("measured"):
                lines += [
                    f"### {name}",
                    "",
                    f"Reason: {harness.get('reason') or 'not measured'}",
                    "",
                ]
                if harness.get("stderr_tail"):
                    lines += ["```text", harness["stderr_tail"].strip(), "```", ""]
                if harness.get("stdout_tail"):
                    lines += ["```text", harness["stdout_tail"].strip(), "```", ""]
        artifacts = report.get("artifacts") or {}
        if artifacts.get("temp_root"):
            lines += [f"Preserved run directory: `{artifacts['temp_root']}`", ""]

    return "\n".join(lines)


def _write_reports(report: dict[str, Any], json_path: Path, markdown_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_path.write_text(
        render_markdown(report, json_path=json_path, markdown_path=markdown_path),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable, help="Python for the Machina run")
    parser.add_argument(
        "--opencode-bin",
        default=os.environ.get("OPENCODE_BIN") or str(DEFAULT_OPENCODE),
        help="OpenCode executable",
    )
    parser.add_argument("--json-out", default=str(DEFAULT_JSON_OUT))
    parser.add_argument("--markdown-out", default=str(DEFAULT_MARKDOWN_OUT))
    parser.add_argument("--database-url", default=None, help="Use this disposable PostgreSQL URL")
    parser.add_argument("--workdir", default=None, help="Use this empty directory (kept)")
    parser.add_argument(
        "--keep-temp", action="store_true", help="Keep temp workspace and request log"
    )
    parser.add_argument(
        "--timeout", type=float, default=240.0, help="Per-harness timeout in seconds"
    )
    parser.add_argument("--skip-machina", action="store_true")
    parser.add_argument("--skip-opencode", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    count, basis = _token_count()
    args._count = count  # type: ignore[attr-defined]
    args._tokenizer_basis = basis  # type: ignore[attr-defined]
    report, paths = run_benchmark(args)
    _write_reports(report, paths["json_out"], paths["markdown_out"])

    print(f"head-to-head first-request benchmark: {report['status']}")
    for name, harness in report["harnesses"].items():
        if harness.get("measured"):
            selected = harness["selected_request"]
            print(
                f"  {name}: {selected['input_tokens']:,} input tokens, "
                f"{selected['tool_count']} tools, {selected['message_count']} messages"
            )
        else:
            print(f"  {name}: not measured — {harness.get('reason')}")
    print(f"  json: {paths['json_out']}")
    print(f"  markdown: {paths['markdown_out']}")
    if report["status"] != "ok":
        artifacts = report.get("artifacts") or {}
        if artifacts.get("temp_root"):
            print(f"  preserved: {artifacts['temp_root']}")
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
