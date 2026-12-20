"""Policy loading and base-branch policy semantics for Work Receipts.

A PR gate must evaluate receipts against the policy that exists on the *base*
branch, never a policy file a PR can edit. :func:`load_policy_from_git` reads
one path from a base ref with fixed ``git`` argv (no shell, no repository
hooks/filters) and binds the result with its commit and SHA-256.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from machina.receipts.canonical import (
    canonical_json,
    safe_relative_path,
    sha256_bytes,
    sha256_text,
)
from machina.receipts.schema import DEFAULT_POLICY, normalize_policy, validate_policy_object

Runner = Callable[[list[str], str], str]

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@{}^~:+-]{0,199}$")
_PATH_RE = re.compile(r"^[A-Za-z0-9._/@{}^~:+-]{1,512}$")
_POLICY_KEYS_OPTIONAL = frozenset(DEFAULT_POLICY)


class PolicyError(ValueError):
    """Policy file or base-branch policy could not be loaded."""


def _run(argv: list[str], cwd: str) -> str:
    env = {
        "PATH": str(Path("/usr/bin")),  # populated below with real PATH
    }
    import os

    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
    }
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise PolicyError(detail[:400] or f"{argv[0]} failed")
    return result.stdout


def parse_policy_text(text: str) -> tuple[dict[str, Any], str]:
    """Parse JSON or YAML policy text; return (validated policy, format)."""
    stripped = text.strip()
    if not stripped:
        raise PolicyError("policy file is empty")
    loaded: Any
    fmt = "json"
    try:
        loaded = json.loads(stripped)
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore

            loaded = yaml.safe_load(stripped)
            fmt = "yaml"
        except Exception as error:
            raise PolicyError(
                f"policy is neither valid JSON nor YAML: {type(error).__name__}"
            ) from error
    if not isinstance(loaded, dict):
        raise PolicyError("policy document must be a mapping")
    try:
        return validate_policy_object(loaded), fmt
    except ValueError as error:
        raise PolicyError(str(error)) from error


def load_policy_file(path: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load one local policy file and return (policy, source metadata)."""
    target = Path(path).expanduser()
    if not target.is_file():
        raise PolicyError(f"policy file not found: {target}")
    raw = target.read_bytes()
    if len(raw) > 256_000:
        raise PolicyError("policy file exceeds 256 KB bound")
    text = raw.decode("utf-8", errors="strict")
    policy, fmt = parse_policy_text(text)
    source = {
        "kind": "file",
        "path": str(target),
        "format": fmt,
        "sha256": sha256_bytes(raw),
        "policy_hash": sha256_text(canonical_json(policy)),
    }
    return policy, source


def load_policy_from_git(
    repo: str | Path,
    base_ref: str,
    policy_path: str,
    *,
    runner: Runner | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read *policy_path* from *base_ref* using fixed git argv (no shell)."""
    if not isinstance(base_ref, str) or not _REF_RE.fullmatch(base_ref) or base_ref.startswith("-"):
        raise PolicyError("base ref is not a safe git ref name")
    relative = safe_relative_path(policy_path)
    if relative is None or not _PATH_RE.fullmatch(relative):
        raise PolicyError("policy path must be a safe repository-relative path")
    root = str(Path(repo).resolve())
    run = runner or _run
    # Resolve the base commit explicitly; refs are never passed through shell.
    try:
        commit_raw = run(
            ["git", "-C", root, "rev-parse", "--verify", f"{base_ref}^{{commit}}"], root
        )
        commit = commit_raw.strip().splitlines()[0].strip() if commit_raw.strip() else ""
        if not re.fullmatch(r"[0-9a-f]{40,159}", commit):
            raise PolicyError("base ref did not resolve to a commit")
        text = run(["git", "-C", root, "show", f"{commit}:{relative}"], root)
        policy, fmt = parse_policy_text(text)
    except PolicyError:
        raise
    except Exception as error:
        detail = str(error)[:300] or type(error).__name__
        raise PolicyError(f"could not read policy from base ref {base_ref!r}: {detail}") from error
    policy_hash = sha256_text(canonical_json(policy))
    source = {
        "kind": "git",
        "repo": root,
        "ref": base_ref,
        "commit": commit,
        "path": relative,
        "format": fmt,
        "sha256": sha256_bytes(text.encode("utf-8")),
        "policy_hash": policy_hash,
    }
    return policy, source


def default_policy() -> tuple[dict[str, Any], dict[str, Any]]:
    policy = normalize_policy(None)
    return policy, {
        "kind": "default",
        "policy_hash": sha256_text(canonical_json(policy)),
    }


def resolve_policy(
    *,
    policy_path: str | Path | None = None,
    repo: str | Path | None = None,
    policy_ref: str | None = None,
    repo_policy_path: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve the verification policy.

    Precedence:
    - ``policy_ref`` + ``repo_policy_path`` reads the policy from that git ref
      (the base-branch semantics used by the PR gate).
    - ``policy_path`` loads a local file.
    - otherwise the conservative default policy is returned (source=default).
    """
    if policy_ref:
        if not repo_policy_path:
            raise PolicyError("--policy-ref requires a policy path from the base ref")
        if repo is None:
            raise PolicyError("--policy-ref requires --repo")
        return load_policy_from_git(repo, policy_ref, repo_policy_path)
    if policy_path:
        return load_policy_file(policy_path)
    return default_policy()


# ─── matching helpers shared with the verifier ──────────────────────────────


def _normalize_command(text: Any) -> str:
    return " ".join(str(text or "").split())


def check_matches(declaration: Any, check: dict[str, Any]) -> bool:
    """True when *check* satisfies a required-check declaration.

    A declaration is a command string (exact, prefix + arguments, or fnmatch
    glob) or ``{"command": ..., "declared_only": true}``.
    """
    declared_only = False
    if isinstance(declaration, dict):
        pattern = declaration.get("command", "")
        declared_only = bool(declaration.get("declared_only"))
    else:
        pattern = declaration
    if declared_only and check.get("declared") is not True:
        return False
    pattern_norm = _normalize_command(pattern)
    command_norm = _normalize_command(check.get("command"))
    if not pattern_norm or not command_norm:
        return False
    if any(ch in pattern_norm for ch in "*?["):
        return fnmatch.fnmatchcase(command_norm, pattern_norm)
    return command_norm == pattern_norm or command_norm.startswith(pattern_norm + " ")


_READ_ONLY_OPERATIONS = frozenset(
    {
        "file.read",
        "context.read",
        "memory.search",
        "session.recall",
        "rag.search",
        "tool.mcp_list",
        "tool.mcp_describe",
        "tool.read_file",
        "tool.list_files",
        "tool.search_files",
        "network.search",
        "network.fetch",
    }
)
_READ_ONLY_CAPABILITIES = frozenset({"read-only", "context.read", "fs.read"})
_EXECUTION_OPERATIONS = frozenset({"process.exec", "network.fetch", "file.write", "registry.write"})
_EXECUTION_TOOLS = frozenset(
    {
        "terminal",
        "compute",
        "write_file",
        "edit_file",
        "repo_stage",
        "repo_activate",
        "opencli",
        "browser_verify",
        "web_verify",
        "web_form_submit",
        "mcp_call",
        "mcp_connect",
        "mcp_disconnect",
        "apple_mail_send",
        "resident_desktop_press",
        "resident_desktop_run",
        "computer",
    }
)


def action_unsandboxed(action: dict[str, Any]) -> bool:
    """Count only host-side consequential actions as unsandboxed.

    Read-only host reads are not counted. Missing backend information is
    treated as host (fail closed for a max-unsandboxed policy).
    """
    backend = str(action.get("backend") or "host")
    if backend == "sandbox":
        return False
    mode = str(action.get("mode") or "")
    if mode == "sandbox":
        return False
    operation = str(action.get("operation") or "")
    capabilities = {str(item) for item in (action.get("capabilities") or [])}
    tool = str(action.get("tool") or "")
    if capabilities and capabilities <= _READ_ONLY_CAPABILITIES:
        return False
    if operation in _READ_ONLY_OPERATIONS and operation not in ("network.fetch", "network.search"):
        return False
    if operation in _EXECUTION_OPERATIONS or tool in _EXECUTION_TOOLS:
        return True
    return bool(capabilities - _READ_ONLY_CAPABILITIES)


def action_consequential(action: dict[str, Any]) -> bool:
    """Consequential actions need an approval when policy requires one."""
    operation = str(action.get("operation") or "")
    capabilities = {str(item) for item in (action.get("capabilities") or [])}
    if capabilities & {"mutating-tool", "destructive_system", "credential_access", "send", "exec"}:
        return True
    if any(cap.startswith(("fx:exec", "fx:net", "fx:fs.write")) for cap in capabilities):
        return True
    if operation.startswith(("tool.apple_mail_send", "network.", "process.", "file.write")):
        return True
    return False


def model_allowed(route: dict[str, Any], patterns: list[str]) -> bool:
    """Match provider/model route strings against policy patterns.

    Patterns may be ``provider``, ``provider/model``, ``model``, ``role:planner``
    or fnmatch globs. Empty pattern list allows any non-empty model identity.
    """
    if not patterns:
        return True
    provider = str(route.get("provider") or "")
    model = str(route.get("resolved_model") or route.get("requested_model") or "")
    requested = str(route.get("requested_model") or "")
    role = str(route.get("role") or route.get("purpose") or "")
    candidates = {
        provider,
        model,
        requested,
        f"{provider}/{model}",
        f"{provider}/{requested}",
        f"role:{role}" if role else "",
    }
    candidates.discard("")
    for pattern in patterns:
        if any(fnmatch.fnmatchcase(candidate, pattern) for candidate in candidates):
            return True
    return False


__all__ = [
    "PolicyError",
    "action_consequential",
    "action_unsandboxed",
    "check_matches",
    "default_policy",
    "load_policy_file",
    "load_policy_from_git",
    "model_allowed",
    "parse_policy_text",
    "resolve_policy",
]
