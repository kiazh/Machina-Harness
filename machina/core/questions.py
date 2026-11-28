"""Interactive questions raised by a running agent turn.

A question is a short, structured pause in the current turn. The agent asks
for a decision, the active client renders the options, and the answer is
returned to the same tool call so the turn can continue with its original
context. Non-interactive routes get an explicit refusal rather than hanging.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from machina.observability.instrumentation import log_event

# Keep a question bounded so a foreground turn cannot wait forever. This is
# deliberately longer than the default tool timeout: waiting for a human is
# not provider or tool latency.
QUESTION_TIMEOUT_SECONDS = 600.0
MAX_QUESTION_CHARS = 2_000
MAX_OPTIONS = 6
MAX_ANSWER_CHARS = 4_000
question_wait: ContextVar[Callable[[], AbstractContextManager[None]]] = ContextVar(
    "question_wait", default=nullcontext
)


@dataclass(frozen=True)
class QuestionOption:
    id: str
    label: str
    description: str = ""


@dataclass
class PendingQuestion:
    request_id: str
    session_id: str
    owner_session_id: str
    future: asyncio.Future[str]
    payload: dict[str, Any]


class QuestionBroker:
    """Session-scoped broker for one interactive question at a time.

    The gateway binds a listener for the duration of a turn. The listener
    emits a ``question.asked`` event. Any authenticated client can answer via
    ``question.answer``; the waiting tool call receives the answer.
    """

    def __init__(self) -> None:
        self._listeners: dict[str, tuple[str, Callable[[dict[str, Any]], None] | None]] = {}
        self._pending: dict[str, PendingQuestion] = {}

    def bind(
        self,
        session_id: Any,
        listener: Callable[[dict[str, Any]], None] | None,
        *,
        owner_session_id: Any = None,
    ) -> None:
        session = str(session_id)
        owner = str(owner_session_id) if owner_session_id is not None else session
        self._listeners[session] = (owner, listener)

    def unbind(self, session_id: Any) -> None:
        self._listeners.pop(str(session_id), None)
        self.cancel_session(session_id)

    async def ask(
        self,
        session_id: Any,
        question: str,
        options: list[QuestionOption],
        *,
        allow_other: bool = True,
    ) -> str:
        """Ask one question and wait for the answer.

        The returned string is model-facing tool output. It is intentionally
        plain text so it remains understandable to every provider.
        """
        session = str(session_id)
        binding = self._listeners.get(session)
        if binding is None:
            return (
                "No interactive client is connected to ask the user. "
                "Do not block; continue with the best available option or ask in your final response."
            )
        if any(
            pending.session_id == session and not pending.future.done()
            for pending in self._pending.values()
        ):
            return "A question is already waiting for an answer in this session."
        text = " ".join(str(question or "").split())
        if not text:
            return "Error: ask_user requires a non-empty question."
        if len(text) > MAX_QUESTION_CHARS:
            return f"Error: question is too long (max {MAX_QUESTION_CHARS} characters)."
        cleaned: list[QuestionOption] = []
        labels: set[str] = set()
        for index, option in enumerate(options):
            if isinstance(option, str):
                label, description = option, ""
            elif isinstance(option, QuestionOption):
                label, description = option.label, option.description
            elif isinstance(option, dict):
                label = str(option.get("label") or "").strip()
                description = str(option.get("description") or "").strip()
            else:
                continue
            if not label:
                continue
            label = " ".join(label.split())
            if len(label) > 200:
                label = label[:197] + "..."
            if label.casefold() in labels:
                continue
            labels.add(label.casefold())
            if len(description) > 500:
                description = description[:497] + "..."
            cleaned.append(QuestionOption(f"option-{index + 1}", label, description))
        if len(cleaned) < 2:
            return "Error: ask_user needs at least two distinct options."
        if len(cleaned) > MAX_OPTIONS:
            cleaned = cleaned[:MAX_OPTIONS]

        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        request_id = uuid.uuid4().hex
        owner, listener = binding
        payload = {
            "requestId": request_id,
            "question": text,
            "options": [
                {"id": option.id, "label": option.label, "description": option.description}
                for option in cleaned
            ],
            "allowOther": bool(allow_other),
        }
        self._pending[request_id] = PendingQuestion(request_id, session, owner, future, payload)
        if owner != session:
            log_event("resident.question.waiting", session_id=session, request_id=request_id)
        try:
            try:
                if listener is not None:
                    listener(payload)
            except Exception as error:
                from machina.observability.diagnostics import record_failure

                record_failure("questions.emit", error)
                return "No interactive client is available to answer the question. Continue without blocking."
            with question_wait.get()():
                return await asyncio.wait_for(
                    asyncio.shield(future), timeout=QUESTION_TIMEOUT_SECONDS
                )
        except TimeoutError:
            return "The user did not answer in time. Stop if the decision is required to proceed."
        except asyncio.CancelledError:
            raise
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    def pending_for(self, owner_session_id: Any) -> list[dict[str, Any]]:
        return [
            {**pending.payload, "sessionId": pending.session_id}
            for pending in self._pending.values()
            if pending.owner_session_id == str(owner_session_id) and not pending.future.done()
        ]

    def can_answer(self, owner_session_id: Any, session_id: Any, request_id: str) -> bool:
        pending = self._pending.get(request_id)
        return bool(
            pending is not None
            and pending.owner_session_id == str(owner_session_id)
            and pending.session_id == str(session_id)
            and not pending.future.done()
        )

    def answer(
        self, session_id: Any, request_id: str, answer: str, *, cancelled: bool = False
    ) -> bool:
        pending = self._pending.get(str(request_id))
        if pending is None or pending.session_id != str(session_id):
            return False
        if pending.future.done():
            return False
        cleaned = " ".join(str(answer or "").split())
        if cancelled or not cleaned:
            cleaned = "The user skipped this question. Stop if the decision is required to proceed."
        elif not pending.payload["allowOther"] and all(
            cleaned != option["label"] for option in pending.payload["options"]
        ):
            return False
        if len(cleaned) > MAX_ANSWER_CHARS:
            cleaned = cleaned[:MAX_ANSWER_CHARS]
        pending.future.set_result(cleaned)
        if pending.owner_session_id != pending.session_id:
            log_event(
                "resident.question.answered",
                session_id=pending.session_id,
                request_id=request_id,
                skipped=cancelled or not answer.strip(),
            )
        return True

    def cancel_session(self, session_id: Any) -> None:
        session = str(session_id)
        for pending in list(self._pending.values()):
            if pending.session_id == session and not pending.future.done():
                pending.future.set_result(
                    "The question was cancelled because the interactive client closed. "
                    "Stop if the decision is required to proceed."
                )
                self._pending.pop(pending.request_id, None)


question_broker = QuestionBroker()

__all__ = [
    "QuestionBroker",
    "QuestionOption",
    "QUESTION_TIMEOUT_SECONDS",
    "question_broker",
]
