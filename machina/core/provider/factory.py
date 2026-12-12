"""Provider factory — map a provider name to a configured transport."""

from __future__ import annotations

import uuid
from copy import copy

from machina.core.config import config
from machina.core.exceptions import ValidationError
from machina.core.provider.aliases import canonical_provider
from machina.core.provider.anthropic import AnthropicProvider
from machina.core.provider.base import LLMProvider
from machina.core.provider.chatgpt import ChatGPTProvider
from machina.core.provider.copilot import CopilotProvider
from machina.core.provider.direct import DirectProvider
from machina.core.provider.grok import GrokProvider
from machina.core.provider.ollama import OllamaProvider
from machina.core.provider.openrouter import OpenRouterProvider
from machina.core.provider.specs import PROVIDER_SPECS, ProviderSpec, provider_names


def _custom_provider(model: str | None, reasoning_effort: str | None) -> LLMProvider:
    """Any OpenAI-compatible endpoint: CUSTOM_BASE_URL + optional CUSTOM_API_KEY.

    Keyless is a supported mode (local LM Studio/vLLM/llama.cpp servers and
    the Hermes loopback proxy all accept unauthenticated requests), so the
    dynamic spec sets ``requires_key=False``. Deliberately absent from
    PROVIDER_SPECS: it is built per call from config, not a fixed vendor.
    """
    base_url = str(config.get("custom_base_url") or "").strip()
    if not base_url:
        raise ValidationError(
            "custom provider requires custom_base_url (set the CUSTOM_BASE_URL env var)"
        )
    if not model:
        raise ValidationError(
            "custom provider requires a model id (pass --model or set MACHINA_MODEL)"
        )
    spec = ProviderSpec(
        name="custom",
        base_url=base_url,
        api_key_env="CUSTOM_API_KEY",
        default_model=model,
        description="Custom OpenAI-compatible endpoint",
        requires_key=False,
    )
    return DirectProvider(spec, model=model, reasoning_effort=reasoning_effort)


def _hermes_provider(model: str | None, reasoning_effort: str | None) -> LLMProvider:
    """Detect/start the Hermes loopback proxy and build its OpenAI client."""
    from machina.core import hermes_proxy

    ok, message = hermes_proxy.start(wait=True)
    if not ok:
        raise ValidationError(message)
    resolved = model or hermes_proxy.default_model()
    # Legacy Hermes catalogs used a `:free` suffix that the current gateway
    # omits. Keep the same family instead of failing an old saved session.
    if resolved.endswith(":free"):
        rows = hermes_proxy.cached_models() or []
        ids = {str(row.get("id") or "") for row in rows if row.get("id")}
        base = resolved.removesuffix(":free")
        if resolved not in ids and base in ids:
            resolved = base
    spec = ProviderSpec(
        name="hermes",
        base_url=hermes_proxy.base_url(),
        api_key_env="HERMES_PROXY_API_KEY",
        default_model=resolved,
        description="Hermes local proxy (Nous Portal / xAI OAuth)",
        requires_key=False,
        reasoning="openai",
    )
    # The proxy attaches the OAuth credential upstream and accepts any local
    # bearer; HERMES_PROXY_API_KEY is only needed for a user-fronted token
    # check.
    local_key = str(config.get("hermes_proxy_api_key") or "").strip() or "machina"
    return DirectProvider(
        spec,
        api_key=local_key,
        model=resolved,
        reasoning_effort=reasoning_effort,
    )


def _named_provider(
    name: str, model: str | None, reasoning_effort: str | None
) -> LLMProvider | None:
    """User-added named provider from the security store (None when absent).

    Same OpenAI-compatible transport as ``custom``, but with a persisted
    name/base URL and its model catalog pulled from ``GET {base}/models``.
    The key is resolved through the shared secret idiom (env -> .env ->
    backend) under the store-assigned env name; keyless local endpoints are
    a supported mode, matching ``custom``.
    """
    from machina.security.providers import get_provider_entry, resolve_provider_key

    entry = get_provider_entry(name)
    if entry is None:
        return None
    resolved_model = model or str(entry.get("default_model") or "") or _first_known_model(entry)
    if not resolved_model:
        raise ValidationError(
            f"provider {name!r} has no known model yet; refresh its catalog "
            f"(/provider add or /models) or pass an explicit model id"
        )
    spec = ProviderSpec(
        name=name,
        base_url=str(entry.get("base_url") or ""),
        api_key_env=str(entry.get("api_key_env") or ""),
        default_model=resolved_model,
        description="User-added OpenAI-compatible provider",
        requires_key=False,
    )
    key = resolve_provider_key(entry)
    return DirectProvider(
        spec, api_key=key or None, model=resolved_model, reasoning_effort=reasoning_effort
    )


def _first_known_model(entry: dict) -> str:
    models = entry.get("models") if isinstance(entry.get("models"), list) else []
    ids = [str(item.get("id") or "").strip() for item in models if isinstance(item, dict)]
    return next((identifier for identifier in ids if identifier), "")


def _opencode_spec() -> ProviderSpec:
    """The OpenCode Zen preset, honoring an optional base-url override."""
    spec = copy(PROVIDER_SPECS["opencode"])
    override = str(config.get("opencode_base_url") or "").strip()
    if override:
        spec.base_url = override
    return spec


def _kiro_spec() -> ProviderSpec:
    """The local Kiro gateway preset, honoring its loopback base-url override."""
    from machina.core.provider.kiro_proxy import base_url

    spec = copy(PROVIDER_SPECS["kiro"])
    spec.base_url = base_url()
    return spec


def get_provider(
    provider: str = "openrouter",
    model: str | None = None,
    reasoning_effort: str | None = None,
    read_timeout: float | None = None,
) -> LLMProvider:
    """Factory: return the configured provider.

    ``reasoning_effort`` (low|medium|high) optionally pins the reasoning depth;
    otherwise each provider falls back to the ``reasoning_effort`` config key.
    ``read_timeout`` widens the socket read budget for reasoning-heavy runs;
    it applies to direct OpenAI-compatible providers.
    """
    provider = canonical_provider(provider)
    if provider == "openrouter":
        return OpenRouterProvider(
            model=model or "openrouter/free", reasoning_effort=reasoning_effort
        )
    elif provider == "anthropic":
        return AnthropicProvider(
            model=model or AnthropicProvider.DEFAULT_MODEL, reasoning_effort=reasoning_effort
        )
    elif provider == "chatgpt":
        return ChatGPTProvider(model=model, reasoning_effort=reasoning_effort)
    elif provider == "copilot":
        # GitHub Copilot seat (GitHub token); no API key.
        return CopilotProvider(model=model, reasoning_effort=reasoning_effort)
    elif provider == "grok":
        # xAI Grok subscription tokens from the device OAuth flow.
        return GrokProvider(model=model, reasoning_effort=reasoning_effort)
    elif provider == "opencode-go":
        from machina.security import opencode_go_auth

        try:
            tokens = opencode_go_auth.resolve_tokens()
        except opencode_go_auth.OpenCodeGoAuthError as error:
            raise ValidationError(
                f"OpenCode Go is not ready: {error}. Sign in with `machina auth opencode login`."
            ) from None
        org = str(tokens.get("org_id") or "")
        if not org:
            raise ValidationError(
                "OpenCode Go account has no organization selected; "
                "run `machina auth opencode login` again."
            )
        headers = {
            "Authorization": f"Bearer {tokens['access_token']}",
            "x-org-id": org,
            "x-opencode-session": str(uuid.uuid4()),
            "x-opencode-project": "machina",
            "x-opencode-request": str(uuid.uuid4()),
            "User-Agent": "opencode/1.18.8",
        }
        return DirectProvider(
            PROVIDER_SPECS["opencode-go"],
            api_key=str(tokens["access_token"]),
            model=model or PROVIDER_SPECS["opencode-go"].default_model,
            reasoning_effort=reasoning_effort,
            extra_headers=headers,
            default_thinking=bool(config.get("agent_thinking")),
            read_timeout=read_timeout,
        )
    elif provider == "hermes":
        return _hermes_provider(model, reasoning_effort)
    elif provider == "custom":
        return _custom_provider(model, reasoning_effort)
    elif provider == "ollama":
        return OllamaProvider(model=model or "llama3.1", reasoning_effort=reasoning_effort)
    spec = PROVIDER_SPECS.get(provider)
    if spec is not None:
        api_key = None
        if provider == "opencode":
            spec = _opencode_spec()
        elif provider == "kiro":
            # The upstream Kiro login lives in the local proxy's credential
            # store. This bearer value is only the proxy's loopback password
            # (default: the documented dummy-local-only), never an AWS key.
            import machina.core.provider.kiro_proxy as kiro_proxy

            spec = _kiro_spec()
            api_key = kiro_proxy.api_key()
            # Earlier builds exposed the gateway's ``auto-kiro`` spelling.
            # Always normalize it before a saved session reaches upstream.
            if model:
                model = kiro_proxy.canonical_model_id(model)
        return DirectProvider(
            spec,
            api_key=api_key,
            model=model or spec.default_model,
            reasoning_effort=reasoning_effort,
            read_timeout=read_timeout,
        )
    named = _named_provider(provider, model, reasoning_effort)
    if named is not None:
        return named
    raise ValidationError(
        f"Unknown provider: {provider}. Choose one of: {', '.join(provider_names())}"
    )
