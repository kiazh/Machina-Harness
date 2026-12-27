"""FastAPI application factory for the Machina HTTP API.

Exposes REST endpoints that reuse the same core services (session_manager,
context_manager, memory_store, job_store, agent_registry) and the Gateway
class that the terminal UI drives via JSON-RPC.

Structure (S4.1): routes live in per-resource APIRouter modules under
``machina.api.routes`` (sessions, memory, jobs, documents, approvals,
agents, rpc, health, plus shared models/helpers/streaming). ``create_app``
below only assembles them onto one ``FastAPI`` instance — lifespan and
middleware are preserved here.

Backwards-compatibility surface: several names are re-exported (or kept as
module attributes) because tests and callers address them as
``machina.api.app.<name>`` — ``db`` / ``Gateway`` / ``session_manager`` /
``context_manager`` (patch targets), ``StreamEvent``, ``PromptRequest`` and
the other request models, ``_serialize_event`` / ``_redact_value``,
``CLAIM_RENEW_INTERVAL_SECONDS``, and ``lifespan``.

The shared JSON-RPC gateway lives on ``app.state.gateway``; HTTP dispatch uses
the typed ``Gateway.call`` seam rather than synthesizing JSON-RPC frames.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib import import_module
from typing import Any

from fastapi import FastAPI

from machina import __version__
from machina.api.rate_limit import RateLimitMiddleware
from machina.api.routes import (
    a2a,
    agents,
    approvals,
    channels,
    devices,
    documents,
    health,
    jobs,
    memory,
    mobile,
    openapi,
    push,
    rpc,
    sessions,
    team,
    triggers,
    webapp,
)
from machina.api.routes.models import (
    CreateDocumentRequest,
    CreateJobRequest,
    CreateMemoryRequest,
    CreatePersonaMemoryRequest,
    CreateSessionRequest,
    PromptRequest,
    ResolveApprovalRequest,
    ResumeApprovalRequest,
    RpcRequest,
    UpdateSessionRequest,
)
from machina.api.routes.shared import _redact_value, _serialize_event
from machina.core.context import context_manager  # re-exported (patch target)
from machina.core.models import StreamEvent  # re-exported (test attribute)
from machina.core.session import session_manager  # re-exported (patch target)
from machina.db.connection import db
from machina.gateway.server import Gateway
from machina.observability.diagnostics import record_failure
from machina.observability.instrumentation import warm

logger = logging.getLogger(__name__)
CLAIM_RENEW_INTERVAL_SECONDS = 30.0

__all__ = [
    "CLAIM_RENEW_INTERVAL_SECONDS",
    "CreateDocumentRequest",
    "CreateJobRequest",
    "CreateMemoryRequest",
    "CreatePersonaMemoryRequest",
    "CreateSessionRequest",
    "PromptRequest",
    "ResolveApprovalRequest",
    "ResumeApprovalRequest",
    "RpcRequest",
    "StreamEvent",
    "UpdateSessionRequest",
    "_redact_value",
    "_serialize_event",
    "context_manager",
    "create_app",
    "db",
    "lifespan",
    "session_manager",
]


# ─── gateway helper ────────────────────────────────────────────────────────


def _discard_gateway_frame(frame: dict[str, Any]) -> None:
    """Discard gateway notifications on the HTTP transport.

    ``Gateway.call`` returns request results directly; streamed events use the
    SSE transport instead of gateway frames. The writer is still required by
    the Gateway constructor (shell job listeners and turn tasks may emit).
    """
    del frame


# ─── lifespan ──────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Single shared lifecycle: the runtime graph owns DB/audit/scheduler.

    Every initialized resource is cleaned up on ordinary *and* exceptional
    exits (MCH-005): the yielded lifetime is wrapped in ``try/finally`` with
    each stage independently guarded, so one failing (or cancelled) cleanup
    cannot skip the rest or replace the primary exception.
    """
    from machina.resident.token import ensure_notch_token

    await asyncio.to_thread(ensure_notch_token)
    from machina.core.runtime import runtime_services
    from machina.plugins.loader import load_plugins

    load_plugins()
    runner = None
    warmers_task = None
    gateway = None
    primary_error: BaseException | None = None
    try:
        try:
            warm()
            report = await runtime_services.startup()
            if report.get("db") == "ready":
                from machina.core.scheduler import JobRunner

                runner = JobRunner()
                runner.start()
                config_module = import_module("machina.core.config")
                warmers_task = import_module(
                    "machina.core.optimization.warmers.startup"
                ).schedule_startup_warmers(
                    provider=config_module.config.get("provider"),
                    model=config_module.config.get("model"),
                )
            # One embedded gateway for all /rpc dispatches. It borrows the
            # application's runtime/DB (owns_db=False) and exposes the typed
            # Gateway.call seam; streamed events stay on the SSE transport.
            # W8: never inherit the stdio MACHINA_GATEWAY_TOKEN — the HTTP
            # boundary already enforces API-key auth.
            gateway = Gateway(
                _discard_gateway_frame,
                owns_db=False,
                inherit_env_token=False,
                local_only=False,
            )
            app.state.gateway = gateway
            if report.get("db") == "ready":
                # F5: a process restart can leave persisted turns with no
                # terminal; append exactly one aborted ``done`` for each
                # unfinished turn before any new turn can run. Safe to call
                # once; an already-terminated turn is never given a second
                # terminal.
                try:
                    from machina.control_plane.durable_turns import (
                        reconcile_detached_turns,
                        start_background_runner,
                    )

                    detached = await reconcile_detached_turns()
                    if detached.get("interrupted"):
                        logger.warning(
                            "reconciled %d interrupted detached turn(s) after restart",
                            detached["interrupted"],
                        )
                    await start_background_runner()
                except Exception as reconcile_error:
                    logger.warning("detached turn reconciliation failed: %s", reconcile_error)
                try:
                    from machina.control_plane.triggers import trigger_service

                    await trigger_service.expire_stale_pending()
                except Exception as trigger_error:
                    logger.warning("trigger delivery expiry failed: %s", trigger_error)
                try:
                    from machina.core.turn_events import reconcile_interrupted_turns

                    reconciled = await reconcile_interrupted_turns()
                    if reconciled:
                        logger.warning(
                            "reconciled %d interrupted turn(s) after restart", reconciled
                        )
                except Exception as reconcile_error:
                    logger.warning("turn restart reconciliation failed: %s", reconcile_error)
                try:
                    from machina.resident.runtime import reconcile_stale_delegations

                    stale = await reconcile_stale_delegations()
                    if stale:
                        logger.warning("closed %d stale delegation row(s) after restart", stale)
                except Exception as reconcile_error:
                    logger.warning("delegation restart reconciliation failed: %s", reconcile_error)
                try:
                    from machina.core.worker_lifecycle import purge_archived_workers

                    purged = await purge_archived_workers()
                    if purged:
                        logger.warning(
                            "purged %d archived worker session(s) left by older runs", purged
                        )
                except Exception as purge_error:
                    logger.warning("archived worker purge failed: %s", purge_error)
                from machina.resident.daemon import restore as restore_resident

                await restore_resident(gateway)
        except Exception as e:
            logger.warning("Runtime startup degraded: %s", e, exc_info=True)
        yield
    except BaseException as error:
        primary_error = error
        raise
    finally:
        # AH-AUDIT-024: bounded shutdown — no stage awaits cancellation-
        # resistant work indefinitely. Failures are reported, never raised
        # over the primary outcome.
        cleanup_cancelled: asyncio.CancelledError | None = None

        async def _cleanup_stage(label: str, cleanup: Any, timeout: float) -> None:
            nonlocal cleanup_cancelled
            try:
                await asyncio.wait_for(cleanup(), timeout=timeout)
            except asyncio.CancelledError as error:
                cleanup_cancelled = cleanup_cancelled or error
                logger.warning("API %s cleanup was cancelled; continuing", label)
            except Exception as error:
                logger.warning("API %s cleanup failed: %s", label, error, exc_info=True)
                record_failure(f"app.lifespan.{label}", error)

        if runner is not None:
            await _cleanup_stage("job_runner_stop", runner.stop, 10)
        try:
            from machina.control_plane.durable_turns import shutdown_detached_runner
        except ImportError:
            shutdown_detached_runner = None
        if shutdown_detached_runner is not None:
            await _cleanup_stage("detached_runner_stop", shutdown_detached_runner, 8)
        try:
            from machina.acp_client import acp_client_manager
        except ImportError:
            acp_client_manager = None
        if acp_client_manager is not None:
            await _cleanup_stage("acp_client_close_all", acp_client_manager.close_all, 8)
        if warmers_task is not None:
            warmers_task.cancel()

            async def _stop_warmers() -> None:
                try:
                    await warmers_task
                except (asyncio.CancelledError, Exception):
                    pass

            await _cleanup_stage("optimization_warmers_stop", _stop_warmers, 2)
        try:
            shadow_module = import_module("machina.core.optimization.shadow")
        except ImportError:
            shadow_module = None
        if shadow_module is not None:
            await _cleanup_stage("optimization_shadow_drain", shadow_module.drain_shadow_tasks, 2)
        if gateway is not None:
            await _cleanup_stage("gateway_close", gateway.close, 10)
        await _cleanup_stage("runtime_shutdown", runtime_services.shutdown, 15)
        if cleanup_cancelled is not None and primary_error is None:
            raise cleanup_cancelled


# ─── app factory ───────────────────────────────────────────────────────────


class NoStoreMiddleware:
    """Never let a browser or proxy cache API responses.

    Transcripts, approval cards, session lists, and one-time device tokens
    are all sensitive. ``no-cache`` permits storage with revalidation; only
    ``no-store`` forbids it. SSE responses already set the header, but the
    middleware makes the guarantee uniform.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: dict) -> None:
            if message.get("type") == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"cache-control"
                ]
                headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_no_store)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application (thin assembly)."""
    # INFRA-M4 (infra audit): the .env.example placeholder is a publicly
    # known value — refuse to start behind it (fail closed). An UNSET key
    # stays the per-request 503 contract; only the literal placeholder is
    # rejected, so dev/test environments without a key are unaffected.
    from machina.api.auth import configured_key

    if configured_key() == "replace-with-a-long-random-key":
        raise RuntimeError(
            "MACHINA_API_KEY is still the .env.example placeholder; set a real "
            "random key (e.g. `machina setup` or openssl rand -hex 32)."
        )
    from machina.api import oidc

    if oidc.configured():
        try:
            oidc.validate_operator_scope(oidc.allowed_subjects())
        except oidc.OIDCError as error:
            raise RuntimeError(str(error)) from error
    app = FastAPI(
        title="Machina API",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def _openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        from fastapi.openapi.utils import get_openapi

        app.openapi_schema = get_openapi(
            title=app.title,
            version=app.version,
            openapi_version="3.2.1",
            routes=app.routes,
        )
        return app.openapi_schema

    app.openapi = _openapi  # type: ignore[method-assign]
    app.add_middleware(NoStoreMiddleware)
    app.add_middleware(RateLimitMiddleware)
    # Mount each resource router's routes directly (instead of
    # ``include_router``): the installed FastAPI resolves included routers
    # lazily, leaving placeholder objects in ``app.routes``. The test-suite
    # and operators introspect ``app.routes`` for real ``APIRoute`` entries
    # (path/methods/endpoint), so mount the already-built routes verbatim.
    # Registration order groups by resource; no two same-method routes
    # overlap, so matching is identical to the pre-split inline order.
    for resource in (
        health,
        sessions,
        memory,
        jobs,
        documents,
        approvals,
        devices,
        mobile,
        channels,
        push,
        triggers,
        team,
        agents,
        rpc,
        openapi,
        a2a,
    ):
        app.router.routes.extend(resource.router.routes)
    # The hosted web shell and multi-session browser controls are mounted as
    # sub-apps: the legacy top-level APIRoute parity table stays unchanged
    # while ``/`` and ``/api/v1/mobile/*`` serve the new surfaces normally.
    hosted_mobile = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    hosted_mobile.router.routes.extend(mobile.hosted_router.routes)
    app.mount("/api/v1/mobile", hosted_mobile)
    web_shell = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    web_shell.router.routes.extend(webapp.router.routes)
    app.mount("/", web_shell)
    _mark_changed = getattr(app.router, "_mark_routes_changed", None)
    if callable(_mark_changed):
        _mark_changed()
    return app
