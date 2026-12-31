"""Turn-local user steering, isolated from delegated child sessions."""

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID, uuid4


@dataclass(frozen=True)
class SteeringItem:
    id: str
    text: str
    turn_owner: str | None = None

    def view(self, *, retained: bool = False) -> dict[str, str | bool]:
        view: dict[str, str | bool] = {"id": self.id, "text": self.text}
        if retained:
            view["retained"] = True
        return view


@dataclass(frozen=True, slots=True)
class SteeringFollowup:
    session_id: UUID
    turn_owner: str
    id: UUID


def clean_text(text: str) -> str:
    if not text.strip() or len(text) > 20_000:
        raise ValueError("steering must contain 1–20000 characters")
    return text.strip()


class SteeringInbox:
    def __init__(
        self, session_id: UUID, changed: Callable | None = None, *, owner_token: str | None = None
    ):
        self.session_id = session_id
        self.items: list[SteeringItem] = []
        self.changed = changed
        self.owner_token = owner_token
        self.durable = False
        self.mutation = asyncio.Lock()

    def pending(self) -> bool:
        if not self.durable:
            return bool(self.items)
        return any(item.turn_owner == self.owner_token for item in self.items)

    def snapshot(self) -> list[dict]:
        return [
            item.view(retained=self.durable and item.turn_owner != self.owner_token)
            for item in self.items
        ]

    def notify(self, delivered: list[dict] | None = None) -> None:
        if self.changed:
            try:
                self.changed(self.snapshot(), delivered or [])
            except Exception as error:
                from machina.observability.diagnostics import record_failure

                record_failure("steering.notify", error)

    def add(self, text: str) -> SteeringItem:
        text = clean_text(text)
        if len(self.items) >= 32:
            raise ValueError("steering queue is full (32 messages)")
        item = SteeringItem(uuid4().hex, text)
        self.items.append(item)
        self.notify()
        return item

    def remove(self, item_id: str) -> bool:
        before = len(self.items)
        self.items = [item for item in self.items if item.id != item_id]
        if len(self.items) != before:
            self.notify()
            return True
        return False

    def replace(self, item_id: str, text: str) -> bool:
        text = clean_text(text)
        for index, item in enumerate(self.items):
            if item.id == item_id:
                self.items[index] = SteeringItem(item_id, text)
                self.notify()
                return True
        return False

    def drain(self, session_id: UUID) -> list[SteeringItem]:
        if session_id != self.session_id:
            return []
        items, self.items = self.items, []
        return items


steering_inbox: ContextVar[SteeringInbox | None] = ContextVar("steering_inbox", default=None)
steering_followup: ContextVar[SteeringFollowup | None] = ContextVar(
    "steering_followup", default=None
)


def pending_steering(session_id: UUID) -> bool:
    inbox = steering_inbox.get()
    return bool(inbox and inbox.session_id == session_id and inbox.pending())


async def pending_remote_steering(session_id: UUID) -> bool:
    inbox = steering_inbox.get()
    if inbox is None or inbox.session_id != session_id or not inbox.owner_token:
        return False
    from machina.resident.project_guidance import pending

    try:
        return await pending(session_id, inbox.owner_token)
    except Exception as error:
        from machina.observability.diagnostics import record_failure

        record_failure("steering.remote_pending", error)
        return False


async def apply_steering(session_id: UUID, agent_id: str, messages: list) -> bool:
    inbox = steering_inbox.get()
    if inbox is None or inbox.session_id != session_id:
        return False
    remote_delivered = False
    if (
        not inbox.pending()
        and inbox.owner_token
        and await pending_remote_steering(session_id)
        and not inbox.pending()
    ):
        from machina.resident.project_guidance import deliver

        text = await deliver(session_id, inbox.owner_token, agent_id)
        if text is not None:
            messages.append({"role": "user", "content": text})
            remote_delivered = True
    # An operator message may have arrived during either database await.
    # Apply it on this boundary, with the operator's direction last.
    if not inbox.pending():
        return remote_delivered
    if inbox.durable:
        from machina.core.steering_store import deliver_turn

        assert inbox.owner_token is not None
        async with inbox.mutation:
            delivered = await deliver_turn(session_id, inbox.owner_token, agent_id)
            inbox.items = [item for item in inbox.items if item.turn_owner != inbox.owner_token]
            for item in delivered:
                messages.append({"role": "user", "content": item.text})
            inbox.notify([item.view() for item in delivered])
        return bool(delivered) or remote_delivered
    from machina.core.assembler import get_token_count
    from machina.core.context import context_manager

    delivered = []
    # Persist before exposing a message to the model or marking it delivered.
    claimed = inbox.drain(session_id)
    for index, item in enumerate(claimed):
        try:
            await context_manager.add_chunk(
                session_id=session_id,
                agent_id=agent_id,
                chunk_type="user_message",
                payload={"content": item.text, "steering_id": item.id},
                token_count=get_token_count(item.text),
            )
        except BaseException:
            inbox.items = claimed[index:] + inbox.items
            inbox.notify(delivered)
            raise
        messages.append({"role": "user", "content": item.text})
        delivered.append(item.view())
    inbox.notify(delivered)
    return True


# Live delegated workers register an inbox keyed by their child session id so
# operator steering from Maki's task chat reaches the running worker at its
# next safe model-step boundary. Delegation sets the steering_inbox
# ContextVar from this inbox, so the normal apply_steering path delivers it.
_worker_inboxes: dict[UUID, SteeringInbox] = {}


def register_worker_inbox(session_id: UUID, inbox: SteeringInbox) -> None:
    _worker_inboxes[session_id] = inbox


def unregister_worker_inbox(session_id: UUID, inbox: SteeringInbox) -> None:
    if _worker_inboxes.get(session_id) is inbox:
        _worker_inboxes.pop(session_id, None)


def queue_worker_steering(session_id: UUID, text: str) -> bool:
    """Queue steering on a live delegated worker. False when no worker inbox is live."""
    inbox = _worker_inboxes.get(session_id)
    if inbox is None:
        return False
    try:
        inbox.add(text)
    except ValueError:
        return False
    return True


def worker_inbox_live(session_id: UUID) -> bool:
    inbox = _worker_inboxes.get(session_id)
    return inbox is not None
