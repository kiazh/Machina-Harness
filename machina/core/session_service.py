"""Shared session lifecycle semantics for every transport.

The HTTP API and the gateway RPC used to resolve agents/routes, validate
request fields, build initial state, persist a session, and delete one
independently. This module owns that common work; transports keep their
request/response shapes, transport defaults, and their own error envelopes.
Validation and mutation failures carry a stable, transport-neutral code plus
the final user-facing message so a caller can map them without rewriting text.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from machina.core.agent_def import agent_registry
from machina.core.agent_factory import resolve_provider_model
from machina.core.config import config
from machina.core.context import context_manager
from machina.core.models import ContextChunk, Session
from machina.core.provider import PROVIDERS
from machina.core.session import session_manager
from machina.services import session_context_window

__all__ = [
    "INVALID_MODEL",
    "SESSION_BUSY",
    "UNKNOWN_AGENT",
    "UNKNOWN_EMOTION",
    "UNKNOWN_PROVIDER",
    "SessionBusyError",
    "SessionContextView",
    "SessionCreateError",
    "SessionCreateSpec",
    "SessionService",
    "SessionUpdateError",
    "SessionUpdateSpec",
    "session_service",
]

# Stable transport-neutral rejection codes. Transports map these to their
# native error codes while preserving ``message`` exactly.
UNKNOWN_AGENT = "unknown_agent"
UNKNOWN_PROVIDER = "unknown_provider"
INVALID_MODEL = "invalid_model"
UNKNOWN_EMOTION = "unknown_emotion"
SESSION_BUSY = "session_busy"


class SessionBusyError(RuntimeError):
    """A live turn owns the session, so a mutation cannot start.

    Transports map this onto their native conflict envelope (HTTP 409 or
    ``RpcError(TURN_IN_PROGRESS)``); the shared service never picks one.
    """

    code = SESSION_BUSY


@dataclass(frozen=True)
class SessionContextView:
    """Transport-neutral context read model; chunks are newest first."""

    chunks: list[ContextChunk]
    total_tokens: int
    budget: int
    goal: str | None


@dataclass(frozen=True)
class SessionUpdateSpec:
    """Transport-neutral session edit.

    ``None`` leaves a field unchanged. ``update_emotion`` is the explicit
    "emotion was supplied" flag because an empty string clears the field.
    """

    title: str | None = None
    goal: str | None = None
    emotion: str | None = None
    update_emotion: bool = False


class SessionCreateError(ValueError):
    """A session-creation request rejected by shared validation.

    ``code`` identifies the failure for transport mapping; ``message`` is the
    final user-facing text (the same text both transports returned before the
    shared seam existed).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class SessionUpdateError(ValueError):
    """A session edit rejected by shared validation (e.g. unknown emotion)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SessionCreateSpec:
    """Transport-neutral description of a session to create.

    ``default_provider`` / ``default_model`` are transport defaults (the
    gateway passes its live route here); HTTP leaves them unset so the shared
    resolver falls back to global config exactly as before.
    """

    title: str | None = None
    agent_id: str = "harness"
    model: str | None = None
    provider: str | None = None
    goal: str | None = None
    emotion: str | None = None
    desktop_workspace_root: str | None = None
    default_provider: str | None = None
    default_model: str | None = None


def _validate(spec: SessionCreateSpec) -> None:
    """Validate fields in the order the HTTP path already applied.

    Keeping emotion first preserves the pre-seam response when a request has
    more than one invalid field; the RPC path never supplied these fields, so
    its only observable validation (agent) is unaffected.
    """
    if spec.emotion:
        from machina.memory.persona import EmotionTopology

        if spec.emotion not in EmotionTopology.EMOTION_PROFILES:
            raise SessionCreateError(UNKNOWN_EMOTION, "unknown emotion")
    if spec.provider is not None and spec.provider not in PROVIDERS:
        raise SessionCreateError(UNKNOWN_PROVIDER, f"unknown provider: {spec.provider}")
    if spec.model is not None and (not isinstance(spec.model, str) or not spec.model.strip()):
        raise SessionCreateError(INVALID_MODEL, "model must be a non-empty string")


async def _resolve_definition(agent_id: str):
    """Resolve an agent definition with each transport's existing semantics.

    ``harness`` tolerates a failed registry lookup (the factory's permitted
    fallback); any other agent fails closed because the turn factory would
    otherwise fail later.
    """
    if agent_id == "harness":
        try:
            return await agent_registry.get(agent_id)
        except Exception:
            return None
    try:
        definition = await agent_registry.get(agent_id)
    except Exception as exc:
        raise SessionCreateError(UNKNOWN_AGENT, f"unknown agent: {agent_id}") from exc
    if definition is None:
        raise SessionCreateError(UNKNOWN_AGENT, f"unknown agent: {agent_id}")
    return definition


def _initial_state(spec: SessionCreateSpec) -> dict[str, Any] | None:
    """Build the common initial state; absent/empty fields stay absent."""
    state: dict[str, Any] = {}
    if spec.emotion:
        state["emotion"] = spec.emotion
    if spec.desktop_workspace_root:
        state["desktop_workspace_root"] = spec.desktop_workspace_root
    return state or None


class SessionService:
    """Own session lifecycle mutations: validation, routes, and persistence."""

    async def create(self, spec: SessionCreateSpec) -> Session:
        """Validate *spec*, resolve its agent/route, and persist a session.

        Raises :class:`SessionCreateError` for request validation failures.
        The transport owns the error envelope and the post-create activation
        step (``grant_full_default``), matching the previous ordering and
        diagnostics for both callers.
        """
        _validate(spec)
        agent_id = str(spec.agent_id or "harness").strip() or "harness"
        definition = await _resolve_definition(agent_id)
        provider, model = resolve_provider_model(
            definition=definition,
            provider_override=spec.provider,
            model_override=spec.model,
            default_provider=spec.default_provider,
            default_model=spec.default_model,
        )
        return await session_manager.create(
            title=spec.title,
            agent_id=agent_id,
            model=model,
            provider=provider,
            goal=spec.goal,
            context_budget=config.get("context_budget"),
            state=_initial_state(spec),
        )

    async def update(
        self,
        session_id: uuid.UUID,
        spec: SessionUpdateSpec | Callable[[], SessionUpdateSpec],
    ) -> Session | None:
        """Apply one session edit under the shared mutation claim.

        Field order matches the HTTP route that used to own the sequence:
        emotion, title, goal. A callable spec runs after the claim is acquired,
        letting the gateway keep its payload validation in the same position
        without duplicating claim handling.
        """
        from machina.core.turns import mutation_scope

        async with mutation_scope(session_id) as token:
            if token is None:
                raise SessionBusyError
            resolved = spec if isinstance(spec, SessionUpdateSpec) else spec()
            if resolved.update_emotion:
                if resolved.emotion:
                    from machina.memory.persona import EmotionTopology

                    if resolved.emotion not in EmotionTopology.EMOTION_PROFILES:
                        raise SessionUpdateError(UNKNOWN_EMOTION, "unknown emotion")
                # AH-AUDIT-018: transactional field merge — concurrent
                # compaction/watermark writes are preserved, never clobbered.
                await session_manager.update_state_fields(
                    session_id, {"emotion": resolved.emotion or None}
                )
            if resolved.title is not None:
                await session_manager.set_title(session_id, resolved.title)
            if resolved.goal is not None:
                await session_manager.set_goal(session_id, resolved.goal)
            return await session_manager.get(session_id)

    async def delete(self, session_id: uuid.UUID) -> bool:
        """Delete one session under the shared mutation claim.

        Returns ``False`` when the session no longer exists. Raises
        :class:`SessionBusyError` when a live turn owns the session. The
        transport owns the HTTP/RPC envelope; the durable delete and the
        ``session.end`` plugin hook happen exactly once here.
        """
        from machina.core.turns import begin_mutation, end_mutation, turn_active

        if await turn_active(session_id):
            raise SessionBusyError
        token = await begin_mutation(session_id)
        if not token:
            raise SessionBusyError
        try:
            # Recheck after acquiring the claim: a turn admitted before the
            # claim landed must still reject instead of racing the delete.
            if await turn_active(session_id):
                raise SessionBusyError
            deleted = await session_manager.delete(session_id)
            if deleted:
                from machina.platform.plugin_runtime import HOOK_SESSION_END, emit_plugin_hook

                emit_plugin_hook(
                    HOOK_SESSION_END,
                    {"sessionId": str(session_id), "deleted": True},
                )
            return deleted
        finally:
            await end_mutation(session_id, token)

    async def context_view(self, session: Session, *, limit: int) -> SessionContextView:
        """Read bounded context plus token totals for one session.

        Both transports render this view; each keeps its native chunk ``id``
        field and goal-redaction policy.
        """
        chunks = (
            await context_manager.get_chunks(session.id, limit=limit, include_embedding=False)
            if limit
            else []
        )
        return SessionContextView(
            chunks=chunks,
            total_tokens=await context_manager.get_token_usage(session.id),
            budget=await session_context_window(session),
            goal=session.goal,
        )


session_service = SessionService()
