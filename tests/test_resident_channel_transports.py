"""Production outbound transports with injected fakes (no network, no DB)."""

from __future__ import annotations

import email.policy
import json
import smtplib
import socket
import ssl
from email.parser import BytesParser

import pytest
from click.testing import CliRunner

from machina.resident.channels import adapters, policy
from machina.resident.channels.adapters import (
    ChannelUnavailable,
    HttpResponse,
    OutboundMessage,
    SlackApiTransport,
    SmtpTransport,
    TelegramApiTransport,
    TransportRejected,
    TransportUncertain,
    WebhookHttpsTransport,
)

SLACK_TOKEN = "\x78oxb-1234567890-abcdefghijklmnop"
TELEGRAM_TOKEN = "\x3123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
SMTP_PASSWORD = "smtp-test-password"


def _slack_envelope(**payload_overrides):
    message = OutboundMessage(
        channel_id="ch-1",
        channel_kind="slack",
        recipient="C123",
        body="hello from Maki",
        subject="1700.1",
        idempotency_key="idem-1",
    )
    envelope = adapters.adapter_for("slack").format_outbound(message)
    envelope["payload"].update(payload_overrides)
    return envelope


def _telegram_envelope():
    return adapters.adapter_for("telegram").format_outbound(
        OutboundMessage(
            channel_id="ch-1",
            channel_kind="telegram",
            recipient="1001",
            body="<b>hello</b> plain text",
            idempotency_key="idem-1",
        )
    )


def _email_envelope(**overrides):
    envelope = adapters.adapter_for("email").format_outbound(
        OutboundMessage(
            channel_id="ch-1",
            channel_kind="email",
            recipient="owner@example.test",
            body="Hello\nWorld",
            subject="Quarterly update",
            sender="maki@example.test",
            idempotency_key="idem-1",
        )
    )
    envelope.update(overrides)
    return envelope


def _webhook_envelope(**overrides):
    envelope = adapters.adapter_for("webhook").format_outbound(
        OutboundMessage(
            channel_id="ch-1",
            channel_kind="webhook",
            recipient="sink-1",
            body="payload body",
            subject="event",
            idempotency_key="idem-1",
        )
    )
    envelope.update(overrides)
    return envelope


def _response(status=200, body=b"", headers=None):
    return HttpResponse(status=status, headers=headers or {}, body=body)


def _json_response(status, payload, headers=None):
    return _response(status, json.dumps(payload).encode("utf-8"), headers)


# ─── Policy: transport options, credentials, URL/signature validation ───────


def test_transport_choice_and_options_validation():
    assert policy.normalize_transport("slack", " slack_api ") == "slack_api"
    for kind, bad in (
        ("slack", "smtp"),
        ("telegram", "https"),
        ("email", "telegram_api"),
        ("webhook", "slack_api"),
        ("unknown", "local"),
        ("slack", None),
        ("slack", 3),
    ):
        with pytest.raises(ValueError):
            policy.normalize_transport(kind, bad)
    assert policy.transport_requires_credentials("smtp") is True
    assert policy.transport_requires_credentials("local") is False

    assert policy.validate_transport_options("slack", "local", {"transport": "local"}) == {
        "transport": "local",
        "transportTimeoutSeconds": 15,
    }
    assert (
        policy.validate_transport_options(
            "slack", "local", {"transport": "local", "spoolDir": "/tmp/spool"}
        )["spoolDir"]
        == "/tmp/spool"
    )
    for kind, transport, options in (
        ("slack", "slack_api", {"transport": "slack_api", "url": "https://x.test"}),
        ("telegram", "telegram_api", {"transport": "telegram_api", "smtpHost": "smtp.test"}),
        ("slack", "local", {"transport": "local", "smtpHost": "smtp.test"}),
        ("webhook", "local", {"transport": "local", "url": "https://hooks.test"}),
        ("email", "smtp", {"transport": "smtp"}),
        ("email", "smtp", {"transport": "smtp", "smtpHost": "bad host"}),
        ("email", "smtp", {"transport": "smtp", "smtpHost": "smtp.test", "smtpTls": "none"}),
        ("email", "smtp", {"transport": "smtp", "smtpHost": "smtp.test", "smtpPort": 0}),
        ("email", "smtp", {"transport": "smtp", "smtpHost": "smtp.test", "smtpPort": 70000}),
        ("email", "smtp", {"transport": "smtp", "smtpHost": "smtp.test", "token": "x"}),
        ("email", "smtp", {"transport": "smtp", "smtpHost": "smtp.test", "transportRef": "x"}),
        ("slack", "slack_api", {"transport": "slack_api", "transportTimeoutSeconds": 0}),
        ("slack", "slack_api", {"transport": "slack_api", "transportTimeoutSeconds": 61}),
        ("slack", "slack_api", {"transport": "slack_api", "transportTimeoutSeconds": True}),
        ("slack", "slack_api", {"transport": "slack_api", "spoolDir": "/tmp"}),
        ("webhook", "https", {"transport": "https"}),
        ("webhook", "https", {"transport": "https", "url": "http://hooks.example.test"}),
        ("webhook", "https", {"transport": "https", "url": "https://u:p@hooks.example.test"}),
    ):
        with pytest.raises(ValueError):
            policy.validate_transport_options(kind, transport, options)

    smtp = policy.validate_transport_options(
        "email", "smtp", {"transport": "smtp", "smtpHost": "smtp.example.test"}
    )
    assert smtp == {
        "transport": "smtp",
        "transportTimeoutSeconds": 15,
        "smtpHost": "smtp.example.test",
        "smtpPort": 587,
        "smtpTls": "starttls",
    }
    smtp_ssl = policy.validate_transport_options(
        "email",
        "smtp",
        {"transport": "smtp", "smtpHost": "smtp.example.test", "smtpTls": "ssl"},
    )
    assert smtp_ssl["smtpPort"] == 465 and smtp_ssl["smtpTls"] == "ssl"
    hook = policy.validate_transport_options(
        "webhook",
        "https",
        {
            "transport": "https",
            "url": "https://hooks.example.test/events",
            "transportTimeoutSeconds": 30,
        },
    )
    assert (
        hook["url"] == "https://hooks.example.test/events" and hook["transportTimeoutSeconds"] == 30
    )


def test_webhook_url_validation_blocks_http_credentials_and_internal_targets():
    for url, reason in (
        ("", "invalid_url"),
        ("https://hooks.example.test/a b", "invalid_url"),
        ("https://hooks.example.test\\evil", "invalid_url"),
        ("http://hooks.example.test/x", "https_required"),
        ("https://user:pass@hooks.example.test/x", "credentials_not_allowed"),
        ("https:///missing-host", "host_missing"),
        ("https://hooks.example.test:0/x", "port_invalid"),
        ("https://localhost/x", "blocked_host"),
        ("https://api.localhost/x", "blocked_host"),
        ("https://metadata.google.internal/computeMetadata/v1", "blocked_host"),
        ("https://169.254.169.254/latest/meta-data", "blocked_host"),
        ("https://127.0.0.1/x", "blocked_host"),
        ("https://10.0.0.5/x", "blocked_host"),
        ("https://172.16.0.1/x", "blocked_host"),
        ("https://192.168.1.10/x", "blocked_host"),
        ("https://[::1]/x", "blocked_host"),
        ("https://[fe80::1]/x", "blocked_host"),
        ("https://0.0.0.0/x", "blocked_host"),
        ("https://224.0.0.1/x", "blocked_host"),
    ):
        assert policy.webhook_url_denial(url) == reason, url
    assert policy.webhook_url_denial("https://hooks.example.test/events?x=1") == "ok"
    assert policy.webhook_url_denial("https://93.184.216.34/hook") == "ok"
    assert policy.public_channel_config(
        {"address": "a@b.co", "secretRef": "secret-item", "transportRef": "transport-item"}
    ) == {"address": "a@b.co"}


def test_transport_credentials_are_strictly_validated_and_redacted():
    assert policy.validate_transport_credentials("local", None) == {}
    assert policy.validate_transport_credentials("local", {}) == {}
    with pytest.raises(ValueError):
        policy.validate_transport_credentials("local", {"botToken": SLACK_TOKEN})
    assert policy.validate_transport_credentials("slack_api", {"botToken": SLACK_TOKEN}) == {
        "botToken": SLACK_TOKEN
    }
    assert policy.validate_transport_credentials("telegram_api", {"botToken": TELEGRAM_TOKEN}) == {
        "botToken": TELEGRAM_TOKEN
    }
    assert policy.validate_transport_credentials(
        "smtp", {"username": "maki@example.test", "password": SMTP_PASSWORD}
    ) == {"username": "maki@example.test", "password": SMTP_PASSWORD}
    assert policy.validate_transport_credentials(
        "https", {"signingSecret": "0123456789abcdef"}
    ) == {"signingSecret": "0123456789abcdef"}

    bad_cases = [
        ("slack_api", None),
        ("slack_api", {}),
        ("slack_api", {"botToken": "\x78oxp-1234567890-abcdefghij"}),
        ("slack_api", {"botToken": "xoxb-short"}),
        ("slack_api", {"botToken": SLACK_TOKEN + "\n"}),
        ("slack_api", {"botToken": SLACK_TOKEN, "extra": "x"}),
        ("telegram_api", {"botToken": "123456/" + "A" * 30}),
        ("telegram_api", {"botToken": "123456:short"}),
        ("telegram_api", {"botToken": "123456:" + "A" * 25 + "?x"}),
        ("telegram_api", {"botToken": "123456:" + "A" * 25 + "\n"}),
        ("smtp", {"username": "maki@example.test"}),
        ("smtp", {"username": "maki\n@example.test", "password": "x"}),
        ("smtp", {"username": "maki@example.test", "password": "bad\npassword"}),
        ("smtp", {"username": "", "password": "x"}),
        ("smtp", {"username": "u", "password": "p", "host": "x"}),
        ("https", {"signingSecret": "short"}),
        ("https", {"signingSecret": "0123456789abcdef\n"}),
        ("https", {"signingSecret": "x" * 257}),
    ]
    for transport, credentials in bad_cases:
        with pytest.raises(ValueError) as caught:
            policy.validate_transport_credentials(transport, credentials)
        message = str(caught.value)
        for secret in (SLACK_TOKEN, TELEGRAM_TOKEN, SMTP_PASSWORD, "bad\npassword"):
            assert secret not in message


def test_webhook_request_signature_is_deterministic_and_strict():
    body = b'{"hello":"world"}'
    signature = policy.sign_webhook_request("0123456789abcdef", "1700000000", body)
    expected = policy.sign_payload("0123456789abcdef", b"1700000000." + body)
    assert signature == expected and signature.startswith("sha256=") and len(signature) == 71
    assert signature != policy.sign_webhook_request("0123456789abcdef", "1700000001", body)
    assert signature != policy.sign_webhook_request("0123456789abcdef", "1700000000", body + b" ")
    for bad in ("", "has space", "x" * 33, "\n"):
        with pytest.raises(ValueError):
            policy.sign_webhook_request("0123456789abcdef", bad, body)
    with pytest.raises(ValueError):
        policy.sign_webhook_request("0123456789abcdef", True, body)


# ─── Slack Web API transport ────────────────────────────────────────────────


def test_slack_transport_success_uses_bearer_header_and_fixed_endpoint():
    calls: list[tuple[str, dict]] = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _json_response(200, {"ok": True, "ts": "1700.42", "channel": "C123"})

    transport = SlackApiTransport({"botToken": SLACK_TOKEN}, http_post=post, timeout_seconds=12)
    result = transport.send("slack", _slack_envelope(), idempotency_key="idem-1")
    assert result == {"transportId": "slack:C123:1700.42", "status": "sent"}
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == adapters.SLACK_POST_MESSAGE_URL == "https://slack.com/api/chat.postMessage"
    assert "token" not in url.lower() and SLACK_TOKEN not in url
    assert kwargs["headers"]["Authorization"] == f"Bearer {SLACK_TOKEN}"
    assert kwargs["headers"]["Content-Type"].startswith("application/json")
    assert kwargs["timeout"] == 12.0 and kwargs["max_response_bytes"] == 65536
    body = json.loads(kwargs["body"].decode("utf-8"))
    assert body["channel"] == "C123" and body["text"] == "hello from Maki"
    assert body["mrkdwn"] is False and body["thread_ts"] == "1700.1"
    assert body["metadata"]["event_payload"]["idempotency_key"] == "idem-1"
    assert SLACK_TOKEN not in kwargs["body"].decode("utf-8")
    assert SLACK_TOKEN not in json.dumps(result) and SLACK_TOKEN not in repr(transport)
    assert SLACK_TOKEN not in str(transport)


def test_slack_transport_maps_auth_rate_limit_channel_and_api_errors():
    def run(response):
        transport = SlackApiTransport(
            {"botToken": SLACK_TOKEN}, http_post=lambda url, **kwargs: response
        )
        with pytest.raises(TransportRejected) as caught:
            transport.send("slack", _slack_envelope(), idempotency_key="idem-1")
        assert SLACK_TOKEN not in str(caught.value)
        assert SLACK_TOKEN not in repr(caught.value)
        return caught.value.reason

    assert run(_json_response(200, {"ok": False, "error": "invalid_auth"})) == "slack_auth_failed"
    assert run(_json_response(200, {"ok": False, "error": "token_revoked"})) == "slack_auth_failed"
    assert run(_json_response(200, {"ok": False, "error": "missing_scope"})) == "slack_auth_failed"
    assert run(_response(401, b"unauthorized")) == "slack_auth_failed"
    assert run(_response(403)) == "slack_auth_failed"
    assert run(_json_response(200, {"ok": False, "error": "ratelimited"})) == "slack_rate_limited"
    assert run(_response(429, b"", {"Retry-After": "5"})) == "slack_rate_limited"
    assert (
        run(_json_response(200, {"ok": False, "error": "channel_not_found"}))
        == "slack_channel_error"
    )
    assert (
        run(_json_response(200, {"ok": False, "error": "not_in_channel"})) == "slack_channel_error"
    )
    assert run(_json_response(200, {"ok": False, "error": "is_archived"})) == "slack_channel_error"
    assert run(_json_response(200, {"ok": False, "error": "something_else"})) == "slack_api_error"
    assert run(_response(400, b"bad request")) == "slack_request_rejected"


def test_slack_transport_malformed_redirect_upstream_and_timeout_outcomes():
    def run(post):
        transport = SlackApiTransport({"botToken": SLACK_TOKEN}, http_post=post)
        with pytest.raises((TransportRejected, TransportUncertain)) as caught:
            transport.send("slack", _slack_envelope(), idempotency_key="idem-1")
        assert SLACK_TOKEN not in str(caught.value)
        return type(caught.value).__name__, caught.value.reason

    assert run(lambda url, **kw: _response(200, b"not json")) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: _response(200, b"\xff\xfe")) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: _json_response(200, {})) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: _json_response(200, {"ok": True})) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: _json_response(200, {"ok": True, "ts": 123})) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: _json_response(200, {"ok": "yes"})) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: {"status": 200}) == (
        "TransportUncertain",
        "slack_malformed_response",
    )
    assert run(lambda url, **kw: _response(500, b"oops")) == (
        "TransportUncertain",
        "slack_upstream_error",
    )
    assert run(lambda url, **kw: _response(408)) == (
        "TransportUncertain",
        "slack_upstream_error",
    )
    assert run(lambda url, **kw: _response(302, b"", {"Location": "https://evil.test"})) == (
        "TransportRejected",
        "slack_redirect_not_allowed",
    )

    def timeout_post(url, **kwargs):
        raise TimeoutError("read timed out")

    assert run(timeout_post) == ("TransportUncertain", "slack_timeout")

    def reset_post(url, **kwargs):
        raise ConnectionResetError("reset")

    assert run(reset_post) == ("TransportUncertain", "slack_connection_lost")
    assert run(lambda url, **kw: (_ for _ in ()).throw(RuntimeError("boom"))) == (
        "TransportUncertain",
        "slack_transport_error",
    )
    transport = SlackApiTransport({"botToken": SLACK_TOKEN}, http_post=lambda url, **kw: None)
    with pytest.raises(TransportRejected) as caught:
        transport.send("telegram", _slack_envelope(), idempotency_key="idem-1")
    assert caught.value.reason == "slack_kind_mismatch"
    with pytest.raises(TransportRejected) as caught:
        transport.send("slack", {"payload": {}}, idempotency_key="idem-1")
    assert caught.value.reason == "slack_invalid_envelope"
    with pytest.raises(ValueError):
        SlackApiTransport({"botToken": "not-a-slack-token"})
    with pytest.raises(ValueError):
        SlackApiTransport({"botToken": SLACK_TOKEN}, timeout_seconds=0)


# ─── Telegram Bot API transport ─────────────────────────────────────────────


def test_telegram_transport_success_omits_parse_mode_and_redacts_token():
    calls: list[tuple[str, dict]] = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _json_response(200, {"ok": True, "result": {"message_id": 77, "chat": {"id": 1001}}})

    transport = TelegramApiTransport(
        {"botToken": TELEGRAM_TOKEN}, http_post=post, timeout_seconds=9
    )
    envelope = _telegram_envelope()
    envelope["payload"]["parse_mode"] = "HTML"
    envelope["payload"]["reply_markup"] = {"inline_keyboard": [[{"text": "x"}]]}
    result = transport.send("telegram", envelope, idempotency_key="idem-1")
    assert result == {"transportId": "telegram:1001:77", "status": "sent"}
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    body = json.loads(kwargs["body"].decode("utf-8"))
    assert body == {
        "chat_id": "1001",
        "text": "<b>hello</b> plain text",
        "disable_web_page_preview": True,
    }
    assert "parse_mode" not in body and "reply_markup" not in body and "metadata" not in body
    assert kwargs["headers"]["Content-Type"].startswith("application/json")
    assert "Authorization" not in kwargs["headers"]
    assert kwargs["timeout"] == 9.0
    assert TELEGRAM_TOKEN not in json.dumps(result)
    assert TELEGRAM_TOKEN not in repr(transport) and TELEGRAM_TOKEN not in str(transport)


def test_telegram_transport_maps_auth_rate_limit_chat_and_message_errors():
    def run(response):
        transport = TelegramApiTransport(
            {"botToken": TELEGRAM_TOKEN}, http_post=lambda url, **kwargs: response
        )
        with pytest.raises(TransportRejected) as caught:
            transport.send("telegram", _telegram_envelope(), idempotency_key="idem-1")
        assert TELEGRAM_TOKEN not in str(caught.value)
        assert TELEGRAM_TOKEN not in repr(caught.value)
        assert "api.telegram.org" not in str(caught.value)
        return caught.value.reason

    assert run(_response(401, b"unauthorized")) == "telegram_auth_failed"
    assert run(_response(403)) == "telegram_auth_failed"
    assert (
        run(_json_response(401, {"ok": False, "error_code": 401, "description": "Unauthorized"}))
        == "telegram_auth_failed"
    )
    assert run(_response(429, b"", {"Retry-After": "3"})) == "telegram_rate_limited"
    assert (
        run(
            _json_response(
                200,
                {"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 3"},
            )
        )
        == "telegram_rate_limited"
    )
    assert (
        run(
            _json_response(
                400, {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
            )
        )
        == "telegram_chat_error"
    )
    assert (
        run(
            _json_response(
                200,
                {
                    "ok": False,
                    "error_code": 400,
                    "description": "Forbidden: bot was blocked by the user",
                },
            )
        )
        == "telegram_chat_error"
    )
    assert (
        run(
            _json_response(
                200,
                {"ok": False, "error_code": 400, "description": "Bad Request: message is too long"},
            )
        )
        == "telegram_message_rejected"
    )
    assert (
        run(
            _json_response(
                200,
                {
                    "ok": False,
                    "error_code": 400,
                    "description": "Bad Request: can't parse entities",
                },
            )
        )
        == "telegram_message_rejected"
    )
    assert run(_response(400, b"bad request")) == "telegram_request_rejected"


def test_telegram_transport_malformed_upstream_redirect_and_uncertain_outcomes():
    def run(post):
        transport = TelegramApiTransport({"botToken": TELEGRAM_TOKEN}, http_post=post)
        with pytest.raises((TransportRejected, TransportUncertain)) as caught:
            transport.send("telegram", _telegram_envelope(), idempotency_key="idem-1")
        assert TELEGRAM_TOKEN not in str(caught.value)
        assert "api.telegram.org" not in str(caught.value)
        return type(caught.value).__name__, caught.value.reason

    assert run(lambda url, **kw: _response(200, b"not json")) == (
        "TransportUncertain",
        "telegram_malformed_response",
    )
    assert run(lambda url, **kw: _json_response(200, {"ok": True})) == (
        "TransportUncertain",
        "telegram_malformed_response",
    )
    assert run(lambda url, **kw: _json_response(200, {"ok": True, "result": {}})) == (
        "TransportUncertain",
        "telegram_malformed_response",
    )
    assert run(
        lambda url, **kw: _json_response(200, {"ok": True, "result": {"message_id": "77"}})
    ) == (
        "TransportUncertain",
        "telegram_malformed_response",
    )
    assert run(
        lambda url, **kw: _json_response(200, {"ok": True, "result": {"message_id": 0}})
    ) == (
        "TransportUncertain",
        "telegram_malformed_response",
    )
    assert run(lambda url, **kw: _response(200, b"[]")) == (
        "TransportUncertain",
        "telegram_malformed_response",
    )
    assert run(lambda url, **kw: _response(500, b"oops")) == (
        "TransportUncertain",
        "telegram_upstream_error",
    )
    assert run(lambda url, **kw: _response(408)) == (
        "TransportUncertain",
        "telegram_upstream_error",
    )
    assert run(lambda url, **kw: _response(302, b"", {"Location": "https://evil.test"})) == (
        "TransportRejected",
        "telegram_redirect_not_allowed",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(TimeoutError("timeout"))) == (
        "TransportUncertain",
        "telegram_timeout",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(OSError("reset"))) == (
        "TransportUncertain",
        "telegram_connection_lost",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(RuntimeError("boom"))) == (
        "TransportUncertain",
        "telegram_transport_error",
    )
    transport = TelegramApiTransport({"botToken": TELEGRAM_TOKEN}, http_post=lambda url, **kw: None)
    with pytest.raises(TransportRejected) as caught:
        transport.send("slack", _telegram_envelope(), idempotency_key="idem-1")
    assert caught.value.reason == "telegram_kind_mismatch"
    with pytest.raises(TransportRejected) as caught:
        transport.send("telegram", {"payload": {"chat_id": "1"}}, idempotency_key="idem-1")
    assert caught.value.reason == "telegram_invalid_envelope"
    with pytest.raises(ValueError):
        TelegramApiTransport({"botToken": "123456/abcdefghijklmnopqrstuvwxyz"})


# ─── SMTP submission transport ──────────────────────────────────────────────


class _FakeSMTP:
    def __init__(
        self,
        *,
        login_error=None,
        login_result=True,
        send_error=None,
        refused=None,
    ):
        self.login_error = login_error
        self.login_result = login_result
        self.send_error = send_error
        self.refused = refused or {}
        self.logins: list[tuple[str, str]] = []
        self.messages: list[object] = []
        self.quit_called = False

    def login(self, username, password):
        self.logins.append((username, password))
        if self.login_error is not None:
            raise self.login_error
        return self.login_result

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.messages.append((message, from_addr, to_addrs))
        if self.send_error is not None:
            raise self.send_error
        return self.refused

    def quit(self):
        self.quit_called = True


def _smtp_config(**overrides):
    config = {
        "transport": "smtp",
        "smtpHost": "smtp.example.test",
        "smtpPort": 587,
        "smtpTls": "starttls",
        "transportTimeoutSeconds": 20,
    }
    config.update(overrides)
    return config


def _smtp_creds():
    return {"username": "maki@example.test", "password": SMTP_PASSWORD}


def test_smtp_transport_success_builds_safe_message_with_strict_tls():
    calls: list[tuple] = []
    client = _FakeSMTP()

    def factory(host, port, tls_mode, timeout, context):
        calls.append((host, port, tls_mode, timeout, context))
        return client

    transport = SmtpTransport(
        _smtp_config(), _smtp_creds(), smtp_factory=factory, max_message_bytes=4096
    )
    result = transport.send("email", _email_envelope(), idempotency_key="idem-1")
    assert result["status"] == "sent" and result["transportId"].startswith("smtp:")
    assert len(calls) == 1
    host, port, tls_mode, timeout, context = calls[0]
    assert (host, port, tls_mode, timeout) == ("smtp.example.test", 587, "starttls", 20.0)
    assert context.check_hostname is True and context.verify_mode == ssl.CERT_REQUIRED
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert client.logins == [("maki@example.test", SMTP_PASSWORD)]
    assert client.quit_called is True
    message, from_addr, to_addrs = client.messages[0]
    assert from_addr == "maki@example.test" and to_addrs == ["owner@example.test"]
    parsed = BytesParser(policy=email.policy.default).parsebytes(message.as_bytes())
    assert parsed["From"] == "maki@example.test"
    assert parsed["To"] == "owner@example.test"
    assert parsed["Subject"] == "Quarterly update"
    assert (
        parsed["Message-ID"]
        and parsed["Message-ID"].startswith("<")
        and parsed["Message-ID"].endswith(">")
    )
    assert parsed["Date"] and parsed["X-Maki-Idempotency-Key"] == "idem-1"
    assert parsed.get_content_type() == "text/plain"
    assert "Hello\nWorld" in parsed.get_content()
    assert len(result["transportId"]) > len("smtp:") and " " not in result["transportId"]
    assert SMTP_PASSWORD not in repr(transport) and SMTP_PASSWORD not in str(transport)
    assert SMTP_PASSWORD not in json.dumps(result)


def test_smtp_transport_ssl_default_port_and_plaintext_rejected():
    calls = []
    client = _FakeSMTP()
    transport = SmtpTransport(
        {"transport": "smtp", "smtpHost": "smtp.example.test", "smtpTls": "ssl"},
        _smtp_creds(),
        smtp_factory=lambda *args: calls.append(args) or client,
    )
    assert transport.send("email", _email_envelope(), idempotency_key="idem-1")["status"] == "sent"
    assert calls[0][1] == 465 and calls[0][2] == "ssl"
    with pytest.raises(ValueError):
        SmtpTransport(_smtp_config(smtpTls="none"), _smtp_creds(), smtp_factory=lambda *a: client)
    with pytest.raises(ValueError):
        SmtpTransport(
            _smtp_config(), _smtp_creds(), smtp_factory=lambda *a: client, max_message_bytes=-1
        )


def test_smtp_transport_maps_auth_recipient_sender_and_data_rejections():
    def run(factory, envelope=None, max_bytes=4096):
        transport = SmtpTransport(
            _smtp_config(), _smtp_creds(), smtp_factory=factory, max_message_bytes=max_bytes
        )
        with pytest.raises(TransportRejected) as caught:
            transport.send("email", envelope or _email_envelope(), idempotency_key="idem-1")
        assert SMTP_PASSWORD not in str(caught.value)
        return caught.value.reason

    auth_err = smtplib.SMTPAuthenticationError(535, b"5.7.8 bad credentials")
    assert run(lambda *a: _FakeSMTP(login_error=auth_err)) == "smtp_auth_failed"
    assert run(lambda *a: _FakeSMTP(login_result=False)) == "smtp_auth_failed"
    assert run(lambda *a: _FakeSMTP(refused={"owner@example.test": (550, b"no")})) == (
        "smtp_recipient_refused"
    )
    assert (
        run(
            lambda *a: _FakeSMTP(
                send_error=smtplib.SMTPRecipientsRefused({"owner@example.test": (550, b"no")})
            )
        )
        == "smtp_recipient_refused"
    )
    assert (
        run(
            lambda *a: _FakeSMTP(
                send_error=smtplib.SMTPSenderRefused(553, b"no", "maki@example.test")
            )
        )
        == "smtp_sender_refused"
    )
    assert run(lambda *a: _FakeSMTP(send_error=smtplib.SMTPDataError(554, b"rejected"))) == (
        "smtp_message_rejected"
    )
    assert run(lambda *a: (_ for _ in ()).throw(ConnectionRefusedError("refused"))) == (
        "smtp_connect_failed"
    )
    assert run(lambda *a: (_ for _ in ()).throw(socket.gaierror("dns"))) == "smtp_connect_failed"
    assert (
        run(lambda *a: (_ for _ in ()).throw(ssl.SSLCertVerificationError("bad cert")))
        == "smtp_tls_verification_failed"
    )
    assert run(lambda *a: (_ for _ in ()).throw(ssl.SSLError("tls"))) == "smtp_tls_failed"
    assert (
        run(lambda *a: (_ for _ in ()).throw(smtplib.SMTPNotSupportedError("STARTTLS missing")))
        == "smtp_tls_required"
    )


def test_smtp_transport_uncertain_timeouts_and_malformed_envelope_validation():
    def run(factory, envelope=None, max_bytes=4096):
        transport = SmtpTransport(
            _smtp_config(), _smtp_creds(), smtp_factory=factory, max_message_bytes=max_bytes
        )
        with pytest.raises((TransportRejected, TransportUncertain)) as caught:
            transport.send("email", envelope or _email_envelope(), idempotency_key="idem-1")
        assert SMTP_PASSWORD not in str(caught.value)
        return type(caught.value).__name__, caught.value.reason

    assert run(lambda *a: _FakeSMTP(send_error=TimeoutError("timed out"))) == (
        "TransportUncertain",
        "smtp_timeout_or_disconnect",
    )
    assert run(lambda *a: _FakeSMTP(send_error=smtplib.SMTPServerDisconnected("gone"))) == (
        "TransportUncertain",
        "smtp_timeout_or_disconnect",
    )
    assert run(lambda *a: _FakeSMTP(login_error=TimeoutError("timed out"))) == (
        "TransportUncertain",
        "smtp_timeout_or_disconnect",
    )
    assert run(lambda *a: _FakeSMTP(send_error=RuntimeError("weird"))) == (
        "TransportUncertain",
        "smtp_outcome_unknown",
    )
    factory_calls = []
    for envelope, reason in (
        (_email_envelope(subject="Hi\r\nBcc: evil@example.test"), "smtp_header_injection"),
        (_email_envelope(to="owner@example.test\r\nX-Evil: 1"), "smtp_header_injection"),
        (_email_envelope(**{"from": "maki@example.test\n"}), "smtp_header_injection"),
        (_email_envelope(to="not-an-email"), "smtp_invalid_address"),
        (_email_envelope(**{"from": "not-an-email"}), "smtp_invalid_address"),
        (_email_envelope(text="   "), "smtp_invalid_message"),
        (_email_envelope(subject="x" * 201), "smtp_header_too_long"),
    ):
        calls = []
        result = run(lambda *a: calls.append(a) or _FakeSMTP(), envelope=envelope)
        assert result == ("TransportRejected", reason), reason
        assert calls == []
    assert run(lambda *a: factory_calls.append(a) or _FakeSMTP(), max_bytes=4) == (
        "TransportRejected",
        "smtp_message_too_large",
    )
    assert factory_calls == []
    transport = SmtpTransport(_smtp_config(), _smtp_creds(), smtp_factory=lambda *a: _FakeSMTP())
    with pytest.raises(TransportRejected) as caught:
        transport.send("email", _email_envelope(), idempotency_key="bad\nkey")
    assert caught.value.reason == "smtp_header_injection"
    with pytest.raises(TransportRejected) as caught:
        transport.send("slack", _email_envelope(), idempotency_key="idem-1")
    assert caught.value.reason == "smtp_kind_mismatch"


# ─── Signed HTTPS webhook transport ─────────────────────────────────────────


WEBHOOK_SECRET = "0123456789abcdef0123456789abcdef"


def _webhook_config(**overrides):
    config = {
        "transport": "https",
        "url": "https://hooks.example.test/events?source=maki",
        "transportTimeoutSeconds": 12,
    }
    config.update(overrides)
    return config


def test_webhook_transport_signs_json_envelope_and_pins_validated_ip():
    calls: list[tuple[str, dict]] = []
    resolved: list[tuple[str, int]] = []

    def resolve(host, port):
        resolved.append((host, port))
        return ["93.184.216.34"]

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _response(200, b'{"accepted":true}', {"X-Maki-Delivery-Id": "delivery-42"})

    transport = WebhookHttpsTransport(
        _webhook_config(),
        {"signingSecret": WEBHOOK_SECRET},
        http_post=post,
        resolve_host=resolve,
        clock=lambda: 1_700_000_000,
    )
    result = transport.send("webhook", _webhook_envelope(), idempotency_key="idem-1")
    assert result == {"transportId": "webhook:delivery-42", "status": "sent"}
    assert resolved == [("hooks.example.test", 443)]
    url, kwargs = calls[0]
    assert url == "https://hooks.example.test/events?source=maki"
    assert kwargs["connect_ip"] == "93.184.216.34"
    assert kwargs["timeout"] == 12.0 and kwargs["max_response_bytes"] == 16384
    headers = kwargs["headers"]
    assert headers["Content-Type"].startswith("application/json")
    assert headers["User-Agent"] == "Machina-Maki-Webhook/1"
    assert headers["X-Maki-Idempotency-Key"] == "idem-1"
    assert headers["X-Maki-Timestamp"] == "1700000000"
    assert headers["X-Maki-Signature"] == policy.sign_webhook_request(
        WEBHOOK_SECRET, "1700000000", kwargs["body"]
    )
    assert headers["X-Maki-Signature"].startswith("sha256=")
    body = json.loads(kwargs["body"].decode("utf-8"))
    assert body["to"] == "sink-1" and body["subject"] == "event" and body["body"] == "payload body"
    assert body["metadata"]["idempotency_key"] == "idem-1"
    assert WEBHOOK_SECRET not in json.dumps(result) and WEBHOOK_SECRET not in repr(transport)
    assert WEBHOOK_SECRET not in json.dumps(kwargs["headers"])


def test_webhook_transport_blocks_private_metadata_and_unresolved_targets():
    def run(resolver):
        calls: list = []

        def post(url, **kwargs):
            calls.append((url, kwargs))
            return _response(200, b"ok")

        transport = WebhookHttpsTransport(
            _webhook_config(),
            {"signingSecret": WEBHOOK_SECRET},
            http_post=post,
            resolve_host=resolver,
            clock=lambda: 1_700_000_000,
        )
        with pytest.raises(TransportRejected) as caught:
            transport.send("webhook", _webhook_envelope(), idempotency_key="idem-1")
        assert calls == []
        return caught.value.reason

    for target in (
        "169.254.169.254",
        "127.0.0.1",
        "10.0.0.5",
        "172.16.1.1",
        "192.168.0.10",
        "::1",
        "fe80::1",
        "not-an-ip",
    ):
        assert run(lambda host, port, target=target: [target]) == "webhook_blocked_target", target
    assert run(lambda host, port: ["93.184.216.34", "169.254.169.254"]) == "webhook_blocked_target"
    assert run(lambda host, port: []) == "webhook_dns_failed"
    assert (
        run(lambda host, port: (_ for _ in ()).throw(socket.gaierror("dns")))
        == "webhook_dns_failed"
    )

    def no_post(url, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("http_post must not be called for rejected targets")

    for bad_url in (
        "http://hooks.example.test/events",
        "https://user:pass@hooks.example.test/events",
        "https://localhost/events",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.1/events",
        "https://metadata.google.internal/events",
    ):
        with pytest.raises(ValueError):
            WebhookHttpsTransport(
                _webhook_config(url=bad_url),
                {"signingSecret": WEBHOOK_SECRET},
                http_post=no_post,
                resolve_host=lambda host, port: ["93.184.216.34"],
            )


def test_webhook_transport_tampered_url_rejected_before_network():
    calls = []
    transport = WebhookHttpsTransport(
        _webhook_config(),
        {"signingSecret": WEBHOOK_SECRET},
        http_post=lambda url, **kwargs: calls.append(url) or _response(200, b"ok"),
        resolve_host=lambda host, port: ["93.184.216.34"],
        clock=lambda: 1_700_000_000,
    )
    transport._url = "http://hooks.example.test/events"
    with pytest.raises(TransportRejected) as caught:
        transport.send("webhook", _webhook_envelope(), idempotency_key="idem-1")
    assert caught.value.reason == "webhook_url_https_required" and calls == []
    transport._url = "https://169.254.169.254/events"
    with pytest.raises(TransportRejected) as caught:
        transport.send("webhook", _webhook_envelope(), idempotency_key="idem-1")
    assert caught.value.reason == "webhook_url_blocked_host" and calls == []


def test_webhook_transport_maps_http_and_uncertain_outcomes():
    def run(post, config=None, envelope=None, max_body_bytes=65536):
        transport = WebhookHttpsTransport(
            config or _webhook_config(),
            {"signingSecret": WEBHOOK_SECRET},
            http_post=post,
            resolve_host=lambda host, port: ["93.184.216.34"],
            clock=lambda: 1_700_000_000,
            max_body_bytes=max_body_bytes,
        )
        with pytest.raises((TransportRejected, TransportUncertain)) as caught:
            transport.send("webhook", envelope or _webhook_envelope(), idempotency_key="idem-1")
        assert WEBHOOK_SECRET not in str(caught.value)
        return type(caught.value).__name__, caught.value.reason

    for status, expected in (
        (301, "webhook_redirect_not_allowed"),
        (302, "webhook_redirect_not_allowed"),
        (307, "webhook_redirect_not_allowed"),
        (400, "webhook_bad_request"),
        (401, "webhook_auth_failed"),
        (403, "webhook_auth_failed"),
        (404, "webhook_not_found"),
        (409, "webhook_conflict"),
        (413, "webhook_payload_too_large"),
        (422, "webhook_rejected"),
        (429, "webhook_rate_limited"),
        (418, "webhook_request_rejected"),
    ):
        assert run(lambda url, **kw: _response(status)) == ("TransportRejected", expected), status
    assert run(lambda url, **kw: _response(408)) == ("TransportUncertain", "webhook_timeout")
    assert run(lambda url, **kw: _response(500)) == ("TransportUncertain", "webhook_upstream_error")
    assert run(lambda url, **kw: _response(503)) == ("TransportUncertain", "webhook_upstream_error")
    assert run(lambda url, **kw: _response(200, b"x" * 16385)) == (
        "TransportUncertain",
        "webhook_response_too_large",
    )
    # 204/201 with no delivery header still succeeds with a generated id.
    transport = WebhookHttpsTransport(
        _webhook_config(),
        {"signingSecret": WEBHOOK_SECRET},
        http_post=lambda url, **kw: _response(204),
        resolve_host=lambda host, port: ["93.184.216.34"],
        clock=lambda: 1_700_000_000,
    )
    delivery = transport.send("webhook", _webhook_envelope(), idempotency_key="idem-1")
    assert delivery["status"] == "sent" and delivery["transportId"].startswith("webhook:")
    assert run(lambda url, **kw: {"status": 200}) == (
        "TransportUncertain",
        "webhook_malformed_response",
    )
    assert run(lambda url, **kw: HttpResponse(status=99, headers={}, body=b"")) == (
        "TransportUncertain",
        "webhook_malformed_response",
    )
    assert run(lambda url, **kw: HttpResponse(status=200, headers={}, body="text")) == (
        "TransportUncertain",
        "webhook_malformed_response",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(TimeoutError("timeout"))) == (
        "TransportUncertain",
        "webhook_timeout",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(OSError("reset"))) == (
        "TransportUncertain",
        "webhook_connection_lost",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(RuntimeError("boom"))) == (
        "TransportUncertain",
        "webhook_transport_error",
    )
    conflicting = WebhookHttpsTransport(
        _webhook_config(),
        {"signingSecret": WEBHOOK_SECRET},
        http_post=lambda url, **kw: _response(200),
        resolve_host=lambda host, port: ["93.184.216.34"],
        clock=lambda: 1_700_000_000,
    )
    with pytest.raises(TransportRejected) as caught:
        conflicting.send("webhook", _webhook_envelope(), idempotency_key="bad\nkey")
    assert caught.value.reason == "webhook_invalid_idempotency_key"
    with pytest.raises(TransportRejected) as caught:
        conflicting.send("slack", _webhook_envelope(), idempotency_key="idem-1")
    assert caught.value.reason == "webhook_kind_mismatch"
    assert run(
        lambda url, **kw: (_ for _ in ()).throw(TransportRejected("webhook_blocked_target"))
    ) == (
        "TransportRejected",
        "webhook_blocked_target",
    )
    assert run(lambda url, **kw: (_ for _ in ()).throw(TransportUncertain("webhook_timeout"))) == (
        "TransportUncertain",
        "webhook_timeout",
    )


def test_webhook_body_size_bound_checked_before_resolution_or_post():
    calls: list = []
    transport = WebhookHttpsTransport(
        _webhook_config(),
        {"signingSecret": WEBHOOK_SECRET},
        http_post=lambda url, **kwargs: calls.append((url, kwargs)) or _response(200, b"ok"),
        resolve_host=lambda host, port: ["93.184.216.34"],
        clock=lambda: 1_700_000_000,
        max_body_bytes=512,
    )
    big = adapters.adapter_for("webhook").format_outbound(
        OutboundMessage(
            channel_id="ch-1",
            channel_kind="webhook",
            recipient="sink-1",
            body="x" * 600,
            idempotency_key="idem-1",
        )
    )
    with pytest.raises(TransportRejected) as caught:
        transport.send("webhook", big, idempotency_key="idem-1")
    assert caught.value.reason == "webhook_message_too_large" and calls == []
    with pytest.raises(ValueError):
        WebhookHttpsTransport(
            _webhook_config(transportTimeoutSeconds=61),
            {"signingSecret": WEBHOOK_SECRET},
        )


# ─── Default HTTPS helper validation and transport_for gating ───────────────


def test_default_https_post_validates_before_any_socket_use():
    with pytest.raises(TransportRejected) as caught:
        adapters._default_https_post(
            "http://hooks.example.test/x", headers={}, body=b"", timeout=5, max_response_bytes=100
        )
    assert caught.value.reason == "https_required"
    with pytest.raises(TransportRejected) as caught:
        adapters._default_https_post(
            "https://user:pass@hooks.example.test/x",
            headers={},
            body=b"",
            timeout=5,
            max_response_bytes=100,
        )
    assert caught.value.reason == "credentials_not_allowed"
    with pytest.raises(TransportRejected) as caught:
        adapters._default_https_post(
            "https://hooks.example.test/x", headers={}, body=b"", timeout=0, max_response_bytes=100
        )
    assert caught.value.reason == "invalid_timeout"
    with pytest.raises(TransportRejected) as caught:
        adapters._default_https_post(
            "https://hooks.example.test/x", headers={}, body=b"", timeout=5, max_response_bytes=0
        )
    assert caught.value.reason == "invalid_response_bound"
    context = adapters.strict_ssl_context()
    assert context.check_hostname is True and context.verify_mode == ssl.CERT_REQUIRED
    connection = adapters._PinnedHTTPSConnection(
        "hooks.example.test",
        connect_ip="93.184.216.34",
        port=443,
        timeout=5,
        context=context,
    )
    assert connection.host == "hooks.example.test" and connection._connect_ip == "93.184.216.34"


def test_transport_for_defaults_to_local_and_fails_closed_for_production(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINA_VAULT_DIR", str(tmp_path / "vault"))
    local = adapters.transport_for({"kind": "slack", "config": {}})
    assert isinstance(local, adapters.LocalSpoolTransport)
    with pytest.raises(ChannelUnavailable) as caught:
        adapters.transport_for({"kind": "slack", "config": {"transport": "smtp"}})
    assert caught.value.reason == "unsupported_transport"
    with pytest.raises(ChannelUnavailable) as caught:
        adapters.transport_for(
            {"kind": "slack", "config": {"transport": "slack_api", "transportTimeoutSeconds": 15}}
        )
    assert caught.value.reason == "transport_credentials_missing"
    # A production channel pointing at a missing vault key fails closed.
    with pytest.raises(ChannelUnavailable) as caught:
        adapters.transport_for(
            {
                "kind": "slack",
                "config": {
                    "transport": "slack_api",
                    "transportTimeoutSeconds": 15,
                    "transportRef": "a" * 32,
                },
            }
        )
    assert caught.value.reason.startswith("vault_unavailable:")
    # A vault item bound to another transport fails closed.
    from machina.resident import vault as vault_module

    handle = vault_module.Vault()
    handle.init()
    item = handle.put(
        "token",
        "channel-transport:telegram:x",
        {
            "transport": "telegram_api",
            "kind": "telegram",
            "credentials": {"botToken": TELEGRAM_TOKEN},
        },
    )
    with pytest.raises(ChannelUnavailable) as caught:
        adapters.transport_for(
            {
                "kind": "slack",
                "config": {
                    "transport": "slack_api",
                    "transportTimeoutSeconds": 15,
                    "transportRef": item["record"]["id"],
                },
            }
        )
    assert caught.value.reason == "transport_credentials_mismatch"
    # Correct vault item builds each production transport (no network call happens at construction).
    slack_item = handle.put(
        "token",
        "channel-transport:slack:x",
        {"transport": "slack_api", "kind": "slack", "credentials": {"botToken": SLACK_TOKEN}},
    )
    built = adapters.transport_for(
        {
            "kind": "slack",
            "max_message_bytes": 4096,
            "config": {
                "transport": "slack_api",
                "transportTimeoutSeconds": 9,
                "transportRef": slack_item["record"]["id"],
            },
        }
    )
    assert isinstance(built, SlackApiTransport) and SLACK_TOKEN not in repr(built)
    telegram_item = handle.put(
        "token",
        "channel-transport:telegram:x",
        {
            "transport": "telegram_api",
            "kind": "telegram",
            "credentials": {"botToken": TELEGRAM_TOKEN},
        },
    )
    built_telegram = adapters.transport_for(
        {
            "kind": "telegram",
            "config": {
                "transport": "telegram_api",
                "transportTimeoutSeconds": 9,
                "transportRef": telegram_item["record"]["id"],
            },
        }
    )
    assert isinstance(built_telegram, TelegramApiTransport)
    smtp_item = handle.put(
        "token",
        "channel-transport:email:x",
        {
            "transport": "smtp",
            "kind": "email",
            "credentials": {"username": "maki@example.test", "password": SMTP_PASSWORD},
        },
    )
    built_smtp = adapters.transport_for(
        {
            "kind": "email",
            "max_message_bytes": 4096,
            "config": {
                "transport": "smtp",
                "smtpHost": "smtp.example.test",
                "smtpPort": 587,
                "smtpTls": "starttls",
                "transportTimeoutSeconds": 9,
                "transportRef": smtp_item["record"]["id"],
            },
        }
    )
    assert isinstance(built_smtp, SmtpTransport) and SMTP_PASSWORD not in repr(built_smtp)
    hook_item = handle.put(
        "token",
        "channel-transport:webhook:x",
        {"transport": "https", "kind": "webhook", "credentials": {"signingSecret": WEBHOOK_SECRET}},
    )
    built_hook = adapters.transport_for(
        {
            "kind": "webhook",
            "max_message_bytes": 4096,
            "config": {
                "transport": "https",
                "url": "https://hooks.example.test/events",
                "transportTimeoutSeconds": 9,
                "transportRef": hook_item["record"]["id"],
            },
        }
    )
    assert isinstance(built_hook, WebhookHttpsTransport)


# ─── CLI `channels transport` surface ───────────────────────────────────────


def test_cli_channels_transport_reads_secrets_from_stdin_and_never_prints_them(monkeypatch):
    from machina.cli import resident as resident_cli
    from machina.cli.lazy import lazy_app
    from machina.resident.channels import service as channel_service

    calls: list[tuple] = []

    async def fake_configure(channel, transport, *, options=None, credentials=None):
        calls.append((channel, transport, options, credentials))
        return {
            "channel": {"id": "ch-1", "transport": transport, "transportConfigured": True},
            "transport": transport,
            "transportConfigured": True,
            "credentialsUpdated": True,
        }

    async def passthrough(coro_factory):
        return await coro_factory()

    monkeypatch.setattr(resident_cli, "_with_db", passthrough)
    monkeypatch.setattr(channel_service, "configure_transport", fake_configure)
    runner = CliRunner()
    result = runner.invoke(
        lazy_app,
        [
            "resident",
            "channels",
            "transport",
            "alerts",
            "--transport",
            "slack_api",
            "--credentials-stdin",
        ],
        input=json.dumps({"botToken": SLACK_TOKEN}),
    )
    assert result.exit_code == 0, result.output
    assert calls and calls[0][0] == "alerts" and calls[0][1] == "slack_api"
    assert calls[0][3] == {"botToken": SLACK_TOKEN}
    assert SLACK_TOKEN not in result.output
    assert '"transportConfigured": true' in result.output
    # Bad JSON options and non-production stdin credentials fail before service calls.
    bad_options = runner.invoke(
        lazy_app,
        [
            "resident",
            "channels",
            "transport",
            "alerts",
            "--transport",
            "slack_api",
            "--options",
            "{",
        ],
    )
    assert bad_options.exit_code == 1 and len(calls) == 1
    bad_stdin = runner.invoke(
        lazy_app,
        [
            "resident",
            "channels",
            "transport",
            "alerts",
            "--transport",
            "slack_api",
            "--credentials-stdin",
        ],
        input="not json",
    )
    assert bad_stdin.exit_code == 1 and len(calls) == 1
    local_stdin = runner.invoke(
        lazy_app,
        [
            "resident",
            "channels",
            "transport",
            "alerts",
            "--transport",
            "local",
            "--credentials-stdin",
        ],
        input="{}",
    )
    assert local_stdin.exit_code == 1 and len(calls) == 1
    # Options parsing for SMTP passes non-secret options through.
    smtp_result = runner.invoke(
        lazy_app,
        [
            "resident",
            "channels",
            "transport",
            "alerts",
            "--transport",
            "smtp",
            "--options",
            json.dumps({"smtpHost": "smtp.example.test", "smtpPort": 587, "smtpTls": "starttls"}),
            "--credentials-stdin",
        ],
        input=json.dumps({"username": "maki@example.test", "password": SMTP_PASSWORD}),
    )
    assert smtp_result.exit_code == 0, smtp_result.output
    assert calls[-1][1] == "smtp" and calls[-1][2]["smtpHost"] == "smtp.example.test"
    assert SMTP_PASSWORD not in smtp_result.output
    # Non-interactive prompt path still works when stdin carries the hidden prompt value.
    prompted = runner.invoke(
        lazy_app,
        ["resident", "channels", "transport", "alerts", "--transport", "slack_api"],
        input=SLACK_TOKEN + "\n",
    )
    assert prompted.exit_code == 0, prompted.output
    assert calls[-1][3] == {"botToken": SLACK_TOKEN}
    assert SLACK_TOKEN not in prompted.output
