"""GitHub Copilot subscription model catalog — live per-account discovery.

``GET {api_base}/models`` lists the models the signed-in Copilot seat can
reach. The list is account/plan-scoped and changes often, so the picker uses
live discovery with a short in-process TTL cache, while the bundled
models.dev ``github-copilot`` snapshot stays as an offline fallback.

Wire facts verified live on 2026-12-16:

* The Copilot API accepts the VS Code identity headers
  (``User-Agent`` / ``Editor-Version`` / ``Copilot-Integration-Id``). For a
  ``ghu_`` device-flow token, :func:`machina.security.copilot_auth.resolve_session`
  exchanges it for a ``tid=…`` session token; that token is scoped to the
  identity headers and its ``endpoints.api`` host routes Individual seats to
  ``api.individual.githubcopilot.com``.
* ``X-GitHub-Api-Version: 2026-06-01`` adds per-model ``billing`` metadata:
  ``restricted_to`` plan gates (``free`` / ``edu`` / ``pro`` / ``pro_plus`` /
  ``max`` / ``business`` / ``enterprise`` / ``individual_trial``) and token
  prices. On a ``free_educational_quota`` seat, paid models are rejected with
  ``400 model_not_supported`` even when ``restricted_to`` lists ``free``, so a
  free-plan SKU only advertises zero-priced models. Legacy models carry no
  ``supported_endpoints`` and work on ``/chat/completions``.
* Models with ``policy.state == "disabled"`` need the account to accept their
  terms first; they are hidden instead of offered and then rejected.
* The Copilot provider transports Chat Completions, so only rows whose
  ``supported_endpoints`` include ``/chat/completions`` (or legacy rows with
  no endpoint list) are listed. Responses-only GPT-6 / MAI rows are omitted
  rather than offered as dead entries.
"""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

import httpx

from machina.security import copilot_auth

MODELS_TTL_SECONDS = 3600.0
_MODELS_TIMEOUT_SECONDS = 20.0
_API_VERSION = "2026-06-01"
_FREE_PLAN_PRICE_KEYS = ("input_price", "output_price")


class CopilotCatalogError(RuntimeError):
    """Typed catalog failure; the message never contains credential values."""


_cache: tuple[str, float, list[dict[str, Any]]] | None = None
_cache_lock = threading.Lock()


def clear_catalog_cache() -> None:
    """Drop the in-process Copilot catalog cache (tests and re-login)."""
    global _cache
    with _cache_lock:
        _cache = None


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _plan_tokens(sku: str) -> set[str]:
    """Plan tags a ``billing.restricted_to`` list uses for one account SKU."""
    value = str(sku or "").strip().lower()
    if not value:
        return set()
    tokens = {token for token in value.replace("-", "_").split("_") if token}
    tokens.add(value)
    if "educational" in tokens or "education" in tokens:
        tokens.add("edu")
    # ``pro_plus`` often arrives as ``pro_plus`` already; keep both halves as
    # harmless aliases if a SKU spells it differently.
    if "pro" in tokens and "plus" in tokens:
        tokens.add("pro_plus")
    if "individual" in tokens and "trial" in tokens:
        tokens.add("individual_trial")
    return tokens


def _is_free_plan(sku: str) -> bool:
    tokens = _plan_tokens(sku)
    return "free" in tokens and not ({"pro", "pro_plus", "max", "business", "enterprise"} & tokens)


def _price_restricted_to_zero(billing: dict[str, Any]) -> bool:
    """True when the model has a non-zero token price on usage-based billing."""
    prices = billing.get("token_prices")
    if not isinstance(prices, dict):
        return False
    default = prices.get("default")
    if not isinstance(default, dict):
        return False
    for key in _FREE_PLAN_PRICE_KEYS:
        value = default.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    return False


def normalize_entry(entry: Any, *, sku: str = "") -> dict[str, Any] | None:
    """One Copilot ``/models`` row as the normalized picker/routing row.

    Returns ``None`` for rows Machina cannot call (non-chat, policy-disabled,
    preview/experimental, plan-restricted, or served only on another API).
    """
    if not isinstance(entry, dict):
        return None
    model_id = entry.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    model_id = model_id.strip()
    capabilities = entry.get("capabilities")
    caps = capabilities if isinstance(capabilities, dict) else {}
    if str(caps.get("type") or "chat") != "chat":
        return None
    policy = entry.get("policy")
    if isinstance(policy, dict) and str(policy.get("state") or "").lower() == "disabled":
        return None
    if entry.get("preview") is True:
        return None
    endpoints = entry.get("supported_endpoints")
    if isinstance(endpoints, list) and endpoints and "/chat/completions" not in endpoints:
        return None
    supports = caps.get("supports")
    support_map = supports if isinstance(supports, dict) else {}
    if support_map.get("tool_calls") is False:
        return None
    billing = entry.get("billing")
    billing_map = billing if isinstance(billing, dict) else {}
    restricted = billing_map.get("restricted_to")
    if isinstance(restricted, list) and restricted and sku:
        allowed = {str(item).strip().lower() for item in restricted if str(item).strip()}
        if allowed and not (_plan_tokens(sku) & allowed):
            return None
    if sku and _is_free_plan(sku) and _price_restricted_to_zero(billing_map):
        return None
    limits = caps.get("limits")
    limit_map = limits if isinstance(limits, dict) else {}
    context = _optional_int(limit_map.get("max_context_window_tokens")) or _optional_int(
        limit_map.get("max_prompt_tokens")
    )
    if context is None:
        return None
    output = _optional_int(limit_map.get("max_output_tokens"))
    raw_efforts = support_map.get("reasoning_effort")
    efforts = (
        [str(item).strip() for item in raw_efforts if isinstance(item, str) and item.strip()]
        if isinstance(raw_efforts, list)
        else []
    )
    vendor = str(entry.get("vendor") or "").strip()
    return {
        "id": model_id,
        "displayName": str(entry.get("name") or model_id).strip() or model_id,
        "description": vendor,
        "efforts": efforts,
        "contextWindow": context,
        "maxOutputTokens": output,
        "family": str(caps.get("family") or ""),
        "tools": bool(support_map.get("tool_calls", True)),
        "reasoning": bool(efforts or support_map.get("adaptive_thinking")),
        "releaseDate": "",
        "source": "copilot",
    }


def normalize_payload(payload: Any, *, sku: str = "") -> list[dict[str, Any]]:
    """Normalize a ``GET /models`` payload into bounded picker rows."""
    if isinstance(payload, dict):
        data = payload.get("data")
    elif isinstance(payload, list):
        data = payload
    else:
        return []
    if not isinstance(data, list):
        return []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in data:
        row = normalize_entry(entry, sku=sku)
        if row is None or row["id"] in seen:
            continue
        seen.add(row["id"])
        rows.append(row)
    return rows


#: Offline fallback rows: legacy Chat Completions models every Copilot seat
#: can call. The picker paints these on a cold process before live discovery;
#: modern /responses-only and plan-gated ids are intentionally absent.
FALLBACK_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "gpt-4o",
        "displayName": "GPT-4o",
        "description": "Azure OpenAI",
        "efforts": [],
        "contextWindow": 128_000,
        "maxOutputTokens": 4_096,
        "family": "gpt-4o",
        "tools": True,
        "reasoning": False,
        "releaseDate": "",
        "source": "fallback",
    },
    {
        "id": "gpt-4o-mini",
        "displayName": "GPT-4o mini",
        "description": "Azure OpenAI",
        "efforts": [],
        "contextWindow": 128_000,
        "maxOutputTokens": 4_096,
        "family": "gpt-4o-mini",
        "tools": True,
        "reasoning": False,
        "releaseDate": "",
        "source": "fallback",
    },
    {
        "id": "gpt-4.1",
        "displayName": "GPT-4.1",
        "description": "Azure OpenAI",
        "efforts": [],
        "contextWindow": 128_000,
        "maxOutputTokens": 16_384,
        "family": "gpt-4.1",
        "tools": True,
        "reasoning": False,
        "releaseDate": "",
        "source": "fallback",
    },
    {
        "id": "gpt-4",
        "displayName": "GPT-4",
        "description": "Azure OpenAI",
        "efforts": [],
        "contextWindow": 32_768,
        "maxOutputTokens": 4_096,
        "family": "gpt-4",
        "tools": True,
        "reasoning": False,
        "releaseDate": "",
        "source": "fallback",
    },
)


def fallback_models() -> list[dict[str, Any]]:
    """Bundled offline fallback rows (Chat Completions-safe Copilot models)."""
    return [dict(row) for row in FALLBACK_MODELS]


def cached_models(
    *, include_stale: bool = False, now: float | None = None
) -> list[dict[str, Any]] | None:
    """In-process live cache rows, or ``None`` when empty/expired."""
    with _cache_lock:
        cached = _cache
    if cached is None:
        return None
    _key, stored_at, rows = cached
    stamp = time.time() if now is None else float(now)
    if not include_stale and stamp - stored_at >= MODELS_TTL_SECONDS:
        return None
    return [dict(row) for row in rows]


def _remember(key: str, rows: list[dict[str, Any]], *, now: float) -> None:
    global _cache
    with _cache_lock:
        _cache = (key, now, [dict(row) for row in rows])


def fetch_models(
    *,
    client: httpx.Client | None = None,
    force: bool = False,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Live per-account Copilot catalog (TTL-cached); raises when unavailable."""
    stamp = time.time() if now is None else float(now)
    tokens = copilot_auth.resolve_tokens()
    raw = str(tokens.get("token") or "").strip()
    if not raw:
        raise CopilotCatalogError("not signed in to Copilot")
    session = copilot_auth.resolve_session(
        tokens,
        headers=copilot_auth.identity_headers(),
        client=client,
        now=stamp,
        force=force,
    )
    api_base = str(session.get("api_base") or copilot_auth.DEFAULT_API_BASE_URL).rstrip("/")
    cache_key = hashlib.sha256(f"{raw}|{api_base}|{session.get('sku') or ''}".encode()).hexdigest()[
        :16
    ]
    if not force:
        with _cache_lock:
            cached = _cache
        if cached is not None and cached[0] == cache_key and stamp - cached[1] < MODELS_TTL_SECONDS:
            return [dict(row) for row in cached[2]]
    headers = {
        "Authorization": f"Bearer {session.get('token') or raw}",
        "Accept": "application/json",
        "X-GitHub-Api-Version": _API_VERSION,
        **copilot_auth.identity_headers(),
    }
    owns = client is None
    http = client or httpx.Client(timeout=_MODELS_TIMEOUT_SECONDS)
    try:
        response = http.get(
            f"{api_base}/models",
            headers=headers,
            timeout=_MODELS_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            raise CopilotCatalogError(f"Copilot catalog returned HTTP {response.status_code}")
        rows = normalize_payload(response.json(), sku=str(session.get("sku") or ""))
        if not rows:
            raise CopilotCatalogError("Copilot catalog returned no usable chat models")
    except CopilotCatalogError:
        raise
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise CopilotCatalogError(
            f"Copilot catalog request failed ({type(exc).__name__})"
        ) from None
    finally:
        if owns:
            http.close()
    _remember(cache_key, rows, now=stamp)
    return [dict(row) for row in rows]
