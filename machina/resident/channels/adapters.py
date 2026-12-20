"""Channel adapters and outbound transports for Email, Slack, Telegram, webhook.

Adapters translate provider-shaped payloads to a small normalized message shape
and format outbound envelopes. Transports perform delivery. The default
transport is a local filesystem spool (0700/0600 under
``$MACHINA_HOME/channel-spool``); production transports (Slack Web API,
Telegram Bot API, SMTP submission, signed HTTPS webhook) are selected only by
an explicit per-channel ``transport`` setting and load their credentials from
the encrypted local vault. Every transport maps definite pre-delivery
rejections to ``TransportRejected`` and timeouts / ambiguous failures to
``TransportUncertain`` so the service records ``failed`` vs ``unknown`` and
never resends automatically. Tests inject fake HTTP/SMTP senders and make no
network calls.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import smtplib
import socket
import ssl
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from machina.resident import platform_support
from machina.resident.channels import policy


class ChannelError(RuntimeError):
    """Base error for channel transport/parsing failures."""


class ChannelDenied(PermissionError):
    """Inbound or outbound action refused by policy, pairing, scope, or budget."""

    def __init__(self, reason: str, *, status_code: int = 403, receipt: dict | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code
        self.receipt = receipt or {}


class ChannelUnavailable(RuntimeError):
    """Channel dependency (vault, secret, transport, dispatcher) is unavailable."""

    def __init__(self, reason: str = "channel_unavailable", *, status_code: int = 503) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


def _safe_reason(value: Any, fallback: str) -> str:
    text = re.sub(r"[^a-z0-9_]+", "_", str(value or "").strip().lower()).strip("_")
    return (text or fallback)[:80]


class TransportRejected(ChannelError):
    """The transport definitively refused the outbound message before delivery."""

    def __init__(self, reason: str = "transport_rejected") -> None:
        self.reason = _safe_reason(reason, "transport_rejected")
        super().__init__(self.reason)


class TransportUncertain(ChannelError):
    """Delivery outcome is unknown; callers must not automatically retry."""

    def __init__(self, reason: str = "transport_uncertain") -> None:
        self.reason = _safe_reason(reason, "transport_uncertain")
        super().__init__(self.reason)


@dataclass(slots=True)
class InboundMessage:
    channel_id: str
    channel_kind: str
    sender: str
    text: str
    external_id: str
    recipient: str = ""
    subject: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    challenge: str | None = None
    raw_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class OutboundMessage:
    channel_id: str
    channel_kind: str
    recipient: str
    body: str
    subject: str = ""
    sender: str = ""
    idempotency_key: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)


def _parse_json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and len(value) <= 65_536:
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


class ChannelAdapter:
    kind = "webhook"

    def normalize_sender(self, sender: Any) -> str:
        return policy.normalize_sender(sender, self.kind)

    def external_id(self, message: dict[str, Any], sender: str, text: str, recipient: str) -> str:
        digest = hashlib.sha256(
            json.dumps(
                [message.get("id"), sender, recipient, text, message.get("timestamp")],
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        return f"{self.kind}:{digest[:32]}"

    def parse_inbound(self, channel_id: str, payload: Any) -> InboundMessage:
        raise NotImplementedError

    def format_outbound(self, message: OutboundMessage) -> dict[str, Any]:
        raise NotImplementedError


class EmailAdapter(ChannelAdapter):
    kind = "email"

    def parse_inbound(self, channel_id: str, payload: Any) -> InboundMessage:
        data = _parse_json_dict(payload)
        sender = self.normalize_sender(
            data.get("from") or data.get("sender") or data.get("From") or ""
        )
        text = data.get("text")
        if text is None:
            text = data.get("body")
        if text is None:
            text = data.get("plain") or ""
        if not isinstance(text, str):
            raise ChannelDenied("invalid_payload", status_code=400)
        recipient = str(data.get("to") or "").strip().lower()[:254]
        subject = str(data.get("subject") or "")[:400]
        external = data.get("messageId") or data.get("message_id") or data.get("id")
        external_id = (
            str(external)[:200] if external else self.external_id(data, sender, text, recipient)
        )
        attachments = data.get("attachments")
        if attachments is not None and not isinstance(attachments, list):
            raise ChannelDenied("invalid_payload", status_code=400)
        return InboundMessage(
            channel_id=channel_id,
            channel_kind=self.kind,
            sender=sender,
            text=text,
            external_id=f"email:{external_id}"[:240],
            recipient=recipient,
            subject=subject,
            attachments=[item for item in (attachments or []) if isinstance(item, dict)][:16],
        )

    def format_outbound(self, message: OutboundMessage) -> dict[str, Any]:
        return {
            "channel": "email",
            "from": message.sender,
            "to": message.recipient,
            "subject": message.subject or "(no subject)",
            "text": message.body,
            "html": html.escape(message.body).replace("\n", "<br>"),
            "headers": {"X-Maki-Idempotency-Key": message.idempotency_key},
        }


class SlackAdapter(ChannelAdapter):
    kind = "slack"

    def parse_inbound(self, channel_id: str, payload: Any) -> InboundMessage:
        data = _parse_json_dict(payload)
        if data.get("type") == "url_verification":
            return InboundMessage(
                channel_id=channel_id,
                channel_kind=self.kind,
                sender="slack",
                text="",
                external_id="",
                challenge=str(data.get("challenge") or "")[:512],
            )
        event = data.get("event") if isinstance(data.get("event"), dict) else data
        if not isinstance(event, dict):
            raise ChannelDenied("invalid_payload", status_code=400)
        sender = self.normalize_sender(event.get("user") or event.get("sender") or "")
        text = event.get("text")
        if not isinstance(text, str):
            raise ChannelDenied("invalid_payload", status_code=400)
        channel = str(event.get("channel") or data.get("channel") or "").strip()[:120]
        ts = str(event.get("ts") or event.get("timestamp") or "").strip()[:64]
        thread = str(event.get("thread_ts") or "").strip()[:64]
        external = data.get("event_id") or (f"{channel}:{ts}" if ts else "")
        external_id = (
            f"slack:{str(external)[:180]}"
            if external
            else self.external_id(event, sender, text, channel)
        )
        attachments = event.get("attachments")
        return InboundMessage(
            channel_id=channel_id,
            channel_kind=self.kind,
            sender=sender,
            text=text,
            external_id=external_id[:240],
            recipient=channel,
            subject=thread,
            attachments=[item for item in attachments if isinstance(item, dict)][:16]
            if isinstance(attachments, list)
            else [],
            raw_meta={"eventId": str(data.get("event_id") or "")[:120]},
            challenge=str(event.get("challenge") or "") if event.get("challenge") else None,
        )

    def format_outbound(self, message: OutboundMessage) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "channel": message.recipient,
            "text": message.body,
            "mrkdwn": False,
            "metadata": {
                "event_type": "maki_outbound",
                "event_payload": {"idempotency_key": message.idempotency_key},
            },
        }
        if message.subject:
            payload["thread_ts"] = message.subject
        return {"channel": "slack", "payload": payload}


class TelegramAdapter(ChannelAdapter):
    kind = "telegram"

    def parse_inbound(self, channel_id: str, payload: Any) -> InboundMessage:
        data = _parse_json_dict(payload)
        message = data.get("message") or data.get("edited_message") or data
        if not isinstance(message, dict):
            raise ChannelDenied("invalid_payload", status_code=400)
        sender_obj = message.get("from") if isinstance(message.get("from"), dict) else {}
        raw_sender = (
            sender_obj.get("id") or message.get("sender") or sender_obj.get("username") or ""
        )
        if type(raw_sender) is int:
            raw_sender = str(raw_sender)
        sender = self.normalize_sender(raw_sender)
        text = message.get("text") or message.get("caption") or ""
        if not isinstance(text, str):
            raise ChannelDenied("invalid_payload", status_code=400)
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        recipient = str(chat.get("id") or message.get("chat_id") or "").strip()[:64]
        update_id = data.get("update_id")
        message_id = message.get("message_id")
        if update_id is not None or message_id is not None:
            external_id = f"telegram:{update_id}:{message_id}"
        else:
            external_id = self.external_id(message, sender, text, recipient)
        attachments = message.get("attachments") or message.get("documents")
        return InboundMessage(
            channel_id=channel_id,
            channel_kind=self.kind,
            sender=sender,
            text=text,
            external_id=external_id[:240],
            recipient=recipient,
            attachments=[item for item in attachments if isinstance(item, dict)][:16]
            if isinstance(attachments, list)
            else [],
        )

    def format_outbound(self, message: OutboundMessage) -> dict[str, Any]:
        return {
            "channel": "telegram",
            "payload": {
                "chat_id": message.recipient,
                "text": message.body,
                "disable_web_page_preview": True,
                "reply_markup": {
                    "inline_keyboard": [],
                },
                "metadata": {"idempotency_key": message.idempotency_key},
            },
        }


class WebhookAdapter(ChannelAdapter):
    kind = "webhook"

    def parse_inbound(self, channel_id: str, payload: Any) -> InboundMessage:
        data = _parse_json_dict(payload)
        sender = self.normalize_sender(data.get("sender") or data.get("from") or "")
        text = data.get("text")
        if text is None:
            text = data.get("message")
        if not isinstance(text, str):
            raise ChannelDenied("invalid_payload", status_code=400)
        external = data.get("externalId") or data.get("id")
        external_id = (
            f"webhook:{str(external)[:200]}"
            if external
            else self.external_id(data, sender, text, "")
        )
        attachments = data.get("attachments")
        return InboundMessage(
            channel_id=channel_id,
            channel_kind=self.kind,
            sender=sender,
            text=text,
            external_id=external_id[:240],
            recipient=str(data.get("recipient") or "")[:254],
            subject=str(data.get("subject") or "")[:200],
            attachments=[item for item in attachments if isinstance(item, dict)][:16]
            if isinstance(attachments, list)
            else [],
        )

    def format_outbound(self, message: OutboundMessage) -> dict[str, Any]:
        return {
            "channel": "webhook",
            "payload": {
                "to": message.recipient,
                "subject": message.subject,
                "body": message.body,
                "metadata": {"idempotency_key": message.idempotency_key},
            },
        }


ADAPTERS: dict[str, ChannelAdapter] = {
    "email": EmailAdapter(),
    "slack": SlackAdapter(),
    "telegram": TelegramAdapter(),
    "webhook": WebhookAdapter(),
}


def adapter_for(kind: str) -> ChannelAdapter:
    adapter = ADAPTERS.get(kind)
    if adapter is None:
        raise ChannelDenied("unsupported_channel_kind", status_code=400)
    return adapter


# ─── Local transports (no network) ──────────────────────────────────────────


class ChannelTransport:
    """Delivery boundary. Implementations must not be invoked before approval."""

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        raise NotImplementedError


class RecordingTransport(ChannelTransport):
    """In-memory transport for tests and deterministic fakes."""

    def __init__(self, *, fail_with: BaseException | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail_with = fail_with

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if self.fail_with is not None:
            raise self.fail_with
        transport_id = f"recorded-{kind}-{uuid.uuid4().hex}"
        self.sent.append(
            {
                "id": transport_id,
                "kind": kind,
                "envelope": envelope,
                "idempotencyKey": idempotency_key,
            }
        )
        return {"transportId": transport_id, "status": "sent"}


class LocalSpoolTransport(ChannelTransport):
    """Filesystem spool used by local/mocked operation (POSIX 0700/0600; ACL on Windows)."""

    def __init__(self, spool_dir: Path | str | None = None) -> None:
        if spool_dir is None:
            override = os.environ.get("MACHINA_CHANNEL_SPOOL_DIR", "").strip()
            if override:
                root = Path(override).expanduser()
            else:
                home = os.environ.get("MACHINA_HOME", "").strip()
                base = Path(home).expanduser() if home else Path.home() / ".machina"
                root = base / "channel-spool"
        else:
            root = Path(spool_dir).expanduser()
        self.root = root

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        directory = self.root / kind
        for candidate in (self.root, directory):
            if platform_support.is_link_like(candidate):
                raise TransportRejected("spool directory must not be a symlink")
            if not candidate.exists():
                try:
                    candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
                except OSError as error:
                    raise TransportRejected(f"spool directory unavailable: {error}") from None
            if not candidate.is_dir():
                raise TransportRejected("spool directory unavailable")
            if not platform_support.is_windows():
                try:
                    os.chmod(candidate, 0o700)
                except OSError as error:
                    raise TransportRejected(f"spool directory unavailable: {error}") from None
        transport_id = f"local-{kind}-{uuid.uuid4().hex}"
        record = {
            "id": transport_id,
            "kind": kind,
            "createdAt": datetime.now(UTC).isoformat(),
            "idempotencyKey": idempotency_key,
            "envelope": envelope,
        }
        target = directory / f"{transport_id}.json"
        data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
        try:
            platform_support.write_atomic_bytes(target, data, mode=0o600)
        except PermissionError:
            raise TransportRejected("local spool write failed") from None
        except OSError as error:
            raise TransportRejected(f"local spool write failed: {error}") from None
        return {"transportId": transport_id, "status": "sent"}


# ─── Production transports (explicit per-channel opt-in) ─────────────────────

SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"
TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_PROVIDER_REQUEST_BYTES = 65_536
MAX_PROVIDER_RESPONSE_BYTES = 65_536
MAX_WEBHOOK_RESPONSE_BYTES = 16_384
DEFAULT_HTTP_TIMEOUT_SECONDS = float(policy.DEFAULT_TRANSPORT_TIMEOUT_SECONDS)
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,120}$")
_SAFE_PART_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,80}$")


@dataclass(slots=True)
class HttpResponse:
    """Bounded HTTPS response passed between transports and the HTTP sender."""

    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def strict_ssl_context() -> ssl.SSLContext:
    """TLS client context with hostname checking and strict certificate verification."""
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection to a pre-validated IP with SNI/certificate hostname preserved."""

    def __init__(
        self,
        host: str,
        *,
        connect_ip: str | None = None,
        port: int | None = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
        context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        if self._connect_ip is None:
            super().connect()
            return
        raw = socket.create_connection((self._connect_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            with contextlib.suppress(OSError):
                raw.close()
            raise


def _default_resolve_host(host: str, port: int) -> list[str]:
    """Resolve a webhook hostname to IP strings for pre-connect target checks."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = info[4][0]
        if isinstance(address, str) and address not in addresses:
            addresses.append(address)
    return addresses


def _default_https_post(
    url: str,
    *,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
    max_response_bytes: int,
    connect_ip: str | None = None,
) -> HttpResponse:
    """Perform one bounded HTTPS POST without redirects or URL logging.

    Uses the standard library HTTPS client with a strict TLS context. DNS,
    certificate, connection-refused failures are definite pre-delivery
    rejections; timeouts, resets, and oversized/truncated responses after the
    request begins are ambiguous and raise ``TransportUncertain``.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise TransportRejected("invalid_url") from None
    if parsed.scheme != "https" or not parsed.hostname:
        raise TransportRejected("https_required")
    if parsed.username is not None or parsed.password is not None:
        raise TransportRejected("credentials_not_allowed")
    if (
        type(timeout) not in (int, float)
        or isinstance(timeout, bool)
        or not 1 <= float(timeout) <= 60
    ):
        raise TransportRejected("invalid_timeout")
    if type(max_response_bytes) is not int or not 1 <= max_response_bytes <= 1_048_576:
        raise TransportRejected("invalid_response_bound")
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    context = strict_ssl_context()
    connection = _PinnedHTTPSConnection(
        parsed.hostname,
        connect_ip=connect_ip,
        port=parsed.port or 443,
        timeout=float(timeout),
        context=context,
    )
    try:
        connection.request("POST", target, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read(max_response_bytes + 1)
        if len(data) > max_response_bytes:
            raise TransportUncertain("response_too_large")
        header_map = {str(key).lower(): str(value) for key, value in response.getheaders()}
        return HttpResponse(status=int(response.status), headers=header_map, body=data)
    except (TransportRejected, TransportUncertain):
        raise
    except ssl.SSLCertVerificationError:
        raise TransportRejected("tls_verification_failed") from None
    except ssl.SSLError:
        raise TransportRejected("tls_failed") from None
    except socket.gaierror:
        raise TransportRejected("dns_failed") from None
    except ConnectionRefusedError:
        raise TransportRejected("connect_refused") from None
    except TimeoutError:
        raise TransportUncertain("timeout") from None
    except (http.client.HTTPException, ConnectionResetError, BrokenPipeError, OSError):
        raise TransportUncertain("connection_lost") from None
    finally:
        with contextlib.suppress(Exception):
            connection.close()


def _timeout_seconds(value: Any) -> float:
    if (
        type(value) not in (int, float)
        or isinstance(value, bool)
        or not 1 <= float(value) <= policy.MAX_TRANSPORT_TIMEOUT_SECONDS
    ):
        raise ValueError(
            f"timeout_seconds must be a number in 1..{policy.MAX_TRANSPORT_TIMEOUT_SECONDS}"
        )
    return float(value)


def _safe_part(value: Any) -> str:
    text = str(value or "").strip()
    return text if _SAFE_PART_RE.fullmatch(text) else ""


def _transport_option_subset(config: Any) -> dict[str, Any]:
    if not isinstance(config, dict):
        return {}
    return {key: value for key, value in config.items() if key in policy.TRANSPORT_OPTION_KEYS}


def _response_parts(response: Any, provider: str) -> tuple[int, dict[str, str], bytes]:
    if not isinstance(response, HttpResponse):
        raise TransportUncertain(f"{provider}_malformed_response")
    status = response.status
    if type(status) is not int or not 100 <= status <= 599:
        raise TransportUncertain(f"{provider}_malformed_response")
    if not isinstance(response.headers, dict):
        headers: dict[str, str] = {}
    else:
        headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
    body = response.body
    if isinstance(body, bytearray):
        body = bytes(body)
    if not isinstance(body, bytes):
        raise TransportUncertain(f"{provider}_malformed_response")
    return status, headers, body


def _post_checked(
    http_post: Any,
    url: str,
    *,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
    max_response_bytes: int,
    provider: str,
    connect_ip: str | None = None,
    include_connect_ip: bool = False,
) -> HttpResponse:
    kwargs: dict[str, Any] = {
        "headers": headers,
        "body": body,
        "timeout": timeout,
        "max_response_bytes": max_response_bytes,
    }
    if include_connect_ip:
        kwargs["connect_ip"] = connect_ip
    try:
        return http_post(url, **kwargs)
    except (TransportRejected, TransportUncertain):
        raise
    except TimeoutError:
        raise TransportUncertain(f"{provider}_timeout") from None
    except OSError:
        raise TransportUncertain(f"{provider}_connection_lost") from None
    except Exception:
        raise TransportUncertain(f"{provider}_transport_error") from None


class SlackApiTransport(ChannelTransport):
    """Slack Web API ``chat.postMessage`` over HTTPS using a vault-held bot token."""

    def __init__(
        self,
        credentials: dict[str, Any],
        *,
        http_post: Any = None,
        timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    ) -> None:
        clean = policy.validate_transport_credentials("slack_api", credentials)
        self._token = clean["botToken"]
        self._http_post = http_post if http_post is not None else _default_https_post
        self._timeout = _timeout_seconds(timeout_seconds)

    def __repr__(self) -> str:
        return f"SlackApiTransport(timeout={self._timeout})"

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if kind != "slack":
            raise TransportRejected("slack_kind_mismatch")
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise TransportRejected("slack_invalid_envelope")
        channel = payload.get("channel")
        text = payload.get("text")
        if (
            not isinstance(channel, str)
            or not channel.strip()
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise TransportRejected("slack_invalid_envelope")
        body_obj = {
            key: payload[key]
            for key in ("channel", "text", "mrkdwn", "thread_ts", "metadata")
            if key in payload
        }
        body = json.dumps(
            body_obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if len(body) > MAX_PROVIDER_REQUEST_BYTES:
            raise TransportRejected("slack_message_too_large")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Machina-Maki-Slack/1",
        }
        response = _post_checked(
            self._http_post,
            SLACK_POST_MESSAGE_URL,
            headers=headers,
            body=body,
            timeout=self._timeout,
            max_response_bytes=MAX_PROVIDER_RESPONSE_BYTES,
            provider="slack",
        )
        status, _resp_headers, resp_body = _response_parts(response, "slack")
        if 300 <= status <= 399:
            raise TransportRejected("slack_redirect_not_allowed")
        if status in (401, 403):
            raise TransportRejected("slack_auth_failed")
        if status == 429:
            raise TransportRejected("slack_rate_limited")
        if status == 408 or 500 <= status <= 599:
            raise TransportUncertain("slack_upstream_error")
        if status != 200:
            raise TransportRejected("slack_request_rejected")
        try:
            parsed = json.loads(resp_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise TransportUncertain("slack_malformed_response") from None
        if not isinstance(parsed, dict) or "ok" not in parsed:
            raise TransportUncertain("slack_malformed_response")
        if parsed.get("ok") is not True:
            if parsed.get("ok") is not False:
                raise TransportUncertain("slack_malformed_response")
            code = str(parsed.get("error") or "").strip().lower()
            if code in {
                "invalid_auth",
                "not_authed",
                "account_inactive",
                "token_revoked",
                "token_expired",
                "missing_scope",
                "ekm_access_denied",
                "org_login_required",
                "invalid_token",
            }:
                raise TransportRejected("slack_auth_failed")
            if code in {"ratelimited", "rate_limited", "rate_limit_exceeded"}:
                raise TransportRejected("slack_rate_limited")
            if code in {
                "channel_not_found",
                "not_in_channel",
                "is_archived",
                "cant_post_to_channel",
                "restricted_action",
                "user_is_restricted",
                "not_allowed",
            }:
                raise TransportRejected("slack_channel_error")
            raise TransportRejected("slack_api_error")
        ts = parsed.get("ts")
        if not isinstance(ts, str) or not _safe_part(ts):
            raise TransportUncertain("slack_malformed_response")
        channel_id = _safe_part(parsed.get("channel") or channel) or _safe_part(channel)
        transport_id = f"slack:{channel_id}:{_safe_part(ts)}"[:160]
        return {"transportId": transport_id, "status": "sent"}


class TelegramApiTransport(ChannelTransport):
    """Telegram Bot API ``sendMessage`` over HTTPS with a vault-held bot token.

    The bot token is embedded only in the request path constructed inside
    ``send``; it is never logged, returned, embedded in receipt payloads, or
    included in exception strings.
    """

    def __init__(
        self,
        credentials: dict[str, Any],
        *,
        http_post: Any = None,
        timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    ) -> None:
        clean = policy.validate_transport_credentials("telegram_api", credentials)
        self._token = clean["botToken"]
        self._http_post = http_post if http_post is not None else _default_https_post
        self._timeout = _timeout_seconds(timeout_seconds)

    def __repr__(self) -> str:
        return f"TelegramApiTransport(timeout={self._timeout})"

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if kind != "telegram":
            raise TransportRejected("telegram_kind_mismatch")
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise TransportRejected("telegram_invalid_envelope")
        chat_id = payload.get("chat_id")
        text = payload.get("text")
        if isinstance(chat_id, int) and not isinstance(chat_id, bool):
            chat_id = str(chat_id)
        if (
            not isinstance(chat_id, str)
            or not chat_id.strip()
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise TransportRejected("telegram_invalid_envelope")
        # Never forward parse_mode or arbitrary client fields: text is sent
        # verbatim with no markup interpretation, link previews disabled.
        body_obj = {
            "chat_id": chat_id.strip(),
            "text": text,
            "disable_web_page_preview": True,
        }
        body = json.dumps(
            body_obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if len(body) > MAX_PROVIDER_REQUEST_BYTES:
            raise TransportRejected("telegram_message_too_large")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Machina-Maki-Telegram/1",
        }
        # The token is confined to this local URL expression. All failures map
        # to fixed reason strings, never exception text or URLs.
        url = f"{TELEGRAM_API_BASE}/bot{self._token}/sendMessage"
        response = _post_checked(
            self._http_post,
            url,
            headers=headers,
            body=body,
            timeout=self._timeout,
            max_response_bytes=MAX_PROVIDER_RESPONSE_BYTES,
            provider="telegram",
        )
        status, _resp_headers, resp_body = _response_parts(response, "telegram")
        if 300 <= status <= 399:
            raise TransportRejected("telegram_redirect_not_allowed")
        if status in (401, 403):
            raise TransportRejected("telegram_auth_failed")
        if status == 429:
            raise TransportRejected("telegram_rate_limited")
        if status == 408 or 500 <= status <= 599:
            raise TransportUncertain("telegram_upstream_error")
        parsed: Any = None
        try:
            parsed = json.loads(resp_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            if status == 200:
                raise TransportUncertain("telegram_malformed_response") from None
            parsed = None
        if status != 200:
            # Non-200 provider JSON still carries error_code/description; map
            # definite 4xx rejections conservatively.
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                code = parsed.get("error_code")
                effective = code if isinstance(code, int) and not isinstance(code, bool) else status
                description = str(parsed.get("description") or "").lower()
                if effective in (401, 403):
                    raise TransportRejected("telegram_auth_failed")
                if effective == 429:
                    raise TransportRejected("telegram_rate_limited")
                if effective == 408 or 500 <= effective <= 599:
                    raise TransportUncertain("telegram_upstream_error")
                if effective in (400, 404):
                    if any(
                        marker in description
                        for marker in (
                            "chat not found",
                            "bot was blocked",
                            "user is deactivated",
                            "kicked",
                        )
                    ):
                        raise TransportRejected("telegram_chat_error")
                    raise TransportRejected("telegram_message_rejected")
            if 400 <= status <= 499:
                raise TransportRejected("telegram_request_rejected")
            raise TransportUncertain("telegram_malformed_response")
        if not isinstance(parsed, dict) or "ok" not in parsed:
            raise TransportUncertain("telegram_malformed_response")
        if parsed.get("ok") is not True:
            if parsed.get("ok") is not False:
                raise TransportUncertain("telegram_malformed_response")
            code = parsed.get("error_code")
            effective = code if isinstance(code, int) and not isinstance(code, bool) else status
            description = str(parsed.get("description") or "").lower()
            if effective in (401, 403):
                raise TransportRejected("telegram_auth_failed")
            if effective == 429:
                raise TransportRejected("telegram_rate_limited")
            if effective == 408 or 500 <= effective <= 599:
                raise TransportUncertain("telegram_upstream_error")
            if effective in (400, 404):
                if any(
                    marker in description
                    for marker in (
                        "chat not found",
                        "bot was blocked",
                        "user is deactivated",
                        "kicked",
                    )
                ):
                    raise TransportRejected("telegram_chat_error")
                raise TransportRejected("telegram_message_rejected")
            raise TransportRejected("telegram_request_rejected")
        result = parsed.get("result")
        if not isinstance(result, dict):
            raise TransportUncertain("telegram_malformed_response")
        message_id = result.get("message_id")
        if type(message_id) is not int or message_id <= 0:
            raise TransportUncertain("telegram_malformed_response")
        chat = result.get("chat") if isinstance(result.get("chat"), dict) else {}
        resolved_chat = _safe_part(chat.get("id") if chat.get("id") is not None else chat_id)
        transport_id = f"telegram:{resolved_chat}:{message_id}"[:160]
        return {"transportId": transport_id, "status": "sent"}


def _default_smtp_factory(
    host: str,
    port: int,
    tls_mode: str,
    timeout: float,
    context: ssl.SSLContext,
) -> Any:
    """Connect to an SMTP submission server using strictly verified TLS."""
    if tls_mode == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
        try:
            client.ehlo()
        except BaseException:
            with contextlib.suppress(Exception):
                client.close()
            raise
        return client
    client = smtplib.SMTP(host, port, timeout=timeout)
    try:
        client.ehlo()
        client.starttls(context=context)
        client.ehlo()
    except BaseException:
        with contextlib.suppress(Exception):
            client.close()
        raise
    return client


def _map_smtp_error(error: BaseException, *, phase: str) -> ChannelError:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return TransportRejected("smtp_auth_failed")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return TransportRejected("smtp_recipient_refused")
    if isinstance(error, smtplib.SMTPSenderRefused):
        return TransportRejected("smtp_sender_refused")
    if isinstance(error, smtplib.SMTPDataError):
        return TransportRejected("smtp_message_rejected")
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return TransportRejected("smtp_tls_required")
    if isinstance(error, ssl.SSLCertVerificationError):
        return TransportRejected("smtp_tls_verification_failed")
    if isinstance(error, ssl.SSLError):
        return TransportRejected("smtp_tls_failed")
    if isinstance(error, (socket.gaierror, ConnectionRefusedError)):
        return TransportRejected("smtp_connect_failed")
    if isinstance(error, (smtplib.SMTPConnectError, smtplib.SMTPHeloError)):
        return TransportRejected("smtp_connect_failed")
    if isinstance(
        error,
        (
            TimeoutError,
            smtplib.SMTPServerDisconnected,
            ConnectionResetError,
            BrokenPipeError,
        ),
    ):
        return TransportUncertain("smtp_timeout_or_disconnect")
    if isinstance(error, smtplib.SMTPResponseException):
        return TransportRejected("smtp_rejected")
    if phase == "connect":
        return TransportRejected("smtp_connect_failed")
    return TransportUncertain("smtp_outcome_unknown")


class SmtpTransport(ChannelTransport):
    """SMTP submission with strict TLS verification, header validation, and authored Message-ID."""

    def __init__(
        self,
        config: dict[str, Any],
        credentials: dict[str, Any],
        *,
        smtp_factory: Any = None,
        max_message_bytes: int = MAX_PROVIDER_REQUEST_BYTES,
    ) -> None:
        options = _transport_option_subset(config)
        options["transport"] = "smtp"
        cleaned = policy.validate_transport_options("email", "smtp", options)
        clean_creds = policy.validate_transport_credentials("smtp", credentials)
        self._host = cleaned["smtpHost"]
        self._port = int(cleaned["smtpPort"])
        self._tls_mode = cleaned["smtpTls"]
        self._timeout = float(cleaned["transportTimeoutSeconds"])
        self._username = clean_creds["username"]
        self._password = clean_creds["password"]
        self._smtp_factory = smtp_factory if smtp_factory is not None else _default_smtp_factory
        if type(max_message_bytes) is not int or max_message_bytes < 1:
            raise ValueError("max_message_bytes must be a positive integer")
        self._max_message_bytes = min(max_message_bytes, MAX_PROVIDER_REQUEST_BYTES)
        if self._tls_mode not in policy.SMTP_TLS_MODES:  # pragma: no cover - validated above
            raise ValueError("plaintext SMTP is not allowed")

    def __repr__(self) -> str:
        return f"SmtpTransport(host={self._host!r}, port={self._port}, tls={self._tls_mode!r})"

    @staticmethod
    def _header_value(value: Any, *, field: str, maximum: int, allow_empty: bool = False) -> str:
        if not isinstance(value, str):
            raise TransportRejected("smtp_header_injection")
        if any(not ch.isprintable() for ch in value):
            raise TransportRejected("smtp_header_injection")
        if not value.strip() and not allow_empty:
            raise TransportRejected("smtp_invalid_message")
        if len(value) > maximum:
            raise TransportRejected("smtp_header_too_long")
        return value

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if kind != "email":
            raise TransportRejected("smtp_kind_mismatch")
        if not isinstance(envelope, dict):
            raise TransportRejected("smtp_invalid_message")
        sender = self._header_value(envelope.get("from"), field="From", maximum=254)
        recipient = self._header_value(envelope.get("to"), field="To", maximum=254)
        subject_raw = envelope.get("subject")
        subject = "(no subject)" if subject_raw in (None, "") else subject_raw
        subject = self._header_value(subject, field="Subject", maximum=200)
        if not policy.recipient_ok("email", sender) or not policy.recipient_ok("email", recipient):
            raise TransportRejected("smtp_invalid_address")
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_RE.fullmatch(idempotency_key):
            raise TransportRejected("smtp_header_injection")
        text = envelope.get("text")
        if not isinstance(text, str) or not text.strip():
            raise TransportRejected("smtp_invalid_message")
        text_bytes = text.encode("utf-8")
        if len(text_bytes) > self._max_message_bytes:
            raise TransportRejected("smtp_message_too_large")
        domain = (sender.rsplit("@", 1)[1] if "@" in sender else "maki.local").lower()
        domain = (
            "".join(ch for ch in domain if ch.isalnum() or ch in ".-").strip(".-") or "maki.local"
        )
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = sender
        message["To"] = recipient
        message["Date"] = formatdate(localtime=False)
        message["Message-ID"] = make_msgid(domain=domain)
        message["X-Maki-Idempotency-Key"] = idempotency_key
        message.set_content(text, subtype="plain", charset="utf-8")
        if len(message.as_bytes()) > self._max_message_bytes + 8_192:
            raise TransportRejected("smtp_message_too_large")
        context = strict_ssl_context()
        client: Any = None
        try:
            client = self._smtp_factory(
                self._host, self._port, self._tls_mode, self._timeout, context
            )
        except (TransportRejected, TransportUncertain):
            raise
        except BaseException as error:
            raise _map_smtp_error(error, phase="connect") from None
        try:
            try:
                logged_in = client.login(self._username, self._password)
            except (TransportRejected, TransportUncertain):
                raise
            except BaseException as error:
                raise _map_smtp_error(error, phase="auth") from None
            if logged_in is False:
                raise TransportRejected("smtp_auth_failed")
            try:
                refused = client.send_message(message, from_addr=sender, to_addrs=[recipient])
            except (TransportRejected, TransportUncertain):
                raise
            except BaseException as error:
                raise _map_smtp_error(error, phase="deliver") from None
            if refused:
                raise TransportRejected("smtp_recipient_refused")
        finally:
            with contextlib.suppress(Exception):
                if hasattr(client, "quit"):
                    client.quit()
                elif hasattr(client, "close"):
                    client.close()
        message_id = str(message["Message-ID"] or "").strip("<>")
        transport_id = (
            f"smtp:{_safe_part(message_id)}"[:200]
            if _safe_part(message_id)
            else f"smtp:{uuid.uuid4().hex}"
        )
        return {"transportId": transport_id, "status": "sent"}


class WebhookHttpsTransport(ChannelTransport):
    """Signed HTTPS webhook POST with explicit URL/redirect/DNS target controls."""

    def __init__(
        self,
        config: dict[str, Any],
        credentials: dict[str, Any],
        *,
        http_post: Any = None,
        resolve_host: Any = None,
        clock: Any = None,
        max_body_bytes: int = MAX_PROVIDER_REQUEST_BYTES,
    ) -> None:
        options = _transport_option_subset(config)
        options["transport"] = "https"
        cleaned = policy.validate_transport_options("webhook", "https", options)
        clean_creds = policy.validate_transport_credentials("https", credentials)
        self._url = cleaned["url"]
        self._timeout = float(cleaned["transportTimeoutSeconds"])
        self._signing_secret = clean_creds["signingSecret"]
        self._http_post = http_post if http_post is not None else _default_https_post
        self._resolve_host = resolve_host if resolve_host is not None else _default_resolve_host
        self._clock = clock if clock is not None else time.time
        if type(max_body_bytes) is not int or max_body_bytes < 1:
            raise ValueError("max_body_bytes must be a positive integer")
        self._max_body_bytes = min(max_body_bytes, MAX_PROVIDER_REQUEST_BYTES + 2_048)

    def __repr__(self) -> str:
        region = urlsplit(self._url).hostname or ""
        return f"WebhookHttpsTransport(host={region!r}, timeout={self._timeout})"

    def send(self, kind: str, envelope: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if kind != "webhook":
            raise TransportRejected("webhook_kind_mismatch")
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise TransportRejected("webhook_invalid_envelope")
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if len(body) > self._max_body_bytes:
            raise TransportRejected("webhook_message_too_large")
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_RE.fullmatch(idempotency_key):
            raise TransportRejected("webhook_invalid_idempotency_key")
        denial = policy.webhook_url_denial(self._url)
        if denial != "ok":
            raise TransportRejected(f"webhook_url_{denial}")
        parsed = urlsplit(self._url)
        hostname = (parsed.hostname or "").strip()
        port = parsed.port or 443
        try:
            addresses = self._resolve_host(hostname, port)
        except Exception:
            raise TransportRejected("webhook_dns_failed") from None
        if not isinstance(addresses, (list, tuple)) or not addresses:
            raise TransportRejected("webhook_dns_failed")
        checked: list[str] = []
        for raw in addresses:
            try:
                address = ipaddress.ip_address(str(raw))
            except ValueError:
                raise TransportRejected("webhook_blocked_target") from None
            if (
                not address.is_global
                or address.is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_multicast
                or address.is_reserved
                or address.is_unspecified
            ):
                raise TransportRejected("webhook_blocked_target")
            checked.append(str(address))
        try:
            timestamp = str(int(self._clock()))
            signature = policy.sign_webhook_request(self._signing_secret, timestamp, body)
        except (TypeError, ValueError, OverflowError):
            raise TransportRejected("webhook_signing_failed") from None
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "Machina-Maki-Webhook/1",
            "X-Maki-Idempotency-Key": idempotency_key,
            "X-Maki-Timestamp": timestamp,
            "X-Maki-Signature": signature,
        }
        response = _post_checked(
            self._http_post,
            self._url,
            headers=headers,
            body=body,
            timeout=self._timeout,
            max_response_bytes=MAX_WEBHOOK_RESPONSE_BYTES,
            provider="webhook",
            connect_ip=checked[0],
            include_connect_ip=True,
        )
        status, resp_headers, resp_body = _response_parts(response, "webhook")
        if len(resp_body) > MAX_WEBHOOK_RESPONSE_BYTES:
            raise TransportUncertain("webhook_response_too_large")
        if 300 <= status <= 399:
            raise TransportRejected("webhook_redirect_not_allowed")
        if 200 <= status <= 299:
            delivery = _safe_part(
                resp_headers.get("x-maki-delivery-id") or resp_headers.get("x-request-id")
            )
            return {
                "transportId": f"webhook:{delivery or uuid.uuid4().hex}"[:160],
                "status": "sent",
            }
        if status in (401, 403):
            raise TransportRejected("webhook_auth_failed")
        if status == 429:
            raise TransportRejected("webhook_rate_limited")
        if status == 408:
            raise TransportUncertain("webhook_timeout")
        if 500 <= status <= 599:
            raise TransportUncertain("webhook_upstream_error")
        if status == 400:
            raise TransportRejected("webhook_bad_request")
        if status == 404:
            raise TransportRejected("webhook_not_found")
        if status == 409:
            raise TransportRejected("webhook_conflict")
        if status == 413:
            raise TransportRejected("webhook_payload_too_large")
        if status == 422:
            raise TransportRejected("webhook_rejected")
        if 400 <= status <= 499:
            raise TransportRejected("webhook_request_rejected")
        raise TransportUncertain("webhook_unexpected_status")


def _transport_vault_record(ref: str) -> dict[str, Any]:
    from machina.resident import vault as vault_module

    try:
        return vault_module.Vault().get(ref)
    except vault_module.VaultError as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault_module.vault_failure(error)}", status_code=503
        ) from error


def transport_for(
    channel: dict[str, Any], *, override: ChannelTransport | None = None
) -> ChannelTransport:
    """Build the configured transport for a channel row (default: local spool).

    Production transports require an explicit ``transport`` setting, validated
    non-secret options, and a vault ``transportRef`` whose encrypted item
    matches the channel kind and transport mode. Any mismatch or missing
    credential fails closed with ``ChannelUnavailable`` before approval claim.
    """
    if override is not None:
        return override
    config = channel.get("config") if isinstance(channel.get("config"), dict) else {}
    kind = str(channel.get("kind") or "")
    raw_mode = config.get("transport") or policy.DEFAULT_CHANNEL_TRANSPORT
    try:
        mode = policy.normalize_transport(kind, raw_mode)
    except ValueError:
        raise ChannelUnavailable("unsupported_transport", status_code=503) from None
    if mode == "local":
        spool = config.get("spoolDir")
        return LocalSpoolTransport(spool if isinstance(spool, str) and spool else None)
    options = _transport_option_subset(config)
    options["transport"] = mode
    try:
        validated = policy.validate_transport_options(kind, mode, options)
    except ValueError:
        raise ChannelUnavailable("invalid_transport_config", status_code=503) from None
    ref = config.get("transportRef")
    if not isinstance(ref, str) or not ref:
        raise ChannelUnavailable("transport_credentials_missing", status_code=503)
    record = _transport_vault_record(ref)
    value = record.get("value") if isinstance(record, dict) else None
    if not isinstance(value, dict):
        raise ChannelUnavailable("transport_credentials_missing", status_code=503)
    if value.get("transport") != mode or value.get("kind") != kind:
        raise ChannelUnavailable("transport_credentials_mismatch", status_code=503)
    credentials = value.get("credentials")
    if not isinstance(credentials, dict):
        raise ChannelUnavailable("transport_credentials_missing", status_code=503)
    timeout_seconds = float(validated["transportTimeoutSeconds"])
    try:
        if mode == "smtp":
            return SmtpTransport(
                validated,
                credentials,
                max_message_bytes=int(channel.get("max_message_bytes") or 4096),
            )
        if mode == "slack_api":
            return SlackApiTransport(credentials, timeout_seconds=timeout_seconds)
        if mode == "telegram_api":
            return TelegramApiTransport(credentials, timeout_seconds=timeout_seconds)
        if mode == "https":
            # Allow for JSON string escaping plus bounded envelope metadata
            # while still capping the request well below the provider limit.
            max_body = min(
                MAX_PROVIDER_REQUEST_BYTES,
                int(channel.get("max_message_bytes") or 4096) * 2 + 4_096,
            )
            return WebhookHttpsTransport(validated, credentials, max_body_bytes=max_body)
    except ValueError:
        raise ChannelUnavailable("invalid_transport_config", status_code=503) from None
    raise ChannelUnavailable("unsupported_transport", status_code=503)
