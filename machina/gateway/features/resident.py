"""Maki feature handlers (``resident.*``).

These methods are local-terminal only. Grants, proxy approval resolution, and
core-memory edits must never be reachable through the shared HTTP surface.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from machina.gateway.errors import INVALID_PARAMS, NOT_FOUND, RpcError
from machina.gateway.features._common import (
    _bool,
    _int,
    _require_local_transport,
    _str,
    _uuid,
)
from machina.gateway.local_transport import notch_local
from machina.observability.diagnostics import record_failure
from machina.resident import runtime as resident_runtime
from machina.resident import store as resident_store

if TYPE_CHECKING:
    from machina.gateway.server import Gateway


def _str_list(params: dict[str, Any], key: str) -> list[str] | None:
    raw = params.get(key)
    if raw is None:
        return None
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return [item.strip() for item in raw if item.strip()]
    raise RpcError(INVALID_PARAMS, f"{key} must be a string or list of strings")


async def _no_desktop_actions() -> None:
    return None


def _initiative_delivery(gw: Gateway, session_id: str):
    """Emit one in-app card event for a ready initiative item."""

    def deliver(item: dict[str, Any]) -> bool:
        gw._write(
            {
                "jsonrpc": "2.0",
                "method": "event",
                "params": gw.event_payload(
                    "resident.initiative",
                    str(session_id),
                    "",
                    initiative=item,
                ),
            }
        )
        return True

    return deliver


async def resident_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.status")
    gw.require_db()
    if _bool(params, "includeApprovals"):
        payload = await resident_runtime.profile_status(include_approvals=True)
    else:
        payload = await resident_runtime.profile_status()
    if _bool(params, "includeQuestions"):
        from machina.core.questions import question_broker

        payload["questions"] = question_broker.pending_for(payload["sessionId"])
    from machina.db.connection import db
    from machina.resident import desktop, initiative, life, project_handoffs

    if db.connected:
        payload["idempotentPrompts"] = True
        payload["replyByTurn"] = True
        from machina.core.agent_factory import resolve_provider_model
        from machina.core.turns import turn_active

        provider, model = resolve_provider_model(
            provider_override=payload.get("provider"),
            model_override=payload.get("model"),
            default_provider=getattr(gw, "provider", None),
            default_model=getattr(gw, "model", None),
        )
        payload.update(provider=provider, model=model)
        if callable(getattr(gw, "_write", None)) and callable(getattr(gw, "event_payload", None)):
            try:
                await initiative.deliver_ready(
                    database=db,
                    deliver=_initiative_delivery(gw, payload["sessionId"]),
                )
            except Exception as error:
                record_failure("resident.initiative.delivery", error)
        # These reads are independent. Run them together instead of serially:
        # an expanded notch polls resident.status on a short cadence.
        life_payload, desktop_actions, turn_running, workers, handoffs = await asyncio.gather(
            life.status(),
            desktop.pending() if notch_local() else _no_desktop_actions(),
            turn_active(uuid.UUID(payload["sessionId"])),
            resident_store.worker_history(payload["sessionId"], visible_only=True),
            project_handoffs.recent(uuid.UUID(payload["sessionId"])),
        )
        payload["life"] = life_payload
        payload["presence"] = life_payload.get("presence")
        payload["initiative"] = life_payload.get("initiative")
        if not isinstance(payload["initiative"], dict):
            payload["initiative"] = await initiative.status(database=db)
        payload["self"] = life_payload.get("self")
        if desktop_actions is not None:
            payload["desktopActions"] = desktop_actions
        payload["turnRunning"] = turn_running
        payload["workers"] = workers
        payload["handoffs"] = handoffs
    daemon = getattr(gw, "_maki_daemon", None)
    payload["daemon"] = (
        daemon.status()
        if daemon is not None
        else {
            "running": False,
            "intervalSeconds": 0,
            "lastTick": None,
            "lastError": "",
        }
    )
    return payload


async def resident_start(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.start")
    gw.require_db()
    from machina.resident.daemon import ResidentDaemon

    interval = params.get("intervalSeconds")
    if interval is not None:
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, "intervalSeconds must be an integer") from None
    profile, session = await resident_runtime.ensure_session()
    await resident_store.update_profile(paused=False, heartbeat_enabled=True)
    daemon = getattr(gw, "_maki_daemon", None)
    if daemon is None:
        daemon = ResidentDaemon(gw)
        setattr(gw, "_maki_daemon", daemon)
    daemon.start(interval=interval)
    launched = _launch_notch()
    return {
        "sessionId": str(session.id),
        "profile": profile.get("name"),
        "daemon": daemon.status(),
        "notchLaunched": launched,
    }


def _launch_notch() -> bool:
    """Open the Maki desktop app when /agent start is used from the terminal.

    The legacy MachinaNotch app is retired: it is stopped and never launched.
    """
    if not shutil.which("open"):
        return False
    override = os.environ.get("MACHINA_MAKI_APP", "").strip()
    candidates = [
        Path(override).expanduser() if override else None,
        Path.home() / "Applications" / "Maki.app",
    ]
    app = next(
        (
            path
            for path in candidates
            if path
            and (path / "Contents" / "Info.plist").is_file()
            and (path / "Contents" / "MacOS" / "maki").is_file()
        ),
        None,
    )
    if app is None:
        return False
    if shutil.which("pkill"):
        subprocess.run(
            ["/usr/bin/pkill", "-f", "MachinaNotch.app/Contents/MacOS/MachinaNotch"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    try:
        subprocess.Popen(
            ["open", "-g", str(app)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


async def resident_stop(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.stop")
    gw.require_db()
    daemon = getattr(gw, "_maki_daemon", None)
    if daemon is not None:
        daemon.stop()
    await resident_store.update_profile(paused=True)
    return {"stopped": True, "daemon": daemon.status() if daemon is not None else None}


async def resident_goal_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.goal.create")
    gw.require_db()
    from machina.resident.daemon import restore

    try:
        goal = await resident_store.create_goal(
            _str(params, "title", max_len=200),
            _str(params, "detail", required=False, max_len=2_000) or "",
        )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    await restore(gw)
    return {"goal": goal}


async def resident_goal_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.goal.list")
    gw.require_db()
    status = _str(params, "status", required=False, max_len=20) or None
    return {"goals": await resident_store.list_goals(status=status)}


async def resident_goal_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.goal.set")
    gw.require_db()
    from machina.resident.daemon import restore

    status = _str(params, "status", max_len=20)
    try:
        changed = await resident_store.set_goal_status(
            _str(params, "goalId", max_len=64),
            status,
        )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    if changed and status == "active":
        await resident_store.update_profile(heartbeat_enabled=True)
        await restore(gw)
    return {"changed": changed}


async def resident_goal_clear(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.goal.clear")
    gw.require_db()
    if params.get("confirm") is not True:
        raise RpcError(INVALID_PARAMS, "confirm: true is required to clear finished work")
    if _bool(params, "includeWorkers"):
        return {"cleared": await resident_store.clear_goals(include_workers=True)}
    return {"cleared": await resident_store.clear_goals()}


async def resident_chat_clear(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.chat.clear")
    gw.require_db()
    if params.get("confirm") is not True:
        raise RpcError(INVALID_PARAMS, "confirm: true is required to clear the conversation")
    _, session = await resident_runtime.ensure_session()
    if "sessionId" in params:
        try:
            requested = uuid.UUID(_str(params, "sessionId", max_len=64))
        except ValueError:
            raise RpcError(INVALID_PARAMS, "sessionId must be a UUID") from None
        if requested != session.id:
            raise RpcError(INVALID_PARAMS, "Maki's session changed. Reopen its conversation.")
    from machina.core.turns import turn_active

    if await turn_active(session.id):
        raise RpcError(INVALID_PARAMS, "Stop the current reply before clearing the conversation.")
    cleared = await resident_store.clear_chat(session.id)
    try:
        from machina.resident import threads as resident_threads

        await resident_threads.clear_session(session.id)
    except Exception as error:
        record_failure("resident.threads.clear", error)
    return {"cleared": cleared}


async def _session_or_error(params: dict[str, Any]):
    _, session = await resident_runtime.ensure_session()
    if "sessionId" in params:
        try:
            requested = uuid.UUID(_str(params, "sessionId", max_len=64))
        except ValueError:
            raise RpcError(INVALID_PARAMS, "sessionId must be a UUID") from None
        if requested != session.id:
            raise RpcError(INVALID_PARAMS, "Maki's session changed. Reopen its conversation.")
    return session


async def resident_threads_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """List Maki's task chats and resident conversation for the desktop UI."""
    _require_local_transport(gw, "resident.threads.list")
    gw.require_db()
    session = await _session_or_error(params)
    limit = _int(params, "limit", 60, 1, 100)
    from machina.resident import threads as resident_threads

    return await resident_threads.list_threads(session.id, limit=limit)


async def resident_threads_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Read one task chat (or the resident chat) with its messages."""
    _require_local_transport(gw, "resident.threads.get")
    gw.require_db()
    session = await _session_or_error(params)
    thread_id = _uuid(params, "threadId")
    limit = _int(params, "limit", 200, 1, 200)
    from machina.resident import threads as resident_threads

    thread = await resident_threads.get_thread(session.id, thread_id, limit=limit)
    if thread is None:
        raise RpcError(NOT_FOUND, "That chat is no longer available.")
    return {"thread": thread}


async def resident_threads_read(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Mark one task chat as opened/read."""
    _require_local_transport(gw, "resident.threads.read")
    gw.require_db()
    session = await _session_or_error(params)
    thread_id = _uuid(params, "threadId")
    from machina.resident import threads as resident_threads

    changed = await resident_threads.mark_read(session.id, thread_id)
    return {"threadId": str(thread_id), "read": bool(changed)}


def _uuid_list(params: dict[str, Any], key: str, *, max_items: int = 100) -> list[uuid.UUID]:
    raw = params.get(key)
    if not isinstance(raw, list) or not raw:
        raise RpcError(INVALID_PARAMS, f"{key} must be a non-empty list of UUIDs")
    if len(raw) > max_items:
        raise RpcError(INVALID_PARAMS, f"{key} may contain at most {max_items} items")
    parsed: list[uuid.UUID] = []
    for item in raw:
        try:
            parsed.append(uuid.UUID(str(item).strip()))
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, f"{key} entries must be UUIDs") from None
    return list(dict.fromkeys(parsed))


async def resident_threads_delete(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Delete one or more task chats and their messages; Maki's resident chat stays."""
    _require_local_transport(gw, "resident.threads.delete")
    gw.require_db()
    session = await _session_or_error(params)
    from machina.resident import threads as resident_threads

    if "threadIds" in params and params["threadIds"] is not None:
        thread_ids = _uuid_list(params, "threadIds")
        count = await resident_threads.delete_threads(session.id, thread_ids)
        return {
            "threadIds": [str(tid) for tid in thread_ids],
            "deletedCount": count,
            "deleted": count > 0,
        }
    thread_id = _uuid(params, "threadId")
    deleted = await resident_threads.delete_thread(session.id, thread_id)
    return {"threadId": str(thread_id), "deleted": bool(deleted)}


async def resident_threads_move(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Move one or more task chats into a folder, or ungroup when folderId is null."""
    _require_local_transport(gw, "resident.threads.move")
    gw.require_db()
    session = await _session_or_error(params)
    raw_folder = params.get("folderId")
    folder_id: uuid.UUID | None = None
    if raw_folder not in (None, ""):
        try:
            folder_id = uuid.UUID(str(raw_folder).strip())
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, "folderId must be a UUID") from None
    from machina.resident import threads as resident_threads

    if "threadIds" in params and params["threadIds"] is not None:
        thread_ids = _uuid_list(params, "threadIds")
        moved = await resident_threads.move_threads(session.id, thread_ids, folder_id)
        if moved is None:
            raise RpcError(NOT_FOUND, "That folder is no longer available.")
        return moved
    thread_id = _uuid(params, "threadId")
    moved = await resident_threads.move_thread(session.id, thread_id, folder_id)
    if moved is None:
        raise RpcError(NOT_FOUND, "That chat or folder is no longer available.")
    return moved


async def resident_threads_stop(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Stop the active workers of one task chat and finish that chat."""
    _require_local_transport(gw, "resident.threads.stop")
    gw.require_db()
    session = await _session_or_error(params)
    thread_id = _uuid(params, "threadId")
    from machina.core.orchestrator import cancel_live_delegations
    from machina.resident import store as resident_store
    from machina.resident import threads as resident_threads

    if not await resident_threads.task_thread_owned(session.id, thread_id):
        raise RpcError(NOT_FOUND, "That chat is no longer available.")
    active = await resident_store.stop_thread_workers(session.id, thread_id)
    child_ids = [row["sessionId"] for row in active]
    if child_ids:
        cancel_live_delegations(child_ids)
    for row in active:
        try:
            await resident_threads.record_worker_finished(
                row["messageId"], "cancelled", "Stopped before finishing."
            )
        except Exception as error:
            record_failure("resident.threads.stop_worker", error)
    await resident_threads.mark_thread_stopped(session.id, thread_id)
    try:
        await gw._prompt_cancel({"sessionId": str(session.id)})
    except Exception as error:
        record_failure("resident.threads.stop_turn", error)
    return {"threadId": str(thread_id), "stopped": len(child_ids)}


async def resident_threads_steer(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Send operator steering to the live workers of one task chat."""
    _require_local_transport(gw, "resident.threads.steer")
    gw.require_db()
    session = await _session_or_error(params)
    thread_id = _uuid(params, "threadId")
    text = _str(params, "text", max_len=4000)
    from machina.core.steering import clean_text, queue_worker_steering
    from machina.resident import store as resident_store
    from machina.resident import threads as resident_threads

    if not await resident_threads.task_thread_owned(session.id, thread_id):
        raise RpcError(NOT_FOUND, "That chat is no longer available.")
    try:
        text = clean_text(text)
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    active = await resident_store.active_thread_workers(session.id, thread_id)
    steered = sum(1 for row in active if queue_worker_steering(row["sessionId"], text))
    if steered:
        try:
            await resident_threads.record_steering(session.id, thread_id, text)
        except Exception as error:
            record_failure("resident.threads.steer_record", error)
    return {"threadId": str(thread_id), "steered": steered, "workerCount": len(active)}


async def resident_folders_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Create a folder for task chats; optionally move one or more chats into it."""
    _require_local_transport(gw, "resident.folders.create")
    gw.require_db()
    session = await _session_or_error(params)
    name = _str(params, "name", max_len=80)
    raw_thread = params.get("threadId")
    thread_id: uuid.UUID | None = None
    if raw_thread not in (None, ""):
        try:
            thread_id = uuid.UUID(str(raw_thread).strip())
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, "threadId must be a UUID") from None
    thread_ids: list[uuid.UUID] | None = None
    if "threadIds" in params and params["threadIds"] is not None:
        thread_ids = _uuid_list(params, "threadIds")
    from machina.resident import threads as resident_threads

    folder = await resident_threads.create_folder(
        session.id, name, thread_id=thread_id, thread_ids=thread_ids
    )
    if folder is None:
        raise RpcError(INVALID_PARAMS, "Could not create that folder.")
    return {"folder": folder}


async def resident_folders_reorder(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Persist sidebar folder display order."""
    _require_local_transport(gw, "resident.folders.reorder")
    gw.require_db()
    session = await _session_or_error(params)
    folder_ids = _uuid_list(params, "folderIds", max_items=40)
    from machina.resident import threads as resident_threads

    folders = await resident_threads.reorder_folders(session.id, folder_ids)
    return {"folders": folders}


async def resident_folders_rename(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Rename one chat folder."""
    _require_local_transport(gw, "resident.folders.rename")
    gw.require_db()
    session = await _session_or_error(params)
    folder_id = _uuid(params, "folderId")
    name = _str(params, "name", max_len=80)
    from machina.resident import threads as resident_threads

    folder = await resident_threads.rename_folder(session.id, folder_id, name)
    if folder is None:
        raise RpcError(NOT_FOUND, "That folder is no longer available.")
    return {"folder": folder}


async def resident_folders_delete(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Delete a folder; its chats stay in history as ungrouped tasks."""
    _require_local_transport(gw, "resident.folders.delete")
    gw.require_db()
    session = await _session_or_error(params)
    folder_id = _uuid(params, "folderId")
    from machina.resident import threads as resident_threads

    deleted = await resident_threads.delete_folder(session.id, folder_id)
    return {"folderId": str(folder_id), "deleted": bool(deleted)}


async def resident_prompt(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.prompt")
    gw.require_db()
    _, session = await resident_runtime.ensure_session()
    if "sessionId" in params:
        try:
            requested = uuid.UUID(_str(params, "sessionId", max_len=64))
        except ValueError:
            raise RpcError(INVALID_PARAMS, "sessionId must be a UUID") from None
        if requested != session.id:
            raise RpcError(INVALID_PARAMS, "Maki's session changed. Reopen its conversation.")
    text = _str(params, "text", max_len=20_000)
    payload: dict[str, Any] = {"sessionId": str(session.id), "text": text}
    images = params.get("images")
    if images is not None:
        payload["images"] = images
    options: dict[str, Any] = {"resident_receipt": True}
    if "clientRequestId" in params:
        raw_id = _str(params, "clientRequestId", max_len=64)
        try:
            options["client_request_id"] = uuid.UUID(raw_id)
        except ValueError:
            raise RpcError(INVALID_PARAMS, "clientRequestId must be a UUID") from None
    thread_id = params.get("threadId")
    if thread_id is not None and (not isinstance(thread_id, str) or len(thread_id) > 64):
        raise RpcError(INVALID_PARAMS, "threadId must be a chat id")
    screenshot = params.get("screenText")
    if screenshot is None:
        result = await gw._prompt_submit(payload, **options)
    else:
        try:
            valid_screen_text = (
                isinstance(screenshot, str)
                and bool(screenshot.strip())
                and len(screenshot.encode()) <= 6_000
            )
        except UnicodeEncodeError:
            valid_screen_text = False
        if not valid_screen_text or images:
            raise RpcError(
                INVALID_PARAMS, "screenText must contain up to 6000 bytes and be sent by itself"
            )
        token = resident_runtime.turn_screen_text.set((str(session.id), screenshot.strip()))
        try:
            result = await gw._prompt_submit(payload, **options)
        finally:
            resident_runtime.turn_screen_text.reset(token)
    try:
        from machina.resident import threads as resident_threads
        from machina.resident.worker_updates import report_only

        if not report_only.get() and isinstance(result, dict):
            await resident_threads.record_prompt(
                session.id,
                result.get("turnId") if isinstance(result.get("turnId"), str) else None,
                text,
                thread_id=thread_id,
            )
    except Exception as error:
        record_failure("resident.threads.prompt", error)
    return result


async def resident_prompt_cancel(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.prompt.cancel")
    gw.require_db()
    session_id = str(_uuid(params, "sessionId"))
    turn_id = _str(params, "turnId", max_len=12)
    if not re.fullmatch(r"[a-f0-9]{12}", turn_id):
        raise RpcError(INVALID_PARAMS, "turnId must be a resident turn identifier")
    profile = await resident_store.get_profile()
    if not profile or profile["session_id"] != session_id:
        raise RpcError(INVALID_PARAMS, "Maki's session changed. Reopen its conversation.")
    return await gw._prompt_cancel({"sessionId": session_id, "turnId": turn_id})


async def resident_reply(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.reply")
    gw.require_db()
    session_id = _uuid(params, "sessionId")
    turn_id = _str(params, "turnId", max_len=12)
    if not re.fullmatch(r"[a-f0-9]{12}", turn_id):
        raise RpcError(INVALID_PARAMS, "turnId must be a resident turn identifier")
    from machina.gateway.features.history import resident_reply_entry

    return await resident_reply_entry(session_id, turn_id)


async def resident_project_handoff(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    from machina.resident import project_handoffs
    from machina.resident.daemon import restore

    _require_local_transport(gw, "resident.project.handoff")
    gw.require_db()
    project = await gw.get_session(params)
    minutes = params.get("minutes")
    if type(minutes) is not int or not 1 <= minutes <= 1_440:
        raise RpcError(INVALID_PARAMS, "minutes must be between 1 and 1440")
    goal = _str(params, "goal", max_len=2_000)
    profile, resident = await resident_runtime.ensure_session()
    if profile.get("paused"):
        raise RpcError(INVALID_PARAMS, "Resume Maki before handing over a project")
    if (
        project.id == resident.id
        or project.status != "active"
        or project.is_fork
        or project.parent_session_id is not None
        or project.agent_id != "harness"
    ):
        raise RpcError(INVALID_PARAMS, "Choose an existing Harness project")
    grant_id = await project_handoffs.create(resident.id, project.id, goal, minutes)
    try:
        receipt = await project_handoffs.dispatch_due(gw, resident.id, project.id)
    except BaseException:
        from machina.core.background_tasks import await_joined

        await await_joined(resident_store.revoke_grant(grant_id))
        raise
    await restore(gw)
    return {"turnId": receipt["turnId"] if receipt else None, "grantId": grant_id}


async def resident_context(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.context")
    gw.require_db()
    payload = {
        "app": _str(params, "app", required=False, max_len=200),
        "bundle": _str(params, "bundle", required=False, max_len=200),
    }
    if not any(payload.values()):
        raise RpcError(INVALID_PARAMS, "context is empty")
    return {"recorded": await resident_store.record_frontmost(payload)}


async def resident_events(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.events")
    gw.require_db()
    limit = _int(params, "limit", 20, 1, 100)
    return {"events": await resident_store.recent_events(limit=limit)}


async def resident_initiative_resolve(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Acknowledge a shared initiative or dismiss one from the companion surface."""
    _require_local_transport(gw, "resident.initiative.resolve")
    gw.require_db()
    from machina.db.connection import db
    from machina.resident import initiative

    event_id = _str(params, "id", max_len=64)
    status = _str(params, "status", max_len=16).lower()
    defer_minutes = 60
    if status in ("defer", "deferred"):
        defer_minutes = _int(
            params,
            "deferMinutes",
            60,
            initiative.MIN_DEFER_MINUTES,
            initiative.MAX_DEFER_MINUTES,
        )
    try:
        resolved = await initiative.resolve(
            event_id, status, defer_minutes=defer_minutes, database=db
        )
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    if not resolved:
        raise RpcError(INVALID_PARAMS, "unknown or already resolved initiative item")
    return {"resolved": True, "initiative": await initiative.status(database=db)}


async def resident_profile_setup(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.profile.setup")
    gw.require_db()
    fields = set(params) - {"token"}
    if not fields:
        return await resident_store.operator_profile()
    if fields - {"operatorName", "contactEmail"}:
        raise RpcError(INVALID_PARAMS, "Unexpected profile setup field")
    name = _str(params, "operatorName", max_len=120)
    email = _str(params, "contactEmail", required=False, max_len=254)
    if not name.isprintable():
        raise RpcError(INVALID_PARAMS, "Use printable characters for the name")
    if email and not resident_store.valid_contact_email(email):
        raise RpcError(INVALID_PARAMS, "Enter a valid email address")
    return await resident_store.save_operator_profile(name, email or None)


async def resident_project_delete(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Delete one personal project from Maki's Tasks surface."""
    _require_local_transport(gw, "resident.project.delete")
    gw.require_db()
    if not isinstance(params, dict) or set(params) - {"token", "id"}:
        raise RpcError(INVALID_PARAMS, "resident.project.delete requires exactly id")
    identifier = str(_uuid(params, "id"))
    from machina.resident import life

    if not await life.delete_project(identifier):
        raise RpcError(NOT_FOUND, "unknown personal project")
    return {"deleted": True, "id": identifier, "life": await life.status()}


async def resident_profile_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.profile.set")
    gw.require_db()
    if "personalProject" in params:
        from machina.resident import life

        project = params["personalProject"]
        if not isinstance(project, dict) or set(params) - {"token", "personalProject"}:
            raise RpcError(INVALID_PARAMS, "personalProject requires a standalone project update")
        if set(project) - {"id", "status"}:
            raise RpcError(INVALID_PARAMS, "Unexpected personal project field")
        identifier = str(_uuid(project, "id"))
        status = _str(project, "status", max_len=20)
        try:
            updated = await life.set_project_status(identifier, status)
        except ValueError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from None
        if not updated:
            raise RpcError(INVALID_PARAMS, "unknown personal project")
        return {"life": await life.status(), "project": {"id": identifier, "status": status}}
    mode = _str(params, "autonomyMode", required=False, max_len=20) or None
    shared = params.get("sharedMemory")
    paused = params.get("paused")
    personal = params.get("personalLife")
    limits: dict[str, int] = {}
    if "personalLife" in params:
        if not isinstance(personal, dict) or type(personal.get("enabled")) is not bool:
            raise RpcError(INVALID_PARAMS, "personalLife.enabled must be a boolean")
        for key, field, minimum, maximum in (
            ("intervalSeconds", "interval", 300, 86400),
            ("dailyTokens", "tokens", 0, 1000000),
            ("dailyCostMicros", "cost", 0, 10000000),
            ("storageBytes", "storage", 0, 64000000),
        ):
            if key in personal:
                value = personal[key]
                if type(value) is not int or not minimum <= value <= maximum:
                    raise RpcError(
                        INVALID_PARAMS, f"personalLife.{key} must be {minimum}..{maximum}"
                    )
                limits[field] = value
    if shared is not None and not isinstance(shared, bool):
        raise RpcError(INVALID_PARAMS, "sharedMemory must be a boolean")
    if paused is not None and not isinstance(paused, bool):
        raise RpcError(INVALID_PARAMS, "paused must be a boolean")
    try:
        profile = await resident_store.update_profile(
            name=_str(params, "name", required=False, max_len=120) or None,
            persona=_str(params, "persona", required=False, max_len=20_000) or None,
            autonomy_mode=mode,
            shared_memory=shared,
            paused=paused,
        )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    if mode:
        from machina.core.session import session_manager

        _, session = await resident_runtime.ensure_session()
        resident_runtime._apply_mode(profile, session)
        # _apply_mode updates the in-process registry; workers read the durable
        # session row. Persist the mapped mode so a later delegation cannot
        # fall back to a stale ask/workspace value.
        await session_manager.set_execution_mode(
            session.id, resident_runtime._SESSION_MODES.get(mode, "ask")
        )
        if mode == "full":
            await resident_runtime.grant_full_authority(session)
    result = {"profile": profile}
    if personal is not None:
        from machina.resident import life

        await life.configure(personal["enabled"], **limits)
    if paused is True:
        daemon = getattr(gw, "_maki_daemon", None)
        if daemon is not None:
            daemon.stop()
    elif paused is False or personal is not None:
        from machina.resident.daemon import restore

        await restore(gw)
    if personal is not None:
        result["life"] = await life.status()
    if paused is not None:
        from machina.observability.instrumentation import log_event

        log_event("resident.heartbeat.pause_changed", paused=paused)
    return result


async def resident_models_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Return Machina's providers and model catalog for Maki's model selector."""
    _require_local_transport(gw, "resident.models.list")
    gw.require_db()
    from machina.core.agent_factory import resolve_provider_model
    from machina.gateway.features.providers_feature import models_list, providers_list

    _, session = await resident_runtime.ensure_session()
    active_provider, active_model = resolve_provider_model(
        provider_override=session.provider,
        model_override=session.model,
        default_provider=getattr(gw, "provider", None),
        default_model=getattr(gw, "model", None),
    )
    requested_provider = _str(params, "provider", required=False, max_len=64) or active_provider
    providers_payload = await providers_list(gw, {})
    try:
        models_payload = await models_list(
            gw,
            {
                "provider": requested_provider,
                "sessionId": str(session.id),
                "fast": not _bool(params, "refresh"),
                "refresh": _bool(params, "refresh"),
            },
        )
    except RpcError as error:
        models_payload = {
            "provider": requested_provider,
            "models": [],
            "source": "error",
            "fetchError": error.message,
        }
    return {
        "sessionId": str(session.id),
        "provider": active_provider,
        "model": active_model,
        "pinnedProvider": session.provider,
        "pinnedModel": session.model,
        "defaultProvider": getattr(gw, "provider", None),
        "defaultModel": getattr(gw, "model", None),
        "providers": providers_payload.get("providers") or [],
        "modelsProvider": models_payload.get("provider") or requested_provider,
        "models": models_payload.get("models") or [],
        "source": models_payload.get("source"),
        "fetchError": models_payload.get("fetchError"),
    }


async def resident_model_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Switch Maki's resident session (and its delegated workers) to a chosen model."""
    _require_local_transport(gw, "resident.model.set")
    gw.require_db()
    from machina.core.agent_factory import resolve_provider_model
    from machina.core.config import config as _cfg
    from machina.core.provider.aliases import canonical_provider
    from machina.core.provider.specs import PROVIDERS
    from machina.core.session import session_manager
    from machina.core.turns import mutation_scope
    from machina.gateway.errors import TURN_IN_PROGRESS
    from machina.security.env_file import sync_env_shadow
    from machina.security.providers import is_named_provider

    _, session = await resident_runtime.ensure_session()
    inherit = _bool(params, "inherit")
    save_default = _bool(params, "saveDefault")
    raw_provider = params.get("provider")
    raw_model = params.get("model")
    if inherit and (raw_provider is not None or raw_model is not None):
        raise RpcError(INVALID_PARAMS, "inherit cannot be combined with provider or model")
    provider = canonical_provider(raw_provider) if raw_provider is not None else None
    model = str(raw_model).strip() if raw_model is not None else None
    if provider is not None:
        if (
            not provider
            or len(provider) > 64
            or (provider not in PROVIDERS and not is_named_provider(provider))
        ):
            raise RpcError(INVALID_PARAMS, f"unknown provider: {raw_provider}")
    if model is not None and (not model or len(model) > 200):
        raise RpcError(INVALID_PARAMS, "model is invalid")
    if not inherit and provider is None and model is None:
        raise RpcError(INVALID_PARAMS, "provider or model is required")

    async with mutation_scope(session.id) as token:
        if token is None:
            raise RpcError(TURN_IN_PROGRESS, "Stop Maki's current reply before switching models.")
        if inherit:
            await session_manager.clear_model(session.id)
        else:
            await session_manager.set_model(session.id, model=model, provider=provider)
        updated = await session_manager.get_fresh(session.id) or session
    if save_default and not inherit:
        if provider is not None:
            _cfg.set("provider", provider, persist=True)
            gw.provider = provider
            try:
                sync_env_shadow("MACHINA_PROVIDER", provider, persist=True)
            except (OSError, ValueError):
                pass
        if model is not None:
            _cfg.set("model", model, persist=True)
            gw.model = model
            try:
                sync_env_shadow("MACHINA_MODEL", model, persist=True)
            except (OSError, ValueError):
                pass
    eff_provider, eff_model = resolve_provider_model(
        provider_override=updated.provider,
        model_override=updated.model,
        default_provider=getattr(gw, "provider", None),
        default_model=getattr(gw, "model", None),
    )
    return {
        "sessionId": str(session.id),
        "provider": eff_provider,
        "model": eff_model,
        "pinnedProvider": updated.provider,
        "pinnedModel": updated.model,
    }


async def resident_self_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Operator correction for Maki's durable self-model (local terminal only)."""
    _require_local_transport(gw, "resident.self.set")
    gw.require_db()
    from machina.resident import life, self_model

    fields = set(params) - {"token"}
    if not fields:
        raise RpcError(INVALID_PARAMS, "self update is empty")
    if fields - {"name", "role", "values", "traits", "interest", "forgetInterest"}:
        raise RpcError(INVALID_PARAMS, "Unexpected self-model field")
    evidence = {"operator": "resident.self.set"}

    if {"name", "role", "values", "traits"} & fields:
        traits = params.get("traits")
        if traits is not None:
            if not isinstance(traits, dict) or not all(
                isinstance(key, str) and type(value) in (int, float)
                for key, value in traits.items()
            ):
                raise RpcError(INVALID_PARAMS, "traits must map names to numbers")
        try:
            await self_model.update_identity(
                name=_str(params, "name", required=False, max_len=80) or None,
                role=_str(params, "role", required=False, max_len=160) or None,
                values=_str_list(params, "values"),
                traits={str(key): float(value) for key, value in (traits or {}).items()},
                evidence=evidence,
            )
        except (ValueError, PermissionError) as error:
            raise RpcError(INVALID_PARAMS, str(error)) from None

    if "interest" in params:
        interest = params["interest"]
        if not isinstance(interest, dict) or set(interest) - {"topic", "strength", "remove"}:
            raise RpcError(INVALID_PARAMS, "interest requires a topic and optional strength")
        topic = _str(interest, "topic", max_len=80)
        strength = interest.get("strength")
        if strength is not None and (
            type(strength) not in (int, float) or not 0 <= float(strength) <= 1
        ):
            raise RpcError(INVALID_PARAMS, "interest.strength must be 0..1")
        remove = interest.get("remove", False)
        if not isinstance(remove, bool):
            raise RpcError(INVALID_PARAMS, "interest.remove must be a boolean")
        try:
            await self_model.correct_interest(
                topic,
                strength=float(strength) if strength is not None else None,
                remove=remove,
                evidence=evidence,
            )
        except (ValueError, PermissionError) as error:
            raise RpcError(INVALID_PARAMS, str(error)) from None

    if "forgetInterest" in params:
        try:
            await self_model.forget_interest(
                _str(params, "forgetInterest", max_len=80),
                evidence=evidence,
            )
        except ValueError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from None

    model = await self_model.load()
    return {
        "self": self_model.snapshot(
            model, motivation=self_model.motivation(model, projects=await life.projects())
        ),
        "life": await life.status(),
    }


async def resident_memory_get(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.memory.get")
    gw.require_db()
    rows = await resident_store.core_memory_rows(
        limit=_int(params, "limit", resident_store.CORE_MEMORY_MAX_ROWS, 1, 100)
    )
    return {"memory": rows}


async def resident_memory_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.memory.set")
    gw.require_db()
    key = _str(params, "key", max_len=120)
    value = _str(params, "value", max_len=2_000)
    confidence_raw = params.get("confidence", 1.0)
    try:
        confidence = float(confidence_raw)
    except (TypeError, ValueError):
        raise RpcError(INVALID_PARAMS, "confidence must be a number") from None
    key = key.strip()
    value = value.strip()
    if not key or not value:
        raise RpcError(INVALID_PARAMS, "core memory key and value are required")
    if len(key) > 120 or len(value) > 2_000:
        raise RpcError(INVALID_PARAMS, "core memory entry is too large")
    # Fail closed before touching the database when the encrypted vault is
    # locked, corrupt, or has unsafe permissions.
    from machina.resident import vault as resident_vault

    try:
        resident_vault.ensure_memory_vault_ready()
    except resident_vault.VaultError as error:
        raise RpcError(
            INVALID_PARAMS, f"private vault unavailable: {resident_vault.vault_failure(error)}"
        ) from None
    try:
        row = await resident_store.upsert_core_memory(
            key,
            value,
            category=_str(params, "category", required=False, max_len=40) or "fact",
            confidence=confidence,
            source=_str(params, "source", required=False, max_len=80) or "user",
            pinned=_bool(params, "pinned"),
        )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    try:
        resident_vault.store_memory_copy(row, provenance_source="resident.memory.set")
    except resident_vault.VaultError as error:
        raise RpcError(
            INVALID_PARAMS, f"private vault write failed: {resident_vault.vault_failure(error)}"
        ) from None
    return {"entry": row}


async def resident_memory_add(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.memory.add")
    gw.require_db()
    from machina.resident import vault as resident_vault

    try:
        resident_vault.ensure_memory_vault_ready()
    except resident_vault.VaultError as error:
        raise RpcError(
            INVALID_PARAMS, f"private vault unavailable: {resident_vault.vault_failure(error)}"
        ) from None
    try:
        row = await resident_store.add_core_memory(
            _str(params, "value", max_len=2_000),
            key=_str(params, "key", required=False, max_len=120) or None,
            category=_str(params, "category", required=False, max_len=40) or "fact",
            pinned=_bool(params, "pinned"),
            source="operator",
        )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    try:
        resident_vault.store_memory_copy(row, provenance_source="resident.memory.add")
    except resident_vault.VaultError as error:
        # Roll back the database row so a memory is never saved without its
        # encrypted vault copy.
        if row.get("key"):
            await resident_store.forget_core_memory(str(row["key"]))
        raise RpcError(
            INVALID_PARAMS, f"private vault write failed: {resident_vault.vault_failure(error)}"
        ) from None
    return {"entry": row}


async def resident_memory_forget(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.memory.forget")
    gw.require_db()
    key = _str(params, "key", max_len=120)
    from machina.resident import vault as resident_vault

    try:
        resident_vault.ensure_memory_vault_ready()
    except resident_vault.VaultError as error:
        raise RpcError(
            INVALID_PARAMS, f"private vault unavailable: {resident_vault.vault_failure(error)}"
        ) from None
    removed = await resident_store.forget_core_memory(key)
    try:
        resident_vault.delete_memory_copies(key.strip())
    except resident_vault.VaultError as error:
        raise RpcError(
            INVALID_PARAMS, f"private vault delete failed: {resident_vault.vault_failure(error)}"
        ) from None
    return {"removed": removed}


async def resident_grant_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.grant.create")
    gw.require_db()
    operations = _str_list(params, "operations") or []
    sessions = _str_list(params, "sessions")
    targets = _str_list(params, "targets")
    include_workers = params.get("includeWorkers", False)
    if type(include_workers) is not bool:
        raise RpcError(INVALID_PARAMS, "includeWorkers must be a boolean")
    max_actions = params.get("maxActions")
    if max_actions is not None:
        try:
            max_actions = int(max_actions)
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, "maxActions must be an integer") from None
    hours = params.get("hours")
    if hours is not None:
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, "hours must be a number") from None
    try:
        grant = await resident_store.create_grant(
            operations=operations,
            sessions=sessions,
            targets=targets,
            include_workers=include_workers,
            max_actions=max_actions,
            hours=hours,
            reason=_str(params, "reason", required=False, max_len=1_000) or "",
        )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    from machina.resident import receipts

    if getattr(resident_store.db, "connected", False):
        await receipts.emit(
            "grant",
            "grant.create",
            subject=",".join(operations)[:200],
            grant_id=str(grant.get("id") or ""),
            outcome="created",
            payload={
                "grantId": str(grant.get("id") or ""),
                "operations": operations,
                "sessionCount": len(sessions or []),
                "targetCount": len(targets or []),
                "includeWorkers": include_workers,
                "maxActions": max_actions,
                "hours": hours,
                "createdBy": "operator",
            },
            limits_disclosed=[
                "Grants are operator-created, narrowly scoped, expiring, revocable, and never created or widened by the resident or channel senders."
            ],
            provenance={"surface": "grant"},
        )
    return {"grant": resident_store.grant_view(grant)}


async def resident_grant_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.grant.list")
    gw.require_db()
    grants = await resident_store.list_grants(active_only=not _bool(params, "all"))
    return {"grants": [resident_store.grant_view(grant) for grant in grants]}


async def resident_grant_revoke(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.grant.revoke")
    gw.require_db()
    grant_id = _str(params, "grantId", max_len=64)
    revoked = await resident_store.revoke_grant(grant_id)
    from machina.resident import receipts

    if getattr(resident_store.db, "connected", False):
        await receipts.emit(
            "grant",
            "grant.revoke",
            grant_id=grant_id,
            outcome="revoked" if revoked else "noop",
            payload={"grantId": grant_id, "revoked": revoked, "revokedBy": "operator"},
            limits_disclosed=[
                "Revocation is immediate for subsequent authority checks; in-flight effects already executed are not undone."
            ],
            provenance={"surface": "grant"},
        )
    return {"revoked": revoked}


async def resident_approval_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.approval.list")
    gw.require_db()
    session_id = _str(params, "sessionId", required=False, max_len=64) or None
    if session_id and await resident_runtime.is_coordinator(session_id):
        return {"approvals": await resident_store.family_pending_approvals(session_id)}
    return {"approvals": await resident_store.pending_approvals(session_id=session_id)}


async def resident_approval_resolve(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.approval.resolve")
    gw.require_db()
    request_id = _str(params, "requestId", max_len=64)
    verdict = _str(params, "verdict", max_len=16).lower()
    session_id = _str(params, "sessionId", max_len=64)
    grant_id = _str(params, "grantId", required=False, max_len=64) or None
    remember_connector = params.get("rememberConnector", False)
    if type(remember_connector) is not bool:
        raise RpcError(INVALID_PARAMS, "rememberConnector must be a boolean")
    result: dict[str, Any] = {"approval": {"requestId": request_id, "status": verdict}}
    try:
        if remember_connector:
            if verdict != "approved" or grant_id is not None:
                raise RpcError(INVALID_PARAMS, "repeated use requires a new approval")
            decision = await resident_store.resolve_connector_with_grant(
                request_id,
                session_id=session_id,
                expected_digest=_str(params, "expectedDigest", max_len=128),
            )
            resolved = None
            if decision is not None:
                resolved, grant = decision
                result["grant"] = resident_store.grant_view(grant)
        else:
            resolved = await resident_runtime.resolve_approval(
                request_id,
                verdict,
                session_id=session_id,
                grant_id=grant_id,
            )
    except resident_store.ResidentError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    if resolved is None:
        raise RpcError(INVALID_PARAMS, "approval already consumed or not permitted")
    _wake_awaiting_turn(gw, request_id, verdict, resolved)
    return result


def _wake_awaiting_turn(
    gw: Gateway,
    request_id: str,
    verdict: str,
    record: dict[str, Any],
) -> None:
    from machina.gateway.features._common import notify_approval_resolved

    notify_approval_resolved(
        gw,
        request_id,
        verdict,
        session_id=str(record.get("session_id") or ""),
        turn_id=str(record.get("turn_id") or ""),
        wake_label="resident.approval.wake",
        notify_label="resident.approval.notify",
    )


async def resident_rsi_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.rsi.list")
    gw.require_db()
    from machina.resident import rsi

    status = _str(params, "status", required=False, max_len=20) or None
    if status is not None and status not in ("proposed", "active", "retired"):
        raise RpcError(INVALID_PARAMS, "status must be proposed|active|retired")
    return {"rules": await rsi.list_rules(status=status)}


async def resident_rsi_propose(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.rsi.propose")
    gw.require_db()
    from machina.resident import rsi

    rule = _str(params, "rule", max_len=2_000)
    evidence = params.get("evidence")
    if evidence is not None and not isinstance(evidence, dict):
        raise RpcError(INVALID_PARAMS, "evidence must be an object")
    try:
        row = await rsi.propose_rule(
            rule,
            category=_str(params, "category", required=False, max_len=40) or "style",
            confidence=float(params.get("confidence", 0.5)),
            evidence=evidence,
        )
    except (TypeError, ValueError) as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    return {"rule": row}


async def resident_rsi_review(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.rsi.review")
    gw.require_db()
    from machina.resident import review

    created = await review.review(days=_int(params, "days", 30, 1, 365))
    return {"created": created}


async def resident_rsi_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.rsi.set")
    gw.require_db()
    from machina.resident import rsi

    rule_id = _str(params, "ruleId", max_len=64)
    status = _str(params, "status", max_len=20)
    try:
        row = await rsi.set_rule_status(rule_id, status, approved_by="user")
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    if row is None:
        raise RpcError(INVALID_PARAMS, "unknown rule")
    return {"rule": row}


async def resident_batch_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.batch.create")
    gw.require_db()
    from machina.resident import batches

    items = params.get("items")
    if not isinstance(items, list) or not items:
        raise RpcError(INVALID_PARAMS, "items must be a non-empty list")
    try:
        batch = await batches.create_batch(
            _str(params, "goal", max_len=1_000),
            items,
            grant_id=_str(params, "grantId", required=False, max_len=64) or None,
            key_prefix=_str(params, "keyPrefix", required=False, max_len=80) or "",
        )
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    return {"batch": batch}


async def resident_batch_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.batch.list")
    gw.require_db()
    from machina.resident import batches

    return {"batches": await batches.list_batches(limit=_int(params, "limit", 50, 1, 100))}


async def resident_batch_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.batch.status")
    gw.require_db()
    from machina.resident import batches

    batch = await batches.batch_status(_str(params, "batchId", max_len=64))
    if batch is None:
        raise RpcError(INVALID_PARAMS, "unknown batch")
    return {"batch": batch}


async def resident_batch_cancel(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.batch.cancel")
    gw.require_db()
    from machina.resident import batches

    return {"cancelled": await batches.cancel_batch(_str(params, "batchId", max_len=64))}


async def resident_kill(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.kill")
    gw.require_db()
    from machina.core.orchestrator import cancel_live_delegations
    from machina.core.session import session_manager
    from machina.core.session_mode import activate_durable_mode

    daemon = getattr(gw, "_maki_daemon", None)
    if daemon is not None:
        daemon.stop()
    profile = await resident_store.update_profile(paused=True, autonomy_mode="ask")
    workers = []
    if session_id := profile.get("session_id"):
        workers = await resident_store.fence_resident_workers(uuid.UUID(session_id))
        cancel_live_delegations(workers)
        session = await session_manager.get_fresh(uuid.UUID(session_id))
        if session is not None:
            await activate_durable_mode(session_id, session.agent_id, "ask")
        await gw._prompt_cancel({"sessionId": session_id})
    revoked = await resident_store.revoke_active_grants()
    await resident_store.log_action(
        "resident.kill", detail={"revoked_grants": revoked, "fenced_workers": len(workers)}
    )
    return {"revokedGrants": revoked, "paused": True}
