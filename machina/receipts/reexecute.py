"""Independent re-execution of declared checks in a clean temporary copy.

``--reexecute`` never touches the verified workspace: the repository working
tree is copied to a fresh temporary directory (regular files only, bounded
sizes, symlinks skipped and disclosed), checks execute there with a minimal
environment, and network isolation is applied via ``unshare -rn`` (Linux) or
``sandbox-exec`` (macOS) when a probe succeeds. When no OS isolation primitive
is available the result records ``network_isolated=false`` honestly and the
disclosure states the limit.
"""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from machina.receipts.canonical import redact_text, safe_relative_path, sha256_bytes

MAX_COPY_FILE_BYTES = 64 * 1024 * 1024
MAX_COPY_TOTAL_BYTES = 512 * 1024 * 1024
MAX_COPY_FILES = 50_000
MAX_CHECK_OUTPUT_BYTES = 64 * 1024
DEFAULT_CHECK_TIMEOUT_S = 120
MAX_CHECK_TIMEOUT_S = 300
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".ssh",
        ".aws",
        ".gnupg",
        ".kube",
        ".docker",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".machina",
        ".tox",
        ".next",
        "dist",
        "build",
    }
)
_COMPOUND_SHELL = set(";|&<>`$()\r\n")
_SHELL_INTERPRETERS = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "csh",
        "tcsh",
        "ash",
        "busybox",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "wsl",
        "wsl.exe",
        "env",
        "xargs",
    }
)


@dataclass
class _CopyState:
    root: Path
    skipped_symlinks: list[str] = field(default_factory=list)
    skipped_large: list[str] = field(default_factory=list)
    skipped_unsupported: list[str] = field(default_factory=list)
    skipped_sensitive: list[str] = field(default_factory=list)
    truncated: bool = False
    files: int = 0
    total_bytes: int = 0


def copy_workspace_clean(source: Path, destination: Path) -> _CopyState:
    """Copy regular files under *source* into *destination* without symlinks."""
    state = _CopyState(root=destination)
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    source_resolved = source.resolve()
    for dirpath, dirnames, filenames in os.walk(source_resolved, followlinks=False):
        current = Path(dirpath)
        rel_dir = current.relative_to(source_resolved)
        kept: list[str] = []
        for name in sorted(dirnames):
            candidate = current / name
            if candidate.is_symlink():
                state.skipped_symlinks.append((rel_dir / name).as_posix())
                continue
            if name in _SKIP_DIRS:
                continue
            kept.append(name)
        dirnames[:] = kept
        if rel_dir.parts and any(part in _SKIP_DIRS for part in rel_dir.parts):
            continue
        target_dir = destination / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in sorted(filenames):
            candidate = current / name
            rel = (rel_dir / name).as_posix()
            lowered_name = name.casefold()
            if (
                lowered_name == ".env"
                or lowered_name.startswith(".env.")
                or lowered_name in {".netrc", ".npmrc", ".pypirc", ".git-credentials"}
            ):
                # Never copy repository secrets into the untrusted check sandbox.
                state.skipped_sensitive.append(rel)
                continue
            try:
                info = candidate.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                state.skipped_symlinks.append(rel)
                continue
            if not stat.S_ISREG(info.st_mode):
                state.skipped_unsupported.append(rel)
                continue
            if info.st_size > MAX_COPY_FILE_BYTES:
                state.skipped_large.append(rel)
                continue
            if (
                state.files >= MAX_COPY_FILES
                or state.total_bytes + info.st_size > MAX_COPY_TOTAL_BYTES
            ):
                state.truncated = True
                return state
            target = target_dir / name
            try:
                shutil.copyfile(candidate, target, follow_symlinks=False)
                os.chmod(target, 0o600)
            except OSError:
                state.skipped_unsupported.append(rel)
                continue
            state.files += 1
            state.total_bytes += info.st_size
    return state


def _network_isolation_prefix() -> tuple[list[str], bool, str]:
    """Return (argv prefix, isolated?, primitive) using an availability probe."""
    if os.name != "nt":
        unshare = shutil.which("unshare")
        if unshare:
            try:
                probe = subprocess.run(
                    [unshare, "-rn", "/bin/true"],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
                if probe.returncode == 0:
                    return [unshare, "-rn"], True, "linux-unshare-netns"
            except (OSError, subprocess.TimeoutExpired):
                pass
        sandbox_exec = shutil.which("sandbox-exec") if os.uname().sysname == "Darwin" else None
        if sandbox_exec:
            try:
                probe = subprocess.run(
                    [
                        sandbox_exec,
                        "-p",
                        "(version 1)(allow default)(deny network*)",
                        "/usr/bin/true",
                    ],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
                if probe.returncode == 0:
                    return (
                        [sandbox_exec, "-p", "(version 1)(allow default)(deny network*)"],
                        True,
                        "macos-sandbox-exec-network-deny",
                    )
            except (OSError, subprocess.TimeoutExpired):
                pass
    return [], False, "environment-only"


def _sanitized_env(home: Path, tmp: Path) -> dict[str, str]:
    path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    env = {
        "PATH": path,
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "TMP": str(tmp),
        "TEMP": str(tmp),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "MACHINA_RECEIPT_OFFLINE": "1",
        "PIP_NO_INDEX": "1",
        "NPM_CONFIG_OFFLINE": "true",
        "GIT_TERMINAL_PROMPT": "0",
        "NO_PROXY": "*",
        "HTTP_PROXY": "",
        "HTTPS_PROXY": "",
        "ALL_PROXY": "",
    }
    return env


def _run_bounded(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_s: float,
    max_output_bytes: int,
) -> tuple[int | None, bytes, bool, bool]:
    """Run argv (never a shell) with bounded output; returns (rc, output, timed_out, truncated)."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            shell=False,
            start_new_session=(os.name != "nt"),
        )
        timed_out = False
        try:
            returncode = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = None
            try:
                if os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except (OSError, ProcessLookupError):
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        out.seek(0)
        data = out.read(max_output_bytes + 1)
    truncated = len(data) > max_output_bytes
    return returncode, data[:max_output_bytes], timed_out, truncated


def _check_argv(check: dict[str, Any]) -> tuple[list[str] | None, str]:
    raw_argv = check.get("argv")
    if (
        isinstance(raw_argv, list)
        and raw_argv
        and all(isinstance(item, str) and item for item in raw_argv)
    ):
        argv = list(raw_argv)
    else:
        command = str(check.get("command") or "")
        if any(ch in _COMPOUND_SHELL for ch in command):
            return None, "compound shell command has no explicit argv; refusing shell re-execution"
        try:
            argv = shlex.split(command)
        except ValueError:
            return None, "check command is not parseable argv"
    if not argv or len(argv) > 256 or any(len(item) > 4096 for item in argv):
        return None, "check argv is empty or exceeds bounds"
    executable = os.path.basename(argv[0].strip()).lower()
    if executable in _SHELL_INTERPRETERS:
        return None, "shell interpreters are refused for re-executed checks"
    return argv, ""


def _select_checks(receipt: dict[str, Any], only_ids: set[str] | None) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for index, check in enumerate(receipt.get("checks") or []):
        if not isinstance(check, dict):
            continue
        check_id = str(check.get("id") or f"check_{index}")
        if only_ids is not None and check_id not in only_ids:
            continue
        if check.get("declared") is not True:
            continue
        tamper = check.get("tamper") if isinstance(check.get("tamper"), dict) else {}
        if tamper.get("skipped") is True:
            continue
        selected.append(check)
    return selected


def reexecute_checks(
    receipt: dict[str, Any],
    repo: str | Path,
    *,
    timeout_s: int = DEFAULT_CHECK_TIMEOUT_S,
    only_check_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Run declared checks on a clean temp copy of *repo*; never touches *repo*."""
    source = Path(repo).expanduser().resolve()
    if not source.is_dir():
        return {
            "executed": [],
            "network_isolated": False,
            "isolation": "unavailable",
            "error": "repo directory not found",
            "copy": {},
        }
    checks = _select_checks(receipt, set(only_check_ids) if only_check_ids else None)
    bounded_timeout = max(1, min(int(timeout_s or DEFAULT_CHECK_TIMEOUT_S), MAX_CHECK_TIMEOUT_S))
    prefix, isolated, primitive = _network_isolation_prefix()
    executed: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="machina-receipt-reexec-") as tmp:
        temp_root = Path(tmp)
        work = temp_root / "workspace"
        home = temp_root / "home"
        scratch = temp_root / "tmp"
        home.mkdir(mode=0o700, exist_ok=True)
        scratch.mkdir(mode=0o700, exist_ok=True)
        copy_state = copy_workspace_clean(source, work)
        env = _sanitized_env(home, scratch)
        for index, check in enumerate(checks):
            check_id = str(check.get("id") or f"check_{index}")
            argv, problem = _check_argv(check)
            if argv is None:
                executed.append(
                    {
                        "check_id": check_id,
                        "command": str(check.get("command") or ""),
                        "status": "skip",
                        "skipped_reason": problem,
                        "matched_recorded": False,
                        "network_isolated": isolated,
                    }
                )
                continue
            raw_cwd = str(check.get("cwd") or ".").strip() or "."
            if raw_cwd in (".", "./"):
                cwd_rel = "."
            else:
                cwd_rel = safe_relative_path(raw_cwd)
            if cwd_rel is None:
                executed.append(
                    {
                        "check_id": check_id,
                        "command": str(check.get("command") or ""),
                        "argv": argv,
                        "status": "fail",
                        "error": "cwd is not a safe workspace-relative path",
                        "matched_recorded": False,
                        "network_isolated": isolated,
                    }
                )
                continue
            cwd = work if cwd_rel == "." else work / cwd_rel
            if not cwd.is_dir():
                executed.append(
                    {
                        "check_id": check_id,
                        "command": str(check.get("command") or ""),
                        "argv": argv,
                        "cwd": cwd_rel,
                        "status": "fail",
                        "error": "check cwd does not exist in clean copy",
                        "matched_recorded": False,
                        "network_isolated": isolated,
                    }
                )
                continue
            full_argv = [*prefix, *argv]
            started = time.monotonic()
            try:
                returncode, output, timed_out, truncated = _run_bounded(
                    full_argv,
                    cwd=cwd,
                    env=env,
                    timeout_s=bounded_timeout,
                    max_output_bytes=MAX_CHECK_OUTPUT_BYTES,
                )
            except OSError as error:
                executed.append(
                    {
                        "check_id": check_id,
                        "command": str(check.get("command") or ""),
                        "argv": argv,
                        "cwd": cwd_rel,
                        "status": "fail",
                        "error": f"check could not start: {type(error).__name__}",
                        "matched_recorded": False,
                        "network_isolated": isolated,
                    }
                )
                continue
            duration_ms = int((time.monotonic() - started) * 1000)
            balance = "pass" if returncode == 0 and not timed_out else "fail"
            recorded_exit = check.get("exit_code")
            recorded_result = str(check.get("result") or "unknown")
            matched = (
                not timed_out
                and type(recorded_exit) is int
                and type(returncode) is int
                and returncode == recorded_exit
                and balance == recorded_result
            )
            executed.append(
                {
                    "check_id": check_id,
                    "command": str(check.get("command") or ""),
                    "argv": argv,
                    "cwd": cwd_rel,
                    "status": balance,
                    "result": balance,
                    "exit_code": returncode,
                    "duration_ms": duration_ms,
                    "timed_out": timed_out,
                    "output_truncated": truncated,
                    "output_sha256": sha256_bytes(output),
                    "output_excerpt": redact_text(output.decode("utf-8", "replace"), limit=400),
                    "recorded_exit_code": recorded_exit,
                    "recorded_result": recorded_result,
                    "matched_recorded": matched,
                    "network_isolated": isolated,
                    "isolation": primitive,
                    "started_by": "verifier",
                }
            )
    return {
        "executed": executed,
        "network_isolated": isolated,
        "isolation": primitive,
        "copy": {
            "files": copy_state.files,
            "total_bytes": copy_state.total_bytes,
            "skipped_symlinks": copy_state.skipped_symlinks[:100],
            "skipped_large": copy_state.skipped_large[:100],
            "skipped_unsupported": copy_state.skipped_unsupported[:100],
            "skipped_sensitive": copy_state.skipped_sensitive[:100],
            "truncated": copy_state.truncated,
        },
        "error": "",
    }


__all__ = [
    "DEFAULT_CHECK_TIMEOUT_S",
    "MAX_CHECK_OUTPUT_BYTES",
    "MAX_CHECK_TIMEOUT_S",
    "copy_workspace_clean",
    "reexecute_checks",
]
