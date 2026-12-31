"""Assemble a Work Receipt v0.1 at turn settle/finalize from durable rows.

Zero model calls: the assembler reads durable turn/receipt rows, permission
approvals/grants, llm_usage, tool_artifacts, context chunks, plan tables, the
per-turn snapshot manifest, and read-only git state. Missing optional rows are
handled deterministically (disclosed as gaps/unknown cost/omissions), never
invented.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import re
import shlex
import stat
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from machina.db.lazy import LazyDb
from machina.receipts import store
from machina.receipts.canonical import (
    LIMITS_DISCLOSED_BASE,
    MAX_HASH_FILE_BYTES,
    SCHEMA_VERSION,
    normalize_hash,
    redact_text,
    redact_value,
    safe_relative_path,
    sha256_json,
    sha256_text,
)
from machina.receipts.rules import (
    compute_diff_hash,
    compute_manifest_hash,
    detect_test_edits,
    disclosure_flags,
    normalize_file_entry,
)

db = LazyDb()

MAX_EVENT_ACTIONS = 400
MAX_ARTIFACTS = 50
MAX_APPROVALS = 200
MAX_GRANTS = 200
MAX_ROUTES = 32
MAX_USAGE_ROWS = 500
MAX_OPEN_SPEC = 20
MAX_EXCERPT = 240
GIT_TIMEOUT = 20.0

_VERIFICATION_RE = re.compile(
    r"^\s*(?:"
    r"pytest\b|python[0-9.]*\s+-m\s+pytest\b|uv\s+run\s+(?:python\s+-m\s+)?pytest\b|"
    r"npm\s+(?:run\s+)?test\b|pnpm\s+(?:run\s+)?test\b|yarn\s+test\b|"
    r"cargo\s+test\b|go\s+test\b|make\s+(?:test|check|lint)\b|"
    r"ruff\s+check\b|mypy\b|pyright\b|eslint\b|tsc\b|vitest\b|jest\b|"
    r"python[0-9.]*\s+-m\s+unittest\b|tox\b|nox\b|rspec\b|bundle\s+exec\s+rspec\b|"
    r"dotnet\s+test\b|mvn\b.*\btest\b|gradle\b.*\btest\b|swift\s+test\b|"
    r"node\s+--test\b|shellcheck\b|flake8\b|black\s+--check\b|prettier\s+--check\b|"
    r"git\s+diff\s+--check\b"
    r")",
    re.IGNORECASE,
)
_COMPOUND_SHELL = set(";|&<>`$()\r\n")
_MUTATING_TERMINAL_RE = re.compile(
    r"(?:"
    r"\bsed\s+(?:-[a-z]*i|-i)|\bperl\s+-[a-z]*i\b|"
    r"\b(?:tee|mv|cp|rm|rmdir|mkdir|touch|chmod|chown|chgrp|patch|truncate|install|ln)\b|"
    r"\bgit\s+(?:apply|checkout|switch|reset|commit|merge|rebase|cherry-pick|clean|rm|mv|stash|am|restore)\b|"
    r"\b(?:npm|pnpm|yarn)\s+(?:install|ci|add|remove)\b|"
    r"\b(?:pip|pip3|uv\s+pip)\s+install\b|"
    r"\b(?:python[0-9.]*|node)\b.*\b(?:write_text|write_bytes|writeFileSync|writeFile|open\([^)]*['\"](?:w|a))\b|"
    r"(?:^|[^0-9&])>{1,2}(?!&)|>>"
    r")",
    re.IGNORECASE,
)
_LOCKFILES = (
    "uv.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "Cargo.lock",
    "go.sum",
    "requirements.txt",
)
_IGNORED_BREAKDOWN = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".machina",
    }
)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        return value
    return str(value)


def _parse_iso(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _decode_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    return value


def _git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
    }


def _git(
    workspace: Path, args: list[str], *, timeout: float = GIT_TIMEOUT
) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(
            [
                "git",
                "-C",
                str(workspace),
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "core.pager=cat",
                *args,
            ],
            capture_output=True,
            timeout=timeout,
            check=False,
            env=_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_repo_slug(workspace: Path) -> str:
    result = _git(workspace, ["remote", "get-url", "origin"], timeout=5)
    if result is None or result.returncode != 0:
        return ""
    remote = result.stdout.decode("utf-8", "replace").strip()
    match = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$", remote)
    return match.group(1) if match else ""


def _git_changed(workspace: Path, base_commit: str) -> dict[str, str]:
    changes: dict[str, str] = {}
    if not base_commit:
        return changes
    diff = _git(
        workspace, ["diff", "--name-status", "-z", "--no-renames", base_commit, "--"], timeout=60
    )
    if diff is not None and diff.returncode == 0:
        tokens = diff.stdout.split(b"\0")
        index = 0
        while index + 1 < len(tokens):
            status = tokens[index].decode("ascii", "replace")
            path = tokens[index + 1].decode("utf-8", "replace")
            index += 2
            if not path:
                continue
            changes[path] = {"A": "added", "D": "deleted", "M": "modified", "T": "modified"}.get(
                status[:1], "modified"
            )
    untracked = _git(workspace, ["ls-files", "--others", "--exclude-standard", "-z"], timeout=60)
    if untracked is not None and untracked.returncode == 0:
        for token in untracked.stdout.split(b"\0"):
            if token:
                changes[token.decode("utf-8", "replace")] = "added"
    filtered: dict[str, str] = {}
    for path, change in changes.items():
        normalized = safe_relative_path(path)
        if normalized is None:
            continue
        if any(part in _IGNORED_BREAKDOWN for part in normalized.split("/")):
            continue
        if normalized.startswith(".machina/"):
            continue
        filtered[normalized] = change
    return filtered


def _git_blob(workspace: Path, base_commit: str, path: str) -> tuple[bool, str | None, int, bool]:
    spec = f"{base_commit}:{path}"
    exists = _git(workspace, ["cat-file", "-e", spec], timeout=10)
    if exists is None or exists.returncode != 0:
        return False, None, 0, False
    try:
        proc = subprocess.Popen(
            ["git", "-C", str(workspace), "cat-file", "blob", spec],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_git_env(),
        )
    except OSError:
        return False, None, 0, False
    assert proc.stdout is not None
    digest = hashlib.sha256()
    head = b""
    total = 0
    too_large = False
    try:
        while True:
            chunk = proc.stdout.read(1024 * 1024)
            if not chunk:
                break
            if len(head) < 8192:
                head += chunk[: 8192 - len(head)]
            total += len(chunk)
            if total > MAX_HASH_FILE_BYTES:
                too_large = True
                proc.kill()
                break
            digest.update(chunk)
    finally:
        try:
            proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if too_large or proc.returncode != 0:
        return False, None, 0, False
    return True, digest.hexdigest(), total, b"\0" in head[:8192]


def _git_blob_batch(
    workspace: Path, base_commit: str, paths: list[str]
) -> dict[str, tuple[bool, str | None, int, bool]]:
    """Resolve many base blobs with one git invocation instead of two per path."""
    results: dict[str, tuple[bool, str | None, int, bool]] = {}
    pending: list[str] = []
    for path in paths:
        if "\n" in path or "\r" in path:
            results[path] = _git_blob(workspace, base_commit, path)
        else:
            pending.append(path)
    if not pending:
        return results

    def fallback(items: list[str]) -> None:
        for path in items:
            results[path] = _git_blob(workspace, base_commit, path)

    config = [
        "git",
        "-C",
        str(workspace),
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=" + os.devnull,
        "-c",
        "core.pager=cat",
        "cat-file",
    ]
    specs = [f"{base_commit}:{path}" for path in pending]
    try:
        checked = subprocess.run(
            [*config, "--batch-check"],
            input=("\n".join(specs) + "\n").encode("utf-8", "surrogateescape"),
            capture_output=True,
            timeout=30,
            check=False,
            env=_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        fallback(pending)
        return results
    lines = checked.stdout.splitlines()
    if checked.returncode != 0 or len(lines) != len(pending):
        fallback(pending)
        return results
    fetch: list[tuple[str, str, int]] = []
    for path, line in zip(pending, lines, strict=True):
        parts = line.split()
        if len(parts) != 3 or parts[1] != b"blob":
            results[path] = (False, None, 0, False)
            continue
        try:
            size = int(parts[2])
        except ValueError:
            results[path] = (False, None, 0, False)
            continue
        if size < 0 or size > MAX_HASH_FILE_BYTES:
            results[path] = (False, None, 0, False)
            continue
        fetch.append((path, f"{base_commit}:{path}", size))
    if not fetch:
        return results
    try:
        proc = subprocess.Popen(
            [*config, "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_git_env(),
        )
    except OSError:
        fallback([path for path, _spec, _size in fetch])
        return results
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(
            ("\n".join(spec for _p, spec, _s in fetch) + "\n").encode("utf-8", "surrogateescape")
        )
        proc.stdin.close()
        for path, _spec, expected in fetch:
            header = proc.stdout.readline()
            parts = header.split()
            if len(parts) != 3 or parts[1] != b"blob":
                raise ValueError("unexpected cat-file header")
            size = int(parts[2])
            if size != expected:
                raise ValueError("unexpected cat-file size")
            digest = hashlib.sha256()
            head = b""
            remaining = size
            while remaining > 0:
                chunk = proc.stdout.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("truncated cat-file payload")
                if len(head) < 8192:
                    head += chunk[: 8192 - len(head)]
                digest.update(chunk)
                remaining -= len(chunk)
            if proc.stdout.read(1) != b"\n":
                raise ValueError("malformed cat-file terminator")
            results[path] = (True, digest.hexdigest(), size, b"\0" in head)
    except (OSError, ValueError):
        try:
            proc.kill()
        except OSError:
            pass
        fallback([path for path, _spec, _size in fetch])
    finally:
        try:
            proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
    return results


def _hash_workspace_file(path: Path) -> tuple[str | None, int, bool, str]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, 0, False, ""
    except OSError as error:
        return None, 0, False, f"stat:{type(error).__name__}"
    if stat.S_ISLNK(info.st_mode):
        return None, 0, False, "symlink"
    if not stat.S_ISREG(info.st_mode):
        return None, 0, False, "not_regular"
    if info.st_size > MAX_HASH_FILE_BYTES:
        return None, 0, False, "too_large"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as error:
        return None, 0, False, f"open:{type(error).__name__}"
    try:
        digest = hashlib.sha256()
        head = b""
        total = 0
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            if len(head) < 8192:
                head += chunk[: 8192 - len(head)]
            total += len(chunk)
            if total > MAX_HASH_FILE_BYTES:
                return None, 0, False, "too_large"
            digest.update(chunk)
        return digest.hexdigest(), total, b"\0" in head[:8192], ""
    except OSError as error:
        return None, 0, False, f"read:{type(error).__name__}"
    finally:
        os.close(fd)


def base_workspace_state(workspace: str | Path) -> dict[str, Any]:
    """Capture workspace identity/base commit/dirty state without model calls."""
    root = Path(workspace).expanduser()
    try:
        root = root.resolve()
    except OSError:
        pass
    state: dict[str, Any] = {
        "workspace_root": str(root),
        "workspace_hash": sha256_text(str(root))[:16],
        "workspace_name": root.name[:120],
        "vcs": "none",
        "repo": root.name[:120],
        "base_commit": "",
        "base_ref": "",
        "dirty_before": False,
    }
    is_git = False
    try:
        probe = _git(root, ["rev-parse", "--is-inside-work-tree"], timeout=5)
        is_git = probe is not None and probe.returncode == 0 and probe.stdout.strip() == b"true"
    except Exception:
        is_git = False
    if not is_git:
        return state
    state["vcs"] = "git"
    head = _git(root, ["rev-parse", "HEAD"], timeout=5)
    commit = (
        head.stdout.decode("utf-8", "replace").strip()
        if head is not None and head.returncode == 0
        else ""
    )
    state["base_commit"] = commit if re.fullmatch(r"[0-9a-f]{40,64}", commit) else ""
    branch = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=5)
    ref = (
        branch.stdout.decode("utf-8", "replace").strip()
        if branch is not None and branch.returncode == 0
        else ""
    )
    state["base_ref"] = ref[:256] if ref and ref != "HEAD" else ""
    slug = _git_repo_slug(root)
    if slug:
        state["repo"] = slug
    try:
        state["dirty_before"] = bool(
            state["base_commit"] and _git_changed(root, state["base_commit"])
        )
    except Exception:
        state["dirty_before"] = False
    return state


def normalize_cwd(value: Any, workspace_root: str | Path) -> str:
    text = str(value or ".").strip() or "."
    root = Path(str(workspace_root)).expanduser()
    try:
        root_resolved = root.resolve()
        raw = Path(text).expanduser()
        candidate = raw if raw.is_absolute() else root_resolved / raw
        resolved = candidate.resolve()
        if resolved.is_relative_to(root_resolved):
            rel = resolved.relative_to(root_resolved).as_posix()
            return rel or "."
        return "[external]:" + sha256_text(str(resolved))[:12]
    except (OSError, ValueError):
        return redact_text(text, limit=512)


def _looks_url_or_identity(text: str) -> bool:
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text):
        return True
    if "@" in text and "/" not in text and not text.startswith("."):
        return True
    return False


def normalize_target(value: Any, workspace_root: str | Path) -> str:
    text = str(value or "")
    if not text:
        return ""
    if _looks_url_or_identity(text):
        return redact_text(text, limit=512)
    return normalize_cwd(text, workspace_root) if text not in (".",) else "."


def normalize_targets(values: Any, workspace_root: str | Path) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    for value in list(values)[:200]:
        normalized = normalize_target(value, workspace_root)
        if normalized:
            out.append(normalized)
    return out


def normalize_grant_scope_path(value: Any, workspace_root: str | Path) -> str:
    if not value:
        return ""
    normalized = normalize_cwd(value, workspace_root)
    return normalized if not normalized.startswith("[external]") else ""


def normalize_proposal(proposal: Any, workspace_root: str | Path) -> dict[str, Any] | None:
    if not isinstance(proposal, dict) or not proposal:
        return None
    out: dict[str, Any] = {
        "version": proposal.get("version", 2),
        "operation": str(proposal.get("operation") or ""),
        "tool": str(proposal.get("tool") or ""),
        "argv": [redact_text(a, limit=4096) for a in (proposal.get("argv") or [])][:200],
        "shell": redact_text(proposal.get("shell") or "", limit=4096),
        "cwd": normalize_cwd(proposal.get("cwd", "."), workspace_root),
        "backend": str(proposal.get("backend") or ""),
        "mode": str(proposal.get("mode") or ""),
        "targets": normalize_targets(proposal.get("targets") or [], workspace_root),
        "capabilities": [str(c) for c in (proposal.get("capabilities") or []) if str(c)][:100],
        "network": [redact_text(n, limit=512) for n in (proposal.get("network") or [])][:50],
        "opaque_network": bool(proposal.get("opaque_network", False)),
        "timeout": proposal.get("timeout", 60),
        "content_digest": str(proposal.get("content_digest") or ""),
        "content_length": int(proposal.get("content_length") or 0),
        "digest": str(proposal.get("digest") or ""),
    }
    return out


def is_verification_command(command: Any) -> bool:
    text = str(command or "").strip()
    if not text or len(text) > 4096:
        return False
    if any(ch in _COMPOUND_SHELL for ch in text):
        return False
    return bool(_VERIFICATION_RE.match(text))


def terminal_looks_mutating(command: Any) -> bool:
    text = str(command or "")
    if not text:
        return False
    if is_verification_command(text):
        return False
    return bool(_MUTATING_TERMINAL_RE.search(text))


def _surface_from_boundary(boundary: str) -> str:
    text = str(boundary or "").lower()
    if "cli" in text or "chat" in text:
        return "cli"
    if "app.create_app" in text or "stream" in text:
        return "http"
    if "acp" in text:
        return "acp"
    if "scheduler" in text or "scheduler" in text:
        return "scheduler"
    if "mcp" in text:
        return "mcp"
    return "gateway"


# ─── DB reads (tolerant of missing optional rows/tables) ────────────────────


async def _optional_fetch(query: str, *args: Any) -> list[Any]:
    try:
        return list(await db.fetch(query, *args))
    except Exception:
        return []


async def _optional_fetchrow(query: str, *args: Any) -> Any | None:
    try:
        return await db.fetchrow(query, *args)
    except Exception:
        return None


def _row_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    try:
        return {key: row[key] for key in row.keys()}
    except Exception:
        return dict(row) if isinstance(row, dict) else {}


async def _session_info(session_id: uuid.UUID) -> dict[str, Any]:
    row = await _optional_fetchrow(
        """
        SELECT id, title, agent_id, model, provider, execution_mode, parent_session_id,
               ancestor_session_ids, ancestor_agent_ids, created_at
        FROM sessions WHERE id = $1
        """,
        session_id,
    )
    if row is None:
        row = await _optional_fetchrow(
            "SELECT id, title, agent_id, model, provider, execution_mode FROM sessions WHERE id = $1",
            session_id,
        )
    return _row_dict(row)


async def _usage_rows(
    session_id: uuid.UUID, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    rows = await _optional_fetch(
        """
        SELECT provider, model, requested_model, purpose, status, reserved_tokens,
               accounted_tokens, prompt_tokens, completion_tokens, cache_read_tokens,
               cache_write_tokens, usage_basis, cost_usd, price_version, accepted, created_at
        FROM llm_usage
        WHERE session_id = $1 AND created_at >= $2 AND created_at <= $3
        ORDER BY created_at ASC
        LIMIT $4
        """,
        session_id,
        start,
        end,
        MAX_USAGE_ROWS,
    )
    return [_row_dict(row) for row in rows]


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _build_usage(
    rows: list[dict[str, Any]], wall_ms: int | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    requests = len(rows)
    prompt = completion = cache_read = cache_write = accounted = 0
    any_null = False
    bases: set[str] = set()
    cost_total = 0.0
    unknown_calls = 0
    price_version = ""
    groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in rows:
        p = _int_or_none(row.get("prompt_tokens"))
        c = _int_or_none(row.get("completion_tokens"))
        cr = _int_or_none(row.get("cache_read_tokens"))
        cw = _int_or_none(row.get("cache_write_tokens"))
        ac = _int_or_none(row.get("accounted_tokens"))
        if p is None or c is None:
            any_null = True
        prompt += p or 0
        completion += c or 0
        cache_read += cr or 0
        cache_write += cw or 0
        accounted += ac or 0
        status = str(row.get("status") or "")
        basis = str(row.get("usage_basis") or "")
        if basis:
            bases.add(basis)
        if status != "complete" or p is None or c is None:
            any_null = True
            bases.add("missing")
        cost_value = row.get("cost_usd")
        if status == "complete" and cost_value is not None:
            try:
                cost_total += float(cost_value)
            except (TypeError, ValueError):
                unknown_calls += 1
        else:
            unknown_calls += 1
        if row.get("price_version"):
            price_version = str(row.get("price_version"))
        provider = str(row.get("provider") or "")
        resolved = str(row.get("model") or "")
        requested = str(row.get("requested_model") or resolved)
        purpose = str(row.get("purpose") or "agent")
        key = (provider, requested, resolved, purpose)
        group = groups.setdefault(
            key,
            {
                "role": purpose,
                "provider": provider,
                "requested_model": requested,
                "resolved_model": resolved,
                "purpose": purpose,
                "requests": 0,
                "tokens": 0,
                "statuses": set(),
                "bases": set(),
            },
        )
        group["requests"] += 1
        group["tokens"] += ac or 0
        group["statuses"].add(status or "unknown")
        if basis:
            group["bases"].add(basis)
    if requests == 0:
        usage_basis = "missing"
        cost_known = False
        cost_usd: float | None = None
    else:
        if "bad" in bases:
            usage_basis = "missing"
        elif "local_estimate" in bases:
            usage_basis = "local_estimate"
        elif "partial" in bases or "failed" in bases or any_null or "missing" in bases:
            usage_basis = "partial"
        else:
            usage_basis = "provider"
        cost_known = unknown_calls == 0 and cost_total >= 0
        cost_usd = round(cost_total, 8) if cost_known else None
        if requests == 0:
            cost_known = False
    uncached = max(0, prompt - cache_read - cache_write)
    tokens = {
        "input": prompt,
        "uncached_input": uncached,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "output": completion,
        "total": accounted or (prompt + completion),
    }
    usage = {
        "requests": requests,
        "tokens": tokens
        if requests
        else {
            "input": None,
            "uncached_input": None,
            "cache_read": None,
            "cache_write": None,
            "output": None,
            "total": None,
        },
        "usage_basis": usage_basis,
        "cost": {
            "known": bool(cost_known),
            "usd": cost_usd,
            "unknown_calls": unknown_calls if requests else 0,
            "price_version": price_version or None,
        },
        "wall_ms": wall_ms,
    }
    routes = []
    for group in sorted(
        groups.values(),
        key=lambda g: (g["role"], g["provider"], g["requested_model"], g["resolved_model"]),
    ):
        routes.append(
            {
                "role": group["role"],
                "provider": group["provider"],
                "requested_model": group["requested_model"],
                "resolved_model": group["resolved_model"],
                "purpose": group["purpose"],
                "requests": group["requests"],
                "tokens": group["tokens"],
                "statuses": sorted(group["statuses"]),
                "usage_basis": sorted(group["bases"])[-1] if group["bases"] else usage_basis,
            }
        )
    return usage, routes[:MAX_ROUTES]


async def _compaction_and_memory(
    session_id: uuid.UUID, start: datetime, end: datetime
) -> tuple[dict[str, Any], str | None]:
    compaction = {"compacted": False, "checkpoint_sha256": None, "ledger_sha256": None, "chunks": 0}
    memory_hashes: list[str] = []
    rows = await _optional_fetch(
        """
        SELECT chunk_type, payload_msgpack FROM context_chunks
        WHERE session_id = $1 AND created_at >= $2 AND created_at <= $3
          AND chunk_type IN ('compression_summary', 'memory')
        ORDER BY created_at ASC LIMIT 200
        """,
        session_id,
        start,
        end,
    )
    for row in rows:
        raw = row["payload_msgpack"] if "payload_msgpack" in row.keys() else None
        payload: Any = {}
        if raw:
            try:
                import msgpack

                payload = msgpack.unpackb(raw, raw=False)
            except Exception:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if row["chunk_type"] == "compression_summary":
            compaction["chunks"] += 1
            checkpoint = payload.get("checkpoint")
            if isinstance(checkpoint, dict):
                compaction["compacted"] = True
                compaction["checkpoint_sha256"] = sha256_json(checkpoint)
            ledger = payload.get("ledger")
            if isinstance(ledger, dict):
                compaction["compacted"] = True
                compaction["ledger_sha256"] = sha256_json(ledger)
            if isinstance(payload.get("content"), str) and payload["content"].strip():
                compaction["compacted"] = True
                if compaction["ledger_sha256"] is None:
                    receipts_payload = payload.get("receipts")
                    if receipts_payload is not None:
                        compaction["ledger_sha256"] = sha256_json(receipts_payload)
        else:
            memory_hashes.append(sha256_json(payload))
    if memory_hashes:
        return compaction, sha256_json(sorted(memory_hashes))
    return compaction, None


async def _artifacts(session_id: uuid.UUID, start: datetime, end: datetime) -> list[dict[str, Any]]:
    rows = await _optional_fetch(
        """
        SELECT id, kind, source_version, content_revision, status, summary, content,
               content_bytes, complete, upstream_truncated, stored_truncated, created_at
        FROM tool_artifacts
        WHERE session_id = $1 AND created_at >= $2 AND created_at <= $3
        ORDER BY created_at ASC LIMIT $4
        """,
        session_id,
        start,
        end,
        MAX_ARTIFACTS,
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        data = _row_dict(row)
        content = str(data.get("content") or "")
        out.append(
            {
                "artifact_id": str(data.get("id") or ""),
                "kind": str(data.get("kind") or "")[:64],
                "content_sha256": sha256_text(content),
                "content_bytes": int(
                    data.get("content_bytes") or len(content.encode("utf-8", "replace"))
                ),
                "summary": redact_text(data.get("summary") or "", limit=160),
                "complete": data.get("complete"),
                "stored_truncated": bool(data.get("stored_truncated") or False),
                "revision": redact_text(data.get("content_revision") or "", limit=64),
            }
        )
    return out


async def _openspec(
    workspace_root: str, session_id: uuid.UUID, start: datetime
) -> tuple[list[dict[str, Any]], list[str]]:
    entries: list[dict[str, Any]] = []
    declared_commands: list[str] = []
    try:
        rows = await db.fetch(
            """
            SELECT c.change_id, c.title, c.status, c.session_id, c.updated_at, c.id,
                   (SELECT json_agg(json_build_object(
                        'task_key', t.task_key, 'title', t.title, 'status', t.status,
                        'verify_command', t.verify_command, 'evidence', t.evidence))
                    FROM plan_tasks t WHERE t.change_id = c.id) AS tasks
            FROM plan_changes c
            WHERE c.workspace_root = $1
              AND (c.session_id = $2 OR c.updated_at >= $3)
            ORDER BY c.updated_at DESC
            LIMIT $4
            """,
            os.path.realpath(workspace_root),
            session_id,
            start - timedelta(seconds=5),
            MAX_OPEN_SPEC,
        )
    except Exception:
        rows = []
    for row in rows:
        data = _row_dict(row)
        tasks = _decode_json(data.get("tasks"), [])
        task_entries: list[dict[str, Any]] = []
        for task in tasks if isinstance(tasks, list) else []:
            if not isinstance(task, dict):
                continue
            verify = str(task.get("verify_command") or "").strip()
            if verify:
                declared_commands.append(verify)
            task_entries.append(
                {
                    "task_key": redact_text(task.get("task_key") or "", limit=128),
                    "status": redact_text(task.get("status") or "", limit=32),
                    "verify_command_sha256": sha256_text(verify) if verify else None,
                    "evidence_sha256": sha256_text(str(task.get("evidence") or ""))
                    if task.get("evidence")
                    else None,
                }
            )
        entries.append(
            {
                "change_id": redact_text(data.get("change_id") or "", limit=128),
                "title": redact_text(data.get("title") or "", limit=160),
                "status": redact_text(data.get("status") or "", limit=32),
                "task_keys": [t["task_key"] for t in task_entries],
                "tasks": task_entries[:100],
            }
        )
    return entries, declared_commands


async def _approvals_and_grants(
    session_id: uuid.UUID,
    turn_id: str,
    workspace_root: str,
    start: datetime,
    end: datetime,
    actions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    approval_rows = await _optional_fetch(
        """
        SELECT * FROM permission_approvals
        WHERE session_id = $1 AND (
            turn_id = $2 OR (turn_id IS NULL AND created_at >= $3 AND created_at <= $4)
        )
        ORDER BY created_at ASC LIMIT $5
        """,
        session_id,
        turn_id,
        start - timedelta(seconds=2),
        end + timedelta(seconds=2),
        MAX_APPROVALS,
    )
    action_by_approval: dict[str, str] = {}
    for action in actions:
        aid = str(action.get("approval_id") or "")
        if aid and aid not in action_by_approval:
            action_by_approval[aid] = str(action.get("ts") or "")
    approvals: list[dict[str, Any]] = []
    for row in approval_rows:
        data = _row_dict(row)
        status = str(data.get("status") or "pending")
        consumed = bool(data.get("consumed"))
        in_force = status in ("claimed", "completed", "failed")
        claim_count = 1 if (consumed and in_force) else (1 if in_force else 0)
        request_id = str(data.get("request_id") or "")
        proposal = normalize_proposal(_decode_json(data.get("proposal"), None), workspace_root)
        approvals.append(
            {
                "approval_id": request_id,
                "digest": str(data.get("digest") or ""),
                "digest_version": "v3",
                "operation": redact_text(data.get("operation") or "", limit=128),
                "tool": redact_text((proposal or {}).get("tool") or "", limit=128),
                "target": redact_text(data.get("target") or "", limit=200),
                "status": status,
                "consumed": consumed,
                "claim_count": claim_count,
                "principal": redact_text(data.get("principal") or "", limit=64),
                "agent_id": redact_text(data.get("agent_id") or "", limit=128),
                "requested_at": _iso(data.get("created_at")),
                "resolved_at": _iso(data.get("resolved_at")),
                "expires_at": _iso(data.get("expires_at")),
                "executed_at": action_by_approval.get(request_id),
                "revalidation": "ok",
                "proposal": proposal,
            }
        )
    grant_rows = await _optional_fetch(
        "SELECT * FROM permission_grants WHERE session_id = $1 ORDER BY created_at ASC LIMIT $2",
        session_id,
        MAX_GRANTS,
    )
    grants: list[dict[str, Any]] = []
    for row in grant_rows:
        data = _row_dict(row)
        grants.append(
            {
                "grant_id": str(data.get("id") or ""),
                "capability": redact_text(data.get("capability") or "", limit=128),
                "scope_type": redact_text(data.get("scope_type") or "file", limit=32),
                "scope_path": normalize_grant_scope_path(data.get("scope_path"), workspace_root),
                "mode": redact_text(data.get("mode") or "", limit=32),
                "digest": redact_text(data.get("digest") or "", limit=128),
                "expires_at": _iso(data.get("expires_at")),
                "revoked": bool(data.get("revoked")),
            }
        )
    return approvals, grants


# ─── snapshot + files ───────────────────────────────────────────────────────


def _find_snapshot(
    workspace: Path, session_id: str, turn_id: str, start: datetime, end: datetime
) -> dict[str, Any] | None:
    try:
        from machina.workspace import snapshots

        payloads = snapshots.list_snapshots(workspace=workspace, session_id=session_id, limit=100)
    except Exception:
        return None
    fallback: dict[str, Any] | None = None
    for payload in payloads:
        if not isinstance(payload, dict) or payload.get("status") != "complete":
            continue
        if payload.get("turn_id") == turn_id:
            return payload
        created = _parse_iso(payload.get("created_at"))
        if created is not None and fallback is None:
            if start - timedelta(seconds=120) <= created <= end + timedelta(seconds=120):
                fallback = payload
    return fallback


def _snapshot_review(workspace: Path, snapshot_id: str) -> dict[str, Any] | None:
    if not snapshot_id:
        return None
    try:
        from machina.workspace import reviews

        review = reviews.load(workspace, snapshot_id)
    except Exception:
        return None
    if not isinstance(review, dict):
        return None
    findings = review.get("findings") if isinstance(review.get("findings"), list) else []
    return {
        "review_id": redact_text(review.get("id") or "", limit=128),
        "engine": redact_text(review.get("engine") or "", limit=32),
        "status": redact_text(review.get("status") or "", limit=32),
        "findings_count": len(findings),
        "findings_sha256": sha256_json(findings),
        "summary": redact_text(review.get("summary") or "", limit=200),
        "coverage": redact_value(review.get("coverage") or {}, limit=64),
    }


def _snapshot_files(
    snapshot: dict[str, Any], workspace: Path
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    files: dict[str, dict[str, Any]] = {}
    gaps: list[dict[str, Any]] = []
    meta: dict[str, Any] = {
        "snapshot_id": str(snapshot.get("snapshot_id") or ""),
        "status": str(snapshot.get("status") or ""),
        "manifest_sha256": sha256_json(snapshot),
        "created_at": snapshot.get("created_at"),
        "finalized_at": snapshot.get("finalized_at"),
        "prompt_sha256": sha256_text(str(snapshot.get("prompt") or ""))
        if snapshot.get("prompt")
        else None,
        "review": _snapshot_review(workspace, str(snapshot.get("snapshot_id") or "")),
    }
    workspace_resolved = workspace.resolve()
    for raw in snapshot.get("files") or []:
        if not isinstance(raw, dict):
            continue
        path_text = str(raw.get("path") or "")
        try:
            target = Path(path_text).expanduser()
            resolved = target.resolve()
            rel = resolved.relative_to(workspace_resolved).as_posix()
        except (OSError, ValueError):
            rel = safe_relative_path(Path(path_text).name) or "unknown"
            gaps.append(
                {
                    "code": "snapshot_path_outside_workspace",
                    "path": redact_text(path_text, limit=160),
                }
            )
            continue
        if raw.get("ignored"):
            gaps.append(
                {
                    "code": "snapshot_ignored",
                    "path": rel,
                    "detail": "snapshot could not capture path safely",
                }
            )
            continue
        change = str(raw.get("change") or "")
        if change not in ("added", "modified", "deleted"):
            continue
        before = normalize_hash(raw.get("before_sha"))
        after = normalize_hash(raw.get("after_sha"))
        if change == "deleted":
            after = None
        if change == "added":
            before = None
        if before is not None and after is not None and before == after and change == "modified":
            continue
        size_after = 0
        if after is not None:
            backup = raw.get("after_backup")
            if backup:
                try:
                    backup_path = Path(str(backup)).expanduser().resolve()
                    root = None
                    try:
                        from machina.workspace.snapshots import store_root

                        root = store_root(workspace)
                    except Exception:
                        root = None
                    if (
                        root is not None
                        and backup_path.is_relative_to(root)
                        and backup_path.is_file()
                    ):
                        size_after = backup_path.stat().st_size
                except (OSError, ValueError):
                    size_after = 0
            if not size_after:
                current_hash, current_size, _bin, _err = _hash_workspace_file(workspace / rel)
                if current_hash == after:
                    size_after = current_size
        entry = {
            "path": rel,
            "change": "added"
            if before is None and after is not None
            else "deleted"
            if after is None and before is not None
            else "modified",
            "before_sha256": before,
            "after_sha256": after,
            "binary": bool(raw.get("binary")),
            "size_after": size_after,
            "additions": int(raw.get("additions") or 0),
            "deletions": int(raw.get("deletions") or 0),
        }
        try:
            normalize_file_entry(entry)
        except ValueError:
            gaps.append({"code": "unsafe_snapshot_path", "path": rel})
            continue
        files[rel] = entry
    return files, gaps, meta


def _git_final_state(workspace: Path, base_commit: str) -> tuple[bool, dict[str, str], str]:
    """Probe git and collect finalize-time changes without blocking the loop."""
    probe = _git(workspace, ["rev-parse", "--is-inside-work-tree"], timeout=5)
    if probe is None or probe.returncode != 0 or probe.stdout.strip() != b"true":
        return False, {}, ""
    actual_changes = _git_changed(workspace, base_commit)
    head = _git(workspace, ["rev-parse", "HEAD"], timeout=5)
    head_at_finalize = (
        head.stdout.decode("utf-8", "replace").strip()
        if head is not None and head.returncode == 0
        else ""
    )
    return True, actual_changes, head_at_finalize


def _post_snapshot_gaps(
    workspace: Path, files_map: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    for rel, entry in list(files_map.items()):
        if entry.get("change") == "deleted" or entry.get("after_sha256") is None:
            continue
        current_hash, _size, _binary, _err = _hash_workspace_file(workspace / rel)
        if current_hash is not None and current_hash != entry.get("after_sha256"):
            gaps.append({"code": "post_snapshot_mutation", "path": rel})
    return gaps


def _merge_git_changes(
    files: dict[str, dict[str, Any]],
    gaps: list[dict[str, Any]],
    workspace: Path,
    base_commit: str,
    actual_changes: dict[str, str],
) -> None:
    missing = [rel for rel in sorted(actual_changes) if rel not in files]
    before_blobs = _git_blob_batch(workspace, base_commit, missing)
    for rel in missing:
        change = actual_changes[rel]
        before_exists, before_hash, _before_size, before_binary = before_blobs[rel]
        digest, size, binary_now, error = _hash_workspace_file(workspace / rel)
        if error:
            gaps.append({"code": "unbound_file", "path": rel, "detail": error})
            continue
        if change == "added" and not before_exists:
            before_hash = None
        if digest is None and not (workspace / rel).exists():
            after_hash = None
        else:
            after_hash = digest
        if after_hash is None and change != "deleted":
            gaps.append(
                {"code": "unbound_file", "path": rel, "detail": "missing or unreadable file"}
            )
            continue
        if before_hash is None and change != "added" and before_exists:
            gaps.append({"code": "unbound_file", "path": rel, "detail": "base blob unavailable"})
            continue
        if before_hash == after_hash:
            continue
        files[rel] = {
            "path": rel,
            "change": "added"
            if before_hash is None and after_hash is not None
            else "deleted"
            if after_hash is None
            else "modified",
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "binary": before_binary or binary_now,
            "size_after": size if after_hash is not None else 0,
            "additions": 0,
            "deletions": 0,
            "observed_by": "git",
        }


def _environment_fingerprint(workspace: Path) -> dict[str, Any]:
    lock_hash = None
    for name in _LOCKFILES:
        candidate = workspace / name
        try:
            if candidate.is_file() and not candidate.is_symlink():
                lock_hash = _hash_workspace_file(candidate)[0]
                if lock_hash:
                    break
        except OSError:
            continue
    return {
        "os": sys.platform,
        "python": platform.python_version(),
        "lockfile_sha256": lock_hash,
    }


def _build_actions(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    auth: dict[str, dict[str, Any]] = {}
    results: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "action":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        phase = str(payload.get("phase") or "")
        request_id = str(payload.get("request_id") or event.get("event_key") or "")
        if phase == "authorized":
            auth[request_id] = {
                "payload": payload,
                "ts": payload.get("ts") or event.get("created_at"),
            }
        elif phase == "result":
            results[request_id] = {
                "payload": payload,
                "ts": payload.get("ts") or event.get("created_at"),
            }
    keys = list(dict.fromkeys([*auth.keys(), *results.keys()]))
    actions: list[dict[str, Any]] = []
    for request_id in keys[:MAX_EVENT_ACTIONS]:
        auth_entry = auth.get(request_id, {})
        result_entry = results.get(request_id, {})
        a = auth_entry.get("payload") or {}
        r = result_entry.get("payload") or {}
        ts = a.get("ts") or result_entry.get("ts") or ""
        completed_at = result_entry.get("ts") or r.get("ts")
        tool = str(a.get("tool") or r.get("tool") or "")
        operation = str(a.get("operation") or f"tool.{tool}" if tool else "")
        if not tool and not operation:
            continue
        result_status = str(r.get("status") or "")
        if result_status:
            status = result_status
        elif a:
            status = "unknown"
        else:
            status = "unknown"
        exit_code = r.get("exit_code")
        if exit_code is None and status == "completed":
            exit_code = 0
        if status == "completed" and isinstance(exit_code, int) and exit_code != 0:
            status = "failed"
        if tool == "terminal" and r.get("background") is True:
            status = "unknown" if exit_code is None else status
        argv = a.get("argv") if isinstance(a.get("argv"), list) else []
        if not argv and isinstance(r.get("argv"), list):
            argv = r.get("argv")
        external = bool(
            operation.startswith(("network.", "tool.apple_mail_send", "tool.web_form_submit"))
            or (a.get("capabilities") or [])
            and any(
                str(c).startswith(("opencli-send", "private-browser-send", "net", "fx:net"))
                for c in a.get("capabilities") or []
            )
        )
        outcome_unknown = (
            bool(r.get("outcome_unknown"))
            or status in ("paused", "cancelled")
            and external
            or (status == "unknown" and external)
            or (tool == "terminal" and r.get("background") is True and exit_code is None)
        )
        approval_id = str(a.get("approval_id") or r.get("approval_id") or "")
        actions.append(
            {
                "index": len(actions),
                "request_id": request_id,
                "ts": ts,
                "completed_at": completed_at,
                "tool": redact_text(tool, limit=128),
                "operation": redact_text(operation, limit=128),
                "argv": [redact_text(item, limit=1024) for item in argv][:200],
                "shell_payload_sha256": a.get("shell_payload_sha256"),
                "cwd": a.get("cwd") or ".",
                "targets": a.get("targets") or [],
                "capabilities": a.get("capabilities") or [],
                "network": a.get("network") or [],
                "mode": a.get("mode") or "",
                "backend": a.get("backend") or "host",
                "authority": a.get("authority") or ("approval" if approval_id else "mode"),
                "approval_id": approval_id or None,
                "approval_digest": a.get("digest") if approval_id else None,
                "approval_required": bool(approval_id),
                "grant_id": a.get("grant_id") or None,
                "grant_revoked": bool(a.get("grant_revoked")) if a.get("grant_id") else False,
                "status": status,
                "exit_code": exit_code if isinstance(exit_code, int) else None,
                "duration_ms": _int_or_none(r.get("elapsed_ms")),
                "output_sha256": r.get("output_sha256"),
                "output_bytes": _int_or_none(r.get("output_bytes")),
                "output_excerpt": r.get("result_excerpt") or "",
                "artifact": r.get("artifact") if isinstance(r.get("artifact"), dict) else None,
                "external_side_effect": external,
                "outcome_unknown": outcome_unknown,
                "truncated_view": bool(r.get("truncated_view") or False),
                "redacted": True,
                # private helper fields stripped before storing
                "_command": r.get("command") or "",
            }
        )
    return actions


def _build_checks(
    actions: list[dict[str, Any]],
    *,
    declared_plan_commands: list[str],
    workspace: Path,
    tests_paths: list[str],
) -> tuple[list[dict[str, Any]], str | None]:
    normalized_plan = {" ".join(cmd.split()) for cmd in declared_plan_commands if cmd}
    for action in actions:
        command = str(action.get("_command") or "")
        action["_is_check"] = bool(
            action.get("tool") == "terminal" and command and is_verification_command(command)
        )
    final_candidates: list[datetime] = []
    for action in actions:
        if action.get("status") not in ("completed", "failed", "unknown"):
            continue
        completed = _parse_iso(action.get("completed_at") or action.get("ts"))
        if completed is None:
            continue
        tool = action.get("tool")
        command = str(action.get("_command") or "")
        if tool in (
            "write_file",
            "edit_file",
            "repo_activate",
            "repo_stage",
            "opencli",
            "resident_desktop_run",
            "resident_desktop_press",
            "web_form_submit",
            "apple_mail_send",
        ):
            final_candidates.append(completed)
        elif tool == "terminal" and (
            terminal_looks_mutating(command) or (not command and not action.get("_is_check"))
        ):
            final_candidates.append(completed)
    final_diff_dt = max(final_candidates) if final_candidates else None
    final_diff_at = _iso(final_diff_dt)
    env = _environment_fingerprint(workspace)
    checks: list[dict[str, Any]] = []
    index = 0
    for action in actions:
        if action.get("tool") != "terminal":
            continue
        if action.get("status") not in ("completed", "failed", "unknown"):
            continue
        command = str(action.get("_command") or "")
        if not command or not is_verification_command(command):
            continue
        normalized_command = " ".join(command.split())
        if any(ch in _COMPOUND_SHELL for ch in command):
            continue
        try:
            argv = shlex.split(command)
        except ValueError:
            continue
        if not argv:
            continue
        redacted_command = redact_text(command, limit=4096)
        redacted_argv = [redact_text(item, limit=1024) for item in argv]
        secret_redacted = redacted_command != command or redacted_argv != argv
        plan_declared = normalized_command in normalized_plan
        action_argv = list(action.get("argv") or [])
        shell_differs = bool(action.get("shell_payload_sha256")) and action_argv != argv
        declared = bool(
            not secret_redacted
            and not shell_differs
            and (plan_declared or not action_argv or action_argv == argv)
        )
        completed_dt = _parse_iso(action.get("completed_at") or action.get("ts"))
        exit_code = action.get("exit_code")
        if exit_code is None:
            result = "unknown"
        else:
            result = "pass" if exit_code == 0 else "fail"
        on_final_diff = bool(
            completed_dt is not None
            and (
                final_diff_dt is None
                or completed_dt.timestamp() + 1e-3 >= final_diff_dt.timestamp()
            )
        )
        tests_modified = bool(tests_paths) and not on_final_diff
        outside_scope = str(action.get("cwd") or ".").startswith("[external]")
        checks.append(
            {
                "id": f"check_{index}",
                "command": redacted_command,
                "argv": redacted_argv,
                "cwd": action.get("cwd") or ".",
                "exit_code": exit_code,
                "duration_ms": action.get("duration_ms"),
                "result": result,
                "started_by": "model",
                "declared": bool(declared),
                "on_final_diff": on_final_diff,
                "completed_at": action.get("completed_at") or action.get("ts"),
                "ts": action.get("ts"),
                "command_sha256": sha256_text(command),
                "environment": env,
                "output_sha256": action.get("output_sha256"),
                "output_excerpt": redact_text(
                    action.get("output_excerpt") or "", limit=MAX_EXCERPT
                ),
                "tamper": {
                    "tests_modified": tests_modified,
                    "outside_scope": outside_scope,
                    "skipped": False,
                },
            }
        )
        index += 1
    return checks, final_diff_at


async def assemble_turn_receipt(
    *,
    session_id: str | uuid.UUID,
    turn_id: str,
    capture_row: dict[str, Any],
    final_info: dict[str, Any] | None = None,
    finalized_at: datetime | None = None,
    reconstructed: bool = False,
) -> dict[str, Any]:
    """Build the complete unsigned Work Receipt v0.1 body for one turn."""
    final_info = final_info or {}
    sid = session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))
    now = finalized_at or _now()
    started_at = _parse_iso(capture_row.get("started_at")) or now
    workspace_root = str(capture_row.get("workspace_root") or "")
    if not workspace_root:
        workspace_root = str(Path.cwd())
    workspace = Path(workspace_root).expanduser()
    try:
        workspace = workspace.resolve()
    except OSError:
        pass
    start_window = started_at - timedelta(seconds=1)
    end_window = now + timedelta(seconds=2)

    session = await _session_info(sid)
    events = await store.list_events(sid, turn_id)
    actions = _build_actions(events)
    usage_rows = await _usage_rows(sid, start_window, end_window)
    wall_ms = max(0, int((now - started_at).total_seconds() * 1000))
    usage, routes = _build_usage(usage_rows, wall_ms)
    compaction, memory_digest = await _compaction_and_memory(sid, start_window, end_window)
    artifacts = await _artifacts(sid, start_window, end_window)
    artifact_map = {item["artifact_id"]: item for item in artifacts if item.get("artifact_id")}
    for action in actions:
        artifact = action.get("artifact")
        if isinstance(artifact, dict) and artifact.get("artifact_id") in artifact_map:
            known = artifact_map[artifact["artifact_id"]]
            action["artifact"] = {
                "artifact_id": artifact["artifact_id"],
                "content_sha256": known.get("content_sha256"),
                "content_bytes": known.get("content_bytes"),
            }
    openspec_entries, plan_commands = await _openspec(str(workspace), sid, start_window)

    # Workspace snapshot + git fallback binding. Git probes and file hashing can
    # take seconds on large repositories, so keep them off the event loop: a
    # synchronous git call here stalls every concurrent gateway RPC during
    # turn finalization.
    snapshot_payload = await asyncio.to_thread(
        _find_snapshot, workspace, str(sid), turn_id, started_at, now
    )
    files_map: dict[str, dict[str, Any]] = {}
    coverage_gaps: list[dict[str, Any]] = []
    snapshot_meta: dict[str, Any] | None = None
    base_commit = str(capture_row.get("base_commit") or "")
    base_ref = str(capture_row.get("base_ref") or "")
    base_note: dict[str, Any] = {}
    for event in events:
        if event.get("event_key") == "workspace:base" and isinstance(event.get("payload"), dict):
            base_note = event["payload"]
    if not base_commit:
        base_commit = str(base_note.get("base_commit") or "")
    if not base_ref:
        base_ref = str(base_note.get("base_ref") or "")
    vcs = "git" if (base_commit or base_note.get("vcs") == "git") else "none"
    head_at_finalize = ""
    actual_changes: dict[str, str] = {}
    if base_commit:
        is_git, actual_changes, head_at_finalize = await asyncio.to_thread(
            _git_final_state, workspace, base_commit
        )
        if not is_git:
            base_commit = ""
            vcs = "none"
    if snapshot_payload is not None:
        files_map, snapshot_gaps, snapshot_meta = await asyncio.to_thread(
            _snapshot_files, snapshot_payload, workspace
        )
        coverage_gaps.extend(snapshot_gaps)
    if base_commit:
        if snapshot_payload is not None:
            # Flag snapshot paths whose workspace bytes changed before settle
            # (parallel session or between snapshot and finalize).
            coverage_gaps.extend(await asyncio.to_thread(_post_snapshot_gaps, workspace, files_map))
        await asyncio.to_thread(
            _merge_git_changes, files_map, coverage_gaps, workspace, base_commit, actual_changes
        )
    elif snapshot_payload is None:
        mutating = any(
            action.get("tool") in ("write_file", "edit_file", "repo_activate", "repo_stage")
            or (
                action.get("tool") == "terminal"
                and terminal_looks_mutating(action.get("_command") or "")
            )
            for action in actions
        )
        if mutating:
            coverage_gaps.append(
                {
                    "code": "snapshot_missing",
                    "path": "",
                    "detail": "no durable snapshot and no git base to bind workspace changes",
                }
            )
    # OpenSpec change ids observed in paths.
    seen_changes = {entry.get("change_id") for entry in openspec_entries}
    for path in sorted(files_map):
        match = re.match(r"^openspec/changes/([^/]+)/", path)
        if match and match.group(1) not in seen_changes:
            openspec_entries.append(
                {
                    "change_id": redact_text(match.group(1), limit=128),
                    "title": "",
                    "status": "observed",
                    "task_keys": [],
                    "tasks": [],
                }
            )
            seen_changes.add(match.group(1))

    files_sorted = [files_map[path] for path in sorted(files_map)]
    normalized_entries: list[dict[str, Any]] = []
    kept_files: list[dict[str, Any]] = []
    for raw in files_sorted:
        try:
            normalized = normalize_file_entry(raw)
        except ValueError:
            coverage_gaps.append({"code": "unsafe_path", "path": str(raw.get("path") or "")})
            continue
        normalized_entries.append(normalized)
        merged = dict(raw)
        merged.update(normalized)
        kept_files.append(merged)
    manifest_hash = compute_manifest_hash(normalized_entries)
    diff_hash = compute_diff_hash(base_commit, normalized_entries)
    stats = {
        "files": len(kept_files),
        "additions": sum(int(item.get("additions") or 0) for item in kept_files),
        "deletions": sum(int(item.get("deletions") or 0) for item in kept_files),
    }

    test_paths_detected = detect_test_edits(
        [item for item in kept_files if item.get("change") != "ignored"]
    )
    checks, final_diff_at = await asyncio.to_thread(
        _build_checks,
        actions,
        declared_plan_commands=plan_commands,
        workspace=workspace,
        tests_paths=test_paths_detected,
    )
    if final_diff_at is None:
        final_diff_at = _iso(started_at)
    # Strip private helper fields from public action rows.
    public_actions: list[dict[str, Any]] = []
    for action in actions:
        cleaned = {key: value for key, value in action.items() if not key.startswith("_")}
        public_actions.append(cleaned)
    approvals, grants = await _approvals_and_grants(
        sid, turn_id, str(workspace), started_at, now, public_actions
    )

    # Context projection + components.
    projection: dict[str, Any] = {
        "mode": "unknown",
        "protected": 0,
        "omitted": 0,
        "omission_disclosed": False,
        "omissions": [],
        "retrieval_hashes": [],
        "refusal": None,
    }
    components: dict[str, list[dict[str, Any]]] = {
        "skills": [],
        "plugins": [],
        "mcp_servers": [],
        "agents": [],
    }
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        key = str(event.get("event_key") or "")
        if event.get("kind") == "context" and key == "context:projection":
            omitted = int(payload.get("omitted") or 0)
            projection = {
                "mode": str(payload.get("mode") or "unknown"),
                "protected": int(payload.get("protected") or 0),
                "omitted": omitted,
                "omission_disclosed": bool(payload.get("omission_disclosed", omitted > 0)),
                "omissions": list(payload.get("omissions") or [])[:100],
                "retrieval_hashes": list(payload.get("retrieval_hashes") or [])[:100],
                "refusal": payload.get("refusal") or None,
                "budget": payload.get("budget"),
                "request_tokens": payload.get("request_tokens"),
                "projected": bool(payload.get("projected")),
            }
        elif event.get("kind") == "context" and key.startswith("component:"):
            group = str(payload.get("group") or "")
            if group in components:
                digest = normalize_hash(payload.get("content_sha256"))
                if digest and payload.get("name"):
                    components[group].append(
                        {
                            "name": redact_text(payload.get("name"), limit=200),
                            "content_sha256": digest,
                            "version": redact_text(payload.get("version") or "", limit=64),
                            "source": redact_text(payload.get("source") or "", limit=128),
                        }
                    )

    mode = str(session.get("execution_mode") or "ask")
    approval_snapshot = [
        {
            "approval_id": item.get("approval_id"),
            "digest": item.get("digest"),
            "status": item.get("status"),
            "consumed": item.get("consumed"),
        }
        for item in approvals
    ]
    grant_snapshot = [
        {
            "grant_id": g.get("grant_id"),
            "capability": g.get("capability"),
            "scope_type": g.get("scope_type"),
            "scope_path": g.get("scope_path"),
            "revoked": g.get("revoked"),
        }
        for g in grants
    ]
    policy_snapshot_sha256 = sha256_json(
        {
            "mode": mode,
            "grants": grant_snapshot,
            "approvals": approval_snapshot,
            "plan_commands": sorted(set(plan_commands)),
        }
    )
    parent = session.get("parent_session_id")
    ancestry: list[str] = []
    raw_ancestors = session.get("ancestor_session_ids")
    if isinstance(raw_ancestors, (list, tuple)):
        ancestry = [str(item) for item in raw_ancestors][:64]
    if parent and str(parent) not in ancestry:
        ancestry.append(str(parent))
    outcome = str(final_info.get("outcome") or capture_row.get("outcome") or "")
    if final_info.get("cancelled") or final_info.get("timed_out"):
        outcome = outcome or "cancelled"
    if not outcome:
        outcome = "completed" if capture_row.get("status") == "final" else "unknown"
    surface = str(
        capture_row.get("surface") or _surface_from_boundary(str(final_info.get("boundary") or ""))
    )
    version = "unknown"
    try:
        from machina import __version__

        version = str(__version__)
    except Exception:
        version = "unknown"

    # Disclosures depend on usage/cost/omissions/gaps.
    base_receipt_for_flags = {
        "context": {"projection": projection},
        "usage": usage,
        "workspace": {"coverage_gaps": coverage_gaps},
    }
    flags = disclosure_flags(base_receipt_for_flags)
    limits = list(LIMITS_DISCLOSED_BASE)
    if coverage_gaps:
        limits.append(
            f"Coverage gaps were detected: {len(coverage_gaps)} path(s) or conditions could not be bound to the receipt."
        )
    if flags["omissions"] > 0:
        limits.append(
            f"Context projection omitted {flags['omissions']} unit(s); omissions are listed in context.projection."
        )
    if flags["unknown_cost"]:
        limits.append(
            "Cost is unknown or incomplete for one or more model calls; usage.cost records the unknown calls."
        )
    if flags["partial_usage"]:
        limits.append(
            "Usage basis is partial/missing/local-estimate; token counts are not fully provider-reported."
        )
    limits.append(
        "Raw prompts, diffs, and tool outputs are excluded by default; only hashes and redacted bounded summaries are included."
    )
    if snapshot_payload is None:
        limits.append(
            "No per-turn workspace snapshot manifest was available; file scope relies on read-only git state or is empty."
        )
    if reconstructed:
        limits.append(
            "Receipt was reconstructed after capture did not finalize normally (crash/abort recovery); optional rows may be missing."
        )
    if final_info.get("cancelled") or final_info.get("timed_out"):
        limits.append(
            "The turn was cancelled or timed out; actions in flight may have unknown outcomes."
        )
    if flags["flags"]:
        limits.append("Disclosed completeness flags: " + ", ".join(flags["flags"]) + ".")

    snapshot_block = snapshot_meta if snapshot_meta is not None else None
    approval_ids = {item.get("approval_id") for item in approvals}
    receipt_actions: list[dict[str, Any]] = []
    for action in public_actions:
        item = dict(action)
        aid = item.get("approval_id")
        if aid and aid not in approval_ids:
            # Action referenced an approval not found for this turn: leave the
            # reference intact so verification flags the missing binding.
            pass
        receipt_actions.append(item)

    src_hash = str(
        capture_row.get("prompt_sha256") or sha256_text(str(final_info.get("text") or ""))
    )
    prompt_excerpt = str(capture_row.get("prompt_excerpt") or "")
    if any(len(limit_text) > 2000 for limit_text in limits):
        raise ValueError("limit disclosure exceeds 2000 chars")

    receipt: dict[str, Any] = {
        "receipt_version": SCHEMA_VERSION,
        "receipt_id": "wr-" + sha256_text(f"{sid}:{turn_id}")[:24],
        "created_at": _iso(now),
        "producer": {
            "name": "machina",
            "version": version,
            "surface": surface
            if surface
            in ("gateway", "cli", "http", "acp", "mcp", "scheduler", "wrapper", "external", "test")
            else "gateway",
        },
        "provenance_level": "runtime_bound",
        "provenance": {
            "level": "runtime_bound",
            "capture": "turn_lifecycle",
            "finalization": "reconstructed" if reconstructed else "settle",
            "signals": [
                "durable_turn_claim",
                "permission_broker",
                "tool_result_journal",
                "durable_usage",
                "workspace_snapshot",
            ],
        },
        "task": {
            "prompt_sha256": src_hash,
            "excerpt": prompt_excerpt,
            "raw_content_included": False,
            "session_id": str(sid),
            "turn_id": str(turn_id),
            "agent_id": redact_text(
                session.get("agent_id") or capture_row.get("agent_id") or "", limit=128
            ),
            "parent_session_id": str(parent) if parent else None,
            "ancestry": ancestry,
            "openspec": openspec_entries,
            "started_at": _iso(started_at),
            "finalized_at": _iso(now),
            "duration_ms": wall_ms,
            "outcome": outcome[:64],
        },
        "workspace": {
            "vcs": vcs,
            "repo": (await asyncio.to_thread(_repo_slug_from_workspace, workspace))
            or redact_text(str(base_note.get("workspace_name") or workspace.name), limit=160),
            "workspace_hash": str(
                capture_row.get("workspace_hash")
                or base_note.get("workspace_hash")
                or sha256_text(str(workspace))[:16]
            ),
            "workspace_name": redact_text(workspace.name, limit=120),
            "base_commit": base_commit,
            "base_ref": redact_text(base_ref, limit=256),
            "head_at_finalize": redact_text(head_at_finalize, limit=128),
            "dirty_before": bool(base_note.get("dirty_before", False)),
            "files": kept_files,
            "stats": stats,
            "manifest_hash": manifest_hash,
            "diff_hash": diff_hash,
            "snapshot": snapshot_block,
            "coverage_gaps": coverage_gaps,
            "final_diff_at": final_diff_at,
        },
        "context": {
            "routes": routes,
            "projection": projection,
            "compaction": compaction,
            "memory_digest_sha256": memory_digest,
            "artifacts_referenced": artifacts,
            "components": components,
        },
        "authority": {
            "mode": mode if mode in ("ask", "workspace", "sandbox", "full") else "ask",
            "policy_snapshot_sha256": policy_snapshot_sha256,
            "grants": grants,
            "approvals": approvals,
            "sandbox": {
                "backend": "sandbox" if mode == "sandbox" else "host",
                "isolated": mode == "sandbox",
                "limits": {
                    "mode": mode,
                    "max_unsandboxed_actions": 0 if mode == "sandbox" else None,
                },
            },
            "capabilities": sorted(
                {
                    str(cap)
                    for action in public_actions
                    for cap in (action.get("capabilities") or [])
                    if cap
                }
            )[:100],
        },
        "actions": receipt_actions,
        "checks": checks,
        "deliverables": {
            "files": [
                {
                    "path": item["path"],
                    "change": item["change"],
                    "after_sha256": item["after_sha256"],
                }
                for item in kept_files
            ],
            "pr": None,
            "issues": [],
            "openspec": [
                {"change_id": entry.get("change_id"), "status": entry.get("status")}
                for entry in openspec_entries
            ],
        },
        "usage": usage,
        "disclosures": {
            "complete": flags["complete"],
            "flags": flags["flags"],
            "omissions": flags["omissions"],
            "unknown_cost": flags["unknown_cost"],
            "coverage_gaps": flags["coverage_gaps"],
            "partial_usage": flags["partial_usage"],
        },
        "limits_disclosed": limits,
        "redaction": {
            "mode": "minimized",
            "raw_content_included": False,
            "limits": "Hashes, counts, and redacted bounded summaries only; raw prompts, diffs, and tool outputs are excluded by default.",
        },
    }
    return receipt


def _repo_slug_from_workspace(workspace: Path) -> str:
    try:
        return _git_repo_slug(workspace)
    except Exception:
        return ""


__all__ = [
    "assemble_turn_receipt",
    "base_workspace_state",
    "is_verification_command",
    "normalize_cwd",
    "normalize_grant_scope_path",
    "normalize_proposal",
    "normalize_target",
    "normalize_targets",
    "terminal_looks_mutating",
]
