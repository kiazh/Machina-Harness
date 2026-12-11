"""First-run wizard selection, defaults, and durable setup behavior."""

from __future__ import annotations

import json
import socket

import pytest
from typer.testing import CliRunner

from machina.cli import setup_wizard
from machina.cli.setup_wizard import (
    WizardPlan,
    connector_choice,
    non_interactive_plan,
    normalize_database_url,
    normalize_db_backend,
    parse_connector_selection,
    persist_connector_choices,
    provider_auth_modes,
    provider_key_env,
    summary_lines,
    validate_gateway_url,
)
from machina.connectors.catalog import connector_catalog
from machina.connectors.store import ConnectorStore
from machina.db.backend import MANAGED_DATABASE_URL
from machina.security.env_file import read_env_values, set_env_values


def _catalog_entry(entry_id: str) -> dict:
    return next(entry for entry in connector_catalog() if entry["id"] == entry_id)


def test_db_backend_normalization_accepts_documented_modes() -> None:
    for backend in ("auto", "docker", "native", "existing"):
        assert normalize_db_backend(f" {backend.upper()} ") == backend
    assert normalize_db_backend("") == "auto"
    assert normalize_db_backend(None) == "auto"
    with pytest.raises(ValueError, match="auto\\|docker\\|native\\|existing"):
        normalize_db_backend("managed")


def test_connector_selection_accepts_numbers_ids_and_none() -> None:
    entries = connector_catalog()
    selected = parse_connector_selection("1, github, 1", entries)
    assert [entry["id"] for entry in selected] == ["composio", "github"]
    assert parse_connector_selection("", entries) == ()
    assert parse_connector_selection("none", entries) == ()
    with pytest.raises(ValueError, match="composio"):
        parse_connector_selection("not-a-starter", entries)


def test_provider_auth_modes_use_real_machina_auth_routes() -> None:
    assert provider_key_env("openrouter") == "OPENROUTER_API_KEY"
    assert provider_key_env("openai") == "OPENAI_API_KEY"
    assert provider_key_env("ollama") is None
    assert provider_auth_modes("openrouter") == ("api-key",)
    assert provider_auth_modes("chatgpt") == ("subscription",)
    assert provider_auth_modes("opencode-go") == ("subscription",)
    assert provider_auth_modes("ollama") == ()


def test_numbered_menu_accepts_leading_zeroes() -> None:
    from machina.cli.setup_ui import pick_choice

    assert pick_choice("02", ("native", "docker", "existing"), label="Database") == "docker"


def test_spotlight_matches_provider_and_model_terms() -> None:
    from machina.cli.setup_ui import _spotlight_matches

    choices = [("OpenRouter", "openrouter/free"), ("Ollama", "llama3.1"), ("Local", "custom")]
    assert _spotlight_matches(choices, "OLL llama3") == [("Ollama", "llama3.1")]
    assert _spotlight_matches(choices, "missing") == []
    assert _spotlight_matches(choices, "") == choices


def test_install_preview_lists_every_builtin_provider(monkeypatch) -> None:
    from machina.core.provider.specs import PROVIDERS
    from tools import preview_installer

    offered: list[str] = []

    def choose(label, choices, **_kwargs):
        if label == "Provider":
            offered.extend(name for name, _ in choices)
            return "ollama"
        return choices[0][0]

    monkeypatch.setattr(preview_installer, "select_option", choose)
    monkeypatch.setattr(preview_installer, "simulate", lambda *args, **kwargs: None)
    monkeypatch.setattr(preview_installer.typer, "prompt", lambda _label, *, default: default)
    preview_installer.install_preview(wordmark=False, layout="field-guide")
    assert tuple(offered) == tuple(PROVIDERS)


def test_patch_bay_provider_groups_cover_the_builtin_registry(monkeypatch) -> None:
    from machina.core.provider.specs import PROVIDERS
    from tools import preview_installer

    seen: list[str] = []
    categories = iter(
        ("API key", "Subscription sign-in", "Local gateway or runtime", "Custom endpoint")
    )

    def choose(label, choices, *, layout):
        assert layout == "patch-bay"
        if label == "Connection type":
            return next(categories)
        seen.extend(provider for provider, _ in choices[:-1])
        return "custom" if choices[0][0] == "custom" else choices[-1][0]

    monkeypatch.setattr(preview_installer, "select_option", choose)
    assert preview_installer._choose_patch_provider([(name, "") for name in PROVIDERS]) == "custom"
    assert sorted(seen) == sorted(PROVIDERS)


def test_non_interactive_defaults_keep_existing_keys_and_skip_connectors() -> None:
    existing = {
        "DATABASE_URL": "postgresql://db.example:5432/machina",
        "MACHINA_PROVIDER": "openai",
        "MACHINA_MODEL": "gpt-test",
        "OPENAI_API_KEY": "sk-existing",
    }
    plan = non_interactive_plan(existing)

    assert plan.db_backend == "auto"
    assert plan.provider == "openai"
    assert plan.model == "gpt-test"
    assert plan.connectors == ()
    assert plan.environment_updates(existing) == {"MACHINA_DB_BACKEND": "auto"}
    assert "OPENAI_API_KEY" not in plan.environment_updates(existing)


def test_non_interactive_honors_durable_backend_and_explicit_docker() -> None:
    existing = {
        "MACHINA_DB_BACKEND": "native",
        "MACHINA_PROVIDER": "openrouter",
        "MACHINA_MODEL": "openrouter/free",
    }
    native = non_interactive_plan(existing)
    assert native.db_backend == "native"
    assert native.environment_updates(existing) == {}

    docker = non_interactive_plan({}, db_backend="docker")
    assert docker.db_backend == "docker"
    assert docker.database_url == MANAGED_DATABASE_URL


def test_environment_updates_are_idempotent_and_preserve_unrelated_lines(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# keep this comment\nOPENAI_API_KEY=sk-unrelated\nMACHINA_DB_BACKEND=auto\n"
    )
    plan = WizardPlan(
        db_backend="auto",
        provider="openrouter",
        model="openrouter/free",
        provider_key_env="OPENROUTER_API_KEY",
        provider_key="sk-new-secret",
        auth_mode="api-key",
    )

    set_env_values(plan.environment_updates(read_env_values(env_file)), env_file)
    first = env_file.read_text()
    set_env_values(
        plan.environment_updates(read_env_values(env_file)),
        env_file,
    )
    second = env_file.read_text()

    assert first == second
    assert "# keep this comment" in first
    assert "OPENAI_API_KEY=sk-unrelated" in first
    assert "OPENROUTER_API_KEY=sk-new-secret" in first
    assert first.count("MACHINA_DB_BACKEND=") == 1
    assert first.count("MACHINA_PROVIDER=") == 1


def test_mcp_secret_choice_stores_declared_env_key_and_never_echoes_it(tmp_path) -> None:
    env_file = tmp_path / ".env"
    store = ConnectorStore(tmp_path / "mcp.json")
    secret = "ghp_example_secret_value"
    choice = connector_choice(_catalog_entry("github"), secret=secret)

    messages = persist_connector_choices([choice], env_target=env_file, store=store)

    assert read_env_values(env_file)["GITHUB_MCP_PAT"] == secret
    _generation, configs = store.load()
    github = next(config for config in configs if config.id == "github")
    assert github.header_refs == {"Authorization": "GITHUB_MCP_PAT"}
    assert secret not in repr(choice)
    assert secret not in " ".join(messages)
    assert "not configured" not in messages[0]


def test_mcp_gateway_choice_validates_shape_and_persists_endpoint(tmp_path) -> None:
    entry = _catalog_entry("arcade")
    with pytest.raises(ValueError, match="missing the account-specific"):
        validate_gateway_url("https://api.arcade.dev/mcp/gw_", example=entry["setup"]["example"])
    with pytest.raises(ValueError, match="https"):
        validate_gateway_url("http://api.arcade.dev/mcp/gw_abc", example=entry["setup"]["example"])
    with pytest.raises(ValueError, match="host"):
        validate_gateway_url("https://example.test/mcp/gw_abc", example=entry["setup"]["example"])

    gateway = "https://api.arcade.dev/mcp/gw_account123"
    choice = connector_choice(entry, gateway_url=gateway)
    store = ConnectorStore(tmp_path / "mcp.json")
    messages = persist_connector_choices([choice], env_target=tmp_path / ".env", store=store)

    _generation, configs = store.load()
    arcade = next(config for config in configs if config.id == "arcade")
    assert arcade.endpoint == gateway
    assert "no connection was opened" in messages[0]


def test_oauth_starter_is_saved_and_reports_authorize_later(tmp_path) -> None:
    store = ConnectorStore(tmp_path / "mcp.json")
    choice = connector_choice(_catalog_entry("composio"))

    messages = persist_connector_choices([choice], env_target=tmp_path / ".env", store=store)

    _generation, configs = store.load()
    composio = next(config for config in configs if config.id == "composio")
    assert composio.oauth == {"client_mode": "auto"}
    assert "authorization is pending" in messages[0]
    assert "/mcp" in messages[0]
    assert "connected" not in messages[0].lower()
    assert not (tmp_path / ".env").exists()


def test_oauth_client_choice_stores_client_id_and_secret_without_echoing_the_secret(
    tmp_path,
) -> None:
    store = ConnectorStore(tmp_path / "mcp.json")
    entry = _catalog_entry("google-gmail")
    choice = connector_choice(
        entry,
        client_id="example-client-id.apps.googleusercontent.com",
        client_secret="google-example-secret",
    )

    messages = persist_connector_choices([choice], env_target=tmp_path / ".env", store=store)

    stored = read_env_values(tmp_path / ".env")
    assert stored["GOOGLE_WORKSPACE_OAUTH_CLIENT_ID"] == (
        "example-client-id.apps.googleusercontent.com"
    )
    assert stored["GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET"] == "google-example-secret"
    _generation, configs = store.load()
    gmail = next(config for config in configs if config.id == "google-gmail")
    assert gmail.oauth["client_mode"] == "preregistered"
    assert gmail.oauth["client_id"] == "example-client-id.apps.googleusercontent.com"
    assert gmail.oauth["callback_port"] == 53682
    assert "authorization is pending" in messages[0]
    assert "google-example-secret" not in repr(choice)
    assert "google-example-secret" not in " ".join(messages)


def test_oauth_client_choice_reuses_an_existing_secret_but_requires_a_client_id(
    tmp_path,
) -> None:
    env_file = tmp_path / ".env"
    store = ConnectorStore(tmp_path / "mcp.json")
    entry = _catalog_entry("google-drive")
    connector_choice(entry, client_secret="saved-secret")
    set_env_values({"GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET": "saved-secret"}, env_file)

    choice = connector_choice(entry, client_id="example-client-id")
    messages = persist_connector_choices([choice], env_target=env_file, store=store)

    assert "saved" in messages[0]
    assert read_env_values(env_file)["GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET"] == ("saved-secret")

    missing = connector_choice(entry)
    message = persist_connector_choices([missing], env_target=tmp_path / "second.env", store=store)[
        0
    ]
    assert "client ID" in message
    assert store.load()[1][0].id == "google-drive"


def test_google_workspace_batch_reuses_one_oauth_client(monkeypatch) -> None:
    entries = [
        entry for entry in connector_catalog() if entry["id"] in ("google-gmail", "google-drive")
    ]
    answers = iter(
        [
            "google-gmail,google-drive",
            "client-id.apps.googleusercontent.com",
            "shared-google-secret",
        ]
    )
    seen_labels: list[str] = []

    def answer_prompt(label, **kwargs):
        seen_labels.append(label)
        value = next(answers)
        if kwargs.get("hide_input"):
            assert "shared-google-secret" not in label
        return value

    monkeypatch.setattr(setup_wizard.typer, "prompt", answer_prompt)
    choices = setup_wizard._ask_connectors(entries)

    assert [choice.id for choice in choices] == ["google-gmail", "google-drive"]
    for choice in choices:
        assert choice.config["oauth"]["client_id"] == ("client-id.apps.googleusercontent.com")
        assert choice.config["oauth"]["client_secret_ref"] == (
            "GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET"
        )
        assert choice.env_updates["GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET"] == (
            "shared-google-secret"
        )
    assert sum("Google OAuth client ID" in label for label in seen_labels) == 1
    assert sum("Google OAuth client secret" in label for label in seen_labels) == 1
    assert "shared-google-secret" not in repr(choices)


def test_blank_secret_does_not_persist_a_fake_connection(tmp_path) -> None:
    store = ConnectorStore(tmp_path / "mcp.json")
    choice = connector_choice(_catalog_entry("github"), secret="")

    messages = persist_connector_choices([choice], env_target=tmp_path / ".env", store=store)

    assert "not configured" in messages[0]
    assert store.load() == (0, [])
    assert not (tmp_path / ".env").exists()


def test_selection_and_persistence_need_no_network_database_or_keyring(
    tmp_path, monkeypatch
) -> None:
    def blocked(*_args, **_kwargs):
        raise AssertionError("wizard touched an external service")

    import asyncpg
    import keyring

    from machina.db.connection import db

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(asyncpg, "connect", blocked)
    monkeypatch.setattr(db, "connect", blocked)
    monkeypatch.setattr(keyring, "get_password", blocked)

    entries = connector_catalog()
    by_id = {entry["id"]: entry for entry in entries}
    selected = [by_id["composio"], by_id["github"]]
    choices = [
        connector_choice(selected[0]),
        connector_choice(selected[1], secret="github_pat_test"),
    ]
    store = ConnectorStore(tmp_path / "mcp.json")
    persist_connector_choices(choices, env_target=tmp_path / ".env", store=store)

    assert {config.id for config in store.load()[1]} == {"composio", "github"}


def test_summary_lines_never_include_a_secret() -> None:
    plan = WizardPlan(
        db_backend="auto",
        provider="openrouter",
        model="openrouter/free",
        provider_key_env="OPENROUTER_API_KEY",
        provider_key="sk-never-print-me",
        auth_mode="api-key",
    )

    rendered = "\n".join(summary_lines(plan))

    assert "OPENROUTER_API_KEY" in rendered
    assert "sk-never-print-me" not in rendered
    assert "openrouter/free" in rendered


def test_database_url_rejects_non_postgres_urls() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        normalize_database_url("mysql://localhost/machina")
    assert normalize_database_url("postgresql://localhost:5432/machina").startswith("postgresql://")


@pytest.mark.parametrize("command", ["setup", "install"])
def test_cli_wizard_prompts_for_only_the_three_decisions(tmp_path, monkeypatch, command) -> None:
    from machina import cli
    from machina.cli import maintenance

    env_file = tmp_path / ".env"
    store_path = tmp_path / "mcp.json"
    real_init = ConnectorStore.__init__

    def isolated_store(self, path=None, **kwargs):
        real_init(self, path if path is not None else store_path, **kwargs)

    monkeypatch.setattr(ConnectorStore, "__init__", isolated_store)
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    monkeypatch.delenv("MACHINA_DB_BACKEND", raising=False)
    monkeypatch.setattr(maintenance, "init", lambda db_url=None: None)
    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI test line.")
    monkeypatch.setattr(maintenance.typer, "confirm", lambda *_a, **_k: True)

    answers = iter(
        [
            "auto",
            "openrouter",
            "openrouter/free",
            "sk-live-example-secret",
            "github",
            "ghp_example_secret",
        ]
    )
    hidden_labels: list[str] = []

    def answer_prompt(label, **kwargs):
        value = next(answers)
        assert label
        if kwargs.get("hide_input"):
            hidden_labels.append(label)
        return value

    monkeypatch.setattr(setup_wizard.typer, "prompt", answer_prompt)

    result = CliRunner().invoke(
        cli.app,
        [command, "--wizard", "--skip-init", "--interop", "none"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    assert any(label.startswith("OPENROUTER_API_KEY") for label in hidden_labels)
    assert any(label.startswith("GITHUB_MCP_PAT") for label in hidden_labels)
    stored = read_env_values(env_file)
    assert stored["MACHINA_DB_BACKEND"] == "auto"
    assert stored["MACHINA_PROVIDER"] == "openrouter"
    assert stored["MACHINA_MODEL"] == "openrouter/free"
    assert stored["OPENROUTER_API_KEY"] == "sk-live-example-secret"
    assert stored["GITHUB_MCP_PAT"] == "ghp_example_secret"

    payload = json.loads(store_path.read_text())
    assert {item["id"] for item in payload["configs"]} == {"github"}
    assert "sk-live-example-secret" not in result.output
    assert "ghp_example_secret" not in result.output


def test_cli_wizard_non_interactive_is_prompt_free_and_leaves_mcp_alone(
    tmp_path, monkeypatch
) -> None:
    from machina import cli
    from machina.cli import maintenance

    env_file = tmp_path / ".env"
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    monkeypatch.delenv("MACHINA_DB_BACKEND", raising=False)
    monkeypatch.setattr(maintenance, "init", lambda db_url=None: None)
    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI test line.")

    def no_prompt(*_args, **_kwargs):
        raise AssertionError("non-interactive setup prompted")

    monkeypatch.setattr(maintenance.typer, "prompt", no_prompt)
    monkeypatch.setattr(maintenance.typer, "confirm", no_prompt)

    result = CliRunner().invoke(
        cli.app,
        ["setup", "--wizard", "--non-interactive", "--skip-init", "--interop", "none"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    assert read_env_values(env_file)["MACHINA_DB_BACKEND"] == "auto"
    assert not (tmp_path / "mcp.json").exists()
    assert not (tmp_path / ".machina" / "mcp.json").exists()


def test_cli_non_interactive_setup_writes_auto_without_prompts(tmp_path, monkeypatch) -> None:
    from machina import cli
    from machina.cli import maintenance

    env_file = tmp_path / ".env"
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    monkeypatch.delenv("MACHINA_DB_BACKEND", raising=False)
    monkeypatch.setattr(maintenance, "init", lambda db_url=None: None)
    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI test line.")

    def no_prompt(*_args, **_kwargs):
        raise AssertionError("non-interactive setup prompted")

    monkeypatch.setattr(maintenance.typer, "prompt", no_prompt)
    monkeypatch.setattr(maintenance.typer, "confirm", no_prompt)

    result = CliRunner().invoke(
        cli.app,
        ["setup", "--non-interactive", "--skip-init", "--interop", "none"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    stored = read_env_values(env_file)
    assert stored["MACHINA_DB_BACKEND"] == "auto"
    assert stored["DATABASE_URL"].startswith("postgresql://")
    assert not (tmp_path / "mcp.json").exists()


def test_cli_non_interactive_native_does_not_seed_a_managed_url(tmp_path, monkeypatch) -> None:
    from machina import cli
    from machina.cli import maintenance

    env_file = tmp_path / ".env"
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    monkeypatch.setattr(maintenance, "init", lambda db_url=None: None)
    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI test line.")

    def no_prompt(*_args, **_kwargs):
        raise AssertionError("non-interactive setup prompted")

    monkeypatch.setattr(maintenance.typer, "prompt", no_prompt)
    monkeypatch.setattr(maintenance.typer, "confirm", no_prompt)

    result = CliRunner().invoke(
        cli.app,
        [
            "setup",
            "--non-interactive",
            "--db-backend",
            "native",
            "--skip-init",
            "--interop",
            "none",
        ],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    stored = read_env_values(env_file)
    assert stored["MACHINA_DB_BACKEND"] == "native"
    assert "DATABASE_URL" not in stored


def test_managed_container_honors_durable_backend(monkeypatch) -> None:
    from machina.db import lifecycle
    from machina.db.backend import DB_BACKEND_ENV

    monkeypatch.setattr(lifecycle.shutil, "which", lambda _name: "/usr/bin/docker")
    monkeypatch.setattr(lifecycle, "_database_url", lambda: MANAGED_DATABASE_URL)
    monkeypatch.setenv("MACHINA_DB_MANAGE", "0")

    monkeypatch.setenv(DB_BACKEND_ENV, "docker")
    assert lifecycle._managed_container() == "machina-db"

    monkeypatch.setenv(DB_BACKEND_ENV, "native")
    assert lifecycle._managed_container() is None

    monkeypatch.setenv(DB_BACKEND_ENV, "existing")
    assert lifecycle._managed_container() is None

    monkeypatch.setenv(DB_BACKEND_ENV, "auto")
    assert lifecycle._managed_container() is None
