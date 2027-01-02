"""Guardrails for the unified computer-use surface.

The design borrows the strongest boundaries from two open-source desktop
agents while keeping Machina's existing permission broker authoritative:

* Opensky's atomic, bounded action batches, target labels and one-task lock.
* Freefall's preflight safety gate, instant commands, and change-gated vision
  loop (fresh observation after every step; no blind fire-and-forget input).

Nothing here grants authority. It validates and bounds plans before execution,
serializes desktop input, and provides deterministic commands/target lookup so
the model can act without spending tokens on routine steps.
"""

from __future__ import annotations

import io
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MAX_BATCH_STEPS = 16
MAX_TYPE_CHARS = 500
MAX_KEY_CHARS = 64
MAX_LABEL_CHARS = 160
MAX_WAIT_MS = 10_000
MAX_URL_CHARS = 2_048
SAFE_KEY = re.compile(
    r"^(?:(?:cmd|command|ctrl|control|alt|option|shift|meta|super|win|primary)\+){0,5}"
    r"(?:[a-z0-9,./=\[\]-]|space|enter|return|tab|escape|backspace|delete|home|end|"
    r"left|right|up|down|pageup|pagedown)$",
    re.I,
)
SAFE_APP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,79}$")
URL_SCHEME = re.compile(r"^https?://", re.I)

# Actions accepted in one bounded `run` batch. `desktop` is intentionally not
# nested: reviewed native sequences have their own approval and one-shot queue.
RUN_ACTIONS = frozenset(
    {
        "observe",
        "read",
        "locate",
        "list_apps",
        "list_windows",
        "click",
        "double_click",
        "right_click",
        "focus",
        "type",
        "set_value",
        "press",
        "select",
        "check",
        "uncheck",
        "scroll",
        "wait",
        "launch",
        "browser",
        "open_url",
    }
)
MUTATING_ACTIONS = frozenset(
    {
        "click",
        "double_click",
        "right_click",
        "focus",
        "type",
        "set_value",
        "press",
        "select",
        "check",
        "uncheck",
        "scroll",
        "launch",
        "browser",
        "open_url",
    }
)
READ_ACTIONS = frozenset({"observe", "read", "locate", "list_apps", "list_windows"})
REF_ACTIONS = frozenset(
    {
        "click",
        "double_click",
        "right_click",
        "focus",
        "type",
        "set_value",
        "select",
        "check",
        "uncheck",
        "scroll",
    }
)
CLICK_ACTIONS = frozenset({"click", "double_click", "right_click"})
RISK_WORDS = re.compile(
    r"\b(?:send|submit|delete|remove|erase|destroy|buy|pay|purchase|checkout|order|"
    r"transfer|post|publish|confirm|approve|allow|sign\s*in|log\s*in|password|"
    r"format|shutdown|restart|quit|close)\b",
    re.I,
)


class ComputerGuardError(ValueError):
    """A plan/target failed validation before any input was injected."""


class ComputerBusy(ComputerGuardError):
    """Another computer-use task already owns the desktop acting lock."""


def _text(step: dict[str, Any], key: str, limit: int) -> str:
    value = step.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ComputerGuardError(f"{key} must be a string")
    value = value.strip() if key != "text" else value
    if len(value) > limit:
        raise ComputerGuardError(f"{key} exceeds {limit} characters")
    if not value.isprintable() and key != "text":
        raise ComputerGuardError(f"{key} contains control characters")
    if key == "text" and any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise ComputerGuardError("text contains control characters")
    return value


def classify_step(step: dict[str, Any]) -> str:
    """Return an honest risk label for one planned step."""
    action = str(step.get("action") or "")
    if action in READ_ACTIONS:
        return "read"
    if action == "wait":
        return "wait"
    if action in {"type", "set_value", "select"}:
        joined = " ".join(str(step.get(k) or "") for k in ("text", "key", "name", "role"))
        text_value = str(step.get("text") or "")
        if RISK_WORDS.search(joined) or "\n" in text_value:
            return "confirm"
        return "input"
    if action == "press":
        key = str(step.get("key") or "").casefold()
        joined = " ".join(str(step.get(k) or "") for k in ("text", "key", "name", "role"))
        quit_like = (
            re.search(r"(?:^|\+)(?:q|w|delete|backspace|power)$", key) is not None
            and ("cmd" in key or "ctrl" in key or "primary" in key or "alt" in key)
            or key in {"cmd+alt+escape", "ctrl+alt+delete"}
        )
        return "confirm" if RISK_WORDS.search(joined) or quit_like else "input"
    if action in CLICK_ACTIONS:
        if RISK_WORDS.search(str(step.get("name") or step.get("role") or "")):
            return "confirm"
        return "input"
    if action in {"focus", "check", "uncheck", "scroll"}:
        return "input"
    if action in {"launch", "browser", "open_url"}:
        return "navigate"
    return "unknown"


def validate_batch(steps: Any, *, app: str = "") -> list[dict[str, Any]]:
    """Validate a whole batch before the first effect (RUN-2 discipline).

    A malformed step refuses the entire batch so partial actions never run.
    Unknown action names, over-wide batches, unbounded text, malformed keys
    and non-HTTP(S) URLs fail closed.
    """
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_BATCH_STEPS:
        raise ComputerGuardError(f"run requires 1-{MAX_BATCH_STEPS} ordered steps")
    normalized: list[dict[str, Any]] = []
    have_ref = False
    keyboard_active = False
    app_context = str(app or "").strip()
    for index, raw in enumerate(steps, start=1):
        if not isinstance(raw, dict):
            raise ComputerGuardError(f"step {index} must be an object")
        action = str(raw.get("action") or "").strip().lower()
        action = {"waitms": "wait", "wait_ms": "wait", "sleep": "wait"}.get(action, action)
        if action in {"type", "set_value", "select"} and "text" not in raw and "value" in raw:
            raw = {**raw, "text": raw["value"]}
            raw.pop("value")
        if action not in RUN_ACTIONS:
            raise ComputerGuardError(
                f"step {index} ({action or 'missing action'}) is not allowed; "
                f"use {', '.join(sorted(RUN_ACTIONS))}"
            )
        step: dict[str, Any] = {"action": action}
        allowed = {
            "app",
            "ref",
            "text",
            "label",
            "key",
            "url",
            "site",
            "command",
            "args",
            "session",
            "backend",
            "name",
            "role",
            "waitMs",
            "ms",
            "bundle",
            "headed",
            "text_only",
            "timeout",
            "direction",
            "amount",
        }
        extra = set(raw) - allowed - {"action"}
        if extra:
            raise ComputerGuardError(
                f"step {index} has unsupported field(s): {', '.join(sorted(extra))}"
            )
        if raw.get("app") is not None:
            step["app"] = _text(raw, "app", 160)
        elif app_context:
            step["app"] = app_context
        if action in REF_ACTIONS:
            ref = _text(raw, "ref", 160)
            if not ref:
                if (
                    action == "type"
                    and not have_ref
                    and (raw.get("app") is not None or app_context or keyboard_active)
                ):
                    # Keyboard typing into an app (no focused field ref needed).
                    pass
                elif have_ref:
                    # Inside one batch, a later action without an explicit ref
                    # naturally targets the last control used/located ($last).
                    ref = "$last"
                else:
                    raise ComputerGuardError(f"step {index} ({action}) requires a snapshot ref")
            if ref:
                step["ref"] = ref
                if ref != "$last":
                    have_ref = True
        if action == "locate":
            name = (
                _text(raw, "text", MAX_LABEL_CHARS)
                or _text(raw, "label", MAX_LABEL_CHARS)
                or _text(raw, "name", MAX_LABEL_CHARS)
            )
            if not name:
                raise ComputerGuardError(f"step {index} (locate) requires a control label")
            step["text"] = name
            role = _text(raw, "role", 40)
            if role:
                step["role"] = role
            have_ref = True
        if "text_only" in raw:
            if not isinstance(raw["text_only"], bool):
                raise ComputerGuardError(f"step {index} text_only must be true or false")
            step["text_only"] = raw["text_only"]
        if action in {"type", "set_value", "select"}:
            text = str(raw.get("text") or "")
            if action == "type" and (not text or len(text) > MAX_TYPE_CHARS):
                raise ComputerGuardError(f"step {index} (type) needs 1-{MAX_TYPE_CHARS} characters")
            if action == "set_value" and len(text) > MAX_TYPE_CHARS:
                raise ComputerGuardError(
                    f"step {index} (set_value) exceeds {MAX_TYPE_CHARS} characters"
                )
            if action == "select" and (
                not text.strip() or len(text.strip()) > MAX_TYPE_CHARS or "\n" in text
            ):
                raise ComputerGuardError(
                    f"step {index} (select) needs one option up to {MAX_TYPE_CHARS} characters"
                )
            step["text"] = text.strip() if action == "select" else text
        if action == "scroll":
            way = str(raw.get("direction") or raw.get("key") or "down").strip().lower()
            if way not in {"up", "down", "left", "right"}:
                raise ComputerGuardError(f"step {index} direction must be up|down|left|right")
            raw_amount = raw.get("amount", raw.get("text", 3))
            if isinstance(raw_amount, str):
                try:
                    amount = int(raw_amount.strip() or "3")
                except ValueError:
                    amount = 0
            elif type(raw_amount) is int:
                amount = raw_amount
            else:
                amount = 0
            if not 1 <= amount <= 100:
                raise ComputerGuardError(f"step {index} scroll amount must be an integer 1..100")
            step["direction"] = way
            step["amount"] = amount
        if action == "press":
            key = _text(raw, "key", MAX_KEY_CHARS)
            if not key or not SAFE_KEY.fullmatch(key):
                raise ComputerGuardError(f"step {index} (press) has an unsupported key combo")
            step["key"] = key
        if action in {"browser", "open_url"}:
            url = _text(raw, "url", MAX_URL_CHARS)
            if action == "open_url" and (not url or not URL_SCHEME.match(url)):
                raise ComputerGuardError(f"step {index} (open_url) requires an http(s) URL")
            if url and not URL_SCHEME.match(url):
                raise ComputerGuardError(f"step {index} URL must start with http(s)://")
            if url:
                step["url"] = url
            if action == "browser":
                command = _text(raw, "command", 60)
                if not command:
                    raise ComputerGuardError(f"step {index} (browser) requires command")
                step["command"] = command
                if raw.get("args") is not None:
                    if not isinstance(raw["args"], list) or not all(
                        isinstance(item, str) for item in raw["args"]
                    ):
                        raise ComputerGuardError(f"step {index} args must be strings")
                    step["args"] = list(raw["args"])
                if raw.get("site") is not None:
                    step["site"] = _text(raw, "site", 80)
                if raw.get("session") is not None:
                    step["session"] = _text(raw, "session", 120)
                if raw.get("backend") is not None:
                    backend = _text(raw, "backend", 20).lower()
                    if backend not in {"auto", "private", "opencli"}:
                        raise ComputerGuardError(
                            f"step {index} backend must be auto|private|opencli"
                        )
                    step["backend"] = backend
        if action == "launch":
            explicit_bundle = _text(raw, "bundle", 160)
            target = _text(raw, "app", 80) or explicit_bundle or str(step.get("app") or "")
            if not target:
                raise ComputerGuardError(f"step {index} (launch) requires a simple app name")
            bundle_value = explicit_bundle or (
                target if "." in target and " " not in target and "/" not in target else ""
            )
            if bundle_value:
                if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+", bundle_value):
                    raise ComputerGuardError(f"step {index} (launch) requires a valid bundle id")
                step["bundle"] = bundle_value
                step["app"] = target or bundle_value
            elif not SAFE_APP.fullmatch(target):
                raise ComputerGuardError(f"step {index} (launch) requires a simple app name")
            else:
                step["app"] = target
            app_context = target
        if action == "wait":
            raw_wait = raw.get("waitMs", raw.get("ms", raw.get("amount", raw.get("text", 400))))
            if isinstance(raw_wait, str) and raw_wait.strip().isdigit():
                raw_wait = int(raw_wait.strip())
            if type(raw_wait) is not int or not 0 <= raw_wait <= MAX_WAIT_MS:
                raise ComputerGuardError(f"step {index} waitMs must be an integer 0..{MAX_WAIT_MS}")
            step["waitMs"] = raw_wait
        step["risk"] = classify_step(step)
        if action in {"launch", "press"}:
            keyboard_active = True
        normalized.append(step)
    return normalized


def instant_command(text: str) -> dict[str, Any]:
    """Parse a small deterministic command grammar without a model call.

    Supported forms: observe/read, locate/find <label>, open/launch <app or
    URL>, press <key chord>, and type <text> (caller supplies a ref).
    Anything conversational returns an error asking for the structured tool.
    """
    raw = str(text or "").strip()
    if not raw or "\n" in raw or len(raw) > 600:
        raise ComputerGuardError("instant command must be one bounded line")
    stripped = re.sub(r"^(?:please\s+|hey\s+)?", "", raw, flags=re.I).strip().rstrip(".!")
    lowered = stripped.casefold()
    if lowered in {"observe", "read", "show screen", "look at screen"}:
        return {"action": "observe"}
    match = re.fullmatch(r"(open|launch)\s+(.+)", stripped, flags=re.I)
    if match:
        target = match.group(2).strip().strip("\"'")
        if URL_SCHEME.match(target):
            if len(target) > MAX_URL_CHARS:
                raise ComputerGuardError("URL is too long")
            return {"action": "open_url", "url": target}
        if not SAFE_APP.fullmatch(target):
            raise ComputerGuardError("open/launch takes a simple app name or http(s) URL")
        return {"action": "launch", "app": target}
    match = re.fullmatch(r"(?:find|locate)\s+(.+)", stripped, flags=re.I)
    if match:
        name = match.group(1).strip().strip("\"'")
        if not name or len(name) > MAX_LABEL_CHARS:
            raise ComputerGuardError("find/locate takes a short control label")
        return {"action": "locate", "text": name}
    match = re.fullmatch(r"press\s+(.+)", stripped, flags=re.I)
    if match:
        key = match.group(1).strip()
        if not SAFE_KEY.fullmatch(key):
            raise ComputerGuardError("press takes one supported key chord")
        return {"action": "press", "key": key}
    match = re.fullmatch(r"type\s+(.+)", stripped, flags=re.I)
    if match:
        value = match.group(1)
        if not value or len(value) > MAX_TYPE_CHARS:
            raise ComputerGuardError(f"type takes 1-{MAX_TYPE_CHARS} characters")
        return {"action": "type", "text": value}
    raise ComputerGuardError(
        "Not a deterministic instant command; use the structured computer action/batch."
    )


def _walk_tree(node: Any, lines: list[dict[str, Any]], *, depth: int = 0) -> None:
    if not isinstance(node, dict) or len(lines) >= 4000 or depth > 64:
        return
    ref = node.get("ref_id")
    name = node.get("name")
    role = node.get("role")
    if ref or name:
        lines.append(
            {
                "ref": str(ref or ""),
                "name": str(name or ""),
                "role": str(role or ""),
                "value": str(node.get("value") or ""),
                "actions": [str(a) for a in (node.get("available_actions") or [])][:20],
            }
        )
    for child in node.get("children") or []:
        _walk_tree(child, lines, depth=depth + 1)


def locate_control(payload: dict[str, Any], name: str, role: str = "") -> dict[str, Any]:
    """Find a control by exact/unique label in a fresh accessibility snapshot."""
    data = payload.get("data") if isinstance(payload, dict) else None
    tree = data.get("tree") if isinstance(data, dict) else None
    nodes: list[dict[str, Any]] = []
    _walk_tree(tree, nodes)
    wanted = " ".join(str(name or "").casefold().split())
    wanted_role = " ".join(str(role or "").strip().casefold().split())
    role_aliases = {
        "searchfield": "textfield",
        "search field": "textfield",
        "search_field": "textfield",
        "text box": "textfield",
        "textbox": "textfield",
        "text field": "textfield",
        "text_field": "textfield",
        "search box": "textfield",
    }
    wanted_role = role_aliases.get(wanted_role, wanted_role)
    if not wanted:
        raise ComputerGuardError("locate requires a control name")
    candidates = [node for node in nodes if node["ref"]]
    exact = [node for node in candidates if " ".join(node["name"].casefold().split()) == wanted]
    contains = [node for node in candidates if wanted in " ".join(node["name"].casefold().split())]
    matches = exact or contains
    if wanted_role:
        matches = [node for node in matches if node["role"].casefold() == wanted_role]
        if not matches and wanted_role == "textfield" and "search" in wanted:
            textfields = [node for node in candidates if node["role"].casefold() == "textfield"]
            if len(textfields) == 1:
                matches = textfields
    if len(matches) > 1 and " " not in wanted:
        comma = [node for node in matches if node["name"].casefold().startswith(wanted + ",")]
        if comma:
            matches = [min(comma, key=lambda node: len(node["name"]))]
    if len(matches) == 1:
        return {
            "unique": True,
            "match": matches[0],
            "count": 1,
            "snapshot": str(data.get("snapshot_id") or ""),
        }
    if not matches:
        return {
            "unique": False,
            "match": None,
            "count": 0,
            "snapshot": str(data.get("snapshot_id") or ""),
        }
    return {
        "unique": False,
        "match": None,
        "count": len(matches),
        "matches": matches[:8],
        "snapshot": str(data.get("snapshot_id") or ""),
    }


def _lock_path() -> Path:
    override = os.environ.get("MACHINA_COMPUTER_LOCK", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".machina" / "computer-use.lock"


@contextmanager
def acting_lock(path: Path | None = None) -> Iterator[None]:
    """One graph/computer-use task owns desktop input at a time (non-blocking)."""
    target = path or _lock_path()
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(target, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise ComputerBusy(
            f"Computer-use lock unavailable: {exc.strerror or type(exc).__name__}"
        ) from None
    locked = False
    try:
        try:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                locked = False
        except ImportError:
            try:
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        if not locked:
            raise ComputerBusy(
                "Another computer-use task is already acting on this desktop. "
                "Stop it or wait for it to finish, then observe again."
            )
        yield
    finally:
        try:
            if locked:
                try:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
                except ImportError:
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)


class ChangeGate:
    """Keep frames that changed enough or hit the heartbeat (Freefall-style).

    Pure Pillow helper used to avoid sending duplicate screenshots while a
    live screen is stable; also verifies a screenshot actually changed.
    """

    THUMB = (96, 60)

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0) -> None:
        self.threshold = float(threshold)
        self.heartbeat_s = float(heartbeat_s)
        self.last_thumb: Any = None
        self.last_kept_t: float | None = None

    def _thumb(self, image: Any) -> Any:
        from PIL import Image

        if isinstance(image, (bytes, bytearray, memoryview)):
            image = Image.open(io.BytesIO(bytes(image))).convert("RGB")
        return image.convert("L").resize(self.THUMB, Image.Resampling.BILINEAR)

    @staticmethod
    def _score(a: Any, b: Any) -> float:
        from PIL import ImageChops

        data = ImageChops.difference(a, b).tobytes()
        return sum(data) / max(1, len(data))

    def check(self, image: Any, now: float | None = None) -> tuple[bool, bool, float]:
        """Return (keep, changed, score) for one frame."""
        at = time.monotonic() if now is None else float(now)
        thumb = self._thumb(image)
        if self.last_thumb is None:
            self.last_thumb, self.last_kept_t = thumb, at
            return True, True, 255.0
        score = self._score(self.last_thumb, thumb)
        changed = score >= self.threshold
        heartbeat = self.last_kept_t is None or (at - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb, self.last_kept_t = thumb, at
        return keep, changed, score

    def reset(self) -> None:
        self.last_thumb = None
        self.last_kept_t = None


__all__ = [
    "ChangeGate",
    "CLICK_ACTIONS",
    "ComputerBusy",
    "ComputerGuardError",
    "MUTATING_ACTIONS",
    "READ_ACTIONS",
    "REF_ACTIONS",
    "RUN_ACTIONS",
    "acting_lock",
    "classify_step",
    "instant_command",
    "locate_control",
    "validate_batch",
]
