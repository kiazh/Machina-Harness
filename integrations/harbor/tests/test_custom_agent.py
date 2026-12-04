import asyncio
import os
import shlex
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.trial.single_step import SingleStepTrial

from integrations.harbor import custom_agent


class RemoteExec:
    """Model a remote exec that keeps running after its client disconnects."""

    def __init__(self, env):
        self.env = env
        self.commands = []

    async def exec(self, command, env, timeout_sec=None):
        process = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            command,
            env={**os.environ, **env, **self.env},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        result = asyncio.create_task(process.communicate())
        self.commands.append((process, result))
        stdout, stderr = await asyncio.shield(result)
        return ExecResult(
            stdout=stdout.decode(),
            stderr=stderr.decode(),
            return_code=process.returncode,
        )


class CustomAgentProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_proxy_takes_precedence_over_opencode_auth(self):
        with tempfile.TemporaryDirectory() as workspace:
            agent = custom_agent.CustomAgent(
                logs_dir=Path(workspace),
                model_name="openai/deepseek-v4.1-flash-1017",
                api_base="http://127.0.0.1:4011/v1",
                model_api_key_name="OPENAI_API_KEY",
            )
            environment = SimpleNamespace(exec=AsyncMock(return_value=ExecResult(return_code=0)))
            with patch.object(agent, "_opencode_auth_path") as auth:
                await agent.run("test task", environment, AgentContext())

            auth.assert_not_called()
            command = environment.exec.await_args_list[0].args[0]
            env = environment.exec.await_args_list[0].kwargs["env"]
            self.assertIn("--provider custom --model deepseek-v4.1-flash-1017", command)
            self.assertIn('export CUSTOM_API_KEY="${OPENAI_API_KEY:-}"', command)
            self.assertEqual(env["CUSTOM_BASE_URL"], "http://127.0.0.1:4011/v1")
            self.assertEqual(env["MACHINA_MODEL_SELECTION"], "pinned")
            self.assertNotIn("MACHINA_OPENCODE_GO_AUTH_FILE", env)

    async def test_harbor_imports_usage_and_trajectory_after_a_normal_exit(self):
        with tempfile.TemporaryDirectory() as workspace:
            logs = Path(workspace)
            (logs / "machina-usage.json").write_text(
                '{"session":{"knownPromptTokens":70,"knownCompletionTokens":8}}'
            )
            (logs / "machina-transcript.json").write_text(
                '{"turns":[{"chunk_type":"assistant_message","content":"Done."}]}'
            )
            agent = custom_agent.CustomAgent(logs_dir=logs)
            environment = SimpleNamespace(exec=AsyncMock(return_value=ExecResult(return_code=0)))
            context = AgentContext()
            await agent.run("test task", environment, context)

            trial = SimpleNamespace(agent=agent, user_agent=None)
            SingleStepTrial._populate_agent_context(trial, context)

            self.assertEqual(context.n_input_tokens, 70)
            self.assertEqual(context.metadata["machina_exit_code"], 0)
            self.assertTrue((logs / "trajectory.json").exists())

    async def test_remote_deadline_stops_the_process_group(self):
        with tempfile.TemporaryDirectory() as workspace:
            state = str(Path(workspace) / "state")
            environment = RemoteExec({"PYTHONPATH": str(Path(__file__).resolve().parents[3])})
            command = shlex.join(
                [
                    sys.executable,
                    "-c",
                    custom_agent._AGENT_PROCESS,
                    "start",
                    state,
                    "0.05",
                    "bash",
                    "-c",
                    "sleep 120 & wait",
                ]
            )
            async with asyncio.timeout(3):
                result = await environment.exec(command, env={})
            self.assertEqual(result.return_code, 124)

    async def test_cancellation_before_launch_prevents_late_execution(self):
        with tempfile.TemporaryDirectory() as workspace:
            state = str(Path(workspace) / "state")
            started = str(Path(workspace) / "started")
            environment = RemoteExec({"PYTHONPATH": str(Path(__file__).resolve().parents[3])})
            driver = [sys.executable, "-c", custom_agent._AGENT_PROCESS]
            stopped = await environment.exec(shlex.join([*driver, "stop", state]), env={})
            self.assertEqual(stopped.return_code, 0)
            result = await environment.exec(
                shlex.join([*driver, "start", state, "", "touch", started]),
                env={},
            )
            self.assertEqual(result.return_code, 130)
            self.assertFalse(Path(started).exists())

    async def test_cancellation_stops_remote_chat_and_exports_before_returning(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            home = root / "home"
            home.mkdir()
            logs = root / "logs"
            started = root / "pid"
            (home / "export_atif.py").write_text(
                "from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_text('{}')\n"
            )
            python_shim = root / "python3"
            python_shim.write_text(
                "#!/bin/bash\n"
                'if [[ "$1 $2 $3" == "-m machina chat" ]]; then\n'
                '  echo "$$" > "$MACHINA_TEST_PID"\n'
                "  exec sleep 120\n"
                "fi\n"
                'if [[ "$1 $2 $3" == "-m machina usage" ]]; then\n'
                '  echo "{}"\n'
                "  exit 0\n"
                "fi\n"
                f'exec {shlex.quote(sys.executable)} "$@"\n'
            )
            python_shim.chmod(0o755)
            environment = RemoteExec(
                {
                    "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                    "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
                    "MACHINA_TEST_PID": str(started),
                }
            )
            with (
                patch.object(custom_agent, "MACHINA_HOME", str(home)),
                patch.object(custom_agent, "LOGS_DIR", str(logs)),
                patch.object(custom_agent, "WORKDIR", workspace),
                patch.object(custom_agent.CustomAgent, "_opencode_auth_path", return_value=None),
            ):
                agent = custom_agent.CustomAgent(logs_dir=logs)
                running = asyncio.create_task(agent.run("test task", environment, AgentContext()))
                try:
                    async with asyncio.timeout(5):
                        while not started.exists() or not started.stat().st_size:
                            await asyncio.sleep(0.01)
                    running.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await running
                    self.assertTrue((logs / "machina-transcript.json").is_file())
                    self.assertTrue((logs / "machina-usage.json").is_file())
                    await asyncio.wait_for(asyncio.shield(environment.commands[0][1]), 2)
                finally:
                    if (
                        environment.commands
                        and not environment.commands[0][1].done()
                        and started.is_file()
                        and started.stat().st_size
                    ):
                        try:
                            os.kill(int(started.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    await asyncio.gather(
                        *(result for _, result in environment.commands),
                        return_exceptions=True,
                    )
