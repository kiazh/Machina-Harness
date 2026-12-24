"""Local two-way voice policy, preferences, and TTS adapter for Maki.

Voice stays local and explicit:
- STT runs on device (Apple Speech in the macOS notch, or Web Speech in a
  browser client when it is available). A manual-text fallback is always available.
- TTS can run on device (AVSpeechSynthesizer in the macOS notch), through the
  local macOS ``say`` utility or Windows SAPI via fixed PowerShell argv (never
  a shell; Windows text is written to stdin), or fall back to text-only on
  unsupported hosts or when the adapter is unavailable. No audio is captured,
  stored, or sent to a provider here.
- Microphone access is push-to-talk by default; the state machine reports the
  exact permission state, keeps the mic indicator tied to active listening,
  and disables waveform motion when reduced motion is requested.
- Preferences are stored in ``resident_voice_settings``; audio is never stored
  server-side. ``resident.voice.speak`` is local-operator only.

No function in this module captures audio. Tests inject a runner fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from machina.memory.redaction import redact_secrets

PROFILE_KEY = "default"
MAX_SPEAK_CHARS = 1_200
DEFAULT_VOICE_SETTINGS: dict[str, Any] = {
    "outputEnabled": True,
    "pushToTalk": True,
    "reducedMotion": False,
    "privacyIndicator": True,
    "voiceId": "",
    "rate": 0.5,
}
VOICE_SETTING_KEYS = frozenset(DEFAULT_VOICE_SETTINGS)
PERMISSION_STATES = ("granted", "denied", "restricted", "not_determined", "unknown")
VOICE_STATES = (
    "idle",
    "listening",
    "thinking",
    "speaking",
    "permission_required",
    "blocked",
    "text_only_fallback",
)
_SAY_PATH = "/usr/bin/say"
_WINDOWS_POWERSHELL_CANDIDATES = ("powershell.exe", "powershell")
_WINDOWS_TTS_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
    "Add-Type -AssemblyName System.Speech; "
    "$text = [Console]::In.ReadToEnd(); "
    "if ([string]::IsNullOrWhiteSpace($text)) { exit 2 }; "
    "$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$speaker.Rate = __MAKI_RATE__; "
    "$speaker.Volume = 100; "
    "$speaker.Speak($text)"
)
_ALLOWED_VOICE_ID = re.compile(r"^[A-Za-z0-9 ._\-:]{0,80}$")


class VoiceError(ValueError):
    """Invalid voice settings or speak request."""


# ─── Pure capability + state policy (mirrored in Lean and conformance) ───────


def _normalize_platform(platform: str | None) -> str:
    if platform is None:
        if sys.platform == "darwin":
            return "darwin"
        if sys.platform == "win32":
            return "win32"
        return "other"
    text = str(platform).strip().lower()
    if text in ("win32", "windows", "nt"):
        return "win32"
    return text or "other"


def capability_matrix(
    *,
    platform: str = "darwin",
    say_present: bool = True,
    on_device_stt: bool = True,
    notch_tts: bool = True,
    browser_speech: bool = False,
    sapi_present: bool = False,
) -> dict[str, Any]:
    """Deterministic adapter availability for a surface/platform."""
    plat = _normalize_platform(platform)
    is_mac = plat == "darwin"
    is_win = plat == "win32"
    stt = [
        {
            "id": "apple-speech-on-device",
            "available": bool(is_mac and on_device_stt),
            "onDevice": True,
            "fallback": False,
        },
        {
            "id": "web-speech",
            "available": bool(browser_speech),
            "onDevice": "browser-dependent",
            "fallback": False,
        },
        {"id": "manual-text", "available": True, "onDevice": True, "fallback": True},
    ]
    tts = [
        {
            "id": "notch-avspeech",
            "available": bool(is_mac and notch_tts),
            "onDevice": True,
            "fallback": False,
        },
        {
            "id": "macos-say",
            "available": bool(is_mac and say_present),
            "onDevice": True,
            "fallback": False,
        },
    ]
    if is_win:
        tts.append(
            {
                "id": "windows-sapi",
                "available": bool(is_win and sapi_present),
                "onDevice": True,
                "fallback": False,
            }
        )
    tts.extend(
        [
            {
                "id": "browser-speech",
                "available": bool(browser_speech),
                "onDevice": "browser-dependent",
                "fallback": False,
            },
            {"id": "text-only", "available": True, "onDevice": True, "fallback": True},
        ]
    )
    preferred_stt = next((item["id"] for item in stt if item["available"]), "manual-text")
    preferred_tts = next((item["id"] for item in tts if item["available"]), "text-only")
    return {
        "platform": plat,
        "stt": stt,
        "tts": tts,
        "preferredStt": preferred_stt,
        "preferredTts": preferred_tts,
        "localOnly": True,
        "cloudProviders": [],
    }


def normalize_permission(value: Any) -> str:
    text = str(value or "unknown").strip().lower().replace("-", "_")
    return text if text in PERMISSION_STATES else "unknown"


def voice_state(
    settings: dict[str, Any],
    *,
    mic_permission: str = "unknown",
    stt_available: bool = True,
    tts_available: bool = True,
    listening: bool = False,
    held: bool = True,
    speaking: bool = False,
    thinking: bool = False,
) -> dict[str, Any]:
    """Pure voice surface state. Push-to-talk gates when the key is not held."""
    permission = normalize_permission(mic_permission)
    push_to_talk = bool(settings.get("pushToTalk", True))
    reduced_motion = bool(settings.get("reducedMotion", False))
    privacy_indicator = bool(settings.get("privacyIndicator", True))
    output_enabled = bool(settings.get("outputEnabled", True))

    state = "idle"
    reason = ""
    if listening:
        if push_to_talk and not held:
            state, reason = "blocked", "push_to_talk_required"
        elif not stt_available:
            state, reason = "text_only_fallback", "stt_unavailable"
        elif permission != "granted":
            state, reason = "permission_required", f"mic_{permission}"
        else:
            state = "listening"
    elif thinking:
        state = "thinking"
    elif speaking:
        if not output_enabled:
            state, reason = "idle", "voice_output_disabled"
        elif not tts_available:
            state, reason = "text_only_fallback", "tts_unavailable"
        else:
            state = "speaking"
    mic_open = state == "listening"
    if state == "permission_required" and permission == "not_determined":
        prompt = "request_microphone_and_speech"
    else:
        prompt = ""
    return {
        "state": state,
        "reason": reason,
        "micOpen": mic_open,
        "indicatorVisible": bool(privacy_indicator and mic_open),
        "privacyIndicatorSetting": privacy_indicator,
        "waveform": "reduced" if reduced_motion else "full",
        "animateWaveform": bool((not reduced_motion) and mic_open),
        "pushToTalk": push_to_talk,
        "reducedMotion": reduced_motion,
        "held": bool(held),
        "permission": permission,
        "permissionPrompt": prompt,
        "sttAvailable": bool(stt_available),
        "ttsAvailable": bool(tts_available),
        "outputEnabled": output_enabled,
        "ttsMode": "local_tts"
        if output_enabled and tts_available
        else ("disabled" if not output_enabled else "text_only"),
        "localOnly": True,
        "audioStored": False,
    }


def validate_settings_update(update: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(update, dict) or not update:
        raise VoiceError("voice settings update is empty")
    unknown = sorted(set(update) - VOICE_SETTING_KEYS)
    if unknown:
        raise VoiceError(f"unsupported voice setting(s): {', '.join(unknown)}")
    clean: dict[str, Any] = {}
    for key in ("outputEnabled", "pushToTalk", "reducedMotion", "privacyIndicator"):
        if key in update:
            if type(update[key]) is not bool:
                raise VoiceError(f"{key} must be a boolean")
            clean[key] = update[key]
    if "voiceId" in update:
        value = update["voiceId"]
        if not isinstance(value, str) or not _ALLOWED_VOICE_ID.fullmatch(value):
            raise VoiceError("voiceId must be 0..80 printable characters")
        clean["voiceId"] = value.strip()
    if "rate" in update:
        value = update["rate"]
        if type(value) not in (int, float) or isinstance(value, bool):
            raise VoiceError("rate must be a number in 0.2..3.0")
        if not 0.2 <= float(value) <= 3.0:
            raise VoiceError("rate must be a number in 0.2..3.0")
        clean["rate"] = float(value)
    return clean


def validate_speak_text(text: Any) -> tuple[str, bool]:
    """Return (clean text to speak, redacted?). Rejects empty/overlong/control text."""
    if not isinstance(text, str):
        raise VoiceError("text must be a string")
    stripped = text.strip()
    if not stripped:
        raise VoiceError("text is required")
    if len(stripped) > MAX_SPEAK_CHARS:
        raise VoiceError(f"text is too long (max {MAX_SPEAK_CHARS} characters)")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in stripped):
        raise VoiceError("text contains control characters")
    redacted = redact_secrets(stripped).text
    return redacted, redacted != stripped


def say_argv(
    text: str, *, rate: float = 0.5, voice_id: str = "", say_path: str = _SAY_PATH
) -> list[str]:
    """Argv for local ``say`` TTS; arguments only, never a shell string."""
    words_per_minute = int(round(180 * max(0.2, min(3.0, float(rate)))))
    argv = [say_path, "-r", str(words_per_minute)]
    if voice_id:
        argv.extend(["-v", voice_id])
    argv.extend(["--", text])
    return argv


def _windows_powershell() -> str | None:
    for name in _WINDOWS_POWERSHELL_CANDIDATES:
        found = shutil.which(name)
        if found:
            return str(found)
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", "").strip()
        if system_root:
            candidate = os.path.join(
                system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
            )
            if os.path.isfile(candidate):
                return candidate
    return None


def windows_sapi_argv(*, rate: float = 0.5, powershell_path: str = "powershell.exe") -> list[str]:
    """Fixed PowerShell/SAPI argv; text is supplied on stdin, never argv/shell."""
    if (
        not isinstance(powershell_path, str)
        or not powershell_path.strip()
        or any(ord(ch) < 32 for ch in powershell_path)
    ):
        raise ValueError("powershell_path must be a non-empty printable path")
    value = max(0.2, min(3.0, float(rate)))
    sapi_rate = max(-10, min(10, int(round((value - 1.0) * 5))))
    script = _WINDOWS_TTS_SCRIPT.replace("__MAKI_RATE__", str(sapi_rate))
    return [
        powershell_path,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        script,
    ]


def detect_capabilities(*, platform: str | None = None) -> dict[str, Any]:
    plat = _normalize_platform(platform)
    say_present = bool(shutil.which("say")) if plat == "darwin" else False
    sapi_present = bool(_windows_powershell()) if plat == "win32" else False
    return capability_matrix(
        platform=plat,
        say_present=say_present,
        on_device_stt=plat == "darwin",
        notch_tts=plat == "darwin",
        browser_speech=False,
        sapi_present=sapi_present,
    )


# ─── Durable preferences ────────────────────────────────────────────────────


def _database() -> Any:
    from machina.db.connection import db

    return db


def _row_to_settings(row: Any) -> dict[str, Any]:
    if row is None:
        return dict(DEFAULT_VOICE_SETTINGS)
    return {
        "outputEnabled": bool(row["output_enabled"]),
        "pushToTalk": bool(row["push_to_talk"]),
        "reducedMotion": bool(row["reduced_motion"]),
        "privacyIndicator": bool(row["privacy_indicator"]),
        "voiceId": str(row.get("voice_id") or ""),
        "rate": float(row.get("rate") if row.get("rate") is not None else 0.5),
    }


async def get_settings(*, connection: Any = None, profile_key: str = PROFILE_KEY) -> dict[str, Any]:
    conn = connection if connection is not None else _database()
    if conn is None or not getattr(conn, "connected", True):
        return dict(DEFAULT_VOICE_SETTINGS)
    row = await conn.fetchrow(
        "SELECT * FROM resident_voice_settings WHERE profile_key=$1", profile_key
    )
    return _row_to_settings(row)


async def set_settings(
    update: dict[str, Any], *, connection: Any = None, profile_key: str = PROFILE_KEY
) -> dict[str, Any]:
    """Operator-only preference update; emits a receipt without any audio data."""
    clean = validate_settings_update(update)
    conn = connection if connection is not None else _database()
    if conn is None or not getattr(conn, "connected", True):
        raise VoiceError("voice settings store is unavailable")
    current = await get_settings(connection=conn, profile_key=profile_key)
    merged = {**current, **clean}
    row = await conn.fetchrow(
        """INSERT INTO resident_voice_settings
           (profile_key, output_enabled, push_to_talk, reduced_motion, privacy_indicator,
            voice_id, rate, updated_at)
           VALUES ($1,$2,$3,$4,$5,$6,$7,now())
           ON CONFLICT (profile_key) DO UPDATE SET
               output_enabled=EXCLUDED.output_enabled, push_to_talk=EXCLUDED.push_to_talk,
               reduced_motion=EXCLUDED.reduced_motion, privacy_indicator=EXCLUDED.privacy_indicator,
               voice_id=EXCLUDED.voice_id, rate=EXCLUDED.rate, updated_at=now()
           RETURNING *""",
        profile_key,
        merged["outputEnabled"],
        merged["pushToTalk"],
        merged["reducedMotion"],
        merged["privacyIndicator"],
        merged["voiceId"],
        merged["rate"],
    )
    settings = _row_to_settings(row)
    from machina.resident import receipts

    await receipts.emit(
        "voice",
        "voice.settings.set",
        outcome="ok",
        payload={"settings": settings, "audioStored": False},
        provenance={"surface": "voice"},
        limits_disclosed=[
            "Voice preferences only: no audio is captured, stored, or transmitted by this setting change."
        ],
    )
    return settings


async def status(
    *,
    client_report: dict[str, Any] | None = None,
    connection: Any = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Local voice capabilities, preferences, and a state hint for surfaces."""
    settings = await get_settings(connection=connection)
    caps = detect_capabilities(platform=platform)
    report = client_report if isinstance(client_report, dict) else {}
    permission = normalize_permission(report.get("micPermission"))
    stt_available = report.get("sttAvailable")
    if type(stt_available) is not bool:
        stt_available = any(
            item["available"] for item in caps["stt"] if item["id"] != "manual-text"
        )
    tts_available = report.get("ttsAvailable")
    if type(tts_available) is not bool:
        tts_available = any(item["available"] for item in caps["tts"] if item["id"] != "text-only")
    hint = voice_state(
        settings,
        mic_permission=permission,
        stt_available=stt_available,
        tts_available=tts_available,
        listening=bool(report.get("listening") is True),
        held=report.get("held") is not False,
        speaking=bool(report.get("speaking") is True),
        thinking=bool(report.get("thinking") is True),
    )
    return {
        "settings": settings,
        "capabilities": caps,
        "state": hint,
        "maxSpeakChars": MAX_SPEAK_CHARS,
        "pushToTalkDefault": bool(settings["pushToTalk"]),
        "privacy": {
            "localOnly": True,
            "audioCapturedByBackend": False,
            "audioStored": False,
            "cloudProviders": [],
            "indicatorWhenMicOpen": bool(settings["privacyIndicator"]),
        },
    }


# ─── Local TTS adapter with graceful fallback ───────────────────────────────

SayRunner = Callable[..., Awaitable[dict[str, Any]] | dict[str, Any]]


async def _default_say_runner(argv: list[str]) -> dict[str, Any]:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        returncode = await asyncio.wait_for(process.wait(), timeout=30)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        return {"returncode": 124}
    return {"returncode": int(returncode or 0)}


async def _default_windows_sapi_runner(argv: list[str], text: str) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.PIPE,
        "stdout": asyncio.subprocess.DEVNULL,
        "stderr": asyncio.subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    process = await asyncio.create_subprocess_exec(*argv, **kwargs)
    try:
        await asyncio.wait_for(process.communicate(input=text.encode("utf-8")), timeout=30)
        return {"returncode": int(process.returncode or 0)}
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        return {"returncode": 124}


def _fallback_result(
    clean: str, redacted: bool, *, reason: str, adapter: str = "text-only"
) -> dict[str, Any]:
    return {
        "spoken": False,
        "adapter": adapter,
        "fallback": True,
        "reason": reason,
        "chars": len(clean),
        "redacted": redacted,
        "argv": [],
    }


async def _invoke_tts(invoke: Callable[..., Any], args: tuple[Any, ...]) -> tuple[bool, str | None]:
    try:
        outcome = invoke(*args)
        if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
            outcome = await outcome  # type: ignore[assignment]
        result = outcome if isinstance(outcome, dict) else {"returncode": int(outcome or 0)}
        returncode = int(result.get("returncode", 1))
    except Exception as error:
        return False, f"tts_failed:{type(error).__name__}"
    if returncode != 0:
        return False, "tts_failed"
    return True, None


async def synthesize(
    text: str,
    *,
    runner: SayRunner | None = None,
    settings: dict[str, Any] | None = None,
    platform: str | None = None,
    allow_say: bool | None = None,
) -> dict[str, Any]:
    """Speak text locally via macOS ``say`` or Windows SAPI, else text-only fallback."""
    clean, redacted = validate_speak_text(text)
    active = settings if isinstance(settings, dict) else dict(DEFAULT_VOICE_SETTINGS)
    plat = _normalize_platform(platform)
    caps = detect_capabilities(platform=plat)
    if not bool(active.get("outputEnabled", True)):
        return {
            "spoken": False,
            "adapter": "disabled",
            "fallback": True,
            "reason": "voice_output_disabled",
            "chars": len(clean),
            "redacted": redacted,
            "argv": [],
        }
    if plat == "win32":
        sapi_available = any(
            item["id"] == "windows-sapi" and bool(item["available"]) for item in caps["tts"]
        )
        can_use_sapi = bool(sapi_available if allow_say is None else (allow_say and sapi_available))
        powershell = _windows_powershell() if can_use_sapi else None
        if not can_use_sapi or not powershell:
            return _fallback_result(clean, redacted, reason="windows_sapi_unavailable")
        argv = windows_sapi_argv(rate=float(active.get("rate") or 0.5), powershell_path=powershell)
        invoke = runner or _default_windows_sapi_runner
        ok, failure = await _invoke_tts(invoke, (argv, clean))
        if not ok:
            return _fallback_result(clean, redacted, reason=failure or "tts_failed")
        return {
            "spoken": True,
            "adapter": "windows-sapi",
            "fallback": False,
            "reason": "",
            "chars": len(clean),
            "redacted": redacted,
            "argv": argv,
        }
    say_available = next(
        (bool(item["available"]) for item in caps["tts"] if item["id"] == "macos-say"), False
    )
    can_use_say = bool(say_available if allow_say is None else (allow_say and say_available))
    if not can_use_say:
        return _fallback_result(clean, redacted, reason="say_unavailable")
    argv = say_argv(
        clean,
        rate=float(active.get("rate") or 0.5),
        voice_id=str(active.get("voiceId") or ""),
    )
    say_path = next((item for item in [argv[0]] if item), _SAY_PATH)
    if runner is None and say_path != "/usr/bin/say":
        return _fallback_result(clean, redacted, reason="runner_required_for_custom_say_path")
    invoke = runner or _default_say_runner
    ok, failure = await _invoke_tts(invoke, (argv,))
    if not ok:
        return _fallback_result(clean, redacted, reason=failure or "tts_failed")
    return {
        "spoken": True,
        "adapter": "macos-say",
        "fallback": False,
        "reason": "",
        "chars": len(clean),
        "redacted": redacted,
        "argv": argv,
    }
