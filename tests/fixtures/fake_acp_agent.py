#!/usr/bin/env python3
"""Fixture external ACP agent used by tests (no database, no network).

Speaks ACP over stdio via the real ``acp`` SDK. Prompt keywords trigger
deterministic behaviors:

- ``PERMISSION``: send ``session/request_permission`` for an execute tool call
  and echo the selected option id (or ``cancelled``).
- ``MANY``: emit 1,000 text/tool updates quickly (backpressure test).
- ``SLOW``: wait for cancellation (or 30s) before returning ``cancelled``.
- ``ECHO <text>``: reply with text chunks.
- default: reply ``fixture:<first 40 chars>``.
"""

from __future__ import annotations

import asyncio
import sys

from acp import PROTOCOL_VERSION, Agent, RequestError, run_agent
from acp.interfaces import Client
from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    AgentThoughtChunk,
    Implementation,
    InitializeResponse,
    NewSessionResponse,
    PermissionOption,
    PromptCapabilities,
    PromptResponse,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
)


class FixtureAgent(Agent):
    def __init__(self) -> None:
        self._conn: Client | None = None
        self._sessions: set[str] = set()
        self._cancelled: dict[str, asyncio.Event] = {}
        self._counter = 0

    def on_connect(self, conn: Client) -> None:
        self._conn = conn

    async def initialize(
        self,
        protocol_version: int,
        client_capabilities=None,
        client_info=None,
        **kwargs,
    ) -> InitializeResponse:
        del protocol_version, client_capabilities, client_info, kwargs
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(
                load_session=True,
                prompt_capabilities=PromptCapabilities(
                    image=False, audio=False, embedded_context=True
                ),
            ),
            agent_info=Implementation(name="fixture-acp", title="Fixture ACP", version="0.1.0"),
            auth_methods=[],
        )

    async def new_session(self, cwd: str, **kwargs) -> NewSessionResponse:
        del kwargs
        self._counter += 1
        session_id = f"fixture-session-{self._counter}"
        self._sessions.add(session_id)
        self._cancelled[session_id] = asyncio.Event()
        return NewSessionResponse(session_id=session_id)

    async def load_session(self, cwd: str, session_id: str, **kwargs):
        del cwd, kwargs
        if session_id not in self._sessions:
            raise RequestError(-32602, "session not found")
        self._cancelled.setdefault(session_id, asyncio.Event())
        return None

    async def set_session_mode(self, session_id: str, mode_id: str, **kwargs):
        del session_id, mode_id, kwargs
        return None

    async def cancel(self, session_id: str, **kwargs) -> None:
        del kwargs
        event = self._cancelled.get(session_id)
        if event is not None:
            event.set()

    async def _text(self, session_id: str, text: str) -> None:
        assert self._conn is not None
        await self._conn.session_update(
            session_id=session_id,
            update=AgentMessageChunk(content=TextContentBlock(text=text)),
        )

    async def prompt(self, session_id: str, prompt, **kwargs) -> PromptResponse:
        del kwargs
        if session_id not in self._sessions:
            raise RequestError(-32602, "session not found")
        self._cancelled[session_id] = asyncio.Event()
        cancel = self._cancelled[session_id]
        text = "".join(
            getattr(block, "text", "") or "" for block in prompt if getattr(block, "text", None)
        ).strip()
        assert self._conn is not None
        if text.startswith("PERMISSION"):
            kind = "execute"
            if "WRITE" in text:
                kind = "edit"
            options = [
                PermissionOption(option_id="allow-1", name="Allow once", kind="allow_once"),
                PermissionOption(
                    option_id="allow-always-1", name="Allow always", kind="allow_always"
                ),
                PermissionOption(option_id="reject-1", name="Reject", kind="reject_once"),
            ]
            response = await self._conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(
                    tool_call_id="tool-1",
                    title="Run fixture command",
                    kind=kind,
                    status="pending",
                    raw_input={"command": "echo hi"},
                ),
                options=options,
            )
            outcome = getattr(response, "outcome", None)
            option_id = getattr(outcome, "option_id", None) or getattr(outcome, "optionId", None)
            if option_id is None and isinstance(outcome, dict):
                option_id = outcome.get("optionId")
            await self._text(session_id, f"permission:{option_id or 'cancelled'}")
            return PromptResponse(stop_reason="end_turn")
        if text.startswith("WRITE_PERMISSION"):
            options = [
                PermissionOption(option_id="ok-write", name="Allow write", kind="allow_once"),
                PermissionOption(option_id="no-write", name="Reject", kind="reject_once"),
            ]
            response = await self._conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(
                    tool_call_id="tool-w",
                    title="Edit file",
                    kind="edit",
                    status="pending",
                ),
                options=options,
            )
            outcome = getattr(response, "outcome", None)
            option_id = getattr(outcome, "option_id", None) or getattr(outcome, "optionId", None)
            if option_id is None and isinstance(outcome, dict):
                option_id = outcome.get("optionId")
            await self._text(session_id, f"permission:{option_id or 'cancelled'}")
            return PromptResponse(stop_reason="end_turn")
        if text.startswith("MANY"):
            for index in range(1000):
                await self._conn.session_update(
                    session_id=session_id,
                    update=AgentMessageChunk(content=TextContentBlock(text=f"u{index};")),
                )
                if index % 50 == 0:
                    await self._conn.session_update(
                        session_id=session_id,
                        update=ToolCallStart(
                            tool_call_id=f"call-{index}",
                            title=f"step {index}",
                            status="in_progress",
                            raw_input={"i": index},
                        ),
                    )
            await self._text(session_id, "MANY-DONE")
            return PromptResponse(stop_reason="end_turn")
        if text.startswith("SLOW"):
            try:
                await asyncio.wait_for(cancel.wait(), timeout=30.0)
                await self._text(session_id, "cancelled-cleanly")
                return PromptResponse(stop_reason="cancelled")
            except TimeoutError:
                await self._text(session_id, "slow-timeout")
                return PromptResponse(stop_reason="end_turn")
        if text.startswith("THINK"):
            await self._conn.session_update(
                session_id=session_id,
                update=AgentThoughtChunk(content=TextContentBlock(text="thinking...")),
            )
        if text.startswith("ECHO "):
            payload = text[5:]
            await self._conn.session_update(
                session_id=session_id,
                update=ToolCallStart(
                    tool_call_id="echo-1",
                    title="echo",
                    kind="read",
                    status="in_progress",
                ),
            )
            for index in range(0, len(payload), 7):
                await self._text(session_id, payload[index : index + 7])
                await asyncio.sleep(0)
            await self._conn.session_update(
                session_id=session_id,
                update=ToolCallProgress(tool_call_id="echo-1", status="completed"),
            )
            return PromptResponse(stop_reason="end_turn")
        if text == "CRASH":
            raise RequestError(-32000, "fixture crash")
        await self._text(session_id, f"fixture:{text[:40]}")
        return PromptResponse(stop_reason="end_turn")

    async def authenticate(self, method_id: str, **kwargs):
        del method_id, kwargs
        return None

    async def close_session(self, session_id: str, **kwargs):
        del kwargs
        self._sessions.discard(session_id)
        return None


async def main() -> None:
    await run_agent(FixtureAgent())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
