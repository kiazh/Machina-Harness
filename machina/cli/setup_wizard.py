"""Interactive first-run setup decisions.

The wizard asks only for choices Machina cannot infer: database ownership,
provider authentication, and optional starter connectors. It never contacts a
provider, downloads a package, starts a process, or connects to PostgreSQL
while collecting those choices.

Provider subscription sign-in is delegated to the existing ``machina auth``
callbacks after an explicit confirmation. Connector OAuth is only saved; the
human completes authorization in the TUI and the wizard never claims that a
connection succeeded.

The caller (``machina.cli.maintenance.setup``) owns .env seeding, schema
provisioning, and the final health report. This module owns the prompts,
normalization, plan, and connector persistence so those pieces stay testable.
"""

from __future__ import annotations

import copy
import os
import re
import secrets as _secrets
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import typer
from rich import box
from rich.panel import Panel
from rich.table import Table

from machina.cli import output
from machina.cli.output import console
from machina.core.config import is_configured_secret
from machina.core.provider.aliases import canonical_provider
from machina.core.provider.specs import PROVIDER_SPECS, provider_names
from machina.db.backend import (
    DB_BACKEND_ENV,
    DB_BACKENDS,
    MANAGED_DATABASE_URL,
    is_managed_database_url,
    normalize_db_backend,
)

__all__ = [
    "DB_BACKENDS",
    "DB_BACKEND_ENV",
    "ConnectorChoice",
    "WizardPlan",
    "collect_wizard_plan",
    "connector_choice",
    "default_model_for",
    "generated_secret_updates",
    "non_interactive_plan",
    "normalize_database_url",
    "normalize_provider",
    "parse_connector_selection",
    "persist_connector_choices",
    "provider_auth_modes",
    "provider_key_env",
    "summary_lines",
    "validate_gateway_url",
]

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
}


@dataclass(frozen=True)
class ConnectorChoice:
    """One catalog starter selected by the human.

    ``secret_value`` is never rendered or included in summaries; it is passed
    only to the existing environment-file writer (0600, hidden prompt).
    """

    id: str
    display_name: str
    setup_type: str
    config: dict[str, Any]
    secret_key: str = ""
    secret_value: str = field(default="", repr=False)
    env_updates: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class WizardPlan:
    """Normalized setup decisions, applied by ``machina setup``."""

    db_backend: str
    database_url: str = ""
    provider: str = ""
    model: str = ""
    provider_key_env: str = ""
    provider_key: str = field(default="", repr=False)
    auth_mode: str = "none"
    connectors: tuple[ConnectorChoice, ...] = ()

    def environment_updates(self, existing: Mapping[str, str]) -> dict[str, str]:
        """Return only changed .env values; provider keys stay out of output."""
        updates: dict[str, str] = {}

        def add(key: str, value: object) -> None:
            text = str(value or "").strip()
            if text and existing.get(key, "") != text:
                updates[key] = text

        add(DB_BACKEND_ENV, self.db_backend)
        add("DATABASE_URL", self.database_url)
        if self.provider:
            add("MACHINA_PROVIDER", self.provider)
            add("MACHINA_MODEL", self.model)
        if self.provider_key_env and self.provider_key:
            add(self.provider_key_env, self.provider_key)
        return updates


def normalize_provider(value: str) -> str:
    """Canonicalize and validate a provider name against ``provider_names()``."""
    normalized = canonical_provider(value)
    names = tuple(provider_names())
    if normalized not in names:
        raise ValueError(f"unknown provider {value!r}; choose one of: {', '.join(names)}")
    return normalized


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


def normalize_auth_mode(value: str, provider: str) -> str:
    """Normalize an authentication answer for *provider*."""
    aliases = {
        "key": "api-key",
        "api": "api-key",
        "apikey": "api-key",
        "login": "subscription",
        "oauth": "subscription",
        "existing": "none",
        "environment": "none",
        "none": "none",
    }
    raw = value.strip().lower().replace("_", "-")
    normalized = aliases.get(raw, raw)
    modes = provider_auth_modes(provider)
    if normalized == "none" and not modes:
        return "none"
    if normalized not in modes:
        accepted = "|".join(modes) or "none"
        raise ValueError(f"authentication for {provider} must be {accepted}")
    return normalized


def subscription_signed_in(provider: str) -> bool:
    """Local-only credential check; never refreshes, contacts, or prompts."""
    try:
        if provider == "chatgpt":
            from machina.security import chatgpt_auth

            return chatgpt_auth.load_tokens() is not None
        if provider == "copilot":
            from machina.security import copilot_auth

            return copilot_auth.load_tokens() is not None
        if provider == "grok":
            from machina.security import grok_auth

            return grok_auth.load_tokens() is not None
        if provider == "opencode-go":
            from machina.security import opencode_go_auth

            return opencode_go_auth.load_tokens() is not None
    except Exception:
        return False
    return False


def _run_subscription_login(provider: str) -> bool:
    """Run the existing ``machina auth`` flow, then verify local credentials.

    This intentionally calls the same Typer callbacks the CLI exposes rather
    than reimplementing OAuth. A failed/interrupted flow returns False; the
    caller prints the exact retry command and never reports success.
    """
    from machina.cli import auth as auth_cli

    try:
        if provider == "chatgpt":
            auth_cli.login(
                no_browser=False,
                timeout=auth_cli.DEFAULT_TIMEOUT_SECONDS,
                import_codex=False,
            )
        elif provider == "copilot":
            auth_cli.copilot_login(
                import_gh=False,
                timeout=auth_cli.DEFAULT_DEVICE_TIMEOUT_SECONDS,
            )
        elif provider == "grok":
            auth_cli.grok_login(no_browser=False, timeout=300.0)
        elif provider == "opencode-go":
            auth_cli.opencode_login(
                no_browser=False,
                timeout=auth_cli.DEFAULT_DEVICE_TIMEOUT_SECONDS,
            )
        else:
            return False
    except typer.Exit as error:
        if error.exit_code not in (0, None):
            return False
    except Exception:
        return False
    return subscription_signed_in(provider)


def normalize_database_url(value: str) -> str:
    """Validate the documented PostgreSQL URL shape without connecting."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("DATABASE_URL is required")
    try:
        parsed = urlparse(text)
        _ = parsed.port
    except ValueError:
        raise ValueError("DATABASE_URL is not a valid URL") from None
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        raise ValueError("DATABASE_URL must be a postgresql:// URL with a host")
    return text


def display_database_url(value: str) -> str:
    """A credential-free label for status output."""
    try:
        parsed = urlparse(value)
        port = f":{parsed.port}" if parsed.port else ""
        database = (parsed.path or "").lstrip("/") or "postgres"
        return f"postgresql://{(parsed.hostname or 'unknown')}{port}/{database}"
    except ValueError:
        return "postgresql://configured"


def validate_gateway_url(value: str, *, example: str) -> str:
    """Validate the catalog's documented gateway URL shape.

    The example uses ``...`` for the account-specific suffix (for example
    ``https://api.arcade.dev/mcp/gw_...``); scheme, host, path prefix, and the
    presence of a suffix are all enforced so a project API key or another
    endpoint is not saved as a gateway.
    """
    text = str(value or "").strip()
    expected = urlparse(example)
    prefix = expected.path.split("...", 1)[0]
    try:
        parsed = urlparse(text)
        _ = parsed.port
    except ValueError:
        raise ValueError("gateway URL is not valid") from None
    if parsed.scheme != "https":
        raise ValueError("gateway URL must use https://")
    if (parsed.hostname or "").lower() != (expected.hostname or "").lower():
        raise ValueError(f"gateway URL must use the host {expected.hostname}")
    if not prefix or not parsed.path.startswith(prefix):
        raise ValueError(f"gateway URL must start with {prefix}")
    if len(parsed.path) <= len(prefix):
        raise ValueError("gateway URL is missing the account-specific gateway id")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("gateway URL must not include credentials, a query, or a fragment")
    return text


def parse_connector_selection(
    raw: str, entries: Sequence[Mapping[str, Any]]
) -> tuple[Mapping[str, Any], ...]:
    """Resolve ``1, github`` style answers to catalog entries.

    Empty, ``none``, and ``skip`` select nothing. Duplicate answers collapse
    while preserving the human's order. Unknown ids/numbers raise one message
    that lists the valid ids.
    """
    text = str(raw or "").strip().lower()
    if not text or text in {"none", "skip"}:
        return ()
    tokens = [token for token in re.split(r"[,\s;]+", text) if token]
    by_id = {str(entry["id"]).lower(): entry for entry in entries}
    selected: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for token in tokens:
        if token.isdigit():
            index = int(token)
            if not 1 <= index <= len(entries):
                raise ValueError(f"connector number must be 1..{len(entries)}")
            entry = entries[index - 1]
        elif token in by_id:
            entry = by_id[token]
        else:
            valid = ", ".join(str(entry["id"]) for entry in entries)
            raise ValueError(f"unknown connector {token!r}; choose: {valid}")
        entry_id = str(entry["id"])
        if entry_id not in seen:
            seen.add(entry_id)
            selected.append(entry)
    return tuple(selected)


def connector_choice(
    entry: Mapping[str, Any],
    *,
    secret: str = "",
    gateway_url: str = "",
    client_id: str = "",
    client_secret: str = "",
) -> ConnectorChoice:
    """Build one validated choice from a catalog starter without network I/O."""
    setup = entry.get("setup") or {}
    setup_type = str(setup.get("type") or "")
    config = copy.deepcopy(dict(entry.get("config") or {}))
    secret_key = ""
    env_updates: dict[str, str] = {}
    if setup_type == "secret":
        secret_key = str(setup.get("secretKey") or "")
        if not secret_key:
            raise ValueError(f"catalog starter {entry.get('id')!r} has no secretKey")
    elif setup_type == "gateway_url":
        config["endpoint"] = validate_gateway_url(
            gateway_url, example=str(setup.get("example") or "")
        )
    elif setup_type == "oauth_client":
        secret_key = str(setup.get("clientSecretKey") or "")
        if not secret_key:
            raise ValueError(f"catalog starter {entry.get('id')!r} has no clientSecretKey")
        oauth = config.get("oauth")
        if not isinstance(oauth, dict):
            raise ValueError(f"catalog starter {entry.get('id')!r} has no oauth config")
        oauth["client_id"] = client_id.strip()
        client_id_key = str(setup.get("clientIdKey") or "")
        if client_id_key and client_id.strip():
            env_updates[client_id_key] = client_id.strip()
        if client_secret:
            env_updates[secret_key] = client_secret

    choice = ConnectorChoice(
        id=str(entry["id"]),
        display_name=str(entry.get("displayName") or entry["id"]),
        setup_type=setup_type,
        config=config,
        secret_key=secret_key,
        secret_value=secret if setup_type != "oauth_client" else client_secret,
        env_updates=env_updates,
    )
    if setup_type == "oauth_client" and client_id.strip():
        from machina.connectors.store import ConnectorStore

        ConnectorStore.validate_input(config)
    return choice


def persist_connector_choices(
    choices: Sequence[ConnectorChoice],
    *,
    env_target: Path,
    store: Any | None = None,
) -> list[str]:
    """Save selected starters and return honest next-step lines.

    Secrets go through :mod:`machina.security.env_file` under the catalog's
    exact key. Configuration goes through the existing connector store. No
    connection is started and no OAuth/token store is touched.
    """
    from machina.connectors.models import ConfigError
    from machina.connectors.store import ConnectorStore
    from machina.security.env_file import read_env_values, set_env_values

    connector_store = store if store is not None else ConnectorStore()
    existing = read_env_values(env_target)
    messages: list[str] = []
    for choice in choices:
        if choice.setup_type == "secret":
            if not choice.secret_value:
                messages.append(
                    f"{choice.display_name}: not configured (no {choice.secret_key} provided)."
                )
                continue
            try:
                set_env_values({choice.secret_key: choice.secret_value}, env_target)
            except (OSError, ValueError):
                messages.append(
                    f"{choice.display_name}: not configured (could not save {choice.secret_key})."
                )
                continue
        elif choice.setup_type == "oauth_client":
            oauth = choice.config.get("oauth") or {}
            client_id = str(oauth.get("client_id") or "").strip()
            secret_value = choice.env_updates.get(choice.secret_key) or existing.get(
                choice.secret_key, ""
            )
            if not client_id or not secret_value:
                missing = (
                    "client ID and client secret"
                    if not client_id and not secret_value
                    else ("client ID" if not client_id else "client secret")
                )
                messages.append(f"{choice.display_name}: not configured (missing OAuth {missing}).")
                continue
            updates = dict(choice.env_updates)
            if secret_value and choice.secret_key not in updates:
                updates[choice.secret_key] = secret_value
            try:
                set_env_values(updates, env_target)
            except (OSError, ValueError):
                messages.append(
                    f"{choice.display_name}: not configured (could not save OAuth credentials)."
                )
                continue
        try:
            connector_store.configure(dict(choice.config))
        except (OSError, ValueError, ConfigError):
            messages.append(
                f"{choice.display_name}: not saved (the connector store rejected its config)."
            )
            continue
        if choice.setup_type in ("oauth", "oauth_client"):
            messages.append(
                f"{choice.display_name}: saved; authorization is pending. Open `/mcp` "
                f"in the TUI and authorize {choice.display_name}."
            )
        else:
            messages.append(
                f"{choice.display_name}: saved; no connection was opened. It connects "
                "when the agent or `/mcp` uses it."
            )
    return messages


def generated_secret_updates(
    existing: Mapping[str, str], *, token_factory: Callable[[], str] | None = None
) -> dict[str, str]:
    """Generate local API/provenance keys when the human did not provide them."""
    factory = token_factory or (lambda: _secrets.token_hex(32))
    return {
        key: factory()
        for key in ("MACHINA_API_KEY", "MACHINA_PROVENANCE_KEY")
        if not existing.get(key, "").strip()
    }


def _select(
    label: str,
    choices: Sequence[tuple[str, str]],
    *,
    default: int = 0,
) -> str:
    """Arrow-key menu on a real terminal; numbered fallback otherwise.

    The fallback keeps piped runs and tests on the same typed prompts they
    already use. Only a TTY enters raw mode, and attributes are always restored.
    """
    if not choices:
        raise ValueError("selection requires at least one choice")
    default = max(0, min(default, len(choices) - 1))
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        for index, (value, description) in enumerate(choices, start=1):
            console.print(f"  {index}. {value} — {description}")
        answer = typer.prompt(label, default=choices[default][0]).strip()
        return answer or choices[default][0]

    selected = default
    lines = len(choices) + 1
    console.print(f"[bold]{label}[/bold]  [dim]↑/↓ then Enter[/dim]")
    hide, show = "\x1b[?25l", "\x1b[?25h"
    sys.stdout.write(hide)
    sys.stdout.flush()
    first = True
    try:
        while True:
            if not first:
                sys.stdout.write(f"\x1b[{lines}A")
            first = False
            for index, (value, description) in enumerate(choices):
                marker = "❯" if index == selected else " "
                line = f"{marker} {value}  [dim]{description}[/dim]"
                # Render one clean, padded line so the menu never smears.
                console.print(truncate_line(line, 100), highlight=False)
            sys.stdout.flush()
            key = _read_key()
            if key == "up":
                selected = (selected - 1) % len(choices)
            elif key == "down":
                selected = (selected + 1) % len(choices)
            elif key == "enter":
                return choices[selected][0]
            elif key in {"q", "escape"}:
                raise typer.Abort()
    finally:
        sys.stdout.write(show)
        sys.stdout.flush()


def truncate_line(text: str, width: int) -> str:
    plain = re.sub(r"\[/?[a-z0-9 #]+\]", "", text)
    return plain if len(plain) <= width else plain[: width - 1] + "…"


def _read_key() -> str:
    """Read one arrow/enter/escape key on POSIX or Windows."""
    if os.name == "nt":
        import msvcrt

        first = msvcrt.getwch()
        if first in ("\x00", "\xe0"):
            second = msvcrt.getwch()
            return {"H": "up", "P": "down"}.get(second, "other")
        return {"\r": "enter", "\n": "enter", "\x1b": "escape", "q": "q"}.get(first, "other")
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        first = sys.stdin.read(1)
        if first == "\x1b":
            second = sys.stdin.read(1)
            if second == "[":
                third = sys.stdin.read(1)
                return {"A": "up", "B": "down"}.get(third, "other")
            return "escape"
        return {"\r": "enter", "\n": "enter", "q": "q"}.get(first, "other")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _step(number: int, title: str, subtitle: str = "") -> None:
    """One visual step header for the guided installer."""
    body = f"[bold]{title}[/bold]"
    if subtitle:
        body += f"\n[dim]{subtitle}[/dim]"
    console.print()
    console.print(
        Panel(
            body,
            title=f"[bold cyan]Step {number} of 4[/bold cyan]",
            border_style="cyan",
            box=box.ROUNDED,
            padding=(0, 2),
        )
    )


def _choice_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    table = Table(
        box=box.SIMPLE_HEAD,
        header_style="bold cyan",
        show_edge=False,
        pad_edge=False,
        padding=(0, 1),
    )
    for header in headers:
        table.add_column(header)
    for row in rows:
        table.add_row(*row)
    console.print(table)


def _pick_choice(answer: str, choices: Sequence[str], *, label: str) -> str:
    text = str(answer or "").strip().lower()
    if text.isdigit():
        index = int(text)
        if 1 <= index <= len(choices):
            return choices[index - 1]
    if text in choices:
        return text
    raise ValueError(f"{label} must be 1..{len(choices)} or one of: {', '.join(choices)}")


def _ask_database(existing: Mapping[str, str], *, selected: str | None) -> tuple[str, str]:
    current_url = existing.get("DATABASE_URL", "").strip()
    if selected is None:
        _step(
            1,
            "Database",
            "Choose where Machina keeps sessions, memory, and context.",
        )
        if sys.stdin.isatty():
            native_ready = shutil.which("pg_isready") is not None
            docker_ready = shutil.which("docker") is not None
            backend = _select(
                "Database",
                [
                    ("native", "Use PostgreSQL already installed here"),
                    ("docker", "Machina-managed container (requires Docker)"),
                    ("existing", "Use DATABASE_URL exactly as supplied"),
                ],
                default=0 if native_ready else (1 if docker_ready else 0),
            )
        else:
            _choice_table(
                ["#", "Mode", "What happens", "Best for"],
                [
                    [
                        "1",
                        "auto",
                        "Detect the local path; managed Docker first, native fallback",
                        "Recommended",
                    ],
                    ["2", "docker", "Machina-managed PostgreSQL container", "Docker users"],
                    [
                        "3",
                        "native",
                        "Use the PostgreSQL already installed on this machine",
                        "No Docker",
                    ],
                    [
                        "4",
                        "existing",
                        "Use DATABASE_URL exactly as supplied; never manage it",
                        "Remote/advanced",
                    ],
                ],
            )
            default = existing.get(DB_BACKEND_ENV, "").strip() or "auto"
            try:
                default = normalize_db_backend(default)
            except ValueError:
                default = "auto"
            while True:
                answer = typer.prompt("Database mode", default=default).strip()
                try:
                    backend = _pick_choice(answer, DB_BACKENDS, label="database mode")
                    break
                except ValueError as error:
                    console.print(f"[red]{error}[/red]")
    else:
        backend = normalize_db_backend(selected)

    if backend in ("native", "existing"):
        if backend == "existing" and current_url:
            output.status_line(
                "Database", f"existing URL kept ({display_database_url(current_url)})", "success"
            )
            return backend, ""
        default_url = current_url or (MANAGED_DATABASE_URL if backend == "native" else "")
        while True:
            answer = typer.prompt(
                "DATABASE_URL (PostgreSQL connection string)",
                default=default_url,
                hide_input=True,
                show_default=False,
            ).strip()
            try:
                return backend, normalize_database_url(answer)
            except ValueError as error:
                console.print(f"[red]{error}[/red]")

    if backend == "docker":
        url = current_url if is_managed_database_url(current_url) else MANAGED_DATABASE_URL
        return backend, url

    if current_url:
        output.status_line(
            "Database", f"auto; keeping DATABASE_URL ({display_database_url(current_url)})", "info"
        )
    else:
        output.status_line("Database", "auto; Docker first, native PostgreSQL fallback", "info")
    return "auto", ""


def _ask_provider(
    existing: Mapping[str, str], *, provider: str | None, model: str | None
) -> tuple[str, str]:
    names = tuple(provider_names())
    if provider is not None:
        selected = normalize_provider(provider)
    else:
        _step(
            2,
            "Model provider",
            "Pick where your first model comes from. You can change this later with /models.",
        )
        current = existing.get("MACHINA_PROVIDER", "").strip()
        try:
            current_provider = normalize_provider(current)
        except ValueError:
            current_provider = "openrouter"
        if sys.stdin.isatty():
            options = []
            for name in names:
                modes = provider_auth_modes(name)
                auth = (
                    " + ".join(
                        {"api-key": "API key", "subscription": "sign in"}.get(mode, mode)
                        for mode in modes
                    )
                    or "no key"
                )
                options.append((name, f"{auth} · {default_model_for(name)}"))
            selected = _select(
                "Provider",
                options,
                default=names.index(current_provider) if current_provider in names else 0,
            )
        else:
            rows = []
            for index, name in enumerate(names, start=1):
                modes = provider_auth_modes(name)
                auth = (
                    " + ".join(
                        {"api-key": "API key", "subscription": "sign in"}.get(mode, mode)
                        for mode in modes
                    )
                    or "no key"
                )
                rows.append([str(index), name, auth, default_model_for(name)])
            _choice_table(["#", "Provider", "Auth", "Default model"], rows)
            while True:
                answer = typer.prompt("Provider", default=current_provider).strip()
                try:
                    selected = _pick_choice(answer, names, label="provider")
                    break
                except ValueError as error:
                    console.print(f"[red]{error}[/red]")

    retained = (
        existing.get("MACHINA_MODEL", "") if selected == existing.get("MACHINA_PROVIDER") else ""
    )
    default_model = default_model_for(selected, keep=retained)
    if model is not None:
        selected_model = str(model).strip() or default_model
    else:
        while True:
            answer = typer.prompt("Model id", default=default_model, show_default=True).strip()
            if answer:
                selected_model = answer
                break
            console.print("[red]A model id is required.[/red]")
    return selected, selected_model


def _ask_api_key(provider: str, existing: Mapping[str, str]) -> tuple[str, str]:
    key_env = provider_key_env(provider) or ""
    if not key_env:
        return "", ""
    current = existing.get(key_env, "").strip()
    if not is_configured_secret(current):
        current = ""
    if current:
        prompt = f"{key_env} (hidden; Enter to keep the saved key)"
    else:
        prompt = f"{key_env} (hidden; Enter to skip)"
    answer = typer.prompt(
        prompt,
        default=current,
        hide_input=True,
        show_default=False,
    ).strip()
    key = answer or current
    if not key:
        output.muted(f"No {key_env} saved; add it later with `machina setup` or the /keys menu.")
    return key_env, key


def _ask_subscription(provider: str) -> None:
    command, label = SUBSCRIPTION_LOGINS[provider]
    if subscription_signed_in(provider):
        output.status_line("Subscription", f"{label} is signed in", "success")
        return
    if not typer.confirm(f"Sign in to {label} now?", default=True):
        output.muted(f"Not signed in. Run `{command}` when ready.")
        return
    output.muted(f"Starting `{command}` (browser/device consent required)...")
    if _run_subscription_login(provider):
        output.status_line("Subscription", f"{label} is signed in", "success")
    else:
        output.error(
            f"{label} sign-in did not complete.",
            f"Run `{command}` and retry; Machina has not stored a credential.",
        )


def _ask_auth(
    provider: str, existing: Mapping[str, str], *, requested: str | None = None
) -> tuple[str, str, str]:
    modes = provider_auth_modes(provider)
    if not modes:
        output.muted(f"{provider}: no Machina-managed credential is required.")
        return "none", "", ""

    if requested is not None:
        mode = normalize_auth_mode(requested, provider)
    elif len(modes) == 1:
        mode = modes[0]
    else:
        _step(
            3,
            "Authentication",
            f"How should Machina authenticate to {provider}?",
        )
        signed_in = subscription_signed_in(provider)
        default = "subscription" if signed_in else "api-key"
        if sys.stdin.isatty():
            mode = _select(
                "Authentication",
                [
                    (
                        "api-key",
                        f"paste once; saved in {provider_key_env(provider) or 'the environment'}",
                    ),
                    ("subscription", "open the provider sign-in flow"),
                ],
                default=0 if default == "api-key" else 1,
            )
        else:
            _choice_table(
                ["Mode", "What happens"],
                [
                    [
                        "api-key",
                        f"Paste a key once; saved in {provider_key_env(provider) or 'the environment'}",
                    ],
                    [
                        "subscription",
                        "Open the provider sign-in flow; Machina stores the local credential",
                    ],
                ],
            )
            while True:
                answer = typer.prompt(
                    f"Authentication ({'|'.join(modes)})", default=default
                ).strip()
                try:
                    mode = normalize_auth_mode(answer, provider)
                    break
                except ValueError as error:
                    console.print(f"[red]{error}[/red]")

    if mode == "api-key":
        key_env, key = _ask_api_key(provider, existing)
        return mode, key_env, key
    _ask_subscription(provider)
    return mode, "", ""


def _ask_connectors(
    catalog: Sequence[Mapping[str, Any]],
    existing: Mapping[str, str] | None = None,
) -> tuple[ConnectorChoice, ...]:
    _step(
        4,
        "MCP connectors & integrations",
        "Optional. Choose the services Machina may connect to; none are launched here.",
    )
    _choice_table(
        ["#", "Connector", "Needs", "What it gives you"],
        [
            [
                str(index),
                f"{entry['displayName']} ({entry['id']})",
                {
                    "oauth": "browser sign-in",
                    "oauth_client": "OAuth client",
                    "secret": "API key",
                    "gateway_url": "gateway URL",
                    "none": "no auth",
                }.get(str((entry.get("setup") or {}).get("type") or ""), "setup"),
                str(entry.get("description") or "").split(".")[0][:88],
            ]
            for index, entry in enumerate(catalog, start=1)
        ]
        + [["0", "Skip", "—", "Do not configure a connector now"]],
    )
    while True:
        answer = typer.prompt(
            "Configure MCP/connectors by number or id (comma-separated; Enter for none)",
            default="",
            show_default=False,
        )
        try:
            selected = parse_connector_selection(answer, catalog)
            break
        except ValueError as error:
            console.print(f"[red]{error}[/red]")

    shared = dict(existing or {})
    shown_provider_setup: set[str] = set()
    choices: list[ConnectorChoice] = []
    for entry in selected:
        setup = entry.get("setup") or {}
        setup_type = str(setup.get("type") or "")
        provider = str(entry.get("provider") or entry["id"])
        secret = ""
        gateway = ""
        client_id = ""
        client_secret = ""
        if setup_type in ("oauth_client", "secret") and provider not in shown_provider_setup:
            shown_provider_setup.add(provider)
            instructions = [str(line) for line in setup.get("instructions") or []]
            if instructions:
                console.print(f"  [bold]{entry['displayName']} setup[/bold]")
                for line in instructions[:4]:
                    console.print(f"    • {line}")
        if setup_type == "secret":
            secret_key = str(setup.get("secretKey") or "")
            secret = typer.prompt(
                f"{secret_key} (hidden; Enter to skip)",
                default="",
                hide_input=True,
                show_default=False,
            ).strip()
        elif setup_type == "oauth_client":
            client_id_key = str(setup.get("clientIdKey") or "")
            secret_key = str(setup.get("clientSecretKey") or "")
            saved_client_id = str(shared.get(client_id_key, "")) if client_id_key else ""
            saved_secret = str(shared.get(secret_key, "")) if secret_key else ""
            if saved_client_id and saved_secret:
                client_id = saved_client_id
                client_secret = saved_secret
                console.print(
                    f"  {entry['displayName']}: using the saved OAuth client for {provider}."
                )
            else:
                while True:
                    client_id = typer.prompt(
                        str(setup.get("clientIdPrompt") or "OAuth client ID"),
                        default=saved_client_id,
                        show_default=bool(saved_client_id),
                    ).strip()
                    if client_id:
                        break
                    console.print("[red]An OAuth client ID is required for this starter.[/red]")
                client_secret = typer.prompt(
                    str(setup.get("clientSecretPrompt") or "OAuth client secret")
                    + (" (hidden; Enter keeps the saved secret)" if saved_secret else " (hidden)"),
                    default="",
                    hide_input=True,
                    show_default=False,
                ).strip()
                if not client_secret:
                    client_secret = saved_secret
                if not client_secret:
                    console.print("[red]An OAuth client secret is required for this starter.[/red]")
                    continue
                if client_id_key:
                    shared[client_id_key] = client_id
                if secret_key:
                    shared[secret_key] = client_secret
        elif setup_type == "gateway_url":
            console.print(f"  {entry['displayName']}: {setup.get('description', '')}")
            example = str(setup.get("example") or "")
            while True:
                gateway = typer.prompt(
                    f"{setup.get('prompt') or 'Gateway URL'} (e.g. {example})",
                    default="",
                    show_default=False,
                ).strip()
                try:
                    validate_gateway_url(gateway, example=example)
                    break
                except ValueError as error:
                    console.print(f"[red]{error}[/red]")
        choices.append(
            connector_choice(
                entry,
                secret=secret,
                gateway_url=gateway,
                client_id=client_id,
                client_secret=client_secret,
            )
        )
    return tuple(choices)


def non_interactive_plan(
    existing: Mapping[str, str],
    *,
    db_backend: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> WizardPlan:
    """Prompt-free defaults: auto DB, existing keys, and no connector changes."""
    backend = normalize_db_backend(
        db_backend if db_backend is not None else existing.get(DB_BACKEND_ENV)
    )
    if provider is not None:
        selected_provider = normalize_provider(provider)
    else:
        try:
            selected_provider = normalize_provider(
                existing.get("MACHINA_PROVIDER", "") or "openrouter"
            )
        except ValueError:
            selected_provider = "openrouter"

    retained = (
        existing.get("MACHINA_MODEL", "")
        if selected_provider == existing.get("MACHINA_PROVIDER")
        else ""
    )
    selected_model = (model or "").strip() or default_model_for(selected_provider, keep=retained)

    existing_url = existing.get("DATABASE_URL", "").strip()
    if backend == "docker":
        database_url = (
            existing_url if is_managed_database_url(existing_url) else MANAGED_DATABASE_URL
        )
    else:
        # auto/native/existing all preserve the operator's URL; auto manages
        # only when the URL is the owned loopback machina database.
        database_url = existing_url

    modes = provider_auth_modes(selected_provider)
    return WizardPlan(
        db_backend=backend,
        database_url=database_url if database_url != existing_url else "",
        provider=selected_provider,
        model=selected_model,
        auth_mode=modes[0] if modes else "none",
        connectors=(),
    )


def collect_wizard_plan(
    existing: Mapping[str, str],
    *,
    non_interactive: bool = False,
    db_backend: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    catalog: Sequence[Mapping[str, Any]] | None = None,
    auth_mode: str | None = None,
) -> WizardPlan:
    """Ask the three setup questions (or return prompt-free defaults)."""
    if non_interactive:
        return non_interactive_plan(existing, db_backend=db_backend, provider=provider, model=model)

    selected_backend, database_url = _ask_database(existing, selected=db_backend)
    selected_provider, selected_model = _ask_provider(existing, provider=provider, model=model)
    selected_auth, key_env, key = _ask_auth(selected_provider, existing, requested=auth_mode)
    if catalog is None:
        from machina.connectors.catalog import connector_catalog

        catalog = connector_catalog()
    connectors = _ask_connectors(catalog, existing)
    return WizardPlan(
        db_backend=selected_backend,
        database_url=database_url,
        provider=selected_provider,
        model=selected_model,
        provider_key_env=key_env,
        provider_key=key,
        auth_mode=selected_auth,
        connectors=connectors,
    )


def summary_lines(plan: WizardPlan) -> list[str]:
    """Non-secret summary lines for the end of setup."""
    lines = [f"Database: {plan.db_backend} (saved in {DB_BACKEND_ENV})."]
    if plan.provider:
        lines.append(f"Provider: {plan.provider} / {plan.model}.")
    if plan.auth_mode == "api-key":
        if plan.provider_key:
            lines.append(f"Provider API key: saved in {plan.provider_key_env}.")
        else:
            lines.append(f"Provider API key: not set ({plan.provider_key_env}).")
    elif plan.auth_mode == "subscription":
        command = SUBSCRIPTION_LOGINS.get(plan.provider, ("machina auth", ""))[0]
        lines.append(f"Provider sign-in: subscription flow ({command}).")
    elif plan.provider:
        lines.append("Provider auth: no Machina-managed credential is required.")
    return lines
