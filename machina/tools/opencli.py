"""Controlled access to OpenCLI (the user's logged-in Chrome).

The integration is deliberately narrow: Machina shells out to the official
``opencli`` executable with an argv list (never a shell), only for a bounded
allowlist derived from OpenCLI's published ``cli-manifest.json``. Browser page
commands require an explicit, reusable session name and only the read/control
primitives below are exposed -- no ``eval``, ``network``, tab, upload,
download, screenshot, or arbitrary adapter flags.

OpenCLI is Apache-2.0 (https://github.com/jackwener/opencli). No OpenCLI code
is vendored here; the boundary is the executable plus its JSON contract.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from machina.core.child_process import sanitized_env
from machina.core.exceptions import ToolError
from machina.tools.base import registry

# Exact setup copy is reused by the tool, ``machina doctor`` and the docs.
OPENCLI_SETUP = (
    "OpenCLI is optional: Machina's private browser already handles the public web. "
    "To use the operator's signed-in Chrome, install OpenCLI with "
    "`npm install -g @jackwener/opencli`, add the Browser Bridge extension "
    "(https://chromewebstore.google.com/detail/opencli/ildkmabpimmkaediidaifkhjpohdnifk), "
    "then run `opencli doctor`. Set MACHINA_OPENCLI_BIN if the binary is not on PATH."
)

_DEFAULT_TIMEOUT = 90
_MAX_TIMEOUT = 180
_MAX_ARGS = 8
_MAX_ARG_CHARS = 4000
_MAX_STDOUT_BYTES = 192_000
_MAX_STDERR_BYTES = 64_000
_MAX_URL_CHARS = 2048
_DNS_TIMEOUT_SECONDS = 2.0
_DNS_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="opencli-dns")
# Cloud metadata addresses that are not covered by a generic private check on
# every platform (168.63.129.16 is Azure's wire-server endpoint).
_METADATA_IPS = frozenset({"169.254.169.254", "100.100.100.200", "fd00:ec2::254", "168.63.129.16"})
# Seam for deterministic tests; production uses the system resolver.
_getaddrinfo = socket.getaddrinfo

_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SITE_NAME = re.compile(r"[a-z0-9-]{1,40}")


class _OutputTooLarge(Exception):
    def __init__(self, limit: int):
        super().__init__(f"OpenCLI output exceeded {limit} bytes")
        self.limit = limit


# ---------------------------------------------------------------------------
# Allowlist: sites/operations taken from OpenCLI's cli-manifest.json.
# ``read`` = inspected data; ``control`` = reversible page/account mutation;
# ``send`` = an external message/submission that cannot be recalled.
# ---------------------------------------------------------------------------

_BROWSER_COMMANDS: dict[str, tuple[str, int, int]] = {
    # command: (risk, min positional args, max positional args)
    "open": ("read", 1, 1),
    "state": ("read", 0, 0),
    "click": ("send", 1, 1),
    "prompt": ("control", 0, 1),
    "type": ("control", 2, 2),
    "fill": ("control", 2, 2),
    "get": ("read", 1, 2),
    "find": ("read", 1, 1),
    "extract": ("read", 0, 1),
    # `wait download` writes a file and `close` controls the user's tab;
    # neither is a passive read even though most wait variants are.
    "wait": ("control", 1, 2),
    "scroll": ("read", 1, 1),
    "back": ("read", 0, 0),
    "close": ("control", 0, 0),
}

_GET_FIELDS = frozenset({"text", "value", "attributes", "html", "title", "url"})
# `download` is deliberately absent: it writes a local file and has no safe
# bounded destination path in this tool. It must not hide behind `read`.
_WAIT_KINDS = frozenset({"selector", "text", "time", "xhr"})

# Restricted to the requested social/web surfaces. Access values are the
# manifest's ``access`` field; only these names are accepted by plan_opencli.
_SITE_ACCESS: dict[str, dict[str, str]] = {
    "github": {
        "login": "write",
        "whoami": "read",
    },
    "linkedin": {
        "company": "read",
        "connect": "write",
        "connections": "read",
        "inbox": "read",
        "job-detail": "read",
        "jobs-preferences": "read",
        "login": "write",
        "people-search": "read",
        "post-analytics": "read",
        "posts": "read",
        "profile-analytics": "read",
        "profile-experience": "read",
        "profile-projects": "read",
        "profile-read": "read",
        "safe-send": "write",
        "salesnav-inbox": "read",
        "salesnav-message": "write",
        "salesnav-search": "read",
        "salesnav-thread": "read",
        "search": "read",
        "sent-invitations": "read",
        "services-read": "read",
        "thread-snapshot": "read",
        "timeline": "read",
        "whoami": "read",
    },
    "twitter": {
        "accept": "write",
        "article": "read",
        "block": "write",
        "bookmark": "write",
        "bookmark-folder": "read",
        "bookmark-folders": "read",
        "bookmarks": "read",
        "collection": "read",
        "delete": "write",
        "device-follow": "read",
        "follow": "write",
        "follow-batch": "write",
        "followers": "read",
        "following": "read",
        "hide-reply": "write",
        "like": "write",
        "likes": "read",
        "list-add": "write",
        "list-add-batch": "write",
        "list-create": "write",
        "list-delete": "write",
        "list-members": "read",
        "list-remove": "write",
        "list-remove-batch": "write",
        "list-tweets": "read",
        "lists": "read",
        "login": "write",
        "mute-word": "write",
        "notifications": "read",
        "post": "write",
        "profile": "read",
        "quote": "write",
        "reply": "write",
        "reply-dm": "write",
        "retweet": "write",
        "search": "read",
        "thread": "read",
        "timeline": "read",
        "trending": "read",
        "tweets": "read",
        "unblock": "write",
        "unbookmark": "write",
        "unfollow": "write",
        "unlike": "write",
        "unretweet": "write",
        "whoami": "read",
    },
    "reddit": {
        "comment": "write",
        "frontpage": "read",
        "home": "read",
        "hot": "read",
        "login": "write",
        "popular": "read",
        "read": "read",
        "reply": "write",
        "save": "write",
        "saved": "read",
        "search": "read",
        "subreddit": "read",
        "subreddit-info": "read",
        "subscribe": "write",
        "subscribed": "read",
        "upvote": "write",
        "upvoted": "read",
        "user": "read",
        "user-comments": "read",
        "user-posts": "read",
        "whoami": "read",
    },
    "hackernews": {
        "ask": "read",
        "best": "read",
        "jobs": "read",
        "new": "read",
        "read": "read",
        "search": "read",
        "show": "read",
        "top": "read",
        "user": "read",
    },
    "amazon": {
        "bestsellers": "read",
        "discussion": "read",
        "login": "write",
        "movers-shakers": "read",
        "new-releases": "read",
        "offer": "read",
        "product": "read",
        "search": "read",
        "whoami": "read",
    },
    "upwork": {
        "detail": "read",
        "feed": "read",
        "login": "write",
        "search": "read",
        "whoami": "read",
    },
}

# Commands whose external effect is a message, post, comment, invitation or
# deletion. These always require a final human decision, even in full mode.
_SEND_COMMANDS = frozenset(
    {
        ("linkedin", "connect"),
        ("linkedin", "safe-send"),
        ("linkedin", "salesnav-message"),
        ("twitter", "post"),
        ("twitter", "reply"),
        ("twitter", "reply-dm"),
        ("twitter", "quote"),
        ("twitter", "retweet"),
        ("twitter", "delete"),
        ("reddit", "comment"),
        ("reddit", "reply"),
    }
)

_SITE_ORIGINS = {
    "github": "https://github.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "reddit": "https://www.reddit.com",
    "hackernews": "https://news.ycombinator.com",
    "amazon": "https://www.amazon.com",
    "upwork": "https://www.upwork.com",
}

SITE_COMMANDS: dict[str, dict[str, str]] = {
    site: {
        name: (
            "send" if (site, name) in _SEND_COMMANDS else "read" if access == "read" else "control"
        )
        for name, access in commands.items()
    }
    for site, commands in _SITE_ACCESS.items()
}


@dataclass(frozen=True)
class Plan:
    site: str
    command: str
    args: tuple[str, ...]
    session: str
    argv: tuple[str, ...]
    risk: str
    timeout: int
    network: tuple[str, ...]
    resolved_ips: tuple[str, ...] = ()

    @property
    def description(self) -> str:
        mode = "read-only" if self.risk == "read" else self.risk
        return f"OpenCLI {self.site} {self.command} ({mode})"

    def approval_content(self) -> str:
        return json.dumps(
            {
                "description": self.description,
                "site": self.site,
                "command": self.command,
                "args": list(self.args),
                "session": self.session or None,
                "timeout": self.timeout,
                "resolved_ips": list(self.resolved_ips),
            },
            sort_keys=True,
            ensure_ascii=False,
        )


def _binary() -> str | None:
    """Resolve the executable without ever invoking a shell."""
    override = os.environ.get("MACHINA_OPENCLI_BIN", "").strip()
    if override:
        path = Path(override).expanduser()
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    return shutil.which("opencli")


def _child_env() -> dict[str, str]:
    env = sanitized_env()
    # OpenCLI reads profile/window/CDP settings from the environment; those
    # names are configuration, not secrets. Everything else stays stripped.
    env.update({k: v for k, v in os.environ.items() if k.startswith("OPENCLI_")})
    env.setdefault("NO_COLOR", "1")
    return env


def _validate_session(session: str) -> str:
    value = str(session or "").strip()
    if not value:
        raise ToolError("OpenCLI browser commands require an explicit `session` name")
    if not _SESSION.fullmatch(value):
        raise ToolError(
            "OpenCLI session names must be 1-64 characters: letters, digits, dot, dash or underscore"
        )
    return value


def _validate_args(args: list[str] | None) -> tuple[str, ...]:
    if args is None:
        return ()
    if not isinstance(args, list):
        raise ToolError("OpenCLI `args` must be a list of positional strings")
    if len(args) > _MAX_ARGS:
        raise ToolError(f"OpenCLI accepts at most {_MAX_ARGS} arguments")
    cleaned: list[str] = []
    for value in args:
        if not isinstance(value, str):
            raise ToolError("OpenCLI arguments must be strings")
        if len(value) > _MAX_ARG_CHARS:
            raise ToolError(f"One OpenCLI argument exceeded {_MAX_ARG_CHARS} characters")
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in value) or "\x7f" in value:
            raise ToolError("OpenCLI arguments cannot contain NUL or terminal control characters")
        # Flags are never accepted from the model: they can select another
        # session/tab/profile, write files, reveal sensitive fields or change
        # output. Only positional values are allowed.
        if value.startswith("-"):
            raise ToolError("OpenCLI flags are not accepted; pass positional arguments only")
        cleaned.append(value)
    return tuple(cleaned)


def _unsafe_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Fail closed for anything that is not a globally routable destination."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    canonical = str(address)
    return (
        not address.is_global
        or address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
        or canonical in _METADATA_IPS
    )


def _canonical_ips(addresses: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    result: set[str] = set()
    for value in addresses:
        try:
            address = ipaddress.ip_address(value.strip().rstrip("."))
        except ValueError:
            raise ToolError("OpenCLI could not validate the destination address") from None
        if _unsafe_address(address):
            raise ToolError("OpenCLI open cannot target local or private hosts")
        result.add(str(address))
    if not result:
        raise ToolError("OpenCLI could not resolve the destination host")
    return tuple(sorted(result))


def _resolve_public_host(host: str, port: int) -> tuple[str, ...]:
    """Resolve *every* A/AAAA answer and reject if any is not public.

    DNS answers are resolved off the event loop but with a bounded wait: a
    hanging resolver must fail closed instead of freezing the turn. Failures,
    timeouts and empty answers are all errors. The canonical IP set is returned
    so the tool can re-check it immediately before execution.
    """
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return _canonical_ips([str(literal)])
    try:
        answers = _DNS_EXECUTOR.submit(_getaddrinfo, host, port, 0, socket.SOCK_STREAM).result(
            timeout=_DNS_TIMEOUT_SECONDS
        )
    except Exception as error:
        raise ToolError(
            f"OpenCLI could not verify the destination host: {type(error).__name__}"
        ) from None
    return _canonical_ips([str(entry[4][0]) for entry in answers if len(entry) > 4])


def _validate_public_url(value: str) -> tuple[str, tuple[str, ...]]:
    """Validate syntax and all resolved addresses; return (url, public IPs)."""
    url = value.strip()
    if not url or len(url) > _MAX_URL_CHARS or not url.isprintable():
        raise ToolError("OpenCLI open requires a printable public HTTPS URL")
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.fragment
            or "\\" in url
        ):
            raise ValueError
    except ValueError as error:
        raise ToolError(
            "OpenCLI open only accepts public HTTPS URLs without credentials"
        ) from error
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ToolError("OpenCLI open cannot target local or private hosts")
    return url, _resolve_public_host(host, 443)


def _browser_argv(
    command: str, args: tuple[str, ...], session: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Build exact argv plus the validated IP set for an `open` destination."""
    if command == "open":
        url, resolved_ips = _validate_public_url(args[0])
        return ("browser", "open", url, "--session", session), resolved_ips
    if command == "find":
        if not args[0]:
            raise ToolError("OpenCLI browser find requires a CSS selector")
        return ("browser", "find", "--css", args[0], "--session", session), ()
    if command == "extract":
        if args and not args[0]:
            raise ToolError("OpenCLI browser extract selector cannot be empty")
        extra = ("--selector", args[0]) if args else ()
        return ("browser", "extract", *extra, "--session", session), ()
    if command == "get":
        field = args[0]
        if field not in _GET_FIELDS:
            raise ToolError(f"OpenCLI browser get supports: {', '.join(sorted(_GET_FIELDS))}")
        if field in {"title", "url"} and len(args) != 1:
            raise ToolError(f"OpenCLI browser get {field} takes no target; pass args=['{field}']")
        if field == "html":
            scope = ("--selector", args[1]) if len(args) == 2 else ()
            return ("browser", "get", "html", *scope, "--max", "20000", "--session", session), ()
        if field == "text" and len(args) == 1:
            return ("browser", "get", "text", "--session", session), ()
        if field in {"value", "attributes"} and len(args) < 2:
            raise ToolError(f"OpenCLI browser get {field} requires a target ref or CSS selector")
        return ("browser", "get", *args, "--session", session), ()
    if command == "wait":
        kind = args[0]
        if kind not in _WAIT_KINDS:
            raise ToolError(f"OpenCLI browser wait supports: {', '.join(sorted(_WAIT_KINDS))}")
        if kind != "time" and len(args) < 2:
            raise ToolError(f"OpenCLI browser wait {kind} requires a value")
        return ("browser", "wait", *args, "--session", session), ()
    if command == "scroll":
        direction = args[0]
        if direction not in {"up", "down"}:
            raise ToolError("OpenCLI browser scroll direction must be up or down")
        return ("browser", "scroll", direction, "--session", session), ()
    return ("browser", command, *args, "--session", session), ()


def plan_opencli(
    *,
    site: str,
    command: str,
    args: list[str] | None = None,
    session: str = "",
    timeout: int = _DEFAULT_TIMEOUT,
) -> Plan:
    """Validate one OpenCLI invocation and return its exact argv.

    Shared by the tool and the permission mapping so authorization and
    execution cannot disagree about the operation or its arguments.
    """
    site_name = str(site or "").strip().lower()
    command_name = str(command or "").strip().lower()
    if not _SITE_NAME.fullmatch(site_name):
        raise ToolError("OpenCLI site must be a lowercase site name")
    try:
        timeout_value = int(timeout)
    except (TypeError, ValueError) as error:
        raise ToolError("OpenCLI timeout must be an integer number of seconds") from error
    if timeout_value < 1 or timeout_value > _MAX_TIMEOUT:
        raise ToolError(f"OpenCLI timeout must be between 1 and {_MAX_TIMEOUT} seconds")
    values = _validate_args(args)

    if site_name == "browser":
        spec = _BROWSER_COMMANDS.get(command_name)
        if spec is None:
            raise ToolError(
                "OpenCLI browser command is not allowlisted. Supported: "
                + ", ".join(sorted(_BROWSER_COMMANDS))
            )
        risk, minimum, maximum = spec
        if not minimum <= len(values) <= maximum:
            raise ToolError(
                f"OpenCLI browser {command_name} takes {minimum}"
                + (f"-{maximum}" if maximum != minimum else "")
                + " positional argument(s)"
            )
        session_name = _validate_session(session)
        argv, resolved_ips = _browser_argv(command_name, values, session_name)
        network = (values[0],) if command_name == "open" else ()
        return Plan(
            site=site_name,
            command=command_name,
            args=values,
            session=session_name,
            argv=argv,
            risk=risk,
            timeout=timeout_value,
            network=network,
            resolved_ips=resolved_ips,
        )

    commands = SITE_COMMANDS.get(site_name)
    if commands is None:
        raise ToolError(
            "OpenCLI site adapter is not allowlisted. Supported: "
            + ", ".join(sorted(SITE_COMMANDS))
            + ", browser"
        )
    risk = commands.get(command_name)
    if risk is None:
        raise ToolError(
            f"OpenCLI command {site_name} {command_name} is not allowlisted. "
            f"Supported: {', '.join(sorted(commands))}"
        )
    if session:
        raise ToolError("OpenCLI site adapters manage their own browser session; omit `session`")
    return Plan(
        site=site_name,
        command=command_name,
        args=values,
        session="",
        argv=(site_name, command_name, *values),
        risk=risk,
        timeout=timeout_value,
        network=(_SITE_ORIGINS[site_name],),
    )


def action_spec(args: dict) -> dict:
    """Broker kwargs for the ``opencli`` tool (single source with execution)."""
    plan = plan_opencli(
        site=str(args.get("site", "")),
        command=str(args.get("command", "")),
        args=args.get("args") or [],
        session=str(args.get("session", "")),
        timeout=args.get("timeout", _DEFAULT_TIMEOUT),
    )
    if plan.risk == "read":
        capabilities = ["opencli-read"]
    elif plan.risk == "send":
        # Always reviewed, including under a full-mode session grant.
        capabilities = ["mutating-tool", "opencli-send"]
    else:
        capabilities = ["mutating-tool", "opencli-control"]
    return {
        "operation": "tool.opencli",
        "targets": [],
        "network": list(plan.network),
        "capabilities": capabilities,
        "content": plan.approval_content(),
        "timeout": plan.timeout,
    }


def _exit_hint(code: int) -> str:
    return {
        69: (
            "The OpenCLI Browser Bridge is not connected. Use Machina's private browser for "
            "public pages, or enable the extension and run `opencli doctor` for signed-in Chrome."
        ),
        75: "OpenCLI timed out. Retry, or inspect the page state before repeating a write.",
        77: "Not signed in to the target site. Sign in in Chrome, then retry.",
        78: "OpenCLI configuration is missing or invalid. Run `opencli doctor`.",
    }.get(code, "")


def _short_detail(text: str, limit: int = 400) -> str:
    line = ""
    for candidate in reversed(text.strip().splitlines()):
        if candidate.strip():
            line = " ".join(candidate.split())
            break
    if not line:
        return ""
    try:
        from machina.memory.redaction import redact_secrets

        line = redact_secrets(line).text
    except Exception:
        pass
    return line[:limit]


async def _read_bounded(stream: asyncio.StreamReader, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await stream.read(65_536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise _OutputTooLarge(limit)
        chunks.append(chunk)
    return b"".join(chunks)


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """Stop the whole OpenCLI process group; never leave a timed-out child."""
    try:
        if os.name != "nt":
            # The launcher created this group. Its pid still identifies the
            # group if the launcher is reaped ahead of its children.
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.returncode is None:
            proc.kill()
    except OSError:
        try:
            if proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except TimeoutError:
        pass


async def _run_plan(binary: str, plan: Plan) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            *plan.argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_child_env(),
            start_new_session=os.name != "nt",
        )
    except FileNotFoundError as error:
        raise ToolError(OPENCLI_SETUP) from error
    except OSError as error:
        raise ToolError(f"Could not start OpenCLI: {_short_detail(str(error))}") from error

    loop = asyncio.get_running_loop()
    deadline = loop.time() + plan.timeout
    stdout_task = asyncio.create_task(_read_bounded(proc.stdout, _MAX_STDOUT_BYTES))
    stderr_task = asyncio.create_task(_read_bounded(proc.stderr, _MAX_STDERR_BYTES))
    tasks = {stdout_task, stderr_task}
    try:
        done, pending = await asyncio.wait(
            tasks,
            timeout=max(0.0, deadline - loop.time()),
            return_when=asyncio.FIRST_EXCEPTION,
        )
    except BaseException:
        await _terminate(proc)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    failure: BaseException | None = None
    for task in done:
        if task.cancelled():
            continue
        if task.exception() is not None:
            failure = task.exception()
            break
    timed_out = not done or (bool(pending) and failure is None)
    if timed_out or failure is not None:
        await _terminate(proc)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if timed_out:
            raise ToolError(f"OpenCLI timed out after {plan.timeout}s; the process was terminated")
        if isinstance(failure, _OutputTooLarge):
            raise ToolError(
                f"OpenCLI output exceeded the {failure.limit}-byte safety cap; "
                "narrow the request (fewer rows or a smaller page scope)"
            )
        raise ToolError(f"OpenCLI failed while reading output: {_short_detail(str(failure))}")

    stdout = stdout_task.result()
    stderr = stderr_task.result()
    try:
        returncode = await asyncio.wait_for(proc.wait(), timeout=max(0.05, deadline - loop.time()))
    except TimeoutError:
        await _terminate(proc)
        raise ToolError(
            f"OpenCLI timed out after {plan.timeout}s; the process was terminated"
        ) from None
    except BaseException:
        await _terminate(proc)
        raise
    text = stdout.decode("utf-8", errors="replace").strip()
    if not text:
        detail = _short_detail(stderr.decode("utf-8", errors="replace"))
        hint = _exit_hint(returncode)
        message = detail or f"OpenCLI exited with code {returncode} without output"
        if hint:
            message = f"{message}. {hint}"
        raise ToolError(message)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        detail = _short_detail(stderr.decode("utf-8", errors="replace"))
        if returncode != 0:
            hint = _exit_hint(returncode)
            message = detail or f"OpenCLI exited with code {returncode}"
            if hint:
                message = f"{message}. {hint}"
            raise ToolError(message) from error
        raise ToolError(
            "OpenCLI returned non-JSON output; the adapter or CLI version changed"
            + (f": {detail}" if detail else "")
        ) from error

    if returncode != 0 and not (isinstance(payload, dict) and payload.get("ok") is False):
        detail = _short_detail(stderr.decode("utf-8", errors="replace"))
        hint = _exit_hint(returncode)
        message = detail or f"OpenCLI exited with code {returncode}"
        if hint:
            message = f"{message}. {hint}"
        raise ToolError(message)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _bridge_connected(output: str) -> bool:
    try:
        report = json.loads(output)
    except ValueError:
        return False
    if not isinstance(report, dict) or report.get("ok") is not True:
        return False
    status = report.get("data")
    if not isinstance(status, dict) or status.get("extensionConnected") is not True:
        return False
    connectivity = status.get("connectivity")
    return isinstance(connectivity, dict) and connectivity.get("ok") is True


def opencli_status(*, doctor: bool = False) -> dict[str, Any]:
    """Read-only install/version/doctor report for setup and ``machina doctor``.

    ``doctor=True`` runs ``opencli doctor`` (it may wait for the Browser Bridge
    extension). It never installs anything and never opens a login flow.
    """
    binary = _binary()
    status: dict[str, Any] = {
        "installed": binary is not None,
        "path": binary,
        "version": None,
        "bridge": "not_checked",
        "detail": "",
        # The install copy is only a next action when the binary is missing.
        # An installed CLI with a disconnected bridge needs `opencli doctor`,
        # not `npm install` (which would mislead the agent and the operator).
        "setup": OPENCLI_SETUP if binary is None else "",
    }
    if binary is None:
        return status
    args = [binary, "--version"]
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            env=_child_env(),
            check=False,
        )
        output = (result.stdout or result.stderr or "").strip()[:4000]
        if result.returncode == 0 and output:
            status["version"] = " ".join(output.splitlines()[0].split())[:120] or "installed"
        else:
            status["detail"] = _short_detail(output) or f"exit code {result.returncode}"
    except (OSError, subprocess.TimeoutExpired) as error:
        status["detail"] = _short_detail(str(error))
    if doctor:
        try:
            result = subprocess.run(
                [binary, "doctor"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                env=_child_env(),
                check=False,
            )
            connected = result.returncode == 0 and _bridge_connected(result.stdout)
            status["bridge"] = "connected" if connected else "unavailable"
            status["detail"] = _short_detail(result.stderr or result.stdout)
        except (OSError, subprocess.TimeoutExpired) as error:
            status["bridge"] = "unavailable"
            status["detail"] = _short_detail(str(error))
    return status


@registry.register(
    name="opencli",
    description=(
        "Drive the user's logged-in Chrome via the installed OpenCLI CLI: allowlisted GitHub, "
        "LinkedIn, X, Reddit, Hacker News, Amazon and Upwork adapters plus bounded page "
        "actions (open/state/get/find/extract/wait/click/type/fill/scroll/back/close). "
        "Missing install returns setup; writes need approval, sends/clicks always."
    ),
    parameters={
        "type": "object",
        "properties": {
            "site": {
                "type": "string",
                "enum": [*sorted(SITE_COMMANDS), "browser"],
                "description": "Site adapter, or `browser` for page primitives.",
            },
            "command": {
                "type": "string",
                "description": (
                    "Allowlisted operation, e.g. browser state, browser open, "
                    "linkedin inbox, twitter search, hackernews top, github whoami."
                ),
            },
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Positional arguments only (query, URL, ref, selector or text). "
                    "Flags, --session and shell syntax are rejected."
                ),
            },
            "session": {
                "type": "string",
                "description": (
                    "Required for `browser` commands. Reuse one task-scoped name; "
                    "finish with browser close. Omit for site adapters."
                ),
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": _MAX_TIMEOUT,
                "description": f"Seconds to wait (default {_DEFAULT_TIMEOUT}, max {_MAX_TIMEOUT}).",
            },
        },
        "required": ["site", "command"],
        "additionalProperties": False,
    },
    effects=("net", "exec"),
)
async def opencli(
    site: str,
    command: str,
    args: list[str] | None = None,
    session: str = "",
    timeout: int = _DEFAULT_TIMEOUT,
) -> str:
    """Run one allowlisted OpenCLI operation and return its JSON stdout."""
    plan = plan_opencli(
        site=site,
        command=command,
        args=args,
        session=session,
        timeout=timeout,
    )
    if plan.site == "browser" and plan.command == "open":
        # Re-resolve just before launch. A DNS answer that changed since the
        # approval/broker plan must never be used: the browser would connect
        # to a different destination than the one that was reviewed.
        current_url, current_ips = _validate_public_url(plan.args[0])
        if current_url != plan.args[0] or frozenset(current_ips) != frozenset(plan.resolved_ips):
            raise ToolError("OpenCLI destination changed after approval; inspect and retry")
    binary = _binary()
    if binary is None:
        raise ToolError(OPENCLI_SETUP)
    return await _run_plan(binary, plan)


__all__ = [
    "OPENCLI_SETUP",
    "SITE_COMMANDS",
    "action_spec",
    "opencli",
    "opencli_status",
    "plan_opencli",
]
