"""Harbor adapter for running Machina inside a Terminal-Bench task container.

Harbor imports this as a custom agent module:

    harbor run ... --agent /path/to/machina_agent.py:Machina

The adapter installs a locally built Machina wheel, starts a task-local
PostgreSQL instance, and runs Machina's headless full-mode CLI against /app.
It intentionally keeps the model route in Harbor's normal credential contract;
use ``DEEPSEEK_API_KEY`` and ``deepseek/deepseek-chat`` for the current test
track.
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.agents.model_connection import ModelConnectionSpec
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext


class Machina(BaseInstalledAgent):
    """Install Machina into a task container and execute its repair loop."""

    DEFAULT_SETUP_TIMEOUT_SEC = 1200.0

    capabilities = AgentCapabilities()

    # DeepSeek is resolved from the model slug; Harbor passes the provider's
    # standard credential env through unchanged (same contract goose/opencode
    # use), so Machina reads DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL directly.
    MODEL_CONNECTION = ModelConnectionSpec(default_provider="deepseek", passthrough=True)

    @staticmethod
    def name() -> str:
        return "machina"

    @staticmethod
    def _wheel_path() -> Path:
        explicit = os.environ.get("MACHINA_HARBOR_WHEEL")
        if explicit:
            path = Path(explicit)
            if path.is_file():
                return path
        candidates = sorted(
            (Path(__file__).resolve().parents[2] / "dist").glob("machina-*.whl"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise RuntimeError(
                "No Machina wheel found. Build one with `uv build --wheel` "
                "or set MACHINA_HARBOR_WHEEL."
            )
        return candidates[0]

    @staticmethod
    def _opencode_auth_path() -> Path | None:
        """Local opencode-go OAuth token file to carry into the container."""
        explicit = os.environ.get("MACHINA_OPENCODE_GO_AUTH_FILE")
        candidate = (
            Path(explicit) if explicit else Path.home() / ".machina" / "auth" / "opencode-go.json"
        )
        return candidate if candidate.is_file() else None

    async def install(self, environment: BaseEnvironment) -> None:
        # pgvector IS required (schema.sql CREATE EXTENSION vector + vector(1536)
        # columns), so init hard-fails without it. Add the official PostgreSQL
        # APT repo (PGDG) which ships a *prebuilt* pgvector for every PG major,
        # so we install a package instead of a slow from-source build. Fall back
        # to source only if the repo add fails.
        await self.exec_as_root(
            environment,
            command=(
                "set -e; "
                "export DEBIAN_FRONTEND=noninteractive; "
                # --no-install-recommends keeps the install small (less to
                # download/unpack), which matters most under VM memory pressure.
                "APT='apt-get install -y --no-install-recommends'; "
                "apt-get update -qq; "
                "$APT python3 python3-pip postgresql ca-certificates curl; "
                'PGMAJOR="$(ls /etc/postgresql 2>/dev/null | head -1)"; '
                'echo "detected postgres major: ${PGMAJOR:-unknown}"; '
                'if $APT "postgresql-${PGMAJOR}-pgvector"; then '
                '  echo "pgvector from base repo"; '
                "else "
                "  install -d /usr/share/postgresql-common/pgdg; "
                "  curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc "
                "    -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc; "
                "  . /etc/os-release 2>/dev/null; "
                '  echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] '
                'https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" '
                "    > /etc/apt/sources.list.d/pgdg.list; "
                "  apt-get update -qq; "
                '  $APT "postgresql-${PGMAJOR}-pgvector" || '
                "  ( $APT git build-essential postgresql-server-dev-all && "
                "    git clone --depth 1 https://github.com/pgvector/pgvector.git /tmp/pgvector && "
                "    make -C /tmp/pgvector && make -C /tmp/pgvector install ); "
                "fi"
            ),
            timeout_sec=1200,
        )
        wheel = self._wheel_path()
        remote_wheel = f"/tmp/{wheel.name}"
        await environment.upload_file(wheel, remote_wheel)
        await self.exec_as_root(
            environment,
            command=(
                "python3 -m pip install --break-system-packages --no-cache-dir "
                f"{shlex.quote(remote_wheel)}"
            ),
            timeout_sec=900,
        )
        await self.exec_as_root(
            environment,
            command=(
                "set -e; "
                'PGMAJOR="$(ls /etc/postgresql 2>/dev/null | head -1)"; '
                "(service postgresql start || "
                'pg_ctlcluster "${PGMAJOR}" main start) 2>/dev/null || true; '
                "sleep 2; "
                'su postgres -c "psql -v ON_ERROR_STOP=1 -c '
                '\\"ALTER USER postgres PASSWORD \'postgres\';\\""; '
                "su postgres -c 'createdb machina' 2>/dev/null || true"
            ),
            timeout_sec=300,
        )
        await self.exec_as_root(
            environment,
            command=(
                "python3 -m machina init --db-url "
                "postgresql://postgres:postgres@127.0.0.1:5432/machina"
            ),
            env={
                "MACHINA_HOME": "/tmp/machina-home",
                "DATABASE_URL": "postgresql://postgres:postgres@127.0.0.1:5432/machina",
            },
            timeout_sec=300,
        )
        # Carry the opencode-go OAuth token into the container so Machina runs
        # on the funded OpenCode subscription (no raw provider API key needed).
        auth = self._opencode_auth_path()
        if auth is not None:
            await self.exec_as_root(
                environment,
                command="mkdir -p /tmp/machina-home/auth",
                timeout_sec=60,
            )
            await environment.upload_file(auth, "/tmp/machina-home/auth/opencode-go.json")

    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        # Run on the opencode-go subscription (funded) rather than a raw
        # provider key. The model id is opencode-go's own catalog name; honor
        # an explicit --model override, else default to the eval track model.
        requested = (self.model_name or "").partition("/")[2] or (self.model_name or "")
        model = requested or "deepseek-v4.1-flash"
        auth_present = self._opencode_auth_path() is not None
        env: dict[str, str] = {
            "DATABASE_URL": "postgresql://postgres:postgres@127.0.0.1:5432/machina",
            "MACHINA_HOME": "/tmp/machina-home",
            "MACHINA_OPENCODE_GO_AUTH_FILE": "/tmp/machina-home/auth/opencode-go.json",
            "MACHINA_WORKSPACE_ROOT": "/app",
            "MACHINA_ENV_FILE": "/dev/null",
            "MACHINA_PROVIDER": "opencode-go",
            "MACHINA_MODEL": model,
            "MACHINA_TERMINAL_SHELL": "posix",
        }
        if not auth_present:
            raise ValueError(
                "opencode-go auth file not found locally; run `machina auth` for "
                "opencode-go or set MACHINA_OPENCODE_GO_AUTH_FILE."
            )
        command = (
            "mkdir -p /logs/agent /tmp/machina-home && "
            f"cd /app && python3 -m machina chat --provider opencode-go --model "
            f"{shlex.quote(model)} --mode full --quiet {shlex.quote(instruction)} "
            "2>&1 | tee /logs/agent/machina.txt || true; "
            "python3 -m machina usage --json "
            "> /logs/agent/machina-usage.json "
            "2> /logs/agent/machina-usage.err || true"
        )
        await self.exec_as_root(environment, command=command, env=env)

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Expose durable Machina usage to Harbor's benchmark ledger."""
        usage_path = self.logs_dir / "machina-usage.json"
        if not usage_path.is_file():
            return
        try:
            payload = json.loads(usage_path.read_text(encoding="utf-8"))
            session = payload.get("session") or {}
            context.n_input_tokens = int(session.get("knownPromptTokens") or 0)
            context.n_cache_tokens = int(session.get("cacheReadTokens") or 0)
            context.n_output_tokens = int(session.get("knownCompletionTokens") or 0)
            context.cost_usd = float(session.get("knownCostUsd") or 0.0)
            context.metadata = {
                **(context.metadata or {}),
                "machina_usage": payload,
            }
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return
