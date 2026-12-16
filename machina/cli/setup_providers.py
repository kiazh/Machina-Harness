"""Provider defaults and authentication options shared by setup and its preview."""

from __future__ import annotations

from machina.core.provider.aliases import canonical_provider
from machina.core.provider.specs import PROVIDER_SPECS, PROVIDERS

# Providers outside PROVIDER_SPECS that still accept an API key.
_EXTRA_PROVIDER_KEYS = {
    "openrouter": "OPENROUTER_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    # Keyless local endpoints are supported; an optional key uses this name.
    "custom": "CUSTOM_API_KEY",
}

# Static fallbacks for providers whose default model lives on the provider
# class instead of PROVIDER_SPECS.
_DEFAULT_MODELS = {
    "openrouter": "openrouter/free",
    "anthropic": "claude-3-5-sonnet-20241022",
    "chatgpt": "gpt-6.1-sol",
    "copilot": "gpt-6.1-sol",
    "grok": "grok-4.7",
    "claude-code": "sonnet",
    "ollama": "llama3.1",
    "hermes": "auto",
}

#: Providers with a real ``machina auth`` subscription flow. The command is
#: also the exact human hand-off when sign-in is declined or interrupted.
SUBSCRIPTION_LOGINS: dict[str, tuple[str, str]] = {
    "chatgpt": ("machina auth chatgpt login", "ChatGPT"),
    "copilot": ("machina auth copilot login", "GitHub Copilot"),
    "grok": ("machina auth grok login", "xAI Grok"),
    "opencode-go": ("machina auth opencode login", "OpenCode Go"),
    "claude-code": ("machina auth cc login", "Claude Code"),
}


def default_model_for(provider: str, *, keep: str = "") -> str:
    """Default model id for *provider*, preserving *keep* when present."""
    if keep.strip():
        return keep.strip()
    spec = PROVIDER_SPECS.get(provider)
    if spec is not None and spec.default_model:
        return spec.default_model
    return _DEFAULT_MODELS.get(provider, "openrouter/free")


def provider_key_env(provider: str) -> str | None:
    """The env key that holds *provider*'s API key, or None when keyless.

    Only providers with a real API-key path are returned. Subscription-only
    routes (ChatGPT, Copilot, Grok, OpenCode Go) and keyless local routes
    (Ollama, Hermes) are not offered a misleading API-key prompt.
    """
    provider = canonical_provider(provider)
    if provider in _EXTRA_PROVIDER_KEYS:
        return _EXTRA_PROVIDER_KEYS[provider]
    spec = PROVIDER_SPECS.get(provider)
    if spec is not None:
        return spec.api_key_env if spec.requires_key else None
    if provider in tuple(PROVIDERS):
        return None
    try:
        from machina.security.providers import api_key_env, is_named_provider

        if is_named_provider(provider):
            return api_key_env(provider)
    except Exception:
        return None
    return None


def provider_auth_modes(provider: str) -> tuple[str, ...]:
    """Supported choices for *provider*: api-key, subscription, or neither."""
    modes: list[str] = []
    if provider_key_env(provider):
        modes.append("api-key")
    if provider in SUBSCRIPTION_LOGINS:
        modes.append("subscription")
    return tuple(modes)


def provider_connection_type(provider: str) -> str:
    """A label for how a provider is configured during setup."""
    if provider == "custom":
        return "Custom endpoint"
    modes = provider_auth_modes(provider)
    if "subscription" in modes:
        return "Subscription sign-in"
    if "api-key" in modes:
        return "API key"
    return "Local gateway or runtime"
