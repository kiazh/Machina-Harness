"""Harbor custom agent for Machina.

Runs the Machina coding agent (https://github.com/kiazh/Machina-Harness) inside
a Harbor task container and exports an ATIF v1.8 trajectory.

Pinned target: Machina 2.4.2 (installed from a prebuilt wheel carried into the
task container). Harbor imports this module as a custom agent, for example::

    harbor run ... --agent /path/to/custom_agent.py:CustomAgent

Design
------
``CustomAgent`` subclasses ``BaseInstalledAgent`` which is itself a
``BaseAgent``; the installed base provides the container install/exec helpers
Machina needs while keeping the ``BaseAgent`` contract (``setup``/``run``/
``version``/``name``/``capabilities``/``MODEL_CONNECTION``).

The run drives Machina's headless ``machina chat`` CLI non-interactively in the
task working directory (``/app``). After the run, a small self-contained
exporter (written into the container at setup) dumps the session's recorded
transcript chunks and durable usage totals as JSON. ``populate_context_post_run``
converts that JSON to ATIF v1.8, attaching each tool observation to the step
that issued the matching call, and validates it with Harbor's own trajectory
models before writing ``trajectory.json``.

No part of this file depends on the Machina development repository: the agent is
installed as a wheel and read through its own installed package.

License: this adapter is distributed under the same terms as the Machina
project (see the repository above). Harbor interfaces are used under Harbor's
license.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shlex
import time
import uuid
from pathlib import Path
from typing import Any

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.agents.model_connection import ModelConnectionSpec
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext, ModelUsage
from harbor.models.trajectories import Trajectory
from harbor.utils.trajectory_validator import TrajectoryValidator

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

AGENT_NAME = "machina"
AGENT_VERSION = "2.4.2"
WORKDIR = "/app"
MACHINA_HOME = "/tmp/machina-home"
LOGS_DIR = "/logs/agent"
DB_URL = "postgresql://postgres:postgres@127.0.0.1:5432/machina"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_PROVIDER = "opencode-go"

# ATIF v1.8 is only claimed because a real, validated export is implemented.
SCHEMA_VERSION = "ATIF-v1.8"

# Harbor passes a model API format as an agent kwarg (``model_api_format``);
# Machina speaks OpenAI-chat-shaped providers. Map the formats we honor and
# reject the rest with a clear error rather than silently misbehaving.
_SUPPORTED_API_FORMATS = {
    "openai_chat_completions",
    "openai-chat",
    "openai",
    None,
    "",
}

# Remote exporter written into the container. It reads Machina's own installed
# package (never the dev repo) and dumps ordered transcript turns + usage as a
# single JSON document. Kept tool-call ids so observations can be linked back.
_EXPORTER = r"""
import asyncio, json, sys
from machina.db.connection import db
from machina.core.context import context_manager
from machina.core.session import session_manager


async def main(out_path):
    await db.connect()
    try:
        session = await session_manager.get_last_active()
        if session is None:
            json.dump({"error": "no active session"}, open(out_path, "w"))
            return
        chunks = await context_manager.get_transcript_chunks(
            session.id, include_embedding=False
        )
        turns = []
        for chunk in reversed(chunks):  # stored newest-first
            payload = getattr(chunk, "payload", None) or {}
            ctype = str(getattr(chunk, "chunk_type", "") or "")
            entry = {"chunk_type": ctype}
            for key in (
                "content", "text", "message", "tool", "args", "arguments",
                "result", "result_preview", "tool_call_id", "id",
                "interrupted", "outcome", "returncode",
            ):
                if key in payload:
                    entry[key] = payload[key]
            turns.append(entry)
        doc = {
            "session_id": str(session.id),
            "title": session.title,
            "agent_id": session.agent_id,
            "turns": turns,
        }
        json.dump(doc, open(out_path, "w"), ensure_ascii=False, default=str)
    finally:
        try:
            await db.close()
        except Exception:
            pass


asyncio.run(main(sys.argv[1]))
"""

# Cancelling a Harbor exec await can leave its container command running.
# Serialize launch and stop so a cancelled launch cannot start after cleanup.
_AGENT_PROCESS = """
import fcntl
import os
import signal
import subprocess
import sys

from machina.core.child_process import kill_tree, process_start_marker

action, path, *command = sys.argv[1:]
with open(path, "a+", encoding="utf-8") as state:
    fcntl.flock(state, fcntl.LOCK_EX)
    state.seek(0)
    previous = state.read()
    if action == "stop":
        state.seek(0)
        state.truncate()
        state.write("cancelled")
        if previous and previous != "cancelled":
            raw_pid, birth = previous.split(maxsplit=1)
            pid = int(raw_pid)
            if process_start_marker(pid) == birth:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        sys.exit(0)
    if previous == "cancelled":
        sys.exit(130)
    timeout, *command = command
    process = subprocess.Popen(command, start_new_session=True)
    birth = process_start_marker(process.pid)
    if birth:
        state.write(f"{process.pid} {birth}")

try:
    status = process.wait(timeout=float(timeout) if timeout else None)
except subprocess.TimeoutExpired:
    kill_tree(process, process.pid)
    process.wait()
    status = 124
sys.exit(status if status >= 0 else 128 - status)
"""


class MachinaConfigurationError(ValueError):
    """Raised for an unusable model/credential/API-format configuration."""


# ---------------------------------------------------------------------------
# Model connection
# ---------------------------------------------------------------------------


def _resolve_api_format(kwargs: dict[str, Any]) -> str | None:
    """Return a normalized, supported API format or raise.

    Honors an explicit ``model_api_format`` override (enum or string). Machina
    only speaks OpenAI-chat-shaped providers, so anything else is rejected with
    a clear error instead of a silent fallback.
    """
    raw = kwargs.get("model_api_format")
    value = getattr(raw, "value", raw)
    if value not in _SUPPORTED_API_FORMATS:
        raise MachinaConfigurationError(
            f"Machina does not support model_api_format={value!r}; "
            "it speaks OpenAI chat-completions providers only."
        )
    return value if value else None


def _redact(text: str, *secrets: str | None) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***")
    return out


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


_PROVIDER_FAILURE_MARKERS = (
    "llm provider error",
    "stream ended without a terminal frame",
    "truncatedstreamerror",
    "llm stream ultimately failed",
    "all connection attempts failed",
)


def _is_provider_failure(text: str) -> bool:
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in _PROVIDER_FAILURE_MARKERS)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class CustomAgent(BaseInstalledAgent):
    """Install Machina into a task container, run it, and export ATIF v1.8."""

    DEFAULT_SETUP_TIMEOUT_SEC = 1800.0

    # A real, validated ATIF v1.8 trajectory is produced by
    # ``populate_context_post_run``; nothing else is claimed.
    capabilities = AgentCapabilities(atif=True)

    # Machina reads a provider slug + a per-provider credential from its own
    # environment. Harbor forwards the provider's standard credential env
    # unchanged (same passthrough contract goose/opencode use).
    MODEL_CONNECTION = ModelConnectionSpec(default_provider="deepseek", passthrough=True)

    def __init__(
        self,
        *args: Any,
        run_timeout_sec: float | str | None = None,
        task_timeout_sec: float | str | None = None,
        **kwargs: Any,
    ) -> None:
        # Capture model-connection kwargs before the base constructor drops
        # unmodeled extras. These never hold secret *values*, only names.
        self._api_format = _resolve_api_format(kwargs)
        self._api_key_name = kwargs.get("model_api_key_name")
        self._api_base = kwargs.get("api_base") or kwargs.get("base_url")
        if (
            self._api_base
            and self._api_key_name
            and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self._api_key_name)
        ):
            raise MachinaConfigurationError(
                "model_api_key_name must be an environment variable name"
            )
        self._instruction = ""
        self._run_metadata: dict[str, Any] = {}
        self._run_timeout_sec = None if run_timeout_sec is None else float(run_timeout_sec)
        if self._run_timeout_sec is not None and (
            not math.isfinite(self._run_timeout_sec) or self._run_timeout_sec <= 0
        ):
            raise MachinaConfigurationError("run_timeout_sec must be positive and finite")
        self._task_timeout_sec = None if task_timeout_sec is None else float(task_timeout_sec)
        if self._task_timeout_sec is not None and (
            not math.isfinite(self._task_timeout_sec) or self._task_timeout_sec <= 0
        ):
            raise MachinaConfigurationError("task_timeout_sec must be positive and finite")
        self._retry_provider_failure = _as_bool(kwargs.get("retry_provider_failure"))
        try:
            retry_limit = int(kwargs.get("provider_retry_limit", 1))
        except (TypeError, ValueError):
            retry_limit = 1
        self._provider_retry_limit = max(0, min(retry_limit, 2))
        super().__init__(*args, **kwargs)

    def _effective_run_timeout(self) -> float | None:
        """Keep the inner deadline safely below the task's own agent timeout."""
        if self._run_timeout_sec is None:
            return None
        if self._task_timeout_sec is None:
            return self._run_timeout_sec
        return max(1.0, min(self._run_timeout_sec, self._task_timeout_sec - 60.0))

    @staticmethod
    def name() -> str:
        return AGENT_NAME

    def version(self) -> str | None:
        return AGENT_VERSION

    # -- installation ------------------------------------------------------

    @staticmethod
    def _wheel_path() -> Path:
        """Locate the Machina wheel to install into the container."""
        explicit = os.environ.get("MACHINA_HARBOR_WHEEL")
        if explicit:
            path = Path(explicit)
            if path.is_file():
                return path
            raise MachinaConfigurationError(
                f"MACHINA_HARBOR_WHEEL does not point at a file: {explicit}"
            )
        search_roots = [
            Path.cwd() / "dist",
            Path(__file__).resolve().parent / "dist",
        ]
        candidates: list[Path] = []
        for root in search_roots:
            if root.is_dir():
                candidates += sorted(
                    root.glob("machina-*.whl"),
                    key=lambda item: item.stat().st_mtime,
                    reverse=True,
                )
        if not candidates:
            raise MachinaConfigurationError(
                "No Machina wheel found. Build one with `uv build --wheel` "
                "or set MACHINA_HARBOR_WHEEL to its path."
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
        """Provision Postgres+pgvector, install the wheel, init the DB.

        ``BaseInstalledAgent`` calls this from ``setup``. Every step is bounded
        by an explicit timeout; pgvector is mandatory (the schema declares
        ``vector`` columns), so a prebuilt PGDG package is preferred over a slow
        from-source build, which remains the fallback.
        """
        await self.exec_as_root(
            environment,
            command=(
                "set -e; export DEBIAN_FRONTEND=noninteractive; "
                "APT='apt-get install -y --no-install-recommends'; "
                "apt-get update -qq; "
                "$APT python3 python3-pip postgresql ca-certificates curl; "
                'PGMAJOR="$(ls /etc/postgresql 2>/dev/null | head -1)"; '
                'echo "postgres major: ${PGMAJOR:-unknown}"; '
                'if $APT "postgresql-${PGMAJOR}-pgvector"; then '
                '  echo "pgvector from base repo"; '
                "else "
                "  install -d /usr/share/postgresql-common/pgdg; "
                "  curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc "
                "    -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc; "
                "  . /etc/os-release 2>/dev/null; "
                '  echo "deb [signed-by=/usr/share/postgresql-common/pgdg/'
                "apt.postgresql.org.asc] "
                'https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main"'
                "    > /etc/apt/sources.list.d/pgdg.list; "
                "  apt-get update -qq; "
                '  $APT "postgresql-${PGMAJOR}-pgvector" || '
                "  ( $APT git build-essential postgresql-server-dev-all && "
                "    git clone --depth 1 https://github.com/pgvector/pgvector.git "
                "/tmp/pgvector && "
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
            command=f"python3 -m machina init --db-url {shlex.quote(DB_URL)}",
            env={"MACHINA_HOME": MACHINA_HOME, "DATABASE_URL": DB_URL},
            timeout_sec=300,
        )
        # Write the self-contained exporter into the container.
        await self.exec_as_root(
            environment,
            command=(
                f"mkdir -p {MACHINA_HOME} {LOGS_DIR} && "
                f"cat > {MACHINA_HOME}/export_atif.py <<'MACHINA_EXPORT_EOF'\n"
                f"{_EXPORTER}\n"
                "MACHINA_EXPORT_EOF"
            ),
            timeout_sec=60,
        )
        auth = None if self._api_base else self._opencode_auth_path()
        if auth is not None:
            await self.exec_as_root(
                environment,
                command=f"mkdir -p {MACHINA_HOME}/auth",
                timeout_sec=60,
            )
            await environment.upload_file(auth, f"{MACHINA_HOME}/auth/opencode-go.json")

    # -- execution ---------------------------------------------------------

    def _model_id(self) -> str:
        requested = (self.model_name or "").partition("/")[2] or (self.model_name or "")
        return requested or DEFAULT_MODEL

    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        """Run Machina headless in ``/app`` and record its outputs.

        The instruction is passed as a single safely-quoted argv element. A
        non-zero Machina exit is preserved: execution/cancellation failures
        surface through the exec result rather than being swallowed, while the
        transcript already written to the DB is still exported afterward.
        """
        model = self._model_id()
        auth_present = not self._api_base and self._opencode_auth_path() is not None
        provider = DEFAULT_PROVIDER if auth_present else "deepseek"
        if self._api_base:
            provider = "custom"
        # Keep the real instruction for the ATIF root step; Machina does not
        # echo it back, so the trajectory would otherwise lack it.
        self._instruction = instruction
        self._run_metadata.clear()
        run_timeout = self._effective_run_timeout()

        env: dict[str, str] = {
            "DATABASE_URL": DB_URL,
            "MACHINA_HOME": MACHINA_HOME,
            "MACHINA_WORKSPACE_ROOT": WORKDIR,
            "MACHINA_ENV_FILE": "/dev/null",
            "MACHINA_PROVIDER": provider,
            "MACHINA_MODEL": model,
            "MACHINA_MODEL_SELECTION": "pinned",
            "MACHINA_TERMINAL_SHELL": "posix",
        }
        if run_timeout is not None:
            # Build by the halfway point, warn five minutes before the stop,
            # then force a tool-free final answer early enough to export and
            # verify before the task's own agent timeout.
            started = time.time()
            env["MACHINA_RUN_BUILD_EPOCH"] = str(int(started + max(1.0, run_timeout * 0.55)))
            env["MACHINA_RUN_DEADLINE_EPOCH"] = str(int(started + max(1.0, run_timeout - 300)))
        if auth_present:
            env["MACHINA_OPENCODE_GO_AUTH_FILE"] = f"{MACHINA_HOME}/auth/opencode-go.json"
        if self._api_base:
            env["CUSTOM_BASE_URL"] = self._api_base

        logs = shlex.quote(LOGS_DIR)
        prepare = f"mkdir -p {logs} {shlex.quote(MACHINA_HOME)}"
        if self._api_base and self._api_key_name and self._api_key_name != "CUSTOM_API_KEY":
            # Read Harbor's injected credential inside the runtime. The
            # command and controller-side metadata carry only its name.
            prepare += f' && export CUSTOM_API_KEY="${{{self._api_key_name}:-}}"'
        chat = shlex.join(
            [
                "python3",
                "-m",
                "machina",
                "chat",
                "--provider",
                provider,
                "--model",
                model,
                "--mode",
                "full",
                "--quiet",
                instruction,
            ]
        )
        chat += f" 2>&1 | tee {logs}/machina.txt; exit ${{PIPESTATUS[0]}}"
        export = (
            f"python3 {shlex.quote(MACHINA_HOME)}/export_atif.py {logs}/machina-transcript.json "
            f"> {logs}/export.err 2>&1 || true; "
            f"python3 -m machina usage --json > {logs}/machina-usage.json "
            f"2> {logs}/machina-usage.err || true"
        )

        attempts = self._provider_retry_limit + 1 if self._retry_provider_failure else 1
        result = None
        for attempt in range(attempts):
            state_path = f"{MACHINA_HOME}/.harbor-process-{uuid.uuid4().hex}"
            launch = shlex.join(
                [
                    "python3",
                    "-c",
                    _AGENT_PROCESS,
                    "start",
                    state_path,
                    str(run_timeout or ""),
                    "bash",
                    "-c",
                    chat,
                ]
            )
            # On a guest-side timeout, export before returning to Harbor so a
            # disconnected controller cannot prevent the logs from being saved.
            run_cmd = (
                f"{prepare} && cd {shlex.quote(WORKDIR)} && {launch}; status=$?; "
                f'if [ "$status" -eq 124 ]; then {export}; fi; exit "$status"'
            )
            try:
                result = await environment.exec(run_cmd, env=env)
            except asyncio.CancelledError:
                stop = shlex.join(["python3", "-c", _AGENT_PROCESS, "stop", state_path])
                try:
                    cleanup = await environment.exec(
                        f"{prepare} && {stop} && ({export})", env=env, timeout_sec=45
                    )
                    if cleanup.return_code != 0:
                        self.logger.warning(
                            "Machina cancellation cleanup exited %s", cleanup.return_code
                        )
                except Exception as exc:
                    self.logger.warning(
                        "Machina cancellation cleanup failed (%s)", type(exc).__name__
                    )
                raise

            if result.return_code == 124 and run_timeout is not None:
                self._run_metadata["machina_exit_code"] = result.return_code
                self._run_metadata["machina_run_timeout_sec"] = run_timeout
                raise TimeoutError(f"Machina reached its {run_timeout:g}s run limit")
            if result.return_code != 124:
                attempt_export = (
                    f"cp {logs}/machina.txt {logs}/machina-attempt-{attempt + 1}.txt "
                    f"2>/dev/null || true; {export}"
                )
                await environment.exec(attempt_export, env=env, timeout_sec=45)
            if result.return_code == 0:
                break

            text = (result.stderr or "") + "\n" + (result.stdout or "")
            if attempt + 1 < attempts and _is_provider_failure(text):
                self._run_metadata["provider_retry_count"] = attempt + 1
                self.logger.warning(
                    "Machina provider failure; retrying (%d/%d)",
                    attempt + 1,
                    attempts - 1,
                )
                continue
            key = os.environ.get(self._api_key_name) if self._api_key_name else None
            tail = _redact(text, key)[-2000:]
            raise self._failure(f"machina chat exited {result.return_code}: {tail or 'no output'}")

        self._run_metadata["machina_exit_code"] = result.return_code if result else None

    @staticmethod
    def _failure(message: str) -> Exception:
        try:
            from harbor.agents.installed.base import NonZeroAgentExitCodeError

            return NonZeroAgentExitCodeError(message)
        except Exception:
            return RuntimeError(message)

    # -- trajectory export -------------------------------------------------

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Backfill usage onto the context and write a validated ATIF file.

        Runs on the host after logs sync back. Usage totals come from Machina's
        durable ledger; the trajectory comes from the recorded transcript. Both
        are optional: a missing artifact degrades to a clearly-marked partial
        export rather than a crash. No reasoning, tokens, or costs are invented.
        """
        # Harbor invokes this hook only for an empty context after downloading
        # agent logs. Record the exit metadata here with the usage and trace.
        if self._run_metadata:
            context.metadata = {**(context.metadata or {}), **self._run_metadata}
        self._apply_usage(context)
        self._record_model_usage(context, self._model_id())
        self._write_trajectory(context)

    def _apply_usage(self, context: AgentContext) -> None:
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
            context.metadata = {**(context.metadata or {}), "machina_usage": payload}
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return

    def _write_trajectory(self, context: AgentContext) -> None:
        transcript_path = self.logs_dir / "machina-transcript.json"
        model = self._model_id()
        instruction = self._instruction or "(task instruction)"
        turns: list[dict[str, Any]] = []
        complete = True
        session_id = None
        if transcript_path.is_file():
            try:
                doc = json.loads(transcript_path.read_text(encoding="utf-8"))
                turns = doc.get("turns") or []
                session_id = doc.get("session_id")
            except (OSError, ValueError):
                complete = False
        else:
            complete = False

        steps = self._build_steps(instruction, turns)
        trace: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "session_id": session_id,
            "trajectory_id": session_id or str(uuid.uuid4()),
            "agent": {"name": AGENT_NAME, "version": AGENT_VERSION, "model_name": model},
            "steps": steps,
            "final_metrics": self._final_metrics(context, len(steps)),
        }
        if not complete:
            trace["notes"] = (
                "Incomplete export: the recorded transcript was missing or "
                "unreadable, so only the available history is included."
            )
            trace["extra"] = {"export_status": "partial"}

        self._save_and_validate(trace, context)

    def _build_steps(self, instruction: str, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert ordered Machina turns into sequential ATIF steps.

        A ``user`` turn is a user step; an ``assistant`` turn is an agent step;
        a ``tool`` turn becomes a tool call on the current agent step with its
        result attached as a matching observation (linked by tool_call_id).
        Streaming is already collapsed in the stored transcript, so no updates
        are duplicated.
        """
        steps: list[dict[str, Any]] = [{"step_id": 1, "source": "user", "message": instruction}]
        current_agent: dict[str, Any] | None = None
        for turn in turns:
            ctype = str(turn.get("chunk_type") or "")
            if ctype in ("user", "user_message"):
                current_agent = None
                text = _text(turn)
                # Machina stores the opening user turn too; don't duplicate the
                # instruction already injected as step 1.
                if len(steps) == 1 and text.strip() == instruction.strip():
                    continue
                steps.append(
                    {
                        "step_id": len(steps) + 1,
                        "source": "user",
                        "message": text,
                    }
                )
            elif ctype in ("assistant", "assistant_message"):
                current_agent = {
                    "step_id": len(steps) + 1,
                    "source": "agent",
                    "model_name": None,
                    "message": _text(turn),
                }
                steps.append(current_agent)
            elif ctype in ("tool_call", "tool"):
                self._attach_tool(steps, current_agent, turn)
            elif ctype in ("system", "compression_summary"):
                current_agent = None
                steps.append(
                    {
                        "step_id": len(steps) + 1,
                        "source": "system",
                        "message": _text(turn) or "(summary of earlier context)",
                    }
                )
        for step in steps:
            if step.get("model_name") is None:
                step.pop("model_name", None)
        return steps

    def _attach_tool(
        self,
        steps: list[dict[str, Any]],
        current_agent: dict[str, Any] | None,
        turn: dict[str, Any],
    ) -> None:
        call_id = str(turn.get("tool_call_id") or turn.get("id") or uuid.uuid4())
        name = str(turn.get("tool") or "tool")
        args = turn.get("args")
        if not isinstance(args, dict):
            args = turn.get("arguments") if isinstance(turn.get("arguments"), dict) else {}
        result = turn.get("result")
        if result is None:
            result = turn.get("result_preview")
        host = current_agent
        if host is None:
            host = {
                "step_id": len(steps) + 1,
                "source": "agent",
                "message": "",
            }
            steps.append(host)
        host.setdefault("tool_calls", []).append(
            {"tool_call_id": call_id, "function_name": name, "arguments": args}
        )
        observation = host.setdefault("observation", {"results": []})
        observation["results"].append(
            {"source_call_id": call_id, "content": _text({"content": result})}
        )

    def _final_metrics(self, context: AgentContext, total_steps: int) -> dict[str, Any]:
        metrics: dict[str, Any] = {"total_steps": total_steps}
        if context.n_input_tokens is not None:
            metrics["total_prompt_tokens"] = context.n_input_tokens
        if context.n_output_tokens is not None:
            metrics["total_completion_tokens"] = context.n_output_tokens
        if context.n_cache_tokens is not None:
            metrics["total_cached_tokens"] = context.n_cache_tokens
        if context.cost_usd is not None:
            metrics["total_cost_usd"] = context.cost_usd
        return metrics

    def _save_and_validate(self, trace: dict[str, Any], context: AgentContext) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        path = self.logs_dir / "trajectory.json"
        try:
            document = Trajectory.model_validate(trace).to_json_dict()
        except Exception as exc:  # pydantic validation or shape error
            # Preserve whatever we have and mark it, rather than lose history.
            context.metadata = {
                **(context.metadata or {}),
                "trajectory_error": str(exc)[:500],
            }
            trace.setdefault("extra", {})["export_status"] = "invalid"
            path.write_text(
                json.dumps(trace, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
        validator = TrajectoryValidator()
        if not validator.validate(path, validate_images=False):
            context.metadata = {
                **(context.metadata or {}),
                "trajectory_validation_errors": validator.get_errors()[:20],
            }

    # Make model_usage available to Harbor's ledger when totals are known.
    def _record_model_usage(self, context: AgentContext, model: str) -> None:
        if context.n_input_tokens is None and context.n_output_tokens is None:
            return
        context.model_usage = {
            model: ModelUsage(
                n_input_tokens=context.n_input_tokens or 0,
                n_cache_tokens=context.n_cache_tokens or 0,
                n_output_tokens=context.n_output_tokens or 0,
                cost_usd=context.cost_usd,
            )
        }


def _text(turn: dict[str, Any]) -> str:
    """Flatten a transcript turn's text-bearing fields to a string."""
    for key in ("content", "text", "message", "result", "result_preview"):
        value = turn.get(key)
        if isinstance(value, str) and value:
            return value
        if value is not None and not isinstance(value, str):
            try:
                return json.dumps(value, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                return str(value)
    return ""
