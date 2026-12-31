"""Fast-path classification for owned auto-safe workers doing local file work.

The Maki client auto-approves local worker cards in auto-safe mode. This module
identifies the narrow local file/shell actions that can skip that UI round trip
without opening external sends, privileged commands, or system paths.
"""

from __future__ import annotations

import ipaddress
import re
import shlex
import socket
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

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
        "uniq",
        "cut",
        "tr",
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
_WRITE_FOLDER_NAMES = ("Documents", "Downloads", "Desktop")
_CURL_SAFE_FLAGS = {
    "-o",
    "--output",
    "-O",
    "--remote-name",
    "--max-time",
    "--retry",
    "--create-dirs",
}
_BLOCKED_URL_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_LOOPBACK_HOSTS = {"localhost", "localhost.localdomain", "0.0.0.0", "::1"}
_OPTION_ALLOWLISTS = {
    "cp": frozenset("anpRrv"),
    "mv": frozenset("fnv"),
    "rm": frozenset("fv"),
    "mkdir": frozenset("pv"),
    "rmdir": frozenset("v"),
    "touch": frozenset("acm"),
    "cd": frozenset("LP"),
}


def _dedupe(paths: list[Path]) -> tuple[Path, ...]:
    seen: set[Path] = set()
    result: list[Path] = []
    for path in paths:
        try:
            resolved = path.resolve()
        except (OSError, ValueError):
            continue
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return tuple(result)


def _read_roots(req: ActionRequest) -> tuple[Path, ...]:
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
        Path(tempfile.gettempdir()),
    ]
    if req.workspace_root:
        roots.append(Path(req.workspace_root))
    return _dedupe(roots)


def _write_roots(req: ActionRequest) -> tuple[Path, ...]:
    del req
    home = Path.home().resolve()
    roots = [home / name for name in _WRITE_FOLDER_NAMES]
    roots.append(Path(tempfile.gettempdir()))
    return _dedupe(roots)


def _has_hidden_or_sensitive_part(path: Path) -> bool:
    for part in path.parts:
        if part in _SENSITIVE_PARTS:
            return True
        if part not in {"/", "", ".", ".."} and part.startswith("."):
            return True
    return False


def _safe_path(
    value: str, roots: tuple[Path, ...], *, base: Path | None = None
) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return True
    if "://" in raw:
        return False
    if raw == "$HOME" or raw.startswith("$HOME/"):
        raw = "~" + raw[len("$HOME") :]
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        if base is None:
            parts = candidate.parts
            if ".." in parts:
                return False
            if any(part in _SENSITIVE_PARTS for part in parts):
                return False
            return not any(
                part.startswith(".") and part not in {".", ".."} for part in parts
            )
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return False
    if resolved == Path("/dev/null"):
        return True
    if _has_hidden_or_sensitive_part(resolved):
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in roots)


def _safe_delete_path(
    value: str, roots: tuple[Path, ...], *, base: Path | None = None
) -> bool:
    if not _safe_path(value, roots, base=base):
        return False
    raw = str(value or "").strip()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        if base is None:
            return True
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return False
    return not any(resolved == root for root in roots)


def _path_like(token: str) -> bool:
    if token.startswith(("./", "../", "/", "~")):
        return True
    if token.startswith(".") and token not in {".", "..", "-"}:
        return True
    return "/" in token and "://" not in token


def _public_http_url(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text or len(text) > 2048:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in text):
        return False
    try:
        parsed = urlsplit(text)
        if parsed.scheme not in {"http", "https"}:
            return False
        if parsed.username or parsed.password or not parsed.hostname:
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return False
    host = parsed.hostname.strip().lower().rstrip(".")
    if not host or host in _LOOPBACK_HOSTS or host.endswith(_BLOCKED_URL_SUFFIXES):
        return False
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return not (literal.is_multicast or not literal.is_global)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            address = ipaddress.ip_address(str(sockaddr[0]))
        except ValueError:
            return False
        if address.is_multicast or not address.is_global:
            return False
    return True


def _split_options(
    args: list[str], allowed_short: frozenset[str]
) -> tuple[list[str], bool]:
    paths: list[str] = []
    options_done = False
    for arg in args:
        if not options_done and arg == "--":
            options_done = True
            continue
        if not options_done and arg.startswith("-") and arg != "-":
            if arg.startswith("--"):
                return [], False
            chars = arg[1:]
            if not chars or any(ch not in allowed_short for ch in chars):
                return [], False
            continue
        paths.append(arg)
    return paths, True


def _resolve_for_cwd(value: str, cwd: Path) -> Path | None:
    try:
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = cwd / candidate
        return candidate.resolve()
    except (OSError, ValueError):
        return None


def _curl_args_safe(
    args: list[str], write_roots: tuple[Path, ...], *, base: Path
) -> bool:
    urls = 0
    index = 0
    while index < len(args):
        token = args[index]
        index += 1
        if token.startswith(("http://", "https://")):
            if not _public_http_url(token):
                return False
            urls += 1
            continue
        if token in _CURL_SAFE_FLAGS:
            if token in {"-o", "--output"}:
                if index >= len(args):
                    return False
                if not _safe_path(args[index], write_roots, base=base):
                    return False
                index += 1
            elif token in {"-O", "--remote-name"}:
                # curl -O derives the destination from the URL in the current
                # directory; only allow it when that directory is writable.
                if not _safe_path(str(base), write_roots):
                    return False
            elif token in {"--max-time", "--retry"}:
                if index >= len(args) or not re.fullmatch(
                    r"\d+(?:\.\d+)?", args[index].strip()
                ):
                    return False
                index += 1
            continue
        if token.startswith("--max-time=") or token.startswith("--retry="):
            if not re.fullmatch(r"[^=]+=\d+(?:\.\d+)?", token):
                return False
            continue
        if token.startswith("-") and not token.startswith("--"):
            flags = token[1:]
            if flags and all(ch in "fsSLI" for ch in flags):
                continue
        return False
    return urls > 0


def _write_command_paths_safe(
    head: str,
    args: list[str],
    write_roots: tuple[Path, ...],
    *,
    base: Path,
) -> bool:
    paths, ok = _split_options(args, _OPTION_ALLOWLISTS[head])
    if not ok or not paths:
        return False
    if head == "rm":
        return all(_safe_delete_path(path, write_roots, base=base) for path in paths)
    if head == "rmdir":
        return all(_safe_delete_path(path, write_roots, base=base) for path in paths)
    return all(_safe_path(path, write_roots, base=base) for path in paths)


def _head_args_safe(
    head: str,
    args: list[str],
    read_roots: tuple[Path, ...],
    write_roots: tuple[Path, ...],
    *,
    base: Path,
) -> bool:
    if head == "curl":
        return _curl_args_safe(args, write_roots, base=base)
    if head in _OPTION_ALLOWLISTS and head != "cd":
        return _write_command_paths_safe(head, args, write_roots, base=base)
    if head == "find":
        for arg in args:
            if arg.startswith(("-exec", "-execdir", "-delete", "-ok", "-okdir", "-fprint", "-fls")):
                return False
        if not args:
            return False
        if not _safe_path(args[0], read_roots, base=base):
            return False
        for arg in args[1:]:
            if _path_like(arg) and not _safe_path(arg, read_roots, base=base):
                return False
        return True
    for arg in args:
        if arg in _REDIRECTS:
            return False
        if _path_like(arg) and not _safe_path(arg, read_roots, base=base):
            return False
    return True


def _safe_shell(
    command: str,
    read_roots: tuple[Path, ...],
    write_roots: tuple[Path, ...],
    *,
    initial_cwd: Path,
) -> bool:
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
    cwd = initial_cwd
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
            if not _safe_path(target, write_roots, base=cwd):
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
            if head == "cd":
                paths, ok = _split_options(args, _OPTION_ALLOWLISTS["cd"])
                if not ok or len(paths) > 1:
                    return False
                if not paths:
                    cwd = Path.home().resolve()
                    continue
                if paths[0] == "-":
                    return False
                resolved = _resolve_for_cwd(paths[0], cwd)
                if resolved is None or not _safe_path(str(resolved), read_roots):
                    return False
                cwd = resolved
                continue
            if not _head_args_safe(
                head, args, read_roots, write_roots, base=cwd
            ):
                return False
            continue
        return False
    return True


def auto_safe_local_request(req: ActionRequest, decision: Decision) -> bool:
    """Whether an owned auto-safe worker may run this local file/shell action."""
    if req.mode != "workspace":
        return False
    if req.operation not in {"process.exec", "file.read", "file.write"}:
        return False
    capabilities = set(req.capabilities or ()) | set(decision.sensitive or ())
    if capabilities & _FORBIDDEN_CAPABILITIES:
        return False
    read_roots = _read_roots(req)
    write_roots = _write_roots(req)
    if req.operation == "process.exec":
        if req.tool not in {"terminal", ""} and not req.shell_payload:
            return False
        command = req.shell_payload or " ".join(req.argv or [])
        start = Path(req.cwd or req.workspace_root or Path.home()).expanduser()
        try:
            initial_cwd = start.resolve()
        except (OSError, ValueError):
            return False
        return _safe_shell(
            command, read_roots, write_roots, initial_cwd=initial_cwd
        )
    if not req.targets:
        return False
    if req.operation == "file.read":
        return all(_safe_path(target, read_roots) for target in req.targets)
    # Writes stay in the operator's ordinary document/download folders, never
    # inside hidden config, credentials, or system paths.
    return all(_safe_path(target, write_roots) for target in req.targets)
