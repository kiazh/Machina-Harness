"""GitHub Copilot subscription credentials — device flow + ``gh`` import.

Machina can run turns on a GitHub Copilot seat against the same public API the
Copilot CLI/VS Code use (``https://api.githubcopilot.com``). The credential is
a GitHub user token (``gho_`` / ``ghu_`` / fine-grained ``github_pat_``); the
API accepts it directly as a Bearer token. For GitHub App user tokens from the
device flow (``ghu_``), :func:`resolve_session` performs the short-lived
session-token exchange at ``api.github.com/copilot_internal/v2/token`` so the
API honors the VS Code identity headers and model entitlement. OAuth-app
tokens and fine-grained PATs keep using the raw bearer token. Tokens live
in ``~/.machina/auth/copilot.json`` (0600, atomic replace);
``import_from_gh_cli`` reads the token ``gh auth token`` already holds
(read-only; the keyring is never modified).

The interactive login is GitHub's standard device flow with VS Code's public
GitHub App client id (published in OSS; the same id the reference Hermes
implementation uses), so no browser listener and no client secret are needed.
A logout bumps the store's authentication generation, so a device
authorization completing afterwards writes nothing.

No token value is ever logged or embedded in an error message; callers get
:class:`CopilotAuthError` with a stable ``code`` and an actionable hint.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from machina.core.config import config
from machina.core.exceptions import ProviderError
from machina.security import store_fence
from machina.security.secrets import remember_secret_value

# VS Code's public GitHub App client id (device flow; no secret).
COPILOT_CLIENT_ID = "Iv1.b507a08c87ecfe98"
DEVICE_CODE_URL = "https://github.com/login/device/code"
ACCESS_TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"
TOKEN_EXCHANGE_URL = "https://api.github.com/copilot_internal/v2/token"
DEFAULT_API_BASE_URL = "https://api.githubcopilot.com"
# VS Code Copilot Chat identity headers. The session token returned by the
# exchange is scoped to these; the Copilot provider sends the same values.
COPILOT_USER_AGENT = "GitHubCopilotChat/0.26.7"
COPILOT_EDITOR_VERSION = "vscode/1.104.1"
COPILOT_INTEGRATION_ID = "vscode-chat"
DEVICE_SCOPE = "read:user"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
DEVICE_POLL_INTERVAL = 5.0
DEVICE_POLL_SAFETY_MARGIN = 3.0
DEVICE_POLL_MAX_WAIT = 60.0
DEFAULT_DEVICE_TIMEOUT = 300.0

# Token families the Copilot API exchanges; classic PATs (ghp_*) are rejected.
# Public module-level constant kept for operators/tests even though the
# classifier below spells the prefixes out (see the guardrail: public surface
# is API, not dead code).
SUPPORTED_PREFIXES = ("gho_", "ghu_", "github_pat_")

AUTH_FILE_ENV = "MACHINA_COPILOT_AUTH_FILE"
LOGIN_HINT = "run `gh auth login` (then `machina auth copilot login --import`) or `machina auth copilot login`"
_STORE_FIELDS = ("token", "account", "token_family", "last_refresh")
_DEFAULT_TIMEOUT = 20.0


class CopilotAuthError(ProviderError):
    """Typed Copilot auth failure. Carries a stable ``code``, never tokens."""

    def __init__(self, message: str, *, code: str = "copilot_auth_error") -> None:
        super().__init__(message)
        self.code = code


def auth_path() -> Path:
    """Resolve the Machina Copilot token file without touching the disk."""
    override = os.environ.get(AUTH_FILE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    home = ""
    with suppress(Exception):
        home = str(config.get("machina_home") or "")
    root = Path(home).expanduser() if home else Path.home() / ".machina"
    return root / "auth" / "copilot.json"


def credential_generation(path: str | Path | None = None) -> int:
    """Current authentication generation for the store (see ``store_fence``).

    Captured before a device flow starts; a logout bumps it, and
    :func:`publish_device_token` then refuses to publish.
    """
    target = Path(path) if path is not None else auth_path()
    return store_fence.credential_generation(target)


def _utc_now_z() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def token_family(token: Any) -> str:
    """Classify a GitHub token: ``gho``, ``ghu``, ``pat``, ``classic`` or ``unknown``."""
    value = str(token or "").strip()
    if value.startswith("gho_"):
        return "gho"
    if value.startswith("ghu_"):
        return "ghu"
    if value.startswith("github_pat_"):
        return "pat"
    if value.startswith("ghp_"):
        return "classic"
    return "unknown"


def validate_token(token: str) -> tuple[bool, str]:
    """Usability of a GitHub token with the Copilot API (hermes parity)."""
    value = str(token or "").strip()
    if not value:
        return False, "empty token"
    family = token_family(value)
    if family == "classic":
        return False, (
            "classic personal access tokens (ghp_*) are not supported by the Copilot API; "
            "use `gh auth login` (gho_*), the device flow, or a fine-grained github_pat_*"
        )
    if family == "unknown":
        return False, (
            "unsupported GitHub token format for Copilot; expected gho_*, ghu_* or github_pat_*"
        )
    return True, "ok"


def _normalize_store(raw: Any) -> dict[str, Any] | None:
    """Shape a stored payload into the Machina token dict."""
    if not isinstance(raw, dict):
        return None
    token = raw.get("token") or raw.get("access_token")
    if not isinstance(token, str) or not token.strip():
        return None
    value = token.strip()
    account = raw.get("account")
    last_refresh = raw.get("last_refresh")
    return {
        "token": value,
        "account": account.strip() if isinstance(account, str) and account.strip() else None,
        "token_family": token_family(value),
        "last_refresh": str(last_refresh) if isinstance(last_refresh, str) else None,
    }


def load_tokens(path: str | Path | None = None) -> dict[str, Any] | None:
    """Read the Machina token store; None when absent or unusable."""
    target = Path(path) if path is not None else auth_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    normalized = _normalize_store(raw)
    if normalized is not None:
        remember_secret_value(normalized["token"])
    return normalized


def save_tokens(tokens: dict[str, Any], path: str | Path | None = None) -> Path:
    """Atomically write the token store with 0600 permissions."""
    target = Path(path) if path is not None else auth_path()
    normalized = _normalize_store(tokens) or {}
    remember_secret_value(normalized.get("token", ""))
    for field in _STORE_FIELDS:
        normalized.setdefault(field, None)
    if not normalized.get("last_refresh"):
        normalized["last_refresh"] = _utc_now_z()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        store_fence.chmod_temp_file(fd, tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(normalized, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        os.chmod(target, 0o600)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise
    return target


# ---------------------------------------------------------------------------
# gh CLI import (read-only: `gh auth token`)
# ---------------------------------------------------------------------------


_GH_PROBE_TTL_SECONDS = 15.0
_gh_probe_cache: tuple[float, str | None] | None = None
_gh_probe_lock = threading.Lock()


def _probe_gh_token(*, force: bool = False) -> str | None:
    """Token from ``gh auth token``; the gh store itself is never modified.

    The probe runs with ``GITHUB_TOKEN``/``GH_TOKEN`` stripped (so gh cannot
    short-circuit on an env token) and with prompts disabled, bounded by a
    5 second timeout.

    ``gh auth token`` costs ~100 ms on Windows. ``/auth`` opens several status
    probes at once, so a short cache keeps repeated menus responsive without
    turning the status into a token store. ``force=True`` bypasses that cache
    for an explicit ``import-gh`` request.
    """
    global _gh_probe_cache
    with _gh_probe_lock:
        now = time.monotonic()
        if (
            not force
            and _gh_probe_cache is not None
            and now - _gh_probe_cache[0] < _GH_PROBE_TTL_SECONDS
        ):
            return _gh_probe_cache[1]
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"GITHUB_TOKEN", "GH_TOKEN"}
        }
        env.setdefault("GH_PROMPT_DISABLED", "1")
        env.setdefault("GH_NO_UPDATE_NOTIFIER", "1")
        try:
            result = subprocess.run(
                ["gh", "auth", "token"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                env=env,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):
            _gh_probe_cache = (time.monotonic(), None)
            return None
        token = result.stdout.strip() if result.returncode == 0 else None
        _gh_probe_cache = (time.monotonic(), token or None)
        return _gh_probe_cache[1]


def fetch_account(
    token: str, *, client: httpx.Client | None = None, timeout: float = _DEFAULT_TIMEOUT
) -> str | None:
    """Best-effort GitHub login for *token* (display metadata only)."""
    http, owns_client = _client_or_new(client, timeout)
    try:
        response = http.get(
            USER_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "machina",
            },
        )
        if response.status_code != 200:
            return None
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if owns_client:
            http.close()
    login = payload.get("login") if isinstance(payload, dict) else None
    return login.strip() if isinstance(login, str) and login.strip() else None


def import_from_gh_cli(
    *,
    path: str | Path | None = None,
    force: bool = False,
    fetch_login: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any] | None:
    """Copy the token ``gh auth token`` holds into the Machina store.

    The gh credential store is only read. Existing Machina tokens win unless
    *force* is set. A token gh holds that the Copilot API cannot use (a
    classic PAT) raises the typed error instead of storing something broken.

    Publication is fenced like the device path: the authentication generation
    (and a store-content snapshot) is captured before the slow ``gh`` probe /
    account lookup, and the publish happens under the store lock only when
    the generation is unchanged, the store was not removed out of band, and
    (unless *force*) no credential appeared meanwhile. A logout racing the
    import therefore stays removed, and a device login completing mid-import
    is not overwritten. A re-import issued *after* the logout/login captures
    the new generation and still succeeds, so intentional re-import is
    preserved. A logout racing the publish gate itself (``fenced_logout``
    does not take the store lock) undoes our own write and reports no import.
    """
    target = Path(path) if path is not None else auth_path()
    generation = store_fence.credential_generation(target)
    snapshot = store_fence.store_fingerprint(target)
    token = _probe_gh_token(force=True)
    if not token:
        return None
    valid, message = validate_token(token)
    if not valid:
        raise CopilotAuthError(
            f"the token from `gh auth token` is not usable with Copilot: {message}",
            code="copilot_token_unsupported",
        )
    account = fetch_account(token, client=client) if fetch_login else None
    with store_fence.store_lock(target):
        if store_fence.credential_generation(target) != generation:
            # A logout invalidated this store while the import was reading
            # the gh credential: never republish revoked credentials.
            return None
        was_present, _ = snapshot
        now_present, _ = store_fence.store_fingerprint(target)
        if was_present and not now_present:
            # The store was removed out of band without a generation bump;
            # that state is indistinguishable from a revocation.
            return None
        if not force and load_tokens(target) is not None:
            # A newer credential (e.g. a device login that completed while
            # the probe was in flight) won; the stale import stays out.
            return None
        save_tokens({"token": token, "account": account}, target)
        published = load_tokens(target)
        if store_fence.credential_generation(target) != generation:
            # A logout raced the publish gate itself: undo our own write so
            # the store stays removed.
            if published is not None and published.get("token") == str(token).strip():
                with suppress(FileNotFoundError):
                    target.unlink()
            return None
        return published


def logout(*, path: str | Path | None = None) -> bool:
    """Remove the Machina token store and fence in-flight authentication work.

    The generation is bumped (durably, next to the store) before the unlink,
    so a device flow completing after a logout writes nothing. The gh CLI's
    credential store is never touched: the next resolution re-imports it.
    Returns True when a store existed and was removed.
    """
    target = Path(path) if path is not None else auth_path()
    return store_fence.fenced_logout(target)


def status(*, path: str | Path | None = None, probe_gh: bool = True) -> dict[str, Any]:
    """Read-only status: signed in?, token family, account, source. Never tokens.

    ``probe_gh`` runs ``gh auth token`` when no Machina store exists, so the
    status is honest before the first call; it never imports.
    """
    result: dict[str, Any] = {
        "signed_in": False,
        "source": None,
        "token_family": None,
        "account": None,
        "last_refresh": None,
    }
    tokens = load_tokens(path)
    source = "machina"
    if tokens is None and probe_gh:
        token = _probe_gh_token()
        if token:
            tokens = _normalize_store({"token": token})
            source = "gh"
    if tokens is None:
        return result
    result.update(
        signed_in=True,
        source=source,
        token_family=tokens.get("token_family"),
        account=tokens.get("account"),
        last_refresh=tokens.get("last_refresh"),
    )
    return result


# ---------------------------------------------------------------------------
# Device flow (GitHub OAuth 2.0 device authorization grant)
# ---------------------------------------------------------------------------


def _client_or_new(client: httpx.Client | None, timeout: float) -> tuple[httpx.Client, bool]:
    if client is not None:
        return client, False
    return httpx.Client(
        timeout=httpx.Timeout(float(timeout), connect=min(10.0, float(timeout)))
    ), True


def _form_headers() -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "machina",
    }


def device_flow_start(
    *,
    client: httpx.Client | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Request a device + user code; returns the fields the CLI displays."""
    http, owns_client = _client_or_new(client, timeout)
    try:
        response = http.post(
            DEVICE_CODE_URL,
            headers=_form_headers(),
            content=urlencode({"client_id": COPILOT_CLIENT_ID, "scope": DEVICE_SCOPE}),
        )
    except httpx.HTTPError as exc:
        raise CopilotAuthError(
            f"GitHub device authorization could not reach {DEVICE_CODE_URL} "
            f"({type(exc).__name__}); retry when the network is available",
            code="copilot_device_unreachable",
        ) from exc
    finally:
        if owns_client:
            http.close()
    if response.status_code != 200:
        raise CopilotAuthError(
            f"GitHub device authorization failed (HTTP {response.status_code}).",
            code="copilot_device_failed",
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise CopilotAuthError(
            "GitHub device authorization returned invalid JSON.",
            code="copilot_device_invalid_json",
        ) from exc
    if (
        not isinstance(payload, dict)
        or not payload.get("device_code")
        or not payload.get("user_code")
    ):
        raise CopilotAuthError(
            "GitHub device authorization response was missing device_code/user_code.",
            code="copilot_device_missing_fields",
        )
    return payload


def device_flow_poll(
    device_code: str,
    *,
    interval: float = DEVICE_POLL_INTERVAL,
    timeout: float = DEFAULT_DEVICE_TIMEOUT,
    client: httpx.Client | None = None,
    sleep: Any = time.sleep,
) -> str:
    """Poll the access-token endpoint until the user authorizes or it expires."""
    http, owns_client = _client_or_new(client, _DEFAULT_TIMEOUT)
    deadline = time.monotonic() + max(1.0, float(timeout))
    wait = max(1.0, float(interval)) + DEVICE_POLL_SAFETY_MARGIN
    try:
        while time.monotonic() < deadline:
            sleep_left = min(wait, max(0.0, deadline - time.monotonic()))
            while sleep_left > 0:
                piece = min(sleep_left, DEVICE_POLL_MAX_WAIT, max(0.0, deadline - time.monotonic()))
                if piece <= 0:
                    break
                sleep(piece)
                sleep_left -= piece
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = http.post(
                    ACCESS_TOKEN_URL,
                    timeout=min(_DEFAULT_TIMEOUT, remaining),
                    headers=_form_headers(),
                    content=urlencode(
                        {
                            "client_id": COPILOT_CLIENT_ID,
                            "device_code": device_code,
                            "grant_type": DEVICE_GRANT_TYPE,
                        }
                    ),
                )
            except httpx.HTTPError:
                continue
            try:
                payload = response.json()
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            token = payload.get("access_token")
            if isinstance(token, str) and token.strip():
                valid, message = validate_token(token)
                if not valid:
                    raise CopilotAuthError(
                        f"GitHub returned a token the Copilot API cannot use: {message}",
                        code="copilot_token_unsupported",
                    )
                return token.strip()
            error = str(payload.get("error") or "")
            if error == "slow_down":
                server_interval = payload.get("interval")
                if isinstance(server_interval, (int, float)) and server_interval > 0:
                    wait = float(server_interval)
                else:
                    wait += 5.0
            elif error in ("expired_token", "access_denied"):
                raise CopilotAuthError(
                    f"GitHub device authorization {error.replace('_', ' ')}; run the login again",
                    code=f"copilot_device_{error}",
                )
            elif error and error != "authorization_pending":
                raise CopilotAuthError(
                    f"GitHub device authorization failed: {error}",
                    code="copilot_device_failed",
                )
    finally:
        if owns_client:
            http.close()
    raise CopilotAuthError(
        "GitHub device authorization timed out; run the login again",
        code="copilot_device_timeout",
    )


def _device_cancelled() -> CopilotAuthError:
    return CopilotAuthError(
        "GitHub device authorization was cancelled by a logout; run the login again",
        code="copilot_auth_cancelled",
    )


def publish_device_token(
    token: str,
    *,
    account: str | None,
    generation: int,
    path: str | Path | None = None,
) -> dict[str, Any]:
    """Persist a device-flow token, fenced against a concurrent logout.

    The caller captures :func:`credential_generation` before the device flow
    starts; a logout bumps it, so a flow completing afterwards raises
    ``copilot_auth_cancelled`` and writes nothing.
    """
    target = Path(path) if path is not None else auth_path()
    with store_fence.store_lock(target):
        if store_fence.credential_generation(target) != generation:
            raise _device_cancelled()
        save_tokens({"token": token, "account": account}, target)
        published = load_tokens(target)
        if store_fence.credential_generation(target) != generation:
            # A logout raced the publish gate: undo our own write so the
            # store stays removed.
            if published is not None and published.get("token") == str(token).strip():
                with suppress(FileNotFoundError):
                    target.unlink()
            raise _device_cancelled()
        assert published is not None  # the atomic save above just wrote it
        return published


def resolve_tokens(
    *,
    path: str | Path | None = None,
    import_when_missing: bool = True,
) -> dict[str, Any]:
    """Provider-facing credential resolution: store -> gh CLI import.

    Raises :class:`CopilotAuthError` with the login hint when nothing usable
    is available. There is no refresh: the GitHub token is long-lived, and a
    revoked one surfaces as a typed 401 from the API call.
    """
    target = Path(path) if path is not None else auth_path()
    tokens = load_tokens(target)
    if tokens is None and import_when_missing:
        tokens = import_from_gh_cli(path=target)
    if tokens is None:
        raise CopilotAuthError(
            "not signed in to Copilot: no Machina token store and no gh CLI "
            f"credential found; {LOGIN_HINT}",
            code="copilot_auth_missing",
        )
    valid, message = validate_token(tokens["token"])
    if not valid:
        raise CopilotAuthError(
            f"the stored Copilot credential is unusable: {message}; {LOGIN_HINT}",
            code="copilot_token_unsupported",
        )
    return tokens


# ---------------------------------------------------------------------------
# Copilot session token (VS Code identity-scoped access)
# ---------------------------------------------------------------------------

_SESSION_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SESSION_CACHE_LOCK = threading.Lock()
_SESSION_REFRESH_SKEW_SECONDS = 60.0
_SESSION_FAILURE_TTL_SECONDS = 60.0


def identity_headers() -> dict[str, str]:
    """The VS Code Copilot Chat identity headers tied to the session token."""
    return {
        "User-Agent": COPILOT_USER_AGENT,
        "Editor-Version": COPILOT_EDITOR_VERSION,
        "Copilot-Integration-Id": COPILOT_INTEGRATION_ID,
    }


def clear_session_cache() -> None:
    """Drop cached Copilot session tokens (tests and reconfiguration)."""
    with _SESSION_CACHE_LOCK:
        _SESSION_CACHE.clear()


def _configured_base_url() -> str:
    return (
        os.environ.get("MACHINA_COPILOT_BASE_URL", "").strip().rstrip("/") or DEFAULT_API_BASE_URL
    )


def resolve_session(
    tokens: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    base_url: str = "",
    client: httpx.Client | None = None,
    now: float | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Resolve the bearer token + API base to use for a Copilot request.

    GitHub App user tokens from the device flow (``ghu_``) exchange for a
    short-lived ``tid=…`` session token whose model entitlement follows the
    VS Code identity headers; raw ``ghu_`` tokens are classified as the
    ``copilot-language-server`` integrator and rejected for several current
    models. OAuth-app tokens (``gho_``) and fine-grained PATs are sent raw —
    the exchange only accepts ``ghu_``.

    Returns ``{"token", "api_base", "sku", "session", "expires_at"}``. The
    exchange is best-effort: any failure (offline, 4xx) falls back to the raw
    token and configured base so existing flows keep working. Never logs or
    embeds the token value.
    """
    raw = str(tokens.get("token") or "").strip()
    override_base = str(base_url or "").strip().rstrip("/")
    fallback_base = override_base or _configured_base_url()
    result: dict[str, Any] = {
        "token": raw,
        "api_base": fallback_base,
        "sku": "",
        "session": False,
        "expires_at": None,
    }
    if not raw or token_family(raw) != "ghu":
        return result
    identity = dict(headers or identity_headers())
    stamp = time.time() if now is None else float(now)
    key = hashlib.sha256(
        (
            raw
            + "|"
            + fallback_base
            + "|"
            + "|".join(f"{name}:{identity.get(name, '')}" for name in sorted(identity))
        ).encode("utf-8")
    ).hexdigest()
    with _SESSION_CACHE_LOCK:
        cached = _SESSION_CACHE.get(key)
    if cached is not None and not force and stamp < cached[0]:
        return dict(cached[1])
    failure_until = stamp + _SESSION_FAILURE_TTL_SECONDS
    try:
        request_headers = {"Authorization": f"token {raw}", "Accept": "application/json"}
        request_headers.update(identity)
        if client is not None:
            response = client.get(TOKEN_EXCHANGE_URL, headers=request_headers, timeout=10.0)
        else:
            with httpx.Client(timeout=10.0) as http:
                response = http.get(TOKEN_EXCHANGE_URL, headers=request_headers)
        if response.status_code != 200:
            raise CopilotAuthError(
                f"Copilot session exchange returned HTTP {response.status_code}",
                code="copilot_session_exchange_failed",
            )
        payload = response.json()
        session_token = str(payload.get("token") or "").strip() if isinstance(payload, dict) else ""
        if not session_token:
            raise CopilotAuthError(
                "Copilot session exchange returned no token",
                code="copilot_session_exchange_invalid",
            )
        expires_raw = payload.get("expires_at")
        try:
            expires_at = float(expires_raw)
        except (TypeError, ValueError):
            expires_at = stamp + 3600.0
        endpoints = payload.get("endpoints")
        api_base = fallback_base
        if not override_base:
            candidate = endpoints.get("api") if isinstance(endpoints, dict) else None
            if isinstance(candidate, str) and candidate.strip():
                api_base = candidate.strip().rstrip("/")
        resolved = {
            "token": session_token,
            "api_base": api_base,
            "sku": str(payload.get("sku") or ""),
            "session": True,
            "expires_at": expires_at,
        }
        with _SESSION_CACHE_LOCK:
            _SESSION_CACHE[key] = (
                max(expires_at - _SESSION_REFRESH_SKEW_SECONDS, stamp + 1.0),
                resolved,
            )
        return dict(resolved)
    except Exception:
        with _SESSION_CACHE_LOCK:
            _SESSION_CACHE[key] = (failure_until, result)
        return dict(result)
