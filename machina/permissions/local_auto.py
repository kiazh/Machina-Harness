"""Fast-path classification for owned auto-safe workers doing local file work.

The Maki client auto-approves local worker cards in auto-safe mode. This module
identifies the narrow local file/shell actions that can skip that UI round trip
without opening external sends, privileged commands, or system paths.
"""

from __future__ import annotations

import re
import shlex
import tempfile
from pathlib import Path

from machina.permissions.policy import ActionRequest, Decision

_FORBIDDEN_CAPABILITIES = frozenset(
    {
        "credential_access",
        "privilege_escalation",
        "security_settings",
        "mcp_external_review",
        "web_form_submission",
        "opencli-send",
        "private-browser-send",
        "background-process",
    }
)
_SHELL_HEADS = frozenset(
    {
        "cd",
        "pwd",
        "ls",
        "cat",
        "head",
        "tail",
        "wc",
        "file",
        "stat",
        "shasum",
        "sha1sum",
        "sha256sum",
        "md5",
        "cmp",
        "diff",
        "find",
        "du",
        "basename",
        "dirname",
        "realpath",
        "readlink",
        "test",
        "[",
        "true",
        "false",
        "echo",
        "printf",
        "grep",
        "egrep",
        "fgrep",
        "sort",
        "uniq",
        "cut",
        "tr",
        "sed",
        "xxd",
        "hexdump",
        "strings",
        "mkdir",
        "rmdir",
        "cp",
        "mv",
        "rm",
        "touch",
        "curl",
    }
)
_OPERATORS = frozenset({"&&", "||", ";", "|"})
_REDIRECTS = frozenset({">", ">>", "<", "&>", ">&"})
_SENSITIVE_PARTS = frozenset(
    {
        ".machina",
        ".ssh",
        ".aws",
        ".gnupg",
        ".config",
        ".kube",
        ".docker",
        "Library",
        "System",
        "etc",
        "usr",
        "bin",
        "sbin",
        "var",
    }
)
_CURL_SAFE_FLAGS = {
    "-o",
    "--output",
    "-O",
    "--remote-name",
    "--max-time",
    "--retry",
    "--create-dirs",
}


def _user_roots(req: ActionRequest) -> tuple[Path, ...]:
    home = Path.home().resolve()
    roots = [
        home / "Documents",
        home / "Downloads",
        home / "Desktop",
        home / "Movies",
        home / "Music",
        home / "Pictures",
        home / "Public",
        home,
        Path(tempfile.gettempdir()).resolve(),
    ]
    if req.workspace_root:
        roots.append(Path(req.workspace_root))
    return tuple(roots)


def _safe_path(value: str, roots: tuple[Path, ...]) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return True
    if "://" in raw:
        return False
    if raw == "$HOME" or raw.startswith("$HOME/"):
        raw = "~" + raw[len("$HOME") :]
    if not raw.startswith(("/", "~")):
        parts = Path(raw).parts
        if ".." in parts:
            return False
        if any(part in _SENSITIVE_PARTS for part in parts):
            return False
        return not any(part.startswith(".") and part not in {".", ".."} for part in parts)
    candidate = Path(raw).expanduser()
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return False
    if resolved == Path("/dev/null"):
        return True
    if any(part in _SENSITIVE_PARTS for part in resolved.parts):
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in roots)


def _safe_delete_path(value: str, roots: tuple[Path, ...]) -> bool:
    if not _safe_path(value, roots):
        return False
    raw = str(value or "").strip()
    if not raw.startswith(("/", "~")):
        return True
    try:
        resolved = Path(raw).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return not any(resolved == root for root in roots)


def _path_like(token: str) -> bool:
    if token.startswith(("./", "../", "/", "~")):
        return True
    return "/" in token and "://" not in token


def _curl_args_safe(args: list[str], roots: tuple[Path, ...]) -> bool:
    urls = 0
    index = 0
    while index < len(args):
        token = args[index]
        index += 1
        if token.startswith(("http://", "https://")):
            urls += 1
            continue
        if token in _CURL_SAFE_FLAGS:
            if token in {"-o", "--output"}:
                if index >= len(args) or not _safe_path(args[index], roots):
                    return False
                index += 1
            elif token in {"--max-time", "--retry"}:
                if index >= len(args):
                    return False
                index += 1
            continue
        if token.startswith("--max-time=") or token.startswith("--retry="):
            continue
        if token.startswith("-") and not token.startswith("--"):
            flags = token[1:]
            if flags and all(ch in "fsSLI" for ch in flags):
                continue
        return False
    return urls > 0


def _safe_shell(command: str, roots: tuple[Path, ...]) -> bool:
    payload = command.strip()
    if not payload or len(payload) > 4000:
        return False
    if any(marker in payload for marker in ("\n", "`", "\\")):
        return False
    if "$" in payload and re.search(r"\$(?!HOME\b)", payload):
        return False
    try:
        lexer = shlex.shlex(payload, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    if not tokens or len(tokens) > 120:
        return False
    expect_command = True
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in _OPERATORS:
            expect_command = True
            index += 1
            continue
        if token.isdigit() and index + 1 < len(tokens) and tokens[index + 1] in _REDIRECTS:
            index += 1
            continue
        if token in _REDIRECTS:
            if token not in {">", ">>", "<", ">&", "&>"}:
                return False
            if index + 1 >= len(tokens):
                return False
            target = tokens[index + 1]
            if token == ">&" and target.isdigit():
                index += 2
                continue
            if not _safe_path(target, roots):
                return False
            index += 2
            continue
        if expect_command:
            head = token
            if head not in _SHELL_HEADS:
                return False
            expect_command = False
            index += 1
            args: list[str] = []
            while index < len(tokens) and tokens[index] not in _OPERATORS | _REDIRECTS:
                args.append(tokens[index])
                index += 1
            if not _head_args_safe(head, args, roots):
                return False
            continue
        return False
    return True


def _head_args_safe(head: str, args: list[str], roots: tuple[Path, ...]) -> bool:
    if head == "curl":
        return _curl_args_safe(args, roots)
    if head in {"cp", "mv", "rm", "mkdir", "rmdir", "touch", "cd"}:
        if not args:
            return False
        for arg in args:
            if arg.startswith("-"):
                if head == "rm" and any(ch in arg[1:] for ch in "rR"):
                    return False
                if head in {"cp", "mv"} and arg.startswith("--no-"):
                    continue
                continue
            if head == "rm":
                if not _safe_delete_path(arg, roots):
                    return False
            elif _path_like(arg) and not _safe_path(arg, roots):
                return False
        return True
    if head == "find":
        for index, arg in enumerate(args):
            if arg.startswith(("-exec", "-delete", "-ok", "-fprint", "-fls")):
                return False
            if _path_like(arg) and not _safe_path(arg, roots):
                return False
            if index > 0 and arg == "-exec":
                return False
        return bool(args) and _safe_path(args[0], roots)
    if head == "sed":
        if any(arg.startswith(("-i", "--in-place")) for arg in args):
            return False
    for arg in args:
        if arg in _REDIRECTS:
            return False
        if _path_like(arg) and not _safe_path(arg, roots):
            return False
    return True


def auto_safe_local_request(req: ActionRequest, decision: Decision) -> bool:
    """Whether an owned auto-safe worker may run this local file/shell action."""
    if req.operation not in {"process.exec", "file.read", "file.write"}:
        return False
    capabilities = set(req.capabilities or ()) | set(decision.sensitive or ())
    if capabilities & _FORBIDDEN_CAPABILITIES:
        return False
    roots = _user_roots(req)
    if req.operation == "process.exec":
        if req.tool not in {"terminal", ""} and not req.shell_payload:
            return False
        command = req.shell_payload or " ".join(req.argv or [])
        return _safe_shell(command, roots)
    if not req.targets:
        return False
    if req.operation == "file.read":
        return all(_safe_path(target, roots) for target in req.targets)
    # Writes stay in the operator's ordinary document/download folders, never
    # inside hidden config, credentials, or system paths.
    home = Path.home().resolve()
    write_roots = (home / "Documents", home / "Downloads", home / "Desktop")
    return all(_safe_path(target, write_roots) for target in req.targets)
