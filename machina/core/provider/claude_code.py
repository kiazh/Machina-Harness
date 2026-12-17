"""Claude Code CLI provider — model calls through the user's Claude Code login.

Machina never reads or stores Claude.ai OAuth tokens. This provider runs the
user's installed, unmodified ``claude`` CLI (signed in with
``claude auth login``) as a model backend: Claude Code sends the request with
the user's own login, and Machina streams back the reply. Tools are disabled
for this backend (``--tools ""``) so Claude Code does not execute workspace
actions outside Machina's tool/permission loop; use an API-key provider when
Machina's own tools are needed.

Every call is bounded, disables user hooks/settings through
``--setting-sources ""`` and ``--settings '{"disableAllHooks":true}'``, and
ignores user MCP servers (``--strict-mcp-config``) so the model call stays
deterministic and does not inherit unrelated Claude Code plugins.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Any

from machina.core.models import LLMResponse, StreamEvent, ToolDefinition
from machina.core.provider.base import LLMProvider
from machina.core.provider.usage_map import parse_anthropic_usage
from machina.security import claude_code_auth

_PROVIDER_NAME = "claude-code"
_DEFAULT_TIMEOUT_SECONDS = 600.0
_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        return "\n".join(part for part in parts if part)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False, default=str)


def _conversation(messages: list[dict[str, Any]]) -> tuple[str, str]:
    """Return ``(system_prompt, prompt)`` for the Claude Code CLI."""
    system_parts: list[str] = []
    turns: list[tuple[str, str]] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user").strip().lower()
        text = _content_text(message.get("content"))
        if role == "system":
            if text.strip():
                system_parts.append(text.strip())
            continue
        if not text.strip():
            continue
        if role == "user":
            turns.append(("User", text))
        elif role == "assistant":
            turns.append(("Assistant", text))
        elif role == "tool":
            name = str(message.get("name") or "tool")
            turns.append((f"Tool result ({name})", text))
        else:
            turns.append((role.title(), text))
    system_prompt = "\n\n".join(system_parts)
    if len(turns) == 1 and turns[0][0] == "User":
        return system_prompt, turns[0][1]
    if not turns:
        return system_prompt, ""
    blocks = [f"{role}:\n{text}" for role, text in turns]
    blocks.append("Reply as the assistant to the latest message.")
    return system_prompt, "\n\n".join(blocks)


def _friendly_error(text: str) -> str:
    detail = " ".join(str(text or "").split())[:300]
    lowered = detail.lower()
    if any(
        marker in lowered
        for marker in (
            "not logged in",
            "authentication_failed",
            "please run /login",
            "invalid api key",
            "oauth token",
            "login expired",
        )
    ):
        return (
            "Claude Code is not signed in or its login expired. "
            "Run `claude auth login` in a terminal, then retry."
        )
    return f"Claude Code provider error: {detail or 'request failed'}"


def _usage(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return parse_anthropic_usage(raw)


class ClaudeCodeProvider(LLMProvider):
    """Claude subscription access delegated to the installed Claude Code CLI."""

    DEFAULT_MODEL = "sonnet"
    PROVIDER_NAME = _PROVIDER_NAME

    def __init__(
        self,
        model: str | None = None,
        reasoning_effort: str | None = None,
        *,
        cli_path: str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.model = str(model or self.DEFAULT_MODEL).strip() or self.DEFAULT_MODEL
        self._reasoning_effort = str(reasoning_effort or "").strip().lower()
        self._cli_path = cli_path
        self._timeout = float(timeout)

    def _binary(self) -> str:
        path = self._cli_path or claude_code_auth.find_binary()
        if not path:
            raise_missing = (
                "Claude Code is not installed. Install it from "
                f"{claude_code_auth.INSTALL_URL}, then run `claude auth login`."
            )
            from machina.core.exceptions import ProviderError

            raise ProviderError(raise_missing)
        return path

    def _command(
        self,
        binary: str,
        resolved_model: str,
        system_prompt: str,
    ) -> list[str]:
        cmd = [
            binary,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--setting-sources",
            "",
            "--settings",
            '{"disableAllHooks": true}',
            "--tools",
            "",
            "--model",
            resolved_model,
        ]
        if system_prompt:
            cmd.extend(["--system-prompt", system_prompt])
        if self._reasoning_effort in _EFFORTS:
            cmd.extend(["--effort", self._reasoning_effort])
        return cmd

    async def stream_complete(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        tools: list[ToolDefinition] | None = None,
        reasoning_effort: str | None = None,
        session_id: Any | None = None,
        agent_id: str | None = None,
        usage_reserved: bool = False,
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream one Claude Code reply as Machina StreamEvents (text-only)."""
        del temperature, max_tokens, tools, session_id, agent_id, usage_reserved
        from machina.core.exceptions import ProviderError

        binary = self._binary()
        resolved_model = str(model or self.model or self.DEFAULT_MODEL).strip()
        system_prompt, prompt = _conversation(list(messages))
        if not prompt:
            raise ProviderError("Claude Code provider received no prompt text")
        cmd = self._command(binary, resolved_model, system_prompt)
        env = dict(os.environ)
        env.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=os.name != "nt",
            )
        except OSError as error:
            raise ProviderError(f"Could not start Claude Code ({type(error).__name__}).") from None

        async def _feed_stdin() -> None:
            assert process.stdin is not None
            try:
                process.stdin.write(prompt.encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with suppress(Exception):
                    process.stdin.close()

        async def _read_stderr() -> bytes:
            if process.stderr is None:
                return b""
            with suppress(Exception):
                return await process.stderr.read()
            return b""

        writer = asyncio.create_task(_feed_stdin())
        stderr_task = asyncio.create_task(_read_stderr())
        saw_partial_text = False
        parts: list[str] = []
        final_result: dict[str, Any] | None = None
        result_error: str | None = None
        started = asyncio.get_running_loop().time()
        try:
            assert process.stdout is not None
            while True:
                remaining = self._timeout - (asyncio.get_running_loop().time() - started)
                if remaining <= 0:
                    raise ProviderError("Claude Code timed out")
                try:
                    raw_line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
                except TimeoutError:
                    raise ProviderError("Claude Code timed out") from None
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                event_type = event.get("type")
                if event_type == "stream_event":
                    inner = event.get("event")
                    if not isinstance(inner, dict):
                        continue
                    if inner.get("type") != "content_block_delta":
                        continue
                    delta = inner.get("delta")
                    if not isinstance(delta, dict) or delta.get("type") != "text_delta":
                        continue
                    text = delta.get("text")
                    if isinstance(text, str) and text:
                        saw_partial_text = True
                        parts.append(text)
                        yield StreamEvent(type="text", content=text)
                elif event_type == "assistant":
                    if saw_partial_text or event.get("error"):
                        continue
                    message = event.get("message")
                    blocks = message.get("content") if isinstance(message, dict) else None
                    if not isinstance(blocks, list):
                        continue
                    for block in blocks:
                        if (
                            isinstance(block, dict)
                            and block.get("type") == "text"
                            and isinstance(block.get("text"), str)
                            and block["text"]
                        ):
                            parts.append(block["text"])
                            yield StreamEvent(type="text", content=block["text"])
                elif event_type == "result":
                    final_result = event
                    if event.get("is_error"):
                        result_error = str(event.get("result") or event.get("error") or "")
            returncode = await process.wait()
            stderr_text = (await stderr_task).decode("utf-8", "replace")
            if result_error is not None:
                raise ProviderError(_friendly_error(result_error))
            if final_result is None and returncode != 0:
                raise ProviderError(_friendly_error(stderr_text))
            if final_result is not None and not saw_partial_text and not parts:
                result_text = final_result.get("result")
                if isinstance(result_text, str) and result_text:
                    parts.append(result_text)
                    yield StreamEvent(type="text", content=result_text)
            if final_result is not None and final_result.get("is_error"):
                raise ProviderError(_friendly_error(str(final_result.get("result") or "")))
            if returncode != 0 and not parts:
                raise ProviderError(_friendly_error(stderr_text))
            content = "".join(parts)
            if not content:
                detail = ""
                if final_result is not None:
                    detail = str(final_result.get("result") or "")
                raise ProviderError(
                    _friendly_error(detail or stderr_text or "Claude Code returned no text")
                )
            response = LLMResponse(
                content=content,
                model=resolved_model,
                usage=_usage(final_result.get("usage") if final_result else None),
                raw={
                    "provider": _PROVIDER_NAME,
                    "total_cost_usd": (
                        final_result.get("total_cost_usd") if final_result else None
                    ),
                },
                tool_calls=[],
            )
            yield StreamEvent(type="done", response=response)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError, OSError):
                    process.terminate()
                with suppress(Exception):
                    await asyncio.wait_for(process.wait(), timeout=3.0)
                if process.returncode is None:
                    with suppress(ProcessLookupError, OSError):
                        process.kill()
                    with suppress(Exception):
                        await process.wait()
            for task in (writer, stderr_task):
                if not task.done():
                    task.cancel()
                with suppress(Exception, asyncio.CancelledError):
                    await task

    async def complete(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        tools: list[ToolDefinition] | None = None,
        reasoning_effort: str | None = None,
        session_id: Any | None = None,
        agent_id: str | None = None,
        usage_reserved: bool = False,
    ) -> LLMResponse:
        response: LLMResponse | None = None
        async for event in self.stream_complete(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            reasoning_effort=reasoning_effort,
            session_id=session_id,
            agent_id=agent_id,
            usage_reserved=usage_reserved,
        ):
            if event.type == "done" and isinstance(event.response, LLMResponse):
                response = event.response
        if response is None:
            from machina.core.exceptions import ProviderError

            raise ProviderError("Claude Code stream produced no terminal response")
        return response

    async def close(self) -> None:
        return None
