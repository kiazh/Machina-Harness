"""Per-client HTTP request throttling for the API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import os
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from machina.api.device_tokens import is_device_token

TRUSTED_PROXIES_ENV = "MACHINA_TRUSTED_PROXIES"


def _trusted_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse configured proxy addresses/CIDRs; invalid entries are ignored."""
    raw = os.environ.get(TRUSTED_PROXIES_ENV, "").strip()
    if not raw or raw.lower() in {"none", "off", "false"}:
        return ()
    networks = []
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        try:
            networks.append(ipaddress.ip_network(candidate, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _is_trusted(
    address: str,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(parsed in network for network in networks)


def _read_notch_token() -> str:
    """Read the local notch token once; only that caller gets the UI budget."""
    try:
        return (Path.home() / ".machina" / "notch.token").read_text().strip()
    except OSError:
        return ""


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Sliding-window throttle keyed by device when authenticated.

    - A paired-device bearer token is bucketed by a hash of the token, so all
      requests from that phone share one budget even if its address changes.
    - Operator requests use the transport peer.
    - ``X-Forwarded-For`` is believed only when the TCP peer is listed in
      ``MACHINA_TRUSTED_PROXIES`` (IPs or CIDRs). The rightmost untrusted hop
      wins, so an untrusted client cannot choose its bucket.
    - The authenticated local notch token gets its own UI budget; other
      loopback callers keep the normal operator budget.
    """

    def __init__(
        self,
        app,
        requests_per_minute: int | None = None,
        ready_requests_per_minute: int = 60,
        notch_token: str | None = None,
    ) -> None:
        super().__init__(app)
        self.limit = (
            requests_per_minute
            if requests_per_minute is not None
            else int(os.environ.get("MACHINA_HTTP_RATE_LIMIT", "120"))
        )
        if self.limit < 0:
            self.limit = 0
        # The notch is a local, token-authenticated client that polls status
        # and history continuously. Sharing the remote-device budget made its
        # own UI hit 429s and look frozen, so loopback gets a separate budget.
        self.local_limit = max(0, int(os.environ.get("MACHINA_LOCAL_RATE_LIMIT", "1200")))
        self._notch_token = notch_token if notch_token is not None else _read_notch_token()
        self.ready_limit = max(0, int(ready_requests_per_minute))
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._ready_calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._last_prune = 0.0
        self._trusted_proxies = _trusted_networks()

    def _prune(self, calls: dict[str, deque[float]], now: float) -> None:
        """Drop stale client buckets and cap the total bucket count."""
        if len(calls) <= 10_000 or now - self._last_prune < 60:
            return
        self._last_prune = now
        for key in [key for key, bucket in calls.items() if not bucket or now - bucket[-1] >= 60]:
            calls.pop(key, None)
        if len(calls) > 10_000:
            # Active peers can still exceed the cap during a short window;
            # evict the least-recently-used buckets so the map is bounded.
            oldest = sorted(calls, key=lambda key: calls[key][-1])[: len(calls) - 10_000]
            for key in oldest:
                calls.pop(key, None)

    def _peer_identity(self, request: Request) -> str:
        peer = request.client.host if request.client else "unknown"
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded and _is_trusted(peer, self._trusted_proxies):
            hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
            for hop in reversed(hops):
                if not _is_trusted(hop, self._trusted_proxies):
                    return hop
            if hops:
                return hops[0]
        return peer

    def _device_identity(self, request: Request) -> str | None:
        candidates = [request.headers.get("x-api-key", "").strip()]
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            candidates.append(authorization[7:].strip())
        for token in candidates:
            if token and is_device_token(token):
                digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
                return f"device:{digest}"
        return None

    async def _consume(
        self, calls: dict[str, deque[float]], clients: list[str], now: float, limit: int
    ):
        if limit <= 0:
            return None
        async with self._lock:
            buckets = []
            for client in clients:
                bucket = calls[client]
                while bucket and now - bucket[0] >= 60:
                    bucket.popleft()
                buckets.append(bucket)
            for bucket in buckets:
                if len(bucket) >= limit:
                    return JSONResponse(
                        {"detail": "rate limit exceeded"},
                        status_code=429,
                        headers={"Retry-After": str(max(1, int(60 - (now - bucket[0]))))},
                    )
            for bucket in buckets:
                bucket.append(now)
            self._prune(calls, now)
        return None

    async def dispatch(self, request: Request, call_next):
        # /health is a constant response. /ready performs a database probe, so
        # it gets a separate bounded probe budget instead of sharing the
        # low-volume API budget and without becoming an unbounded DB amplifier.
        if request.url.path == "/health" or self.limit == 0:
            return await call_next(request)
        if request.url.path == "/ready":
            client = request.client.host if request.client else "unknown"
            limited = await self._consume(
                self._ready_calls, [client], time.monotonic(), self.ready_limit
            )
            return limited if limited is not None else await call_next(request)
        peer = self._peer_identity(request)
        device = self._device_identity(request)
        # A device token is limited by its credential across addresses, and
        # every request also drains the resolved peer bucket. Rotating random
        # device-shaped tokens therefore cannot escape the source-address
        # budget, while a real phone keeps one device budget across networks.
        clients = [device, f"peer:{peer}"] if device else [peer]
        supplied = request.headers.get("x-machina-notch", "")
        # Header values may arrive as latin-1 text; compare bytes so a
        # non-ASCII probe cannot raise TypeError inside hmac.compare_digest.
        is_notch = bool(self._notch_token) and hmac.compare_digest(
            supplied.encode("utf-8", "replace"), self._notch_token.encode("utf-8")
        )
        limit = self.local_limit if is_notch else self.limit
        limited = await self._consume(self._calls, clients, time.monotonic(), limit)
        if limited is not None:
            return limited
        return await call_next(request)
