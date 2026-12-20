"""Pure policy tests for Maki's verifiable boundaries (no database, no network)."""

from __future__ import annotations

import base64
import json
import os
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from machina.resident import budgets, push, receipts, vault, voice
from machina.resident.channels import adapters, policy

# ─── Budget envelope kernel ─────────────────────────────────────────────────


def _limits(**overrides):
    base = dict(
        daily_tokens=100,
        daily_cost_micros=50,
        daily_actions=3,
        daily_storage_bytes=20,
        cooldown_seconds=0,
    )
    base.update(overrides)
    return budgets.BudgetLimits(**base)


def test_budget_fits_all_dimensions_and_denial_reason_order():
    limits = _limits()
    usage = budgets.BudgetUsage(tokens=10, cost_micros=10, actions=1, storage_bytes=5)
    req = budgets.BudgetRequest(tokens=5, cost_micros=5, actions=1, storage_bytes=5)
    assert budgets.within_limits(limits, usage, req)
    assert budgets.denial_reason(limits, usage, req) == "ok"
    assert budgets.denial_reason(limits, usage, req, paused=True) == "resident_paused"
    assert budgets.denial_reason(limits, usage, req, enabled=False) == "budget_disabled"
    assert budgets.denial_reason(limits, usage, req, vault_ready=False) == "vault_unavailable"
    keyed = budgets.BudgetRequest(
        tokens=5, cost_micros=5, actions=1, storage_bytes=5, action_key="k"
    )
    assert budgets.denial_reason(limits, usage, keyed, cooldown_active=True) == "cooldown_active"
    assert (
        budgets.denial_reason(
            limits, usage, budgets.BudgetRequest(tokens=91, cost_micros=0, actions=1)
        )
        == "token_budget_exhausted"
    )
    assert (
        budgets.denial_reason(
            limits, usage, budgets.BudgetRequest(tokens=0, cost_micros=41, actions=1)
        )
        == "cost_budget_exhausted"
    )
    assert (
        budgets.denial_reason(limits, usage, budgets.BudgetRequest(actions=3, action_key="k"))
        == "action_budget_exhausted"
    )
    assert (
        budgets.denial_reason(limits, usage, budgets.BudgetRequest(actions=1, storage_bytes=16))
        == "storage_budget_exhausted"
    )
    # A cooldown applies only to charged actions that carry a key.
    assert (
        budgets.denial_reason(
            limits,
            usage,
            budgets.BudgetRequest(actions=0, action_key="k"),
            cooldown_active=True,
        )
        == "ok"
    )
    assert (
        budgets.denial_reason(
            limits,
            usage,
            budgets.BudgetRequest(actions=1, action_key=""),
            cooldown_active=True,
        )
        == "ok"
    )


def test_budget_exact_boundary_is_allowed_and_one_unit_over_is_denied():
    limits = _limits(daily_tokens=10, daily_cost_micros=10, daily_actions=1, daily_storage_bytes=10)
    usage = budgets.BudgetUsage(0, 0, 0, 0)
    exact = budgets.BudgetRequest(tokens=10, cost_micros=10, actions=1, storage_bytes=10)
    assert budgets.within_limits(limits, usage, exact)
    for change in (
        {"tokens": 11},
        {"cost_micros": 11},
        {"actions": 2},
        {"storage_bytes": 11},
    ):
        request = budgets.BudgetRequest(**{**exact.__dict__, **change})
        assert not budgets.within_limits(limits, usage, request)


def test_budget_charge_and_remaining_are_monotonic():
    limits = _limits()
    usage = budgets.BudgetUsage(0, 0, 0, 0)
    req = budgets.BudgetRequest(tokens=30, cost_micros=10, actions=1, storage_bytes=5)
    after = budgets.apply_charge(usage, req)
    assert after.tokens == 30 and after.actions == 1
    assert budgets.remaining(limits, after) == {
        "tokens": 70,
        "costMicros": 40,
        "actions": 2,
        "storageBytes": 15,
    }
    again = budgets.apply_charge(after, req)
    assert again.tokens == 60 and again.actions == 2
    assert budgets.evaluate(
        {
            "daily_tokens": 100,
            "daily_cost_micros": 50,
            "daily_actions": 3,
            "daily_storage_bytes": 20,
        },
        {"tokens": 80, "cost_micros": 0, "actions": 0, "storage_bytes": 0},
        {"tokens": 30, "cost_micros": 0, "actions": 1, "storage_bytes": 0},
    ) == {
        "allowed": False,
        "reason": "token_budget_exhausted",
        "after": {"tokens": 110, "costMicros": 0, "actions": 1, "storageBytes": 0},
        "remaining": {"tokens": 20, "costMicros": 50, "actions": 3, "storageBytes": 20},
    }


def test_limit_validation_and_midnight():
    assert budgets.validate_limit_update(daily_tokens=0, enabled=False) == {
        "daily_tokens": 0,
        "enabled": False,
    }
    for bad in (
        {"daily_tokens": -1},
        {"daily_tokens": budgets.MAX_DAILY_TOKENS + 1},
        {"daily_actions": True},
        {"cooldown_seconds": 86_401},
        {"enabled": 1},
    ):
        with pytest.raises(ValueError):
            budgets.validate_limit_update(**bad)
    moment = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)
    assert budgets.next_utc_midnight(moment) == datetime(2026, 12, 21, 0, 0, tzinfo=UTC)


# ─── Channel policy ─────────────────────────────────────────────────────────


def test_channel_scopes_are_capability_separated():
    assert policy.normalize_scopes("read, prompt,read") == ["read", "prompt"]
    for bad in ("", "root", "read,admin", ["read", 5.5], None):
        with pytest.raises(ValueError):
            policy.normalize_scopes(bad)
    assert policy.channel_action_allowed(["read"], "status") == (True, "ok")
    assert policy.channel_action_allowed(["read"], "prompt") == (False, "scope_prompt_required")
    assert policy.channel_action_allowed(["read"], "approve") == (False, "scope_approve_required")
    assert policy.channel_action_allowed(["prompt"], "prompt") == (True, "ok")
    assert policy.channel_action_allowed(["prompt"], "approve") == (False, "scope_approve_required")
    assert policy.channel_action_allowed(["prompt"], "status") == (False, "scope_read_required")
    assert policy.channel_action_allowed(["approve"], "approve") == (True, "ok")
    assert policy.channel_action_allowed(["approve"], "prompt") == (False, "scope_prompt_required")
    assert policy.channel_action_allowed(["approve"], "deny") == (True, "ok")
    assert policy.channel_action_allowed(["read", "prompt", "approve"], "approvals") == (True, "ok")
    assert policy.read_only(["read"]) and not policy.read_only(["read", "prompt"])
    assert policy.read_only("bogus")


@pytest.mark.parametrize("action", sorted(policy.OPERATOR_ONLY_ACTIONS))
def test_no_channel_scope_combination_authorizes_operator_actions(action):
    for scopes in (
        ["read"],
        ["prompt"],
        ["approve"],
        ["read", "prompt"],
        ["read", "approve"],
        ["prompt", "approve"],
        ["read", "prompt", "approve"],
        "bogus",
    ):
        allowed, reason = policy.channel_action_allowed(scopes, action)
        assert not allowed, action
        assert reason == "operator_only_action"
    assert policy.channel_action_allowed(["read", "prompt", "approve"], "nonsense") == (
        False,
        "unknown_action",
    )


def test_channel_command_parser_separates_prompt_and_privileged_commands():
    assert policy.parse_command("hello Maki") == {"action": "prompt", "text": "hello Maki"}
    assert policy.parse_command("/prompt do the thing") == {
        "action": "prompt",
        "text": "do the thing",
    }
    assert policy.parse_command("") == {"action": "prompt", "text": "", "error": "empty_message"}
    assert policy.parse_command("/status") == {"action": "status"}
    assert policy.parse_command("/help") == {"action": "help"}
    assert policy.parse_command("/receipts") == {"action": "receipts", "limit": 5}
    assert policy.parse_command("/receipts 12") == {"action": "receipts", "limit": 12}
    assert policy.parse_command("/receipts 99") == {
        "action": "receipts",
        "error": "invalid_limit",
    }
    assert policy.parse_command("/approvals") == {"action": "approvals"}
    assert policy.parse_command("/approve req-1 digest_abc") == {
        "action": "approve",
        "requestId": "req-1",
        "digest": "digest_abc",
    }
    assert policy.parse_command("/deny req-1") == {
        "action": "deny",
        "requestId": "req-1",
        "digest": "",
    }
    assert policy.parse_command("/approve ../etc") == {
        "action": "approve",
        "error": "invalid_request_id",
    }
    assert policy.parse_command("/approve req-1 bad digest") == {
        "action": "approve",
        "error": "unexpected_arguments",
    }
    assert policy.parse_command("/approve req-1 bad!digest") == {
        "action": "approve",
        "error": "invalid_digest",
    }
    for text in (
        "/grant *",
        "/budget 999",
        "/kill",
        "/vault export",
        "/channels create",
        "/pair x",
    ):
        parsed = policy.parse_command(text)
        assert parsed["action"] == "operator_only", text


def test_pairing_codes_are_single_use_bound_expiring_and_revocable():
    code = policy.generate_pairing_code()
    assert policy.pairing_code_valid(code)
    assert policy.normalize_pairing_code(f" {code.lower()} ") == code
    for bad in ("not-a-code", "MPAIR-AAAA-AAAA", "MPAIR-0000-0000-0000", None):
        assert not policy.pairing_code_valid(bad)
    hashed = policy.hash_pairing_code(code)
    assert len(hashed) == 64 and code not in hashed
    pairing = {
        "revoked": False,
        "expires_at": 110.0,
        "uses": 0,
        "max_uses": 1,
        "used": False,
        "sender": "a@example.test",
    }
    assert (
        policy.pairing_redeem_denial(
            pairing, channel_active=True, sender="a@example.test", now=100.0
        )
        == "ok"
    )
    assert (
        policy.pairing_redeem_denial(
            pairing, channel_active=False, sender="a@example.test", now=100.0
        )
        == "channel_inactive"
    )
    assert (
        policy.pairing_redeem_denial(
            {**pairing, "revoked": True}, channel_active=True, sender="a@example.test", now=100.0
        )
        == "code_revoked"
    )
    assert (
        policy.pairing_redeem_denial(
            pairing, channel_active=True, sender="a@example.test", now=110.0
        )
        == "code_expired"
    )
    assert (
        policy.pairing_redeem_denial(
            {**pairing, "used": True}, channel_active=True, sender="a@example.test", now=100.0
        )
        == "code_already_used"
    )
    assert (
        policy.pairing_redeem_denial(
            {**pairing, "uses": 1}, channel_active=True, sender="a@example.test", now=100.0
        )
        == "code_already_used"
    )
    assert (
        policy.pairing_redeem_denial(
            pairing, channel_active=True, sender="b@example.test", now=100.0
        )
        == "sender_mismatch"
    )
    assert (
        policy.pairing_redeem_denial(None, channel_active=True, sender="a@example.test", now=100.0)
        == "unknown_code"
    )
    assert policy.sender_active({"status": "active", "revoked_at": None})
    assert not policy.sender_active({"status": "revoked", "revoked_at": None})
    assert policy.sender_allowlisted(
        "a@example.test",
        sender_row={"status": "active", "revoked_at": None},
        allowed=["a@example.test"],
    )
    assert not policy.sender_allowlisted(
        "b@example.test",
        sender_row={"status": "active", "revoked_at": None},
        allowed=["a@example.test"],
    )
    assert not policy.sender_allowlisted("a@example.test", sender_row=None, allowed=[])


def test_channel_size_rate_human_approval_and_config_validation():
    assert policy.message_size_ok(
        body_bytes=10,
        text_bytes=10,
        max_message_bytes=10,
        attachment_bytes=0,
        max_attachment_bytes=0,
    ) == (True, "ok")
    assert policy.message_size_ok(body_bytes=11, text_bytes=10, max_message_bytes=10) == (
        False,
        "message_too_large",
    )
    assert policy.message_size_ok(
        body_bytes=10,
        text_bytes=10,
        max_message_bytes=10,
        attachment_bytes=1,
        max_attachment_bytes=0,
    ) == (False, "attachment_too_large")
    assert policy.rate_limit_ok(2, 2) and not policy.rate_limit_ok(3, 2)
    assert policy.human_approval_principal_ok("tui")
    assert policy.human_approval_principal_ok("channel:abc:deadbeef", channel_id="abc")
    assert not policy.human_approval_principal_ok("channel:abc:deadbeef", channel_id="other")
    for principal in (
        "",
        "agent",
        "agent:harness",
        "resident",
        "resident:g1",
        "policy:full-grant",
        "model",
        "auto",
        "system",
    ):
        assert not policy.human_approval_principal_ok(principal), principal
    assert policy.outbound_send_authorized(
        approval_status="approved",
        approval_digest_matches=True,
        principal="tui",
        channel_id="c",
    ) == (True, "ok")
    assert not policy.outbound_send_authorized(
        approval_status="pending", approval_digest_matches=True, principal="tui"
    )[0]
    assert not policy.outbound_send_authorized(
        approval_status="denied", approval_digest_matches=True, principal="tui"
    )[0]
    assert not policy.outbound_send_authorized(
        approval_status="approved", approval_digest_matches=False, principal="tui"
    )[0]
    assert not policy.outbound_send_authorized(
        approval_status="approved", approval_digest_matches=True, principal="agent:harness"
    )[0]
    assert policy.validate_channel_config(
        "email", {"address": "Maki@Example.test", "allowedSenders": ["Owner@Example.test"]}
    ) == {
        "address": "maki@example.test",
        "mailbox": "INBOX",
        "allowedSenders": ["owner@example.test"],
    }
    for kind, config in (
        ("email", {"address": "bad"}),
        ("email", {"address": "a@b.co", "token": "x"}),
        ("slack", {"signingSecret": "x"}),
        ("telegram", {"botToken": "x"}),
        ("webhook", {"secret": "x"}),
        ("webhook", {"secretRef": "item"}),
        ("nope", {}),
        ("webhook", {"allowedSenders": ["bad sender!"]}),
    ):
        with pytest.raises(ValueError):
            policy.validate_channel_config(kind, config)
    assert policy.public_channel_config({"address": "a@b.co", "secretRef": "x", "apiKey": "y"}) == {
        "address": "a@b.co"
    }
    assert policy.recipient_ok("email", "a@b.co") and not policy.recipient_ok("email", "nope")
    assert policy.recipient_ok("telegram", "-100123") and policy.recipient_ok(
        "telegram", "@maki_bot"
    )
    assert policy.recipient_ok("slack", "C123") and policy.recipient_ok(
        "webhook", "https://local.invalid/hook"
    )
    assert policy.sender_ok("owner@example.test", "email") and not policy.sender_ok(
        "bad sender", "webhook"
    )
    assert policy.validate_channel_limits()["maxMessageBytes"] == 4096
    with pytest.raises(ValueError):
        policy.validate_channel_limits(rate_limit_per_minute=0)


# ─── Channel adapters, local transport, signatures ──────────────────────────


def test_adapters_normalize_all_four_channel_kinds():
    email = adapters.adapter_for("email").parse_inbound(
        "ch",
        {
            "from": "Owner@Example.test",
            "to": "maki@example.test",
            "subject": "Hi",
            "text": "/status",
            "messageId": "m-1",
        },
    )
    assert email.sender == "owner@example.test" and email.external_id == "email:m-1"
    slack = adapters.adapter_for("slack").parse_inbound(
        "ch",
        {
            "type": "event_callback",
            "event_id": "Ev1",
            "event": {"user": "U123", "text": "hello", "channel": "C1", "ts": "123.45"},
        },
    )
    assert slack.sender == "U123" and slack.external_id == "slack:Ev1" and slack.recipient == "C1"
    challenge = adapters.adapter_for("slack").parse_inbound(
        "ch", {"type": "url_verification", "challenge": "abc"}
    )
    assert challenge.challenge == "abc"
    telegram = adapters.adapter_for("telegram").parse_inbound(
        "ch",
        {
            "update_id": 7,
            "message": {
                "message_id": 9,
                "from": {"id": 42, "username": "owner"},
                "chat": {"id": 100},
                "text": "hi",
            },
        },
    )
    assert telegram.sender == "42" and telegram.external_id == "telegram:7:9"
    webhook = adapters.adapter_for("webhook").parse_inbound(
        "ch", {"sender": "chat-1", "text": "hi", "externalId": "w-9", "recipient": "thread"}
    )
    assert webhook.external_id == "webhook:w-9" and webhook.recipient == "thread"
    with pytest.raises(ValueError):
        adapters.adapter_for("webhook").parse_inbound("ch", {"sender": "bad sender", "text": "hi"})
    with pytest.raises(ValueError):
        adapters.adapter_for("telegram").parse_inbound("ch", {"message": {"text": "hi"}})


def test_adapter_outbound_shapes_and_hmac_verification():
    message = adapters.OutboundMessage(
        channel_id="ch",
        channel_kind="slack",
        recipient="C1",
        body="hello",
        subject="thread-1",
        idempotency_key="idem-1",
    )
    for kind in ("email", "slack", "telegram", "webhook"):
        envelope = adapters.adapter_for(kind).format_outbound(
            adapters.OutboundMessage(
                channel_id="ch",
                channel_kind=kind,
                recipient="dest@example.test" if kind == "email" else "C1",
                body=message.body,
                sender="maki@example.test" if kind == "email" else "",
                idempotency_key="idem-1",
            )
        )
        assert envelope["channel"] == kind
        assert "hello" in json.dumps(envelope)
    secret = "s3cret-channel-key-for-tests"
    body = b'{"sender":"a","text":"/status"}'
    signature = policy.sign_payload(secret, body)
    assert signature.startswith("sha256=") and len(signature) == 71
    assert policy.verify_signature(secret, body, signature)
    assert policy.verify_signature(secret, body, signature[7:].upper())
    assert not policy.verify_signature(secret, body + b" ", signature)
    assert not policy.verify_signature("other", body, signature)
    assert not policy.verify_signature(secret, body, "sha256=zz")
    assert not policy.verify_signature("", body, signature)


def test_local_spool_transport_and_recording_transport(tmp_path):
    spool = adapters.LocalSpoolTransport(tmp_path / "spool")
    result = spool.send("email", {"channel": "email", "text": "hi"}, idempotency_key="k1")
    assert result["status"] == "sent" and result["transportId"].startswith("local-email-")
    files = list((tmp_path / "spool" / "email").glob("*.json"))
    assert len(files) == 1
    if os.name != "nt":
        assert (files[0].stat().st_mode & 0o777) == 0o600
        assert ((tmp_path / "spool").stat().st_mode & 0o777) == 0o700
    payload = json.loads(files[0].read_text())
    assert payload["idempotencyKey"] == "k1" and payload["envelope"]["text"] == "hi"
    recording = adapters.RecordingTransport()
    recorded = recording.send("slack", {"a": 1}, idempotency_key="k2")
    assert recorded["status"] == "sent" and len(recording.sent) == 1
    failing = adapters.RecordingTransport(fail_with=adapters.TransportRejected("refused"))
    with pytest.raises(adapters.TransportRejected):
        failing.send("slack", {}, idempotency_key="k3")


# ─── Receipt integrity, redaction, provenance ───────────────────────────────


def _signed_document(seq=1, prev=receipts.GENESIS_HASH, limits=None, text="hello"):
    private = Ed25519PrivateKey.generate()
    public_raw = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    public_text = base64.urlsafe_b64encode(public_raw).decode()
    payload = {
        "receiptVersion": receipts.RECEIPT_FORMAT,
        "receiptId": "r-1",
        "profile": "default",
        "createdAt": "2026-12-20T00:00:00+00:00",
        "kind": "action",
        "action": "test.action",
        "subject": "x",
        "sessionId": None,
        "grantId": None,
        "approval": {"id": "", "digest": "", "claimed": False},
        "budget": {},
        "actionDetail": {"note": text},
        "artifact": {"sha256": "", "size": 0},
        "outcome": "ok",
        "limitsDisclosed": limits if limits is not None else receipts.receipt_limits(),
        "redaction": {"mode": "redacted", "fieldsRedacted": 0},
        "provenance": {
            "label": "signed-local",
            "level": "runtime_bound",
            "producer": "machina-resident",
            "surface": "test",
            "signerKeyId": "key-1",
            "signerPublicKey": public_text,
        },
        "payload": {},
    }
    payload_hash = receipts.compute_payload_hash(payload)
    chain_hash = receipts.compute_chain_hash(prev, payload_hash)
    signature = base64.urlsafe_b64encode(private.sign(chain_hash.encode())).decode()
    return {
        "format": receipts.RECEIPT_FORMAT,
        "seq": seq,
        "prevHash": prev,
        "payloadHash": payload_hash,
        "chainHash": chain_hash,
        "signature": signature,
        "signatureStatus": "signed-local",
        "signerKeyId": "key-1",
        "payload": payload,
    }


def test_receipt_redaction_replaces_secrets_emails_and_sensitive_keys():
    raw = {
        "note": "key \x73k-abcdefghijklmnopqrstuvwx password=hunter2 email bob@example.com",
        "token": "\x78oxb-1234567890-abcdefghijklmnop",
        "nested": {
            "secret": "topsecret",
            "authorization": "Bearer abc",
            "items": [1, 2, {"api_key": "super-key-value"}],
        },
        "long": "y" * 5000,
        "count": 3,
        "bool": True,
        "prompt_digest": "abc123",
    }
    redacted, meta = receipts.redact_receipt_payload(raw)
    serialized = json.dumps(redacted)
    for leak in (
        "sk-abcdef",
        "hunter2",
        "bob@example.com",
        "xoxb-",
        "topsecret",
        "Bearer abc",
        "super-key-value",
    ):
        assert leak not in serialized, leak
    assert redacted["token"] == "[REDACTED]"
    assert redacted["nested"]["secret"] == "[REDACTED]"
    assert redacted["nested"]["items"][0] == 1
    assert redacted["count"] == 3 and redacted["bool"] is True
    assert redacted["prompt_digest"] == "abc123"
    assert redacted["nested"]["items"][2]["api_key"] == "[REDACTED]"
    assert "chars omitted" in redacted["long"]
    assert meta["mode"] == "redacted" and meta["fieldsRedacted"] > 0
    again, _ = receipts.redact_receipt_payload(redacted)
    assert again == redacted
    limits = receipts.receipt_limits(["custom limit", "custom limit", ""])
    assert limits[0] == receipts.BASE_LIMITS_DISCLOSED[0]
    assert limits.count("custom limit") == 1 and "" not in limits


def test_receipt_document_and_bundle_verification_detects_tampering():
    doc = _signed_document()
    valid = receipts.verify_receipt_document(doc)
    assert valid["valid"] and valid["label"] == "signed-local"
    assert receipts.verify_receipt_document(doc, expect_prev=receipts.GENESIS_HASH, expected_seq=1)[
        "valid"
    ]
    # Tampering the payload breaks its hash.
    tampered = json.loads(json.dumps(doc))
    tampered["payload"]["outcome"] = "forged"
    assert not receipts.verify_receipt_document(tampered)["valid"]
    # Recomputing the payload hash without the signing key breaks the signature.
    tampered = json.loads(json.dumps(doc))
    tampered["payload"]["outcome"] = "forged"
    tampered["payloadHash"] = receipts.compute_payload_hash(tampered["payload"])
    tampered["chainHash"] = receipts.compute_chain_hash(
        tampered["prevHash"], tampered["payloadHash"]
    )
    assert "signature verification failed" in receipts.verify_receipt_document(tampered)["errors"]
    # Tampering the signature fails.
    bad_sig = json.loads(json.dumps(doc))
    bad_sig["signature"] = bad_sig["signature"][:-2] + "AA"
    assert not receipts.verify_receipt_document(bad_sig)["valid"]
    # Removing mandatory limits disclosure fails.
    no_limits = _signed_document(limits=["something else"])
    assert not receipts.verify_receipt_document(no_limits)["valid"]
    empty = _signed_document(limits=[])
    assert not receipts.verify_receipt_document(empty)["valid"]
    # Provenance labels must match signatures honestly.
    unsigned_forged = json.loads(json.dumps(doc))
    unsigned_forged["signature"] = ""
    assert not receipts.verify_receipt_document(unsigned_forged)["valid"]
    assert receipts.validate_provenance({"label": "unsigned-local", "level": "runtime_bound"}, "")[
        0
    ]
    assert not receipts.validate_provenance(
        {"label": "signed-local", "level": "runtime_bound"}, ""
    )[0]
    assert not receipts.validate_provenance(
        {"label": "unsigned-local", "level": "runtime_bound"}, "x" * 40
    )[0]
    # Chain linkage and bundle head checks.
    second = _signed_document(seq=2, prev=doc["chainHash"])
    bundle = {
        "format": receipts.BUNDLE_FORMAT,
        "chainStart": {"seq": 1, "prevHash": receipts.GENESIS_HASH},
        "head": {"seq": 2, "chainHash": second["chainHash"]},
        "receipts": [doc, second],
    }
    result = receipts.verify_bundle(bundle)
    assert result["valid"] and result["checked"] == 2 and result["signed"] == 2
    broken = {**bundle, "receipts": [doc, _signed_document(seq=2, prev="0" * 63 + "1")]}
    assert not receipts.verify_bundle(broken)["valid"]
    gap = {**bundle, "receipts": [doc, _signed_document(seq=3, prev=doc["chainHash"])]}
    assert not receipts.verify_bundle(gap)["valid"]
    wrong_head = {**bundle, "head": {"seq": 2, "chainHash": "f" * 64}}
    assert not receipts.verify_bundle(wrong_head)["valid"]
    assert not receipts.verify_bundle({"format": "other"})["valid"]
    assert len(receipts.GENESIS_HASH) == 64


# ─── Vault pure policy ──────────────────────────────────────────────────────


def test_vault_pure_state_and_retention_policy():
    assert (
        vault.vault_state_name(
            key_present=True, index_present=True, index_decrypts=True, permissions_ok=True
        )
        == "ready"
    )
    assert (
        vault.vault_state_name(
            key_present=False, index_present=False, index_decrypts=False, permissions_ok=True
        )
        == "uninitialized"
    )
    assert (
        vault.vault_state_name(
            key_present=False, index_present=True, index_decrypts=False, permissions_ok=True
        )
        == "key_missing"
    )
    assert (
        vault.vault_state_name(
            key_present=True, index_present=True, index_decrypts=False, permissions_ok=True
        )
        == "corrupt"
    )
    assert (
        vault.vault_state_name(
            key_present=True, index_present=True, index_decrypts=True, permissions_ok=False
        )
        == "permission_error"
    )
    assert vault.vault_access_allowed("ready")
    for state in (
        "uninitialized",
        "key_missing",
        "corrupt",
        "permission_error",
        "unavailable",
        "locked",
    ):
        assert not vault.vault_access_allowed(state)
    assert vault.retention_keep(None, 100.0)
    assert vault.retention_keep(101.0, 100.0)
    assert not vault.retention_keep(100.0, 100.0)
    assert not vault.retention_keep(99.0, 100.0)
    assert vault.within_storage_limits(
        item_count=1, total_bytes=10, max_items=2, max_bytes=20, added_count=1, added_bytes=10
    )
    assert not vault.within_storage_limits(
        item_count=2, total_bytes=10, max_items=2, max_bytes=20, added_count=1, added_bytes=0
    )
    assert not vault.within_storage_limits(
        item_count=0, total_bytes=20, max_items=10, max_bytes=20, added_count=1, added_bytes=1
    )


# ─── Voice policy ───────────────────────────────────────────────────────────


def test_voice_capabilities_state_machine_and_privacy_indicator():
    caps = voice.capability_matrix(platform="darwin", say_present=True)
    assert caps["preferredStt"] == "apple-speech-on-device"
    assert caps["preferredTts"] == "notch-avspeech"
    assert caps["localOnly"] and caps["cloudProviders"] == []
    fallback = voice.capability_matrix(
        platform="linux", say_present=False, on_device_stt=False, notch_tts=False
    )
    assert fallback["preferredStt"] == "manual-text" and fallback["preferredTts"] == "text-only"
    settings = dict(voice.DEFAULT_VOICE_SETTINGS)
    blocked = voice.voice_state(settings, mic_permission="granted", listening=True, held=False)
    assert blocked["state"] == "blocked" and blocked["reason"] == "push_to_talk_required"
    assert not blocked["micOpen"] and not blocked["indicatorVisible"]
    needs = voice.voice_state(settings, mic_permission="not_determined", listening=True, held=True)
    assert needs["state"] == "permission_required" and needs["reason"] == "mic_not_determined"
    assert needs["permissionPrompt"] == "request_microphone_and_speech"
    assert not needs["micOpen"]
    denied = voice.voice_state(settings, mic_permission="denied", listening=True, held=True)
    assert denied["state"] == "permission_required" and denied["reason"] == "mic_denied"
    listening = voice.voice_state(settings, mic_permission="granted", listening=True, held=True)
    assert listening["state"] == "listening" and listening["micOpen"]
    assert listening["indicatorVisible"] and listening["animateWaveform"]
    assert listening["waveform"] == "full"
    reduced = voice.voice_state(
        {**settings, "reducedMotion": True}, mic_permission="granted", listening=True, held=True
    )
    assert reduced["waveform"] == "reduced" and not reduced["animateWaveform"]
    assert reduced["micOpen"] and reduced["indicatorVisible"]
    no_indicator = voice.voice_state(
        {**settings, "privacyIndicator": False}, mic_permission="granted", listening=True, held=True
    )
    assert no_indicator["micOpen"] and not no_indicator["indicatorVisible"]
    no_stt = voice.voice_state(
        settings, mic_permission="granted", listening=True, held=True, stt_available=False
    )
    assert no_stt["state"] == "text_only_fallback" and no_stt["reason"] == "stt_unavailable"
    speaking = voice.voice_state(settings, speaking=True)
    assert speaking["state"] == "speaking" and speaking["ttsMode"] == "local_tts"
    disabled = voice.voice_state({**settings, "outputEnabled": False}, speaking=True)
    assert disabled["state"] == "idle" and disabled["ttsMode"] == "disabled"
    no_tts = voice.voice_state(settings, speaking=True, tts_available=False)
    assert no_tts["state"] == "text_only_fallback" and no_tts["reason"] == "tts_unavailable"
    thinking = voice.voice_state(settings, thinking=True)
    assert thinking["state"] == "thinking"
    assert voice.normalize_permission("not-determined") == "not_determined"
    assert voice.normalize_permission("bogus") == "unknown"


def test_voice_settings_and_speak_text_validation_and_redaction():
    clean = voice.validate_settings_update(
        {
            "outputEnabled": True,
            "pushToTalk": False,
            "reducedMotion": True,
            "privacyIndicator": False,
            "voiceId": "Samantha",
            "rate": 1.25,
        }
    )
    assert clean == {
        "outputEnabled": True,
        "pushToTalk": False,
        "reducedMotion": True,
        "privacyIndicator": False,
        "voiceId": "Samantha",
        "rate": 1.25,
    }
    for bad in (
        {},
        {"unknown": True},
        {"outputEnabled": 1},
        {"rate": 3.5},
        {"rate": True},
        {"voiceId": "bad\x00id"},
    ):
        with pytest.raises(voice.VoiceError):
            voice.validate_settings_update(bad)
    text, redacted = voice.validate_speak_text("Your key is \x73k-abcdefghijklmnopqrstuvwx")
    assert redacted and "sk-abcdef" not in text
    with pytest.raises(voice.VoiceError):
        voice.validate_speak_text("   ")
    with pytest.raises(voice.VoiceError):
        voice.validate_speak_text("x" * (voice.MAX_SPEAK_CHARS + 1))
    argv = voice.say_argv("hello", rate=0.5, voice_id="Samantha")
    assert argv[:5] == ["/usr/bin/say", "-r", "90", "-v", "Samantha"]
    assert argv[-2:] == ["--", "hello"]
    assert voice.say_argv("hello")[-2:] == ["--", "hello"]


@pytest.mark.asyncio
async def test_voice_synthesize_uses_fake_runner_or_text_fallback(monkeypatch):
    calls = []

    def runner(argv):
        calls.append(argv)
        return {"returncode": 0}

    # macOS synthesis is exercised via a fake runner; make capability detection
    # deterministic on non-macOS hosts (Windows CI has no /usr/bin/say binary).
    def fake_caps(platform=None):
        plat = "darwin" if platform in (None, "darwin") else str(platform).lower()
        is_mac = plat == "darwin"
        return voice.capability_matrix(
            platform=plat,
            say_present=is_mac,
            on_device_stt=is_mac,
            notch_tts=is_mac,
            browser_speech=False,
            sapi_present=False,
        )

    monkeypatch.setattr(voice, "detect_capabilities", fake_caps)
    settings = {**voice.DEFAULT_VOICE_SETTINGS, "outputEnabled": True, "rate": 1.0}
    spoken = await voice.synthesize(
        "hello \x73k-abcdefghijklmnopqrstuvwx", runner=runner, settings=settings, platform="darwin"
    )
    assert spoken["spoken"] and spoken["adapter"] == "macos-say" and not spoken["fallback"]
    assert spoken["redacted"] and len(calls) == 1
    assert "sk-abcdef" not in " ".join(calls[0])
    assert calls[0][0] == "/usr/bin/say" and "--" in calls[0]
    failed = await voice.synthesize(
        "hello", runner=lambda argv: {"returncode": 1}, settings=settings, platform="darwin"
    )
    assert not failed["spoken"] and failed["fallback"] and failed["adapter"] == "text-only"
    raising = await voice.synthesize(
        "hello",
        runner=lambda argv: (_ for _ in ()).throw(RuntimeError("no audio")),
        settings=settings,
        platform="darwin",
    )
    assert not raising["spoken"] and raising["reason"].startswith("tts_failed")
    disabled = await voice.synthesize(
        "hello",
        runner=runner,
        settings={**settings, "outputEnabled": False},
        platform="darwin",
    )
    assert not disabled["spoken"] and disabled["adapter"] == "disabled"
    no_say = await voice.synthesize("hello", runner=runner, settings=settings, platform="linux")
    assert not no_say["spoken"] and no_say["reason"] == "say_unavailable" and len(calls) == 1


# ─── Push subscription validation ───────────────────────────────────────────


def test_push_subscription_validation_and_vapid_config(monkeypatch):
    good = {
        "endpoint": "https://push.example.test/abc",
        "keys": {"p256dh": "A" * 40, "auth": "B" * 16},
    }
    assert push.validate_subscription(good)["endpoint"] == good["endpoint"]
    for bad in (
        {**good, "endpoint": "http://push.example.test/abc"},
        {**good, "endpoint": "https://user:pass@push.example.test/abc"},
        {**good, "endpoint": "https://push.example.test/a b"},
        {**good, "endpoint": "https://push.example.test/" + "a" * 3000},
        {**good, "keys": {"p256dh": "short", "auth": "B" * 16}},
        {**good, "keys": {"p256dh": "A" * 40}},
        {**good, "expirationTime": -1},
        {**good, "extra": 1},
        "not-an-object",
    ):
        with pytest.raises(ValueError):
            push.validate_subscription(bad)
    assert not push.push_endpoint_ok("http://localhost/x")
    assert push.push_endpoint_ok("https://push.example.test/x?y=1")
    monkeypatch.delenv(push.VAPID_PUBLIC_KEY_ENV, raising=False)
    assert push.vapid_public_key() is None
    raw = bytes([4]) + b"x" * 64
    encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    monkeypatch.setenv(push.VAPID_PUBLIC_KEY_ENV, encoded)
    assert push.vapid_public_key() == encoded
    monkeypatch.setenv(push.VAPID_PUBLIC_KEY_ENV, "not-a-key")
    assert push.vapid_public_key() is None
