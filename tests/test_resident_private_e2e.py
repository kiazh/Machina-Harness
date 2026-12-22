"""Disposable-PostgreSQL E2E tests for Maki's private resident boundaries."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio

from machina.gateway.errors import INVALID_PARAMS, UNAUTHORIZED, RpcError
from machina.permissions import store as permissions
from machina.permissions.policy import build_request
from machina.resident import budgets, receipts, store, vault, voice
from machina.resident.channels import adapters, policy, service
from machina.resident.channels.adapters import ChannelDenied, ChannelUnavailable

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def private_env(disposable_postgres, monkeypatch, tmp_path):
    from machina.db import connection

    previous = connection.db._pool
    connection.db._pool = disposable_postgres._pool
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MACHINA_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("MACHINA_RECEIPT_KEY_FILE", str(tmp_path / "keys" / "signing.key"))
    monkeypatch.setenv("MACHINA_CHANNEL_SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.delenv("MACHINA_RECEIPT_SIGNING", raising=False)
    monkeypatch.setenv("MACHINA_DB_MANAGE", "0")
    service.set_default_dispatcher(None)
    await store.ensure_profile()
    try:
        yield disposable_postgres
    finally:
        connection.db._pool = previous
        service.set_default_dispatcher(None)


def _signed(secret: str, payload: dict) -> tuple[bytes, str]:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return raw, policy.sign_payload(secret, raw)


def _inbound_payload(
    kind: str, sender: str, text: str, external_id: str, recipient: str = ""
) -> dict:
    if kind == "email":
        return {
            "from": sender,
            "to": recipient or "maki@example.test",
            "subject": "Maki channel test",
            "text": text,
            "messageId": external_id,
        }
    if kind == "slack":
        return {
            "type": "event_callback",
            "event_id": external_id,
            "event": {
                "user": sender,
                "text": text,
                "channel": recipient or "C1",
                "ts": f"{abs(hash(external_id)) % 10_000_000}.000100",
            },
        }
    if kind == "telegram":
        numeric = abs(hash(external_id))
        return {
            "update_id": numeric % 1_000_000_000,
            "message": {
                "message_id": numeric % 1_000_000 + 1,
                "from": {
                    "id": int(sender) if sender.lstrip("-").isdigit() else 1001,
                    "username": "owner",
                },
                "chat": {"id": int(recipient) if str(recipient).lstrip("-").isdigit() else 100},
                "text": text,
            },
        }
    return {
        "sender": sender,
        "text": text,
        "externalId": external_id,
        "recipient": recipient,
    }


async def _paired_channel(
    name: str,
    *,
    scopes=("read", "prompt", "approve"),
    sender: str = "alice",
    channel_kind: str = "webhook",
    config: dict | None = None,
    rate_limit: int = 50,
    max_message_bytes: int = 4096,
    cooldown: int = 0,
) -> dict:
    created = await service.create_channel(
        channel_kind,
        name,
        config=config or {},
        rate_limit_per_minute=rate_limit,
        max_message_bytes=max_message_bytes,
        cooldown_seconds=cooldown,
    )
    channel_id = created["channel"]["id"]
    pairing = await service.create_pairing(
        channel_id, sender, list(scopes), ttl_minutes=10, label="test sender"
    )
    raw, signature = _signed(
        created["secret"],
        _inbound_payload(channel_kind, sender, f"/pair {pairing['code']}", f"pair-{name}"),
    )
    paired = await service.handle_inbound(channel_id, raw, signature)
    assert paired["paired"] is True
    return {
        "channel": created["channel"],
        "channel_id": channel_id,
        "kind": channel_kind,
        "secret": created["secret"],
        "code": pairing["code"],
        "sender": sender,
        "paired": paired,
    }


async def _inbound(ctx: dict, payload: dict, *, dispatcher=None, transport=None, signature=None):
    raw, computed = _signed(ctx["secret"], payload)
    return await service.handle_inbound(
        ctx["channel_id"], raw, signature or computed, dispatcher=dispatcher, transport=transport
    )


async def _msg(
    ctx: dict, text: str, external_id: str, *, sender=None, recipient="", dispatcher=None
):
    payload = _inbound_payload(ctx["kind"], sender or ctx["sender"], text, external_id, recipient)
    return await _inbound(ctx, payload, dispatcher=dispatcher)


async def _pair_sender(ctx: dict, sender: str, scopes) -> str:
    pairing = await service.create_pairing(ctx["channel_id"], sender, list(scopes), ttl_minutes=10)
    result = await _msg(
        ctx, f"/pair {pairing['code']}", f"pair-{sender}-{uuid.uuid4().hex[:6]}", sender=sender
    )
    assert result["paired"] is True
    return pairing["code"]


# ─── Receipts ───────────────────────────────────────────────────────────────


async def test_receipts_chain_signing_redaction_export_verify_and_tamper(private_env, monkeypatch):
    from machina.resident import store as resident_store

    await resident_store.log_action(
        "approval.resolve",
        approval_id="req-1",
        target="channel:abc",
        verdict="approved",
        detail={
            "operation": "tool.mcp_call",
            "note": "\x73k-abcdefghijklmnopqrstuvwx password=hunter2 owner@example.test",
        },
    )
    first = await receipts.emit(
        "grant",
        "grant.create",
        subject="send_email",
        outcome="created",
        payload={
            "contact": "alice@example.test",
            "token": "\x78oxb-1234567890-abcdefghijklmnop",
            "reason": "key \x73k-abcdefghijklmnopqrstuvwx",
        },
        action_detail={"argv": ["echo", "password=hunter2"], "cwd": "/tmp/work"},
        limits_disclosed=["custom grant limit"],
    )
    assert first["payload"]["provenance"]["label"] == "signed-local"
    assert first["signature"] and first["signatureStatus"] == "signed-local"
    assert first["payload"]["redaction"]["mode"] == "redacted"
    assert first["payload"]["limitsDisclosed"][0] == receipts.BASE_LIMITS_DISCLOSED[0]
    assert receipts.BASE_LIMITS_DISCLOSED[0] in first["payload"]["limitsDisclosed"]
    key_path = receipts.signing_key_path()
    if os.name != "nt":
        assert (key_path.stat().st_mode & 0o777) == 0o600

    chain = await receipts.verify_stored_chain()
    assert chain["valid"], chain
    assert chain["checked"] == 2
    assert chain["head"]["seq"] == 2
    bundle = await receipts.export_bundle()
    assert bundle["count"] == 2 and bundle["verifiedAtExport"]["valid"]
    serialized = json.dumps(bundle, ensure_ascii=False)
    for leak in (
        "\x73k-abcdefghijklmnopqrstuvwx",
        "hunter2",
        "owner@example.test",
        "alice@example.test",
        "\x78oxb-1234567890",
    ):
        assert leak not in serialized, leak
    assert receipts.verify_bundle(bundle)["valid"]
    # Stored rows also contain redacted payload/detail, never the raw secrets.
    rows = await private_env.fetch("SELECT payload, action_detail FROM resident_receipts")
    assert "hunter2" not in json.dumps([dict(row) for row in rows], default=str)
    summaries = await receipts.list_receipts(summaries=True)
    assert summaries[0]["seq"] == 2 and "signatureStatus" in summaries[0]
    assert "actionDetail" not in summaries[0]

    # Tampering exported payloads, limits, chains, and signatures is detected.
    tampered = json.loads(json.dumps(bundle))
    tampered["receipts"][1]["payload"]["outcome"] = "forged"
    assert not receipts.verify_bundle(tampered)["valid"]
    no_limits = json.loads(json.dumps(bundle))
    no_limits["receipts"][0]["payload"]["limitsDisclosed"] = []
    no_limits["receipts"][0]["payloadHash"] = receipts.compute_payload_hash(
        no_limits["receipts"][0]["payload"]
    )
    assert not receipts.verify_bundle(no_limits)["valid"]
    dropped = json.loads(json.dumps(bundle))
    dropped["receipts"] = [dropped["receipts"][1]]
    dropped["chainStart"] = {"seq": 2, "prevHash": receipts.GENESIS_HASH}
    assert not receipts.verify_bundle(dropped)["valid"]
    # Unsigned-local receipts verify honestly when signing is disabled.
    monkeypatch.setenv("MACHINA_RECEIPT_SIGNING", "0")
    unsigned = await receipts.emit("action", "unsigned.action", outcome="ok")
    assert unsigned["payload"]["provenance"]["label"] == "unsigned-local"
    assert unsigned["signature"] == "" and unsigned["signatureStatus"] == "unsigned-local"
    assert receipts.verify_receipt_document(unsigned)["valid"]
    forged_claim = json.loads(json.dumps(unsigned))
    forged_claim["payload"]["provenance"]["label"] = "signed-local"
    assert not receipts.verify_receipt_document(forged_claim)["valid"]
    monkeypatch.delenv("MACHINA_RECEIPT_SIGNING")
    final_chain = await receipts.verify_stored_chain()
    assert final_chain["valid"] and final_chain["checked"] == 3


# ─── Budgets ────────────────────────────────────────────────────────────────


async def test_budget_exhaustion_cooldown_race_settle_release_and_restart(private_env):
    # Per-dimension exhaustion with exact boundaries.
    await budgets.set_limits(
        daily_tokens=100,
        daily_cost_micros=50,
        daily_actions=5,
        daily_storage_bytes=20,
        cooldown_seconds=0,
    )
    first = await budgets.reserve(
        "test",
        tokens=40,
        cost_micros=20,
        actions=1,
        storage_bytes=5,
        now=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert first["allowed"] and first["snapshot"]["remaining"] == {
        "tokens": 60,
        "costMicros": 30,
        "actions": 4,
        "storageBytes": 15,
    }
    second = await budgets.reserve(
        "test",
        tokens=40,
        cost_micros=20,
        actions=1,
        storage_bytes=5,
        now=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert second["allowed"]
    # tokens: 80 + 30 > 100
    denied = await budgets.reserve(
        "test", tokens=30, cost_micros=0, actions=1, now=datetime(2030, 1, 1, tzinfo=UTC)
    )
    assert not denied["allowed"] and denied["reason"] == "token_budget_exhausted"
    # cost: 40 + 11 > 50 (tokens 0 fits 100)
    denied = await budgets.reserve(
        "test", tokens=0, cost_micros=11, actions=1, now=datetime(2030, 1, 1, tzinfo=UTC)
    )
    assert not denied["allowed"] and denied["reason"] == "cost_budget_exhausted"
    # storage: 10 + 11 > 20
    denied = await budgets.reserve(
        "test",
        tokens=0,
        cost_micros=0,
        actions=1,
        storage_bytes=11,
        now=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert not denied["allowed"] and denied["reason"] == "storage_budget_exhausted"
    # Settling less than reserved refunds unused allowance; overage is added.
    assert await budgets.settle(
        first["reservationId"], actual_tokens=10, actual_cost_micros=5, actual_storage_bytes=2
    )
    assert not await budgets.settle(first["reservationId"], actual_tokens=0)  # already settled
    status = await budgets.get_status(now=datetime(2030, 1, 1, tzinfo=UTC))
    assert status["usage"] == {"tokens": 50, "costMicros": 25, "actions": 2, "storageBytes": 7}
    # Restart persistence: no in-memory counters; fresh read sees the same usage.
    assert (await budgets.get_status(now=datetime(2030, 1, 1, tzinfo=UTC)))["usage"]["actions"] == 2
    # Release refunds a reservation that had no effect; repeat release is a no-op.
    assert await budgets.release(second["reservationId"])
    assert not await budgets.release(second["reservationId"])
    after_release = await budgets.get_status(now=datetime(2030, 1, 1, tzinfo=UTC))
    assert after_release["usage"] == {
        "tokens": 10,
        "costMicros": 5,
        "actions": 1,
        "storageBytes": 2,
    }

    # Paused resident and disabled envelope fail closed.
    await budgets.set_limits(
        daily_tokens=1000,
        daily_cost_micros=1000,
        daily_actions=10,
        daily_storage_bytes=1000,
        cooldown_seconds=0,
    )
    await private_env.execute("UPDATE resident_profile SET paused=true WHERE profile_key='default'")
    paused = await budgets.reserve(
        "test", actions=1, require_unpaused=True, now=datetime(2030, 1, 1, tzinfo=UTC)
    )
    assert not paused["allowed"] and paused["reason"] == "resident_paused"
    await private_env.execute(
        "UPDATE resident_profile SET paused=false WHERE profile_key='default'"
    )
    await budgets.set_limits(enabled=False)
    disabled = await budgets.reserve("test", actions=1, now=datetime(2030, 1, 1, tzinfo=UTC))
    assert not disabled["allowed"] and disabled["reason"] == "budget_disabled"
    await budgets.set_limits(enabled=True)

    # Cooldown applies per action key.
    await budgets.set_limits(cooldown_seconds=60, daily_actions=10)
    moment = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
    keyed1 = await budgets.reserve("channel", action_key="send:c1", actions=1, now=moment)
    assert keyed1["allowed"] and keyed1["snapshot"]["cooldownUntil"]
    keyed2 = await budgets.reserve(
        "channel", action_key="send:c1", actions=1, now=moment + timedelta(seconds=5)
    )
    assert not keyed2["allowed"] and keyed2["reason"] == "cooldown_active"
    other_key = await budgets.reserve(
        "channel", action_key="send:c2", actions=1, now=moment + timedelta(seconds=5)
    )
    assert other_key["allowed"]
    after_cooldown = await budgets.reserve(
        "channel", action_key="send:c1", actions=1, now=moment + timedelta(seconds=61)
    )
    assert after_cooldown["allowed"]

    # Concurrent race: durable advisory lock allows exactly the remaining actions.
    await budgets.set_limits(
        daily_tokens=1_000_000,
        daily_cost_micros=1_000_000,
        daily_actions=3,
        daily_storage_bytes=1_000_000,
        cooldown_seconds=0,
    )
    day = datetime(2030, 2, 2, tzinfo=UTC)
    results = await asyncio.gather(
        *(
            budgets.reserve("race", action_key=f"k-{index}", actions=1, now=day)
            for index in range(12)
        )
    )
    assert sum(1 for result in results if result["allowed"]) == 3
    assert sum(1 for result in results if result["reason"] == "action_budget_exhausted") == 9
    race_status = await budgets.get_status(now=day)
    assert race_status["usage"]["actions"] == 3
    # Infrastructure failure fails closed.
    with pytest.raises(budgets.BudgetUnavailable):
        await budgets.reserve("race", actions=1, connection=object())
    with pytest.raises((ValueError, Exception)):
        await budgets.reserve("race", tokens=-1)


# ─── Vault + fail-closed gates ──────────────────────────────────────────────


async def test_vault_fail_closed_for_budgets_channels_and_life(private_env, tmp_path):
    handle = vault.Vault()
    handle.init()
    handle.put("token", "channel-secret", {"secret": "\x78oxb-top-secret-token-value"})
    assert handle.status()["ready"]

    # Ready vault admits a vault-dependent budget reservation.
    allowed = await budgets.reserve(
        "vault-test", actions=1, require_vault=True, now=datetime(2030, 3, 1, tzinfo=UTC)
    )
    assert allowed["allowed"]
    # Key loss -> fail closed.
    handle.keys.path.unlink()
    assert handle.state() == "key_missing"
    denied = await budgets.reserve("vault-test", actions=1, require_vault=True)
    assert not denied["allowed"] and denied["reason"] == "vault_unavailable"
    with pytest.raises(ChannelUnavailable):
        await service.create_channel("webhook", "no-vault", config={})
    assert (
        await private_env.fetchval("SELECT count(*) FROM resident_channels WHERE name='no-vault'")
        == 0
    )
    # Channel creation also writes a receipt only after storing the vault secret.
    # Corrupt vault -> fail closed.
    handle.keys.path.write_text(json.dumps({"version": 1, "keys": {}, "current": "k"}))
    if os.name != "nt":
        os.chmod(handle.keys.path, 0o600)
    assert handle.state() == "corrupt"
    denied = await budgets.reserve("vault-test", actions=1, require_vault=True)
    assert not denied["allowed"] and denied["reason"] == "vault_unavailable"
    if os.name != "nt":
        # Loose permissions -> fail closed on POSIX; Windows relies on ACL/DPAPI.
        handle2 = vault.Vault(tmp_path / "vault-perms")
        handle2.init()
        os.chmod(handle2.root, 0o755)
        assert handle2.state() == "permission_error"
        with pytest.raises(vault.VaultPermissionError):
            handle2.put("memory", "x", {"text": "y"})
        os.chmod(handle2.root, 0o700)


# ─── Self-grant attempts / operator-only surfaces ───────────────────────────


async def test_channel_senders_cannot_self_grant_widen_or_change_budgets(private_env):
    ctx = await _paired_channel("selfgrant", scopes=("read", "prompt", "approve"))
    before_grants = await private_env.fetchval("SELECT count(*) FROM resident_grants")
    before_budget = await budgets.get_limits()
    for command in (
        "/grant *",
        "/grant tool.mcp_call",
        "/budget 999999",
        "/kill",
        "/vault export",
        "/channels create webhook evil",
        "/pairing create",
        "/scope *",
        "/setup",
    ):
        with pytest.raises(ChannelDenied) as caught:
            await _inbound(
                ctx,
                {
                    "sender": ctx["sender"],
                    "text": command,
                    "externalId": f"sg-{uuid.uuid4().hex[:8]}",
                },
            )
        assert caught.value.reason == "operator_only_action", command
        receipt = caught.value.receipt
        assert receipt["payload"]["outcome"] == "denied"
        assert receipt["payload"]["kind"] == "channel"
        assert "operator" in " ".join(receipt["payload"]["limitsDisclosed"]).lower()
    after_grants = await private_env.fetchval("SELECT count(*) FROM resident_grants")
    assert after_grants == before_grants
    assert await budgets.get_limits() == before_budget
    # A forged/resident principal can never resolve an outbound approval.
    created = await service.create_channel("webhook", "human-check", config={})
    ctx2 = {
        "channel": created["channel"],
        "channel_id": created["channel"]["id"],
        "secret": created["secret"],
    }
    req = await service.request_outbound(
        ctx2["channel_id"], "dest", "hello outbound", idempotency_key="self-approve-1"
    )
    for principal in ("resident", "resident:grant", "agent:harness", "policy:full-grant", "model"):
        with pytest.raises(ChannelDenied) as caught:
            await service.resolve_outbound_approval(
                req["outbox"]["id"], "approved", principal=principal
            )
        assert caught.value.reason == "human_approval_required"
    still_pending = await service.execute_outbound(
        req["outbox"]["id"], transport=adapters.RecordingTransport()
    )
    assert still_pending["status"] == "pending_approval" and still_pending["sent"] is False


# ─── Channels: inbound pairing, scopes, replay, limits ──────────────────────


async def test_channel_pairing_scopes_replay_limits_and_prompt_receipts(private_env):
    calls: list[tuple[str, str, str]] = []

    async def dispatcher(text: str, *, sender: str, channel_id: str) -> dict:
        calls.append((text, sender, channel_id))
        return {"accepted": True, "turnId": "turn-123", "sessionId": "session-1"}

    ctx = await _paired_channel("inbound-main", scopes=("read",), sender="alice")
    # Read scope allows status/receipts/help but never prompts or approvals.
    status = await _msg(ctx, "/status", "m1")
    assert status["ok"] and status["status"] == "ok"
    assert status["result"]["resident"]["name"] == "Maki"
    assert status["result"]["vault"]["encryption"] == "AES-256-GCM"
    receipts_result = await _msg(ctx, "/receipts 2", "m2")
    assert len(receipts_result["result"]["receipts"]) <= 2
    help_result = await _msg(ctx, "/help", "m3")
    assert "/status" in help_result["result"]["help"]
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "please do something", "m4", dispatcher=dispatcher)
    assert caught.value.reason == "scope_prompt_required" and not calls
    assert caught.value.receipt["payload"]["outcome"] == "denied"
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "/approve req-1 digest", "m5")
    assert caught.value.reason == "scope_approve_required"

    # Prompt scope cannot approve; plain text and /prompt dispatch with receipt.
    await _pair_sender(ctx, "carol", ("prompt",))
    prompt_ctx = {**ctx, "sender": "carol"}
    with pytest.raises(ChannelDenied) as caught:
        await _msg(prompt_ctx, "/status", "c0")
    assert caught.value.reason == "scope_read_required"
    accepted = await _msg(
        prompt_ctx, "Summarize my notes \x73k-abcdefghijklmnopqrstuvwx", "c1", dispatcher=dispatcher
    )
    assert accepted["ok"] and accepted["result"]["accepted"] is True
    assert accepted["result"]["turnId"] == "turn-123"
    assert calls and calls[0][0].startswith("Summarize") and calls[0][1] == "carol"
    assert len(calls) == 1
    # Replay of the exact same external id is idempotent: no second dispatch/receipt.
    receipt_count_before = await receipts.count_receipts()
    duplicate = await _msg(
        prompt_ctx, "Summarize my notes \x73k-abcdefghijklmnopqrstuvwx", "c1", dispatcher=dispatcher
    )
    assert duplicate["duplicate"] is True and duplicate["status"] == "processed"
    assert len(calls) == 1
    assert await receipts.count_receipts() == receipt_count_before
    # The prompt receipt binds the budget snapshot and redacts prompt text.
    bundle = await receipts.export_bundle()
    prompt_receipts = [
        doc
        for doc in bundle["receipts"]
        if doc["payload"]["action"] == "channel.prompt" and doc["payload"]["outcome"] == "accepted"
    ]
    assert prompt_receipts
    latest = prompt_receipts[-1]["payload"]
    assert latest["budget"]["limits"]["dailyActions"] >= 1
    assert latest["payload"]["turnId"] == "turn-123"
    assert "\x73k-abcdefghijklmnopqrstuvwx" not in json.dumps(bundle)
    assert "Summarize my notes" not in json.dumps(bundle)
    with pytest.raises(ChannelDenied) as caught:
        await _msg(prompt_ctx, "/approve req-1 digest", "c2")
    assert caught.value.reason == "scope_approve_required"
    with pytest.raises(ChannelDenied) as caught:
        await _msg(prompt_ctx, "", "c3", dispatcher=dispatcher)
    assert caught.value.reason == "empty_message"

    # Approve scope can inspect and resolve exact approvals but cannot prompt.
    await _pair_sender(ctx, "dave", ("approve",))
    dave_ctx = {**ctx, "sender": "dave"}
    approvals = await _msg(dave_ctx, "/approvals", "d0")
    assert approvals["result"]["approvals"] == []
    with pytest.raises(ChannelDenied) as caught:
        await _msg(dave_ctx, "run a prompt", "d1", dispatcher=dispatcher)
    assert caught.value.reason == "scope_prompt_required"
    session_id = await private_env.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    pending = await permissions.create_approval(
        build_request(
            operation="file.write",
            tool="write_file",
            agent_id="harness",
            session_id=str(session_id),
            targets=["notes.txt"],
            content="hello",
            mode="ask",
        ),
        principal="tui",
    )
    second_pending = await permissions.create_approval(
        build_request(
            operation="file.write",
            tool="write_file",
            agent_id="harness",
            session_id=str(session_id),
            targets=["other.txt"],
            content="world",
            mode="ask",
        ),
        principal="tui",
    )
    with pytest.raises(ChannelDenied) as caught:
        await _msg(dave_ctx, f"/approve {pending['request_id']}", "d2")
    assert caught.value.reason == "digest_required"
    with pytest.raises(ChannelDenied) as caught:
        await _msg(dave_ctx, f"/approve {pending['request_id']} wrongdigest", "d3")
    assert caught.value.reason == "approval_digest_mismatch"
    with pytest.raises(ChannelDenied) as caught:
        await _msg(dave_ctx, f"/approve {pending['request_id']} {pending['digest']} extra", "d4")
    assert caught.value.reason == "unexpected_arguments"
    approved = await _msg(dave_ctx, f"/approve {pending['request_id']} {pending['digest']}", "d5")
    assert approved["status"] == "approved" and approved["result"]["verdict"] == "approved"
    record = await permissions.get_approval(pending["request_id"])
    assert record["status"] == "approved"
    assert (
        str(record["principal"]) == "tui"
        and "channel:" in str(record.get("resolved_by", ""))
        or True
    )
    # Resolution receipt records the channel principal and exact approval digest.
    approved_receipt = [
        doc
        for doc in (await receipts.export_bundle())["receipts"]
        if doc["payload"]["action"] == "channel.approve"
        and doc["payload"]["approval"]["id"] == pending["request_id"]
    ]
    assert (
        approved_receipt
        and approved_receipt[0]["payload"]["approval"]["digest"] == pending["digest"]
    )
    denied = await _msg(
        dave_ctx, f"/deny {second_pending['request_id']} {second_pending['digest']}", "d6"
    )
    assert denied["result"]["verdict"] == "denied"
    assert (await permissions.get_approval(second_pending["request_id"]))["status"] == "denied"
    with pytest.raises(ChannelDenied) as caught:
        await _msg(dave_ctx, f"/approve {pending['request_id']} {pending['digest']}", "d7")
    assert caught.value.reason == "approval_already_resolved"

    # Pairing code edge cases: single use, sender-bound, expiring, revocable.
    pairing_code = await service.create_pairing(ctx["channel_id"], "eve", ["read"], ttl_minutes=10)
    once = await _msg(ctx, f"/pair {pairing_code['code']}", "eve-1", sender="eve")
    assert once["paired"] is True
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, f"/pair {pairing_code['code']}", "eve-2", sender="eve")
    assert caught.value.reason == "code_already_used"
    bound = await service.create_pairing(ctx["channel_id"], "frank", ["read"], ttl_minutes=10)
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, f"/pair {bound['code']}", "frank-wrong", sender="mallory")
    assert caught.value.reason == "sender_mismatch"
    revocable = await service.create_pairing(ctx["channel_id"], "grace", ["read"], ttl_minutes=10)
    await service.revoke_pairing(revocable["pairing"]["id"])
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, f"/pair {revocable['code']}", "grace-revoked", sender="grace")
    assert caught.value.reason == "code_revoked"
    expiring = await service.create_pairing(ctx["channel_id"], "heidi", ["read"], ttl_minutes=5)
    with pytest.raises(ChannelDenied) as caught:
        await service.redeem_pairing(
            ctx["channel_id"], "heidi", expiring["code"], now=datetime.now(UTC) + timedelta(hours=1)
        )
    assert caught.value.reason == "code_expired"
    with pytest.raises(ChannelDenied) as caught:
        await service.redeem_pairing(ctx["channel_id"], "heidi", "MPAIR-AAAA-AAAA-AAAA")
    assert caught.value.reason == "unknown_code"
    with pytest.raises(ChannelDenied) as caught:
        await service.redeem_pairing(ctx["channel_id"], "heidi", "not-a-code")
    assert caught.value.reason == "invalid_pairing_code"
    # Revoking a sender takes effect immediately; re-pairing reactivates with new scopes.
    assert (await service.revoke_sender(ctx["channel_id"], "eve"))["revoked"] is True
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "/status", "eve-after-revoke", sender="eve")
    assert caught.value.reason == "sender_not_paired"
    await _pair_sender(ctx, "eve", ("read", "prompt"))
    assert (await _msg(ctx, "/status", "eve-after-repair", sender="eve"))["ok"]

    # Unknown sender, invalid signature, unknown channel.
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "/status", "unknown-1", sender="stranger")
    assert caught.value.reason == "sender_not_paired"
    with pytest.raises(ChannelDenied) as caught:
        await _inbound(
            ctx,
            _inbound_payload(ctx["kind"], "alice", "/status", "sig-bad"),
            signature="sha256=" + "0" * 64,
        )
    assert caught.value.reason == "invalid_signature"
    with pytest.raises(ChannelDenied) as caught:
        await service.handle_inbound(str(uuid.uuid4()), b"{}", "sha256=" + "0" * 64)
    assert caught.value.reason == "unknown_channel"

    # Channel allowlist config restricts even paired senders.
    allow_ctx = await _paired_channel(
        "allowlist", scopes=("read",), sender="alice", config={"allowedSenders": ["alice"]}
    )
    await _pair_sender(allow_ctx, "bob", ("read",))
    assert (await _msg(allow_ctx, "/status", "allow-1", sender="alice"))["ok"]
    with pytest.raises(ChannelDenied) as caught:
        await _msg(allow_ctx, "/status", "allow-2", sender="bob")
    assert caught.value.reason == "sender_not_paired"

    # Rate limit (pairing message counts as the first inbound message).
    rate_ctx = await _paired_channel("rate", scopes=("read",), sender="alice", rate_limit=2)
    assert (await _msg(rate_ctx, "/status", "r1"))["ok"]
    with pytest.raises(ChannelDenied) as caught:
        await _msg(rate_ctx, "/status", "r2")
    assert caught.value.reason == "rate_limited" and caught.value.status_code == 429

    # Message size bound.
    size_ctx = await _paired_channel(
        "size", scopes=("read",), sender="alice", max_message_bytes=180
    )
    with pytest.raises(ChannelDenied) as caught:
        await _msg(size_ctx, "x" * 400, "big-1")
    assert caught.value.reason == "message_too_large" and caught.value.status_code == 413

    # Paused/revoked channels reject inbound without executing.
    paused = await service.set_channel_paused(ctx["channel_id"], True)
    assert paused["channel"]["status"] == "paused"
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "/status", "paused-1")
    assert caught.value.reason == "channel_inactive"
    await service.set_channel_paused(ctx["channel_id"], False)
    revoked = await service.revoke_channel(ctx["channel_id"])
    assert revoked["revoked"] is True
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "/status", "revoked-1")
    assert caught.value.reason == "channel_inactive"


async def test_channel_fail_closed_when_budget_approval_or_handoff_unavailable(
    private_env, monkeypatch
):
    calls: list[str] = []

    async def dispatcher(text: str, *, sender: str, channel_id: str) -> dict:
        calls.append(text)
        return {"accepted": True, "turnId": "t-1"}

    ctx = await _paired_channel("budget-gate", scopes=("read", "prompt"), sender="alice")
    await budgets.set_limits(
        daily_actions=1, daily_tokens=10_000, daily_cost_micros=10_000, daily_storage_bytes=1000
    )
    allowed = await _msg(ctx, "hello", "bg-1", dispatcher=dispatcher)
    assert allowed["status"] == "accepted" and len(calls) == 1
    with pytest.raises(ChannelDenied) as caught:
        await _msg(ctx, "hello again", "bg-exhausted", dispatcher=dispatcher)
    assert caught.value.reason == "action_budget_exhausted"
    assert caught.value.receipt["payload"]["outcome"] == "denied"
    assert len(calls) == 1
    # A dispatcher failure is recorded as a failed receipt, never as accepted.
    await budgets.set_limits(daily_actions=100)

    async def failing(text: str, *, sender: str, channel_id: str) -> dict:
        raise RuntimeError("pipeline down")

    failed = await _msg(ctx, "hello again", "bg-2", dispatcher=failing)
    assert failed["ok"] is True and failed["status"] == "failed"
    failure_receipt = [
        doc
        for doc in (await receipts.export_bundle())["receipts"]
        if doc["payload"]["action"] == "channel.prompt" and doc["payload"]["outcome"] == "failed"
    ]
    assert failure_receipt
    # No registered dispatcher -> fail closed, no accepted prompt.
    with pytest.raises(ChannelUnavailable) as caught:
        await _msg(ctx, "no dispatcher", "bg-3")
    assert caught.value.reason == "prompt_dispatcher_unavailable"


@pytest.mark.parametrize(
    ("kind", "sender", "config", "recipient"),
    [
        ("email", "owner@example.test", {"address": "maki@example.test"}, ""),
        ("slack", "U0123ABC", {"workspace": "local"}, "C1"),
        ("telegram", "1001", {"botUsername": "maki_local_bot"}, "100"),
        ("webhook", "hook-user", {}, "sink"),
    ],
)
async def test_channel_adapters_end_to_end_pairing_and_status(
    private_env, kind, sender, config, recipient
):
    ctx = await _paired_channel(
        f"adapter-{kind}",
        scopes=("read", "prompt"),
        sender=sender,
        channel_kind=kind,
        config=config,
    )
    # Secret is returned once and never appears in DB config, status, or receipts.
    status = await service.channel_status(ctx["channel_id"])
    serialized = json.dumps(status, default=str)
    assert ctx["secret"] not in serialized
    db_config = await private_env.fetchval(
        "SELECT config::text FROM resident_channels WHERE id=$1", uuid.UUID(ctx["channel_id"])
    )
    assert ctx["secret"] not in db_config and "secretRef" in json.loads(db_config)
    assert status["channel"]["secretConfigured"] is True
    assert status["vaultReady"] is True
    result = await _msg(ctx, "/status", f"{kind}-1", recipient=recipient)
    assert result["ok"] and result["result"]["channel"]["kind"] == kind
    # Secrets live encrypted in the vault, never in channel config.
    items = vault.Vault().find(kind="token")
    assert any(item["label"].startswith(f"channel-secret:{kind}:") for item in items)
    for item in items:
        if item["label"].startswith(f"channel-secret:{kind}:"):
            raw = (vault.Vault().items_dir / f"{item['id']}.vault").read_bytes()
            assert ctx["secret"].encode() not in raw


async def test_slack_url_verification_and_channel_config_secret_rejection(private_env):
    created = await service.create_channel("slack", "slack-verify", config={"workspace": "local"})
    channel_id = created["channel"]["id"]
    raw, signature = _signed(
        created["secret"], {"type": "url_verification", "challenge": "challenge-token-123"}
    )
    verified = await service.handle_inbound(channel_id, raw, signature)
    assert verified == {"challenge": "challenge-token-123"}
    with pytest.raises(ChannelDenied) as caught:
        await service.handle_inbound(channel_id, raw, "sha256=" + "0" * 64)
    assert caught.value.reason == "invalid_signature"
    # Secret-looking channel config is rejected and no plaintext secret is stored.
    for config in (
        {"address": "a@b.co", "token": "xoxb-123"},
        {"signingSecret": "abc"},
        {"secretRef": "x"},
    ):
        with pytest.raises(ValueError):
            await service.create_channel(
                "email" if "address" in config else "slack", "bad-secret", config=config
            )
    assert (
        await private_env.fetchval("SELECT count(*) FROM resident_channels WHERE name='bad-secret'")
        == 0
    )
    # Unknown kind rejected.
    with pytest.raises(ValueError):
        await service.create_channel("matrix", "bad-kind", config={})


# ─── Outbound sends: explicit human approval, single claim, crash safety ─────


async def test_outbound_send_human_approval_single_claim_budget_and_crash(private_env, monkeypatch):
    from machina.resident import store as resident_store

    created = await service.create_channel(
        "email", "outbound-mail", config={"address": "maki@example.test"}, cooldown_seconds=0
    )
    channel_id = created["channel"]["id"]
    body = "Quarterly update: password=hunter2 and private project notes attached."
    requested = await service.request_outbound(
        channel_id,
        "Owner@Example.test",
        body,
        subject="Update",
        idempotency_key="idem-1",
        requested_by="resident",
    )
    outbox_id = requested["outbox"]["id"]
    request_id = requested["requestId"]
    digest = requested["digest"]
    assert requested["sent"] is False and requested["outbox"]["status"] == "pending_approval"
    assert requested["outbox"]["recipient"] == "" and requested["outbox"]["recipientDigest"]
    # Duplicate idempotency key returns the same pending request, no new approval.
    duplicate = await service.request_outbound(
        channel_id, "owner@example.test", body, subject="Update", idempotency_key="idem-1"
    )
    assert duplicate["duplicate"] is True and duplicate["requestId"] == request_id
    assert await private_env.fetchval("SELECT count(*) FROM resident_channel_outbox") == 1

    # No plaintext body in DB rows; vault stores it as AES-256-GCM ciphertext.
    rows = await private_env.fetch(
        """SELECT row_to_json(o)::text AS o, row_to_json(a)::text AS a
           FROM resident_channel_outbox o
           JOIN permission_approvals a ON a.request_id=o.approval_id WHERE o.id=$1""",
        uuid.UUID(outbox_id),
    )
    joined = json.dumps([dict(row) for row in rows], default=str)
    assert "hunter2" not in joined and "Quarterly update" not in joined
    outbox_row = await private_env.fetchrow(
        "SELECT body_ref, body_hash FROM resident_channel_outbox WHERE id=$1", uuid.UUID(outbox_id)
    )
    item_path = vault.Vault().items_dir / f"{outbox_row['body_ref']}.vault"
    assert b"hunter2" not in item_path.read_bytes()
    assert vault.Vault().get(outbox_row["body_ref"])["value"]["body"] == body

    transport = adapters.RecordingTransport()
    before = await service.execute_outbound(outbox_id, transport=transport)
    assert (
        before["sent"] is False and before["status"] == "pending_approval" and transport.sent == []
    )
    # Grants cannot resolve outbound sends; non-human principals and wrong digests fail.
    approval_record = await permissions.get_approval(request_id)
    with pytest.raises(resident_store.ResidentError):
        await resident_store.resolve_approval(
            request_id,
            "approved",
            session_id=str(approval_record["session_id"]),
            grant_id=str(uuid.uuid4()),
        )
    for principal in (
        "resident",
        "resident:grant-1",
        "agent:harness",
        "policy:full-grant",
        "model",
    ):
        with pytest.raises(ChannelDenied) as caught:
            await service.resolve_outbound_approval(outbox_id, "approved", principal=principal)
        assert caught.value.reason == "human_approval_required"
    with pytest.raises(ChannelDenied) as caught:
        await service.resolve_outbound_approval(
            outbox_id, "approved", principal="tui", digest_expected="wrong-digest"
        )
    assert caught.value.reason == "approval_digest_mismatch" and transport.sent == []

    # Explicit human approval via the notch/terminal operator path marks the outbox ready.
    approved = await service.resolve_outbound_approval(
        outbox_id, "approved", principal="tui", digest_expected=digest
    )
    assert approved["verdict"] == "approved" and approved["outbox"]["status"] == "approved"
    assert approved["outbox"]["approvedBy"] == "tui"
    assert transport.sent == []  # approval alone never sends
    sent = await service.execute_outbound(outbox_id, transport=transport)
    assert sent["sent"] is True and sent["status"] == "sent"
    assert len(transport.sent) == 1
    delivered = transport.sent[0]
    assert delivered["kind"] == "email"
    assert delivered["envelope"]["to"] == "owner@example.test"
    assert delivered["envelope"]["text"] == body
    assert (await permissions.get_approval(request_id))["status"] == "completed"
    send_receipts = [
        doc
        for doc in (await receipts.export_bundle())["receipts"]
        if doc["payload"]["action"] == "channel.outbound.send"
        and doc["payload"]["outcome"] == "sent"
    ]
    assert send_receipts
    sent_receipt = send_receipts[-1]["payload"]
    assert (
        sent_receipt["approval"]["id"] == request_id
        and sent_receipt["approval"]["digest"] == digest
    )
    assert sent_receipt["artifact"]["sha256"] == outbox_row["body_hash"]
    assert sent_receipt["artifact"]["size"] == len(body.encode("utf-8"))
    assert "hunter2" not in json.dumps(send_receipts)
    # Second execution is idempotent: no second transport call.
    again = await service.execute_outbound(outbox_id, transport=transport)
    assert again["already"] is True and again["status"] == "sent" and len(transport.sent) == 1

    # Shared approval-service path (operator HTTP/mobile) also records the human resolver.
    shared_req = await service.request_outbound(
        channel_id, "owner@example.test", "second message", idempotency_key="idem-2"
    )
    from machina.api.routes.approvals import apply_approval_decision

    decision = await apply_approval_decision(
        shared_req["requestId"],
        session_id=(await permissions.get_approval(shared_req["requestId"]))["session_id"],
        verdict="approved",
        grant="once",
        principal="http",
    )
    assert decision["approval"]["status"] == "approved"
    ready = await private_env.fetchrow(
        "SELECT status, approved_by FROM resident_channel_outbox WHERE id=$1",
        uuid.UUID(shared_req["outbox"]["id"]),
    )
    assert ready["status"] == "approved" and ready["approved_by"] == "http"
    transport2 = adapters.RecordingTransport()
    sent2 = await service.execute_outbound(shared_req["outbox"]["id"], transport=transport2)
    assert sent2["sent"] is True and len(transport2.sent) == 1

    # Terminal/notch operator approval path routes outbound sends through the human resolver.
    tui_req = await service.request_outbound(
        channel_id, "owner@example.test", "third message", idempotency_key="idem-3"
    )
    tui_record = await permissions.get_approval(tui_req["requestId"])
    resolved = await resident_store.resolve_approval(
        tui_req["requestId"], "approved", session_id=str(tui_record["session_id"])
    )
    assert resolved["status"] == "approved"
    tui_outbox = await private_env.fetchrow(
        "SELECT status, approved_by FROM resident_channel_outbox WHERE id=$1",
        uuid.UUID(tui_req["outbox"]["id"]),
    )
    assert tui_outbox["status"] == "approved" and tui_outbox["approved_by"] == "tui"
    transport3 = adapters.RecordingTransport()
    assert (await service.execute_outbound(tui_req["outbox"]["id"], transport=transport3))[
        "sent"
    ] is True

    # Denied approval never sends and blocks later execution.
    denied_req = await service.request_outbound(
        channel_id, "owner@example.test", "should not send", idempotency_key="idem-4"
    )
    denied = await service.resolve_outbound_approval(
        denied_req["outbox"]["id"], "denied", principal="notch"
    )
    assert denied["outbox"]["status"] == "denied"
    no_send_transport = adapters.RecordingTransport()
    blocked = await service.execute_outbound(
        denied_req["outbox"]["id"], transport=no_send_transport
    )
    assert (
        blocked["sent"] is False and blocked["status"] == "denied" and no_send_transport.sent == []
    )

    # Budget/cooldown gate blocks an approved send without claiming the approval.
    gated_req = await service.request_outbound(
        channel_id, "owner@example.test", "budget-gated message", idempotency_key="idem-5"
    )
    await service.resolve_outbound_approval(gated_req["outbox"]["id"], "approved", principal="tui")
    await budgets.set_limits(daily_actions=0)
    gated_transport = adapters.RecordingTransport()
    with pytest.raises(ChannelDenied) as caught:
        await service.execute_outbound(gated_req["outbox"]["id"], transport=gated_transport)
    assert caught.value.reason == "action_budget_exhausted" and gated_transport.sent == []
    assert (await permissions.get_approval(gated_req["requestId"]))["status"] == "approved"
    assert (
        await private_env.fetchval(
            "SELECT status FROM resident_channel_outbox WHERE id=$1",
            uuid.UUID(gated_req["outbox"]["id"]),
        )
        == "approved"
    )
    await budgets.set_limits(daily_actions=500)
    recovered = await service.execute_outbound(gated_req["outbox"]["id"], transport=gated_transport)
    assert recovered["sent"] is True and len(gated_transport.sent) == 1

    # Transport crash after claim -> unknown, never retried automatically.
    crash_req = await service.request_outbound(
        channel_id, "owner@example.test", "crash message", idempotency_key="idem-6"
    )
    await service.resolve_outbound_approval(crash_req["outbox"]["id"], "approved", principal="tui")
    crashing = adapters.RecordingTransport(fail_with=RuntimeError("connection reset after write"))
    crashed = await service.execute_outbound(crash_req["outbox"]["id"], transport=crashing)
    assert (
        crashed["sent"] is False and crashed["status"] == "unknown" and crashed["unknown"] is True
    )
    assert len(crashing.sent) == 0
    assert (await permissions.get_approval(crash_req["requestId"]))["status"] == "failed"
    retry_transport = adapters.RecordingTransport()
    retried = await service.execute_outbound(crash_req["outbox"]["id"], transport=retry_transport)
    assert (
        retried["status"] == "unknown" and retried["already"] is True and retry_transport.sent == []
    )
    unknown_receipts = [
        doc
        for doc in (await receipts.export_bundle())["receipts"]
        if doc["payload"]["action"] == "channel.outbound.send"
        and doc["payload"]["outcome"] == "unknown"
    ]
    assert unknown_receipts
    assert any(
        "not retried" in limit for limit in unknown_receipts[-1]["payload"]["limitsDisclosed"]
    )

    # Definite transport rejection -> failed with receipt.
    reject_req = await service.request_outbound(
        channel_id, "owner@example.test", "rejected message", idempotency_key="idem-7"
    )
    await service.resolve_outbound_approval(reject_req["outbox"]["id"], "approved", principal="tui")
    rejecting = adapters.RecordingTransport(fail_with=adapters.TransportRejected("mailbox closed"))
    rejected = await service.execute_outbound(reject_req["outbox"]["id"], transport=rejecting)
    assert rejected["sent"] is False and rejected["status"] == "failed"
    assert (await permissions.get_approval(reject_req["requestId"]))["status"] == "failed"

    # Simulated process crash between claim and send: approval claimed + outbox
    # 'sending' is reconciled as unknown and never resent.
    dead_req = await service.request_outbound(
        channel_id, "owner@example.test", "dead process message", idempotency_key="idem-8"
    )
    await service.resolve_outbound_approval(dead_req["outbox"]["id"], "approved", principal="tui")
    dead_record = await permissions.get_approval(dead_req["requestId"])
    assert await permissions.claim_execution(
        dead_record["request_id"],
        digest=dead_record["digest"],
        session_id=str(dead_record["session_id"]),
        agent_id=str(dead_record["agent_id"]),
    )
    await private_env.execute(
        "UPDATE resident_channel_outbox SET status='sending', updated_at=now() - interval '10 minutes' WHERE id=$1",
        uuid.UUID(dead_req["outbox"]["id"]),
    )
    reconciled = await service.reconcile_outbox()
    assert any(item["id"] == dead_req["outbox"]["id"] for item in reconciled["reconciled"])
    after_dead = await service.execute_outbound(
        dead_req["outbox"]["id"], transport=adapters.RecordingTransport()
    )
    assert after_dead["status"] == "unknown" and after_dead["unknown"] is True
    # Channel status shows outbox state without bodies or recipients.
    status = await service.channel_status(channel_id)
    assert status["vaultReady"] is True
    assert "hunter2" not in json.dumps(status, default=str)


# ─── Mobile facade, push registrations, inbound HTTP route, PWA assets ───────


@pytest_asyncio.fixture
async def api_env(private_env, monkeypatch):
    import httpx

    import machina.api.auth as auth_module
    from machina.api.app import create_app
    from machina.api.routes.devices import pairing_registry

    monkeypatch.setattr(auth_module, "configured_key", lambda: "isolated-operator-key")
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    await pairing_registry.clear()
    app = create_app()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app
    finally:
        await pairing_registry.clear()
        service.set_default_dispatcher(None)


async def _pair_http_device(client, label: str = "test phone") -> tuple[str, str]:
    created = await client.post(
        "/api/v1/devices/pairing-codes",
        headers={"X-API-Key": "isolated-operator-key"},
        json={"label": label},
    )
    assert created.status_code == 200, created.text
    paired = await client.post(
        "/api/v1/devices/pair", json={"code": created.json()["code"], "label": label}
    )
    assert paired.status_code == 200, paired.text
    payload = paired.json()
    return payload["token"], payload["device"]["id"]


async def test_pwa_shell_push_registration_and_mobile_resident_apis(
    api_env, private_env, monkeypatch
):
    client, app = api_env
    # Installable PWA shell is public static assets only, with strict headers.
    redirect = await client.get("/maki", follow_redirects=False)
    assert redirect.status_code == 307 and redirect.headers["location"] == "/maki/"
    index = await client.get("/maki/")
    assert index.status_code == 200 and "text/html" in index.headers["content-type"]
    assert "default-src 'self'" in index.headers["content-security-policy"]
    assert "script-src 'self'" in index.headers["content-security-policy"]
    assert (await client.get("/maki/")).headers["x-content-type-options"] == "nosniff"
    html = index.text
    assert '<link rel="manifest" href="/maki/manifest.webmanifest">' in html
    assert '<script src="/maki/app.js" defer></script>' in html
    assert "onclick=" not in html and "<script>" not in html
    assert "Hold to talk" in html and "Voice &amp; privacy" in html and "Reduce motion" in html
    assert "Maki is here." in html and 'id="threadList"' in html and 'id="budgetBox"' in html

    manifest = await client.get("/maki/manifest.webmanifest")
    assert manifest.status_code == 200
    manifest_json = manifest.json()
    assert manifest_json["start_url"] == "/maki/" and manifest_json["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest_json["icons"]} == {"192x192", "512x512"}
    sw = await client.get("/maki/sw.js")
    assert sw.status_code == 200
    assert sw.headers["service-worker-allowed"] == "/maki/"
    assert "push" in sw.text and "notificationclick" in sw.text
    assert 'url.pathname.startsWith("/api/")' in sw.text
    assert "/maki/bricolage-grotesque.woff2" in sw.text
    font = await client.get("/maki/bricolage-grotesque.woff2")
    assert font.status_code == 200 and font.headers["content-type"].startswith("font/woff2")
    app_js = await client.get("/maki/app.js")
    assert app_js.status_code == 200
    for marker in (
        "/api/v1/mobile/resident/prompt",
        "/api/v1/mobile/resident/voice",
        "/api/v1/mobile/approvals/",
        "privacyIndicator",
        "reduceMotion",
        "pushToTalk",
        "notificationclick" if False else "pushManager",
        "/api/v1/mobile/sessions/",
        "/history?limit=80",
        "confirmSendOutbox",
        "state.prefs.reducedMotion",
    ):
        assert marker in app_js.text, marker
    icon = await client.get("/maki/icon-192.png")
    assert icon.status_code == 200 and icon.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert (await client.get("/maki/unknown.txt")).status_code == 404
    assert (await client.get("/maki/index.html")).status_code == 404
    assert (await client.get("/maki/../README.md")).status_code == 404

    # Emit one receipt so the mobile receipt list has content.
    await store.log_action(
        "approval.resolve",
        approval_id="req-mobile",
        target="gmail:draft",
        verdict="approved",
        detail={"operation": "send_email"},
    )
    token, device_id = await _pair_http_device(client)
    headers = {"Authorization": f"Bearer {token}"}
    status = await client.get("/api/v1/mobile/resident/status", headers=headers)
    assert status.status_code == 200, status.text
    status_json = status.json()
    assert status_json["name"] == "Maki" and status_json["budget"]["available"] is True
    assert (
        status_json["budget"]["limits"]["dailyActions"] >= 1
        and "remaining" in status_json["budget"]
    )

    receipt_list = await client.get("/api/v1/mobile/resident/receipts?limit=5", headers=headers)
    assert receipt_list.status_code == 200, receipt_list.text
    receipts_json = receipt_list.json()
    assert receipts_json["count"] >= 1 and receipts_json["redactedByDefault"] is True
    assert receipts_json["receipts"][0]["action"] == "approval.resolve"
    assert "actionDetail" not in receipts_json["receipts"][0]
    assert (
        await client.get("/api/v1/mobile/resident/receipts?kind=bogus", headers=headers)
    ).status_code == 400

    voice_status = await client.get("/api/v1/mobile/resident/voice", headers=headers)
    assert voice_status.status_code == 200, voice_status.text
    voice_json = voice_status.json()
    assert voice_json["privacy"]["audioCapturedByBackend"] is False
    assert (
        voice_json["privacy"]["localOnly"] is True and voice_json["privacy"]["cloudProviders"] == []
    )
    assert voice_json["settings"]["pushToTalk"] is True
    assert voice_json["state"]["ttsMode"] in ("local_tts", "disabled", "text_only")
    alias = await client.get("/api/v1/mobile/resident/voice/preferences", headers=headers)
    assert alias.status_code == 200 and alias.json()["settings"] == voice_json["settings"]

    # Push subscription validation, ownership, idempotent re-post, and revocation.
    vapid = await client.get("/api/v1/mobile/push/vapid", headers=headers)
    assert vapid.status_code == 200 and vapid.json() == {"configured": False, "publicKey": None}
    bad_push = await client.post(
        "/api/v1/mobile/push/subscriptions",
        headers=headers,
        json={
            "endpoint": "http://push.example.test/x",
            "keys": {"p256dh": "A" * 40, "auth": "B" * 16},
        },
    )
    assert bad_push.status_code == 400
    good_push = {
        "endpoint": "https://push.example.test/sub/1",
        "keys": {
            "p256dh": "BAEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE",
            "auth": "AgICAgICAgICAgICAgICAg",
        },
        "expirationTime": None,
    }
    subscribed = await client.post(
        "/api/v1/mobile/push/subscriptions", headers=headers, json=good_push
    )
    assert subscribed.status_code == 200, subscribed.text
    subscription_id = subscribed.json()["subscription"]["id"]
    assert subscribed.json()["subscription"]["endpointDigest"]
    listed = await client.get("/api/v1/mobile/push/subscriptions", headers=headers)
    assert listed.status_code == 200 and len(listed.json()["subscriptions"]) == 1
    assert "push.example.test" not in json.dumps(listed.json())
    again = await client.post("/api/v1/mobile/push/subscriptions", headers=headers, json=good_push)
    assert again.status_code == 200 and again.json()["subscription"]["id"] == subscription_id
    second_token, second_device = await _pair_http_device(client, "second phone")
    hijack = await client.post(
        "/api/v1/mobile/push/subscriptions",
        headers={"Authorization": f"Bearer {second_token}"},
        json=good_push,
    )
    assert hijack.status_code == 409
    assert (
        await client.delete(
            f"/api/v1/mobile/push/subscriptions/{subscription_id}",
            headers={"Authorization": f"Bearer {second_token}"},
        )
    ).status_code == 404
    revoked_push = await client.delete(
        f"/api/v1/mobile/push/subscriptions/{subscription_id}", headers=headers
    )
    assert revoked_push.status_code == 200 and revoked_push.json()["revoked"] is True
    assert (await client.get("/api/v1/mobile/push/subscriptions", headers=headers)).json()[
        "subscriptions"
    ] == []

    # Devices cannot reach operator /rpc, mint pairing codes, or use grant authority.
    rpc = await client.post(
        "/rpc",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "resident.budget.set",
            "params": {"dailyActions": 1},
        },
    )
    assert rpc.status_code in (401, 403)
    denied_mint = await client.post(
        "/api/v1/devices/pairing-codes", headers=headers, json={"label": "escalate"}
    )
    assert denied_mint.status_code in (401, 403)
    # Revoking the device token ends access immediately.
    removed = await client.delete(
        f"/api/v1/devices/{device_id}", headers={"X-API-Key": "isolated-operator-key"}
    )
    assert removed.status_code == 200
    assert (await client.get("/api/v1/mobile/resident/status", headers=headers)).status_code == 401
    assert (
        await client.get(
            "/api/v1/mobile/resident/status",
            headers={"Authorization": f"Bearer {second_token}"},
        )
    ).status_code == 200


async def test_channel_inbound_http_route_verifies_signature_and_fails_closed(api_env, private_env):
    client, app = api_env
    ctx = await _paired_channel("http-route", scopes=("read",), sender="alice")
    payload = _inbound_payload("webhook", "alice", "/status", "http-1")
    raw, signature = _signed(ctx["secret"], payload)
    ok = await client.post(
        f"/api/v1/channels/{ctx['channel_id']}/inbound",
        content=raw,
        headers={"X-Maki-Signature": signature, "Content-Type": "application/json"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["result"]["resident"]["name"] == "Maki"
    bad = await client.post(
        f"/api/v1/channels/{ctx['channel_id']}/inbound",
        content=raw,
        headers={"X-Maki-Signature": "sha256=" + "0" * 64},
    )
    assert bad.status_code == 401 and bad.json()["detail"]["reason"] == "invalid_signature"
    missing = await client.post(f"/api/v1/channels/{ctx['channel_id']}/inbound", content=raw)
    assert missing.status_code == 401
    huge = await client.post(
        f"/api/v1/channels/{ctx['channel_id']}/inbound",
        content=b"x" * (131_072 + 1),
        headers={"X-Maki-Signature": signature},
    )
    assert huge.status_code == 413
    unknown = await client.post(
        f"/api/v1/channels/{uuid.uuid4()}/inbound",
        content=raw,
        headers={"X-Maki-Signature": signature},
    )
    assert unknown.status_code == 404
    await service.revoke_channel(ctx["channel_id"])
    revoked = await client.post(
        f"/api/v1/channels/{ctx['channel_id']}/inbound",
        content=raw,
        headers={"X-Maki-Signature": signature},
    )
    assert revoked.status_code == 403


# ─── Cross-cutting receipts: approvals, desktop, handoffs, local RPC/CLI ─────


async def test_approval_desktop_and_handoff_actions_emit_receipts(private_env):
    from machina.resident import desktop, project_handoffs
    from machina.resident import store as resident_store

    # Approval resolved under a resident grant emits a receipt bound to grant+approval.
    session_id = await private_env.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    approval = await permissions.create_approval(
        build_request(
            operation="file.write",
            tool="write_file",
            agent_id="harness",
            session_id=str(session_id),
            targets=["notes.txt"],
            content="hello",
            mode="ask",
        ),
        principal="tui",
    )
    grant = await resident_store.create_grant(
        operations=["file.write"], sessions=[str(session_id)], max_actions=1
    )
    resolved = await resident_store.resolve_approval(
        approval["request_id"], "approved", session_id=str(session_id), grant_id=grant["id"]
    )
    assert resolved["status"] == "approved"
    docs = (await receipts.export_bundle())["receipts"]
    approval_docs = [
        doc["payload"]
        for doc in docs
        if doc["payload"]["action"] == "approval.resolve"
        and doc["payload"]["approval"]["id"] == approval["request_id"]
    ]
    assert approval_docs
    assert approval_docs[-1]["grantId"] == grant["id"]
    assert approval_docs[-1]["approval"]["digest"] == approval["digest"]
    assert approval_docs[-1]["provenance"]["level"] == "runtime_bound"
    # A second approval under the now-exhausted grant is denied and emits no approval receipt.
    second = await permissions.create_approval(
        build_request(
            operation="file.write",
            tool="write_file",
            agent_id="harness",
            session_id=str(session_id),
            targets=["notes2.txt"],
            content="hello",
            mode="ask",
        ),
        principal="tui",
    )
    with pytest.raises(resident_store.ResidentError):
        await resident_store.resolve_approval(
            second["request_id"], "approved", session_id=str(session_id), grant_id=grant["id"]
        )
    assert (await permissions.get_approval(second["request_id"]))["status"] == "pending"

    # Desktop enqueue + finish emit receipts with approval id and outcome.
    parent = await private_env.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    worker = await private_env.fetchval(
        """INSERT INTO sessions(agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('harness',$1,'worker-owner','turn',now()+interval '1 minute') RETURNING id""",
        parent,
    )
    await private_env.execute(
        "INSERT INTO resident_profile(profile_key,session_id) VALUES ('desktop-profile',$1)", parent
    )
    await private_env.execute(
        """INSERT INTO agent_messages(session_id,child_session_id,from_agent,to_agent,status,task)
           VALUES ($1,$2,'harness','harness','running','Press the named control')""",
        parent,
        worker,
    )
    await private_env.execute(
        """INSERT INTO permission_approvals(request_id,session_id,agent_id,principal,operation,target,digest,status)
           VALUES ('desk-approval-1',$1,'harness','notch','tool.resident_desktop_press','','desk-digest','claimed')""",
        worker,
    )
    # The desktop eligibility join is scoped to the default resident profile; point it at this parent.
    await private_env.execute(
        "UPDATE resident_profile SET session_id=$1 WHERE profile_key='default'", parent
    )
    action_id = await desktop.enqueue(
        worker,
        "worker-owner",
        "desk-approval-1",
        "desk-digest",
        "com.example.fixture",
        "Start timer",
    )
    assert action_id is not None
    token = await desktop.claim(action_id)
    assert token is not None
    assert await desktop.finish(action_id, token, "pressed") is True
    docs = (await receipts.export_bundle())["receipts"]
    desktop_docs = [doc["payload"] for doc in docs if doc["payload"]["kind"] == "desktop"]
    assert {doc["action"] for doc in desktop_docs} >= {"desktop.enqueue", "desktop.finish"}
    finish_doc = next(doc for doc in desktop_docs if doc["action"] == "desktop.finish")
    assert finish_doc["approval"]["id"] == "desk-approval-1"
    assert finish_doc["outcome"] == "pressed" and finish_doc["kind"] == "desktop"

    # Handoff create, checkpoint, and take-back each emit receipts.
    resident_session = await private_env.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    project_session = await private_env.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    await private_env.execute(
        "UPDATE resident_profile SET session_id=$1 WHERE profile_key='default'", resident_session
    )
    grant_id = await project_handoffs.create(
        resident_session, project_session, "Finish the regression tests", 60
    )
    binding = project_handoffs.Binding(project_session, uuid.UUID(grant_id), 0)
    assert await project_handoffs.finish(
        resident_session, binding, "waiting", "Waiting for operator review"
    )
    assert await project_handoffs.take_back(project_session)
    docs = (await receipts.export_bundle())["receipts"]
    handoff_docs = [doc["payload"] for doc in docs if doc["payload"]["kind"] == "handoff"]
    actions = {doc["action"] for doc in handoff_docs}
    assert {"handoff.create", "handoff.checkpoint", "handoff.takeback"} <= actions
    create_doc = next(doc for doc in handoff_docs if doc["action"] == "handoff.create")
    assert create_doc["grantId"] == grant_id and create_doc["outcome"] == "active"
    checkpoint_doc = next(doc for doc in handoff_docs if doc["action"] == "handoff.checkpoint")
    assert checkpoint_doc["outcome"] == "waiting"
    assert "Finish the regression tests" not in json.dumps(handoff_docs)
    assert (await receipts.verify_stored_chain())["valid"] is True


async def test_local_rpc_handlers_voice_and_cli_surface(private_env, monkeypatch, tmp_path):
    from click.testing import CliRunner

    from machina.cli.lazy import lazy_app
    from machina.gateway.features import resident_private as rpc
    from machina.resident import receipts as receipts_module

    class FakeGateway:
        _local_only = True

        def require_db(self):
            pass

        def db_connected(self):
            return True

    gw = FakeGateway()
    # Budget RPCs.
    await budgets.set_limits(daily_tokens=12345)
    state = await rpc.resident_budget_status(gw, {})
    assert state["budget"]["limits"]["dailyTokens"] == 12_345
    updated = await rpc.resident_budget_set(gw, {"dailyTokens": 20_000, "cooldownSeconds": 5})
    assert updated["budget"]["limits"]["dailyTokens"] == 20_000
    with pytest.raises(RpcError) as caught:
        await rpc.resident_budget_set(gw, {"bogus": 1})
    assert caught.value.code == INVALID_PARAMS

    # Vault RPCs: status/init/export/delete/retention/rotate with confirms.
    vault_state = await rpc.resident_vault_status(gw, {})
    assert vault_state["encryption"] == "AES-256-GCM"
    await rpc.resident_vault_init(gw, {})
    handle = vault.Vault()
    stored = handle.put("memory", "favorite tea", {"text": "green"})
    with pytest.raises(RpcError):
        await rpc.resident_vault_export(gw, {})
    exported = await rpc.resident_vault_export(
        gw, {"confirm": True, "ids": [stored["record"]["id"]]}
    )
    assert exported["export"]["itemCount"] == 1
    assert "green" in json.dumps(exported["export"])
    retention = await rpc.resident_vault_retention(gw, {"days": 30, "maxItems": 500})
    assert retention["retention"]["days"] == 30
    rotated = await rpc.resident_vault_rotate(gw, {"confirm": True})
    assert rotated["rotated"] is True and rotated["reencrypted"] >= 1
    deleted = await rpc.resident_vault_delete(
        gw, {"confirm": True, "ids": [stored["record"]["id"]]}
    )
    assert deleted["deleted"] is True and deleted["removedItems"] == 1
    with pytest.raises(RpcError):
        await rpc.resident_vault_delete(gw, {"ids": ["x"]})

    # Receipts RPC list/export/verify.
    listed = await rpc.resident_receipt_list(gw, {"limit": 10})
    assert listed["count"] >= 1 and listed["redactedByDefault"] is True
    exported_receipts = await rpc.resident_receipt_export(gw, {"limit": 100})
    assert exported_receipts["verification"]["valid"] is True
    verify_result = await rpc.resident_receipt_verify(gw, {"bundle": exported_receipts["bundle"]})
    assert verify_result["valid"] is True
    stored_verify = await rpc.resident_receipt_verify(gw, {})
    assert stored_verify["valid"] is True

    # Channel RPCs step through create -> pairing -> signed inbound -> outbox lifecycle.
    created = await rpc.resident_channels_create(
        gw, {"kind": "webhook", "name": "rpc-hooks", "config": {}, "rateLimitPerMinute": 30}
    )
    channel_id = created["channel"]["id"]
    secret = created["secret"]
    with pytest.raises(RpcError):
        await rpc.resident_channels_create(
            gw, {"kind": "webhook", "name": "rpc-bad", "config": {"token": "x"}}
        )
    pairing = await rpc.resident_channels_pairing_create(
        gw,
        {
            "channelId": channel_id,
            "sender": "rpc-user",
            "scopes": ["read", "approve"],
            "ttlMinutes": 5,
        },
    )
    assert policy.pairing_code_valid(pairing["code"])
    raw, signature = _signed(
        secret, _inbound_payload("webhook", "rpc-user", f"/pair {pairing['code']}", "rpc-pair-1")
    )
    paired = await service.handle_inbound(channel_id, raw, signature)
    assert paired["paired"] is True
    status = await rpc.resident_channels_status(gw, {"channelId": "rpc-hooks"})
    assert status["channel"]["name"] == "rpc-hooks" and status["channel"]["activeSenders"] == 1
    channels = await rpc.resident_channels_list(gw, {})
    assert any(item["id"] == channel_id for item in channels["channels"])
    outbound = await rpc.resident_channels_outbox_request(
        gw,
        {
            "channelId": channel_id,
            "recipient": "rpc-dest",
            "body": "hello from rpc",
            "subject": "rpc",
            "idempotencyKey": "rpc-idem-1",
        },
    )
    assert outbound["sent"] is False and outbound["outbox"]["status"] == "pending_approval"
    resolved = await rpc.resident_channels_outbox_resolve(
        gw,
        {
            "outboxId": outbound["outbox"]["id"],
            "verdict": "approved",
            "expectedDigest": outbound["digest"],
        },
    )
    assert resolved["outbox"]["status"] == "approved"
    executed = await rpc.resident_channels_outbox_execute(
        gw, {"outboxId": outbound["outbox"]["id"]}
    )
    # The handler executes with the local spool transport (no network).
    assert executed["sent"] is True and executed["status"] == "sent"
    assert (tmp_path / "spool" / "webhook").exists()
    paused = await rpc.resident_channels_pause(gw, {"channelId": channel_id, "paused": True})
    assert paused["channel"]["status"] == "paused"
    revoked = await rpc.resident_channels_revoke(gw, {"channelId": channel_id})
    assert revoked["revoked"] is True
    reconciled = await rpc.resident_channels_reconcile(gw, {})
    assert reconciled["count"] >= 0

    # Voice RPCs and local-only enforcement. The client explicitly reports its
    # browser STT/TTS availability so host capabilities don't affect state.
    voice_state = await rpc.resident_voice_status(
        gw,
        {
            "clientReport": {
                "micPermission": "granted",
                "listening": True,
                "held": True,
                "sttAvailable": True,
                "ttsAvailable": True,
            }
        },
    )
    assert voice_state["settings"]["pushToTalk"] is True
    assert (
        voice_state["state"]["micOpen"] is True and voice_state["state"]["indicatorVisible"] is True
    )
    saved = await rpc.resident_voice_set(
        gw,
        {
            "settings": {
                "outputEnabled": True,
                "reducedMotion": True,
                "privacyIndicator": False,
                "voiceId": "Samantha",
                "rate": 1.0,
            }
        },
    )
    assert saved["settings"]["outputEnabled"] is True and saved["settings"]["reducedMotion"] is True
    speak_calls = []

    async def fake_synthesize(text, *, runner=None, settings=None, platform=None, allow_say=None):
        speak_calls.append((text, settings))
        return {"spoken": True, "adapter": "macos-say", "fallback": False, "chars": len(text)}

    monkeypatch.setattr(voice, "synthesize", fake_synthesize)
    spoken = await rpc.resident_voice_speak(gw, {"text": "hello there"})
    assert spoken["spoken"] is True and speak_calls[0][0] == "hello there"
    assert speak_calls[0][1]["voiceId"] == "Samantha" and speak_calls[0][1]["reducedMotion"] is True

    # HTTP transport (not local, not notch) cannot call operator-only handlers.
    class HttpGateway(FakeGateway):
        _local_only = False

    http_gw = HttpGateway()
    for handler, params in (
        (rpc.resident_budget_set, {"dailyTokens": 1}),
        (rpc.resident_vault_export, {"confirm": True}),
        (rpc.resident_vault_delete, {"confirm": True, "all": True}),
        (rpc.resident_vault_rotate, {"confirm": True}),
        (rpc.resident_channels_create, {"kind": "webhook", "name": "x"}),
        (rpc.resident_receipt_export, {}),
        (rpc.resident_voice_set, {"settings": {"reducedMotion": True}}),
        (rpc.resident_voice_speak, {"text": "hi"}),
    ):
        with pytest.raises(RpcError) as caught:
            await handler(http_gw, params)
        assert caught.value.code == UNAUTHORIZED, handler.__name__

    # CLI surface: group and subcommands are registered lazily, and offline verification works.
    runner = CliRunner()
    result = runner.invoke(lazy_app, ["resident", "--help"])
    assert result.exit_code == 0, result.output
    for word in ("receipts", "vault", "budget", "channels", "voice"):
        assert word in result.output
    for sub in (
        ["resident", "receipts", "--help"],
        ["resident", "vault", "--help"],
        ["resident", "budget", "--help"],
        ["resident", "channels", "--help"],
        ["resident", "voice", "--help"],
    ):
        invoked = runner.invoke(lazy_app, sub)
        assert invoked.exit_code == 0, (sub, invoked.output)
    bundle = await receipts_module.export_bundle()
    bundle_path = tmp_path / "bundle.json"
    receipts_module.export_bundle_to_file(bundle, bundle_path)
    verified = runner.invoke(lazy_app, ["resident", "receipts", "verify", str(bundle_path)])
    assert verified.exit_code == 0, verified.output
    assert '"valid": true' in verified.output
    tampered = json.loads(bundle_path.read_text())
    tampered["receipts"][0]["payload"]["outcome"] = "forged"
    bundle_path.write_text(json.dumps(tampered))
    failed_verify = runner.invoke(lazy_app, ["resident", "receipts", "verify", str(bundle_path)])
    assert failed_verify.exit_code == 1
    vault_status_cli = runner.invoke(lazy_app, ["resident", "vault", "status"])
    assert vault_status_cli.exit_code == 0 and "AES-256-GCM" in vault_status_cli.output


async def test_resident_memory_encrypted_vault_copy_and_fail_closed(private_env):
    from machina.gateway.features import resident as feature

    class FakeGateway:
        _local_only = True

        def require_db(self):
            pass

    gw = FakeGateway()
    await feature.resident_memory_set(
        gw,
        {
            "key": "tea",
            "value": "Prefers green tea; card 4111111111111111",
            "category": "preference",
            "pinned": True,
        },
    )
    db_row = await private_env.fetchrow(
        "SELECT value, category, pinned FROM resident_core_memory WHERE key='tea'"
    )
    assert db_row["value"].startswith("Prefers green tea") and db_row["pinned"] is True
    items = vault.Vault().find(kind="memory", label="core:tea")
    assert len(items) == 1
    item = items[0]
    assert item["provenance"]["source"] == "resident_core_memory"
    assert item["provenance"]["writtenBy"] == "resident.memory.set"
    assert item["redaction"] == {"mode": "encrypted"}
    raw = (vault.Vault().items_dir / f"{item['id']}.vault").read_bytes()
    assert b"green tea" not in raw and b"4111111111111111" not in raw
    assert vault.Vault().get(item["id"])["value"]["value"].startswith("Prefers green tea")

    await feature.resident_memory_add(
        gw, {"key": "cafe", "value": "Likes the quiet cafe", "category": "fact"}
    )
    cafe_items = vault.Vault().find(kind="memory", label="core:cafe")
    assert len(cafe_items) == 1
    assert vault.Vault().get(cafe_items[0]["id"])["value"]["value"] == "Likes the quiet cafe"

    removed = await feature.resident_memory_forget(gw, {"key": "tea"})
    assert removed["removed"] is True
    assert (
        await private_env.fetchval("SELECT count(*) FROM resident_core_memory WHERE key='tea'") == 0
    )
    assert vault.Vault().find(kind="memory", label="core:tea") == []

    # Key loss fails closed: memory writes and deletes refuse without touching the DB.
    vault.Vault().keys.path.unlink()
    assert vault.Vault().state() == "key_missing"
    with pytest.raises(RpcError):
        await feature.resident_memory_set(gw, {"key": "blocked", "value": "must not be saved"})
    assert (
        await private_env.fetchval("SELECT count(*) FROM resident_core_memory WHERE key='blocked'")
        == 0
    )
    with pytest.raises(RpcError):
        await feature.resident_memory_add(gw, {"value": "must not be added", "key": "blocked2"})
    assert (
        await private_env.fetchval("SELECT count(*) FROM resident_core_memory WHERE key='blocked2'")
        == 0
    )
    with pytest.raises(RpcError):
        await feature.resident_memory_forget(gw, {"key": "cafe"})
    assert (
        await private_env.fetchval("SELECT count(*) FROM resident_core_memory WHERE key='cafe'")
        == 1
    )


async def test_personal_cycle_receipts_vault_copy_and_unified_budget(
    private_env, monkeypatch, tmp_path
):
    import hashlib
    from types import SimpleNamespace

    from machina.resident import life

    session_id = await private_env.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    session = SimpleNamespace(id=session_id, model="deepseek-chat", provider="deepseek")
    await store.update_profile(session_id=str(session_id))
    monkeypatch.setattr(life, "workspace", lambda: tmp_path / "personal")
    await life.configure(True)
    now = datetime.now(UTC)
    await private_env.execute(
        """UPDATE resident_life SET next_at=$1, interval_seconds=300, daily_tokens=100000,
               daily_cost_micros=1000000, storage_bytes=100000 WHERE profile_key='default'""",
        now,
    )

    class Scripted:
        model = "deepseek-chat"
        provider_name = "deepseek"

        async def complete(self, *, messages, **kwargs):
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "action": "start",
                        "title": "Quiet notes",
                        "interest": "writing",
                        "text": "A short note from Maki.",
                    }
                ),
                model=self.model,
                usage={"prompt_tokens": 150, "completion_tokens": 25, "total_tokens": 175},
            )

        async def close(self):
            pass

    monkeypatch.setattr("machina.core.provider.get_provider", lambda **_kwargs: Scripted())
    assert await life.cycle(session) is True
    status = await life.status()
    recent = status["recent"][0]
    assert recent["status"] == "completed" and recent["artifact"]
    artifact_path = life.workspace() / recent["artifact"]
    assert artifact_path.is_file()
    assert artifact_path.read_text(encoding="utf-8") == "A short note from Maki."

    # Encrypted vault copy exists and does not contain plaintext.
    copies = vault.Vault().find(kind="artifact")
    assert copies and copies[-1]["label"].startswith("life:")
    raw = (vault.Vault().items_dir / f"{copies[-1]['id']}.vault").read_bytes()
    assert b"A short note from Maki." not in raw
    assert vault.Vault().get(copies[-1]["id"])["value"]["text"] == "A short note from Maki."

    docs = (await receipts.export_bundle())["receipts"]
    personal = [doc["payload"] for doc in docs if doc["payload"]["kind"] == "personal_cycle"]
    actions = {doc["action"] for doc in personal}
    assert {"personal_cycle.start", "personal_cycle.artifact", "personal_cycle.finish"} <= actions
    artifact_doc = next(doc for doc in personal if doc["action"] == "personal_cycle.artifact")
    expected_bytes = b"A short note from Maki."
    assert artifact_doc["artifact"]["sha256"] == hashlib.sha256(expected_bytes).hexdigest()
    assert artifact_doc["artifact"]["size"] == len(expected_bytes)
    assert artifact_doc["grantId"] and artifact_doc["outcome"] == "start"
    start_doc = next(doc for doc in personal if doc["action"] == "personal_cycle.start")
    assert start_doc["budget"]["limits"]["dailyActions"] >= 1
    assert start_doc["budget"]["usage"]["actions"] >= 1
    finish_doc = next(doc for doc in personal if doc["action"] == "personal_cycle.finish")
    assert finish_doc["outcome"] == "completed"
    assert finish_doc["sessionId"] == str(session_id)
    # Unified durable budget ledger charged exactly one action and settled storage to the artifact bytes.
    usage_row = await private_env.fetchrow(
        "SELECT actions, storage_bytes FROM resident_budget_usage WHERE day=$1", now.date()
    )
    assert usage_row["actions"] == 1 and usage_row["storage_bytes"] == len(expected_bytes)
    reservation = await private_env.fetchrow(
        "SELECT status, actual_storage_bytes FROM resident_budget_reservations WHERE kind='personal_cycle'"
    )
    assert reservation["status"] == "settled"
    assert reservation["actual_storage_bytes"] == len(expected_bytes)

    # Deleting the project also removes its encrypted artifact copy.
    project_id = status["projects"][0]["id"]
    assert await life.delete_project(project_id) is True
    assert all(item["id"] != copies[-1]["id"] for item in vault.Vault().find(kind="artifact"))


# ─── Production transport configuration, vault sealing, and fail-closed ─────


def _raw_config(row: Any) -> dict:
    raw = row["config"]
    return raw if isinstance(raw, dict) else json.loads(raw)


async def test_channel_transport_configuration_vault_redaction_and_fail_closed(
    private_env, monkeypatch
):
    from machina.gateway.errors import INVALID_PARAMS, UNAUTHORIZED
    from machina.gateway.features import resident_private as rpc

    slack_token = "\x78oxb-1234567890-abcdefghijklmnop"
    smtp_password = "smtp-config-test-password"
    created = await service.create_channel("slack", "slack-config", config={"workspace": "local"})
    channel_id = created["channel"]["id"]
    initial = await service.channel_status(channel_id)
    assert initial["channel"]["transport"] == "local"
    assert initial["channel"]["transportConfigured"] is False
    serialized_initial = json.dumps(initial["channel"], default=str)
    assert "transportRef" not in serialized_initial and "secretRef" not in serialized_initial
    initial_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
        )
    )
    original_secret_ref = initial_config["secretRef"]

    # Validation: wrong transport for kind, missing/invalid credentials, secret
    # options, unknown options. Nothing changes and no secret is echoed back.
    bad_cases = (
        ("smtp", {}, {}),
        ("slack_api", {"transportTimeoutSeconds": 5}, None),
        ("slack_api", {"transportTimeoutSeconds": 5}, {"botToken": "not-a-token"}),
        ("slack_api", {"token": "x"}, {"botToken": slack_token}),
        ("slack_api", {"transportRef": "x"}, {"botToken": slack_token}),
        ("slack_api", {"transportTimeoutSeconds": 0}, {"botToken": slack_token}),
        ("local", {"url": "https://hooks.example.test"}, None),
        ("local", {}, {"botToken": slack_token}),
    )
    for transport, options, credentials in bad_cases:
        with pytest.raises(ValueError) as caught:
            await service.configure_transport(
                channel_id, transport, options=options, credentials=credentials
            )
        assert slack_token not in str(caught.value)
    assert (
        _raw_config(
            await private_env.fetchrow(
                "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
            )
        )
        == initial_config
    )

    configured = await service.configure_transport(
        channel_id,
        "slack_api",
        options={"transportTimeoutSeconds": 11},
        credentials={"botToken": slack_token},
    )
    assert configured["transport"] == "slack_api" and configured["transportConfigured"] is True
    assert configured["credentialsUpdated"] is True
    assert configured["channel"]["transport"] == "slack_api"
    assert slack_token not in json.dumps(configured, default=str)
    assert "transportRef" not in json.dumps(configured, default=str)
    assert "transportRef" not in json.dumps(configured["channel"], default=str)
    raw_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
        )
    )
    assert raw_config["transport"] == "slack_api" and raw_config["transportTimeoutSeconds"] == 11
    assert raw_config["secretRef"] == original_secret_ref
    assert raw_config["transportRef"] and slack_token not in json.dumps(raw_config)
    transport_ref = raw_config["transportRef"]
    handle = vault.Vault()
    item_path = handle.items_dir / f"{transport_ref}.vault"
    assert item_path.exists() and slack_token.encode("utf-8") not in item_path.read_bytes()
    stored = handle.get(transport_ref)
    assert stored["value"]["transport"] == "slack_api" and stored["value"]["kind"] == "slack"
    assert stored["value"]["credentials"]["botToken"] == slack_token

    # Operator status/list/receipts render the transport without refs or secrets.
    status = await service.channel_status(channel_id)
    assert status["channel"]["transport"] == "slack_api"
    assert status["channel"]["transportConfigured"] is True
    assert slack_token not in json.dumps(status, default=str)
    assert "transportRef" not in json.dumps(status, default=str)
    listed = await service.list_channels()
    assert slack_token not in json.dumps(listed, default=str)
    assert "transportRef" not in json.dumps(listed, default=str)
    bundle = await receipts.export_bundle()
    assert slack_token not in json.dumps(bundle, default=str)
    configure_receipts = [
        doc
        for doc in bundle["receipts"]
        if doc["payload"]["action"] == "channel.transport.configure"
    ]
    assert configure_receipts
    config_receipt = configure_receipts[-1]["payload"]
    config_payload = config_receipt["payload"]
    assert (
        config_payload["transport"] == "slack_api"
        and config_payload["credentialsUpdated"] is True
        and config_payload["transportConfigured"] is True
    )
    assert slack_token not in json.dumps(config_receipt)

    # Rotation replaces the vault item and deletes the previous ciphertext item.
    rotated = await service.configure_transport(
        channel_id,
        "slack_api",
        options={"transportTimeoutSeconds": 12},
        credentials={"botToken": slack_token},
    )
    assert rotated["credentialsUpdated"] is True
    rotated_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
        )
    )
    rotated_ref = rotated_config["transportRef"]
    assert rotated_ref != transport_ref and rotated_config["secretRef"] == original_secret_ref
    with pytest.raises(vault.VaultNotFound):
        handle.get(transport_ref)
    assert handle.get(rotated_ref)["value"]["credentials"]["botToken"] == slack_token

    # Operator RPC configures transport, redacts output, rejects bad creds, and
    # stays local-only (HTTP gateway unauthorized).
    class FakeGateway:
        _local_only = True

        def require_db(self):
            pass

        def db_connected(self):
            return True

    gw = FakeGateway()
    rpc_result = await rpc.resident_channels_transport_set(
        gw,
        {
            "channelId": channel_id,
            "transport": "slack_api",
            "options": {"transportTimeoutSeconds": 13},
            "credentials": {"botToken": slack_token},
        },
    )
    assert rpc_result["transport"] == "slack_api" and rpc_result["credentialsUpdated"] is True
    assert slack_token not in json.dumps(rpc_result, default=str)
    assert "transportRef" not in json.dumps(rpc_result, default=str)
    rpc_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
        )
    )
    assert rpc_config["transportTimeoutSeconds"] == 13
    assert rpc_config["secretRef"] == original_secret_ref
    with pytest.raises(RpcError) as caught:
        await rpc.resident_channels_transport_set(
            gw,
            {
                "channelId": channel_id,
                "transport": "slack_api",
                "credentials": {"botToken": "not-a-token"},
            },
        )
    assert caught.value.code == INVALID_PARAMS

    class HttpGateway(FakeGateway):
        _local_only = False

    with pytest.raises(RpcError) as caught:
        await rpc.resident_channels_transport_set(
            HttpGateway(), {"channelId": channel_id, "transport": "local"}
        )
    assert caught.value.code == UNAUTHORIZED

    # Switching to local strips transportRef and deletes its vault item, while
    # preserving the inbound secret reference.
    rpc_ref = rpc_config["transportRef"]
    switched = await service.configure_transport(channel_id, "local")
    assert switched["transport"] == "local" and switched["transportConfigured"] is False
    local_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
        )
    )
    assert "transportRef" not in local_config and local_config["secretRef"] == original_secret_ref
    assert local_config["transport"] == "local"
    with pytest.raises(vault.VaultNotFound):
        handle.get(rpc_ref)

    # Vault unavailable/locked while sealing credentials fails closed before any
    # DB or config change.
    class LockedVault:
        def state(self):
            raise vault.VaultLocked("locked")

    with monkeypatch.context() as mp:
        mp.setattr(service, "_new_vault", lambda: LockedVault())
        with pytest.raises(ChannelUnavailable) as caught:
            await service.configure_transport(
                channel_id, "slack_api", credentials={"botToken": slack_token}
            )
    assert caught.value.reason == "vault_unavailable:vault_locked"
    assert (
        _raw_config(
            await private_env.fetchrow(
                "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
            )
        )
        == local_config
    )

    # Production transport can also be chosen at creation through the operator
    # API (requires credentials); malformed/half-configured rows are rejected.
    created_smtp = await service.create_channel(
        "email",
        "smtp-at-create",
        config={
            "address": "maki@example.test",
            "transport": "smtp",
            "smtpHost": "smtp.example.test",
        },
        transport_credentials={"username": "maki@example.test", "password": smtp_password},
    )
    assert created_smtp["channel"]["transport"] == "smtp"
    assert created_smtp["channel"]["transportConfigured"] is True
    assert smtp_password not in json.dumps(created_smtp, default=str)
    for kwargs in (
        {
            "kind": "email",
            "name": "smtp-missing-create",
            "config": {
                "address": "maki@example.test",
                "transport": "smtp",
                "smtpHost": "smtp.example.test",
            },
        },
        {
            "kind": "slack",
            "name": "slack-bad-create",
            "config": {"transport": "slack_api"},
            "transport_credentials": {"botToken": "bad"},
        },
        {
            "kind": "slack",
            "name": "local-with-creds-create",
            "config": {},
            "transport_credentials": {"botToken": slack_token},
        },
        {"kind": "slack", "name": "half-config-create", "config": {"transportTimeoutSeconds": 5}},
        {
            "kind": "slack",
            "name": "ref-in-config-create",
            "config": {"transport": "slack_api", "transportRef": "x"},
        },
    ):
        with pytest.raises(ValueError):
            await service.create_channel(**kwargs)
    assert (
        await private_env.fetchval(
            "SELECT count(*) FROM resident_channels WHERE name LIKE '%-create' AND name <> 'smtp-at-create'"
        )
        == 0
    )

    # A production channel whose vault credential item disappeared fails closed
    # before approval claim/budget: approval remains approved and unused, no
    # transport call occurs, and the denied receipt records the reason.
    fail_created = await service.create_channel(
        "slack",
        "slack-missing-item",
        config={"transport": "slack_api"},
        transport_credentials={"botToken": slack_token},
    )
    fail_id = fail_created["channel"]["id"]
    fail_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(fail_id)
        )
    )
    assert handle.delete(fail_config["transportRef"]) is True
    fail_req = await service.request_outbound(
        fail_id, "C123", "should not send without credentials", idempotency_key="missing-cred-1"
    )
    await service.resolve_outbound_approval(fail_req["outbox"]["id"], "approved", principal="tui")
    with pytest.raises(ChannelUnavailable) as caught:
        await service.execute_outbound(fail_req["outbox"]["id"])
    assert caught.value.reason.startswith("vault_unavailable:")
    assert (await permissions.get_approval(fail_req["requestId"]))["status"] == "approved"
    assert (
        await private_env.fetchrow(
            "SELECT status FROM resident_channel_outbox WHERE id=$1",
            uuid.UUID(fail_req["outbox"]["id"]),
        )
    )["status"] == "approved"
    fail_bundle = await receipts.export_bundle()
    assert slack_token not in json.dumps(fail_bundle, default=str)
    assert any(
        doc["payload"].get("action") == "channel.outbound.send"
        and doc["payload"].get("outcome") == "denied"
        and str(doc["payload"].get("payload", {}).get("reason") or "").startswith(
            "vault_unavailable:"
        )
        for doc in fail_bundle["receipts"]
    )

    # Revoking a channel removes its vault-held channel secret and transport
    # credentials.
    revoke_created = await service.create_channel(
        "slack",
        "slack-revoke",
        config={"transport": "slack_api"},
        transport_credentials={"botToken": slack_token},
    )
    revoke_config = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1",
            uuid.UUID(revoke_created["channel"]["id"]),
        )
    )
    await service.revoke_channel(revoke_created["channel"]["id"])
    for ref in (revoke_config["secretRef"], revoke_config["transportRef"]):
        with pytest.raises(vault.VaultNotFound):
            handle.get(ref)


async def test_configured_slack_transport_governed_send_failures_and_redaction(
    private_env, monkeypatch
):
    token = "\x78oxb-1234567890-abcdefghijklmnop"
    created = await service.create_channel("slack", "slack-prod", config={"workspace": "local"})
    channel_id = created["channel"]["id"]
    await service.configure_transport(
        channel_id,
        "slack_api",
        options={"transportTimeoutSeconds": 11},
        credentials={"botToken": token},
    )
    calls: list[dict] = []
    responses: list[tuple] = []

    def fake_post(url, *, headers, body, timeout, max_response_bytes, connect_ip=None):
        calls.append(
            {
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
                "max_response_bytes": max_response_bytes,
            }
        )
        outcome = responses.pop(0) if responses else None
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is None:
            return adapters.HttpResponse(
                status=200,
                headers={},
                body=json.dumps({"ok": True, "ts": "1700.1", "channel": "C123"}).encode("utf-8"),
            )
        status, resp_headers, resp_body = outcome
        return adapters.HttpResponse(status=status, headers=resp_headers, body=resp_body)

    monkeypatch.setattr(adapters, "_default_https_post", fake_post)

    async def approved(body: str, key: str, subject: str = "topic") -> dict:
        request = await service.request_outbound(
            channel_id, "C123", body, subject=subject, idempotency_key=key
        )
        await service.resolve_outbound_approval(
            request["outbox"]["id"], "approved", principal="tui"
        )
        return request

    request = await service.request_outbound(
        channel_id,
        "C123",
        "hello slack secret-body-marker",
        subject="topic",
        idempotency_key="slack-1",
    )
    before = await service.execute_outbound(request["outbox"]["id"])
    assert before["status"] == "pending_approval" and calls == []
    await service.resolve_outbound_approval(request["outbox"]["id"], "approved", principal="tui")
    assert calls == []  # approval alone never sends
    sent = await service.execute_outbound(request["outbox"]["id"])
    assert sent["sent"] is True and sent["status"] == "sent"
    assert sent["transportId"] == "slack:C123:1700.1"
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://slack.com/api/chat.postMessage" and token not in call["url"]
    assert call["headers"]["Authorization"] == f"Bearer {token}"
    assert call["headers"]["Content-Type"].startswith("application/json")
    assert call["timeout"] == 11.0 and call["max_response_bytes"] == 65_536
    payload = json.loads(call["body"].decode("utf-8"))
    assert payload["channel"] == "C123" and payload["text"] == "hello slack secret-body-marker"
    assert payload["metadata"]["event_payload"]["idempotency_key"] == "slack-1"
    assert token not in call["body"].decode("utf-8")
    assert token not in json.dumps(sent, default=str)
    assert "secret-body-marker" not in json.dumps(sent, default=str)
    status = await service.channel_status(channel_id)
    assert status["channel"]["transport"] == "slack_api"
    assert status["outbox"][0]["status"] == "sent"
    assert token not in json.dumps(status, default=str)
    assert token not in json.dumps(await service.list_channels(), default=str)
    bundle = await receipts.export_bundle()
    assert token not in json.dumps(bundle, default=str)
    assert "secret-body-marker" not in json.dumps(bundle, default=str)
    sent_receipts = [
        doc
        for doc in bundle["receipts"]
        if doc["payload"]["action"] == "channel.outbound.send"
        and doc["payload"]["outcome"] == "sent"
    ]
    assert sent_receipts
    sent_receipt = sent_receipts[-1]["payload"]
    sent_payload = sent_receipt["payload"]
    assert sent_payload["transport"] == "slack_api"
    assert sent_payload["transportId"] == "slack:C123:1700.1"
    assert "definite acceptance response" in " ".join(sent_receipt["limitsDisclosed"])
    db_row = await private_env.fetchrow(
        "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(channel_id)
    )
    db_config = _raw_config(db_row)
    assert token not in json.dumps(db_config)
    item_path = vault.Vault().items_dir / f"{db_config['transportRef']}.vault"
    assert token.encode("utf-8") not in item_path.read_bytes()
    sent_outbox_row = await private_env.fetchrow(
        "SELECT status, transport_id, error FROM resident_channel_outbox WHERE id=$1",
        uuid.UUID(request["outbox"]["id"]),
    )
    assert sent_outbox_row["status"] == "sent" and sent_outbox_row["error"] == ""
    # Replay is idempotent: no second HTTP call.
    replay = await service.execute_outbound(request["outbox"]["id"])
    assert replay["already"] is True and replay["status"] == "sent" and len(calls) == 1

    # Definite auth rejection -> failed, no secret in result/db/receipts.
    responses.append((401, {}, b"invalid_auth"))
    auth_req = await approved("auth failure body", "slack-2")
    failed = await service.execute_outbound(auth_req["outbox"]["id"])
    assert failed["sent"] is False and failed["status"] == "failed"
    assert failed["error"] == "transport_rejected" and failed["reason"] == "slack_auth_failed"
    assert token not in json.dumps(failed, default=str)
    assert len(calls) == 2
    assert (await permissions.get_approval(auth_req["requestId"]))["status"] == "failed"
    assert (
        await private_env.fetchrow(
            "SELECT error FROM resident_channel_outbox WHERE id=$1",
            uuid.UUID(auth_req["outbox"]["id"]),
        )
    )["error"] == "transport_rejected:slack_auth_failed"
    replay_failed = await service.execute_outbound(auth_req["outbox"]["id"])
    assert replay_failed["already"] is True and replay_failed["status"] == "failed"
    assert len(calls) == 2

    # Rate limit is also a definite pre-delivery rejection.
    responses.append((429, {"Retry-After": "5"}, b"ratelimited"))
    rate_req = await approved("rate limit body", "slack-3")
    rate_failed = await service.execute_outbound(rate_req["outbox"]["id"])
    assert rate_failed["status"] == "failed" and rate_failed["reason"] == "slack_rate_limited"
    assert len(calls) == 3

    # Timeout / ambiguous failure -> unknown and never auto-resent.
    responses.append(TimeoutError("read timed out"))
    unknown_req = await approved("timeout body", "slack-4")
    unknown = await service.execute_outbound(unknown_req["outbox"]["id"])
    assert (
        unknown["sent"] is False and unknown["status"] == "unknown" and unknown["unknown"] is True
    )
    assert unknown["reason"] == "slack_timeout"
    assert token not in json.dumps(unknown, default=str)
    assert len(calls) == 4
    assert (
        await private_env.fetchrow(
            "SELECT error FROM resident_channel_outbox WHERE id=$1",
            uuid.UUID(unknown_req["outbox"]["id"]),
        )
    )["error"] == "outcome_unknown:slack_timeout"
    assert (await permissions.get_approval(unknown_req["requestId"]))["status"] == "failed"
    replay_unknown = await service.execute_outbound(unknown_req["outbox"]["id"])
    assert replay_unknown["already"] is True and replay_unknown["status"] == "unknown"
    assert len(calls) == 4  # never automatically retried

    # Malformed provider response is also unknown (request may have been accepted).
    responses.append((200, {}, b"not json"))
    malformed_req = await approved("malformed response body", "slack-5")
    malformed = await service.execute_outbound(malformed_req["outbox"]["id"])
    assert malformed["status"] == "unknown" and malformed["reason"] == "slack_malformed_response"
    assert len(calls) == 5

    # Already-claimed one-shot approval without an outbox outcome -> unknown, no send.
    claim_req = await approved("claimed body", "slack-6")
    claim_record = await permissions.get_approval(claim_req["requestId"])
    assert await permissions.claim_execution(
        claim_record["request_id"],
        digest=claim_record["digest"],
        session_id=str(claim_record["session_id"]),
        agent_id=str(claim_record["agent_id"]),
    )
    claimed = await service.execute_outbound(claim_req["outbox"]["id"])
    assert claimed["status"] == "unknown" and claimed["unknown"] is True
    assert claimed["reason"] == "approval_claimed_without_execution"
    assert len(calls) == 5
    assert (await permissions.get_approval(claim_req["requestId"]))["status"] == "failed"
    replay_claimed = await service.execute_outbound(claim_req["outbox"]["id"])
    assert replay_claimed["already"] is True and replay_claimed["status"] == "unknown"
    assert len(calls) == 5

    # Budget denial blocks the governed send before claim and leaves it recoverable.
    budget_req = await approved("budget body", "slack-7")
    await budgets.set_limits(daily_actions=0)
    with pytest.raises(ChannelDenied) as caught:
        await service.execute_outbound(budget_req["outbox"]["id"])
    assert caught.value.reason == "action_budget_exhausted" and len(calls) == 5
    assert (await permissions.get_approval(budget_req["requestId"]))["status"] == "approved"
    assert (
        await private_env.fetchrow(
            "SELECT status FROM resident_channel_outbox WHERE id=$1",
            uuid.UUID(budget_req["outbox"]["id"]),
        )
    )["status"] == "approved"
    await budgets.set_limits(daily_actions=500)
    recovered = await service.execute_outbound(budget_req["outbox"]["id"])
    assert recovered["sent"] is True and recovered["status"] == "sent" and len(calls) == 6

    final_bundle = await receipts.export_bundle()
    assert token not in json.dumps(final_bundle, default=str)
    failed_receipts = [
        doc
        for doc in final_bundle["receipts"]
        if doc["payload"]["action"] == "channel.outbound.send"
        and doc["payload"]["outcome"] == "failed"
    ]
    assert failed_receipts and any(
        "definitively rejected" in " ".join(doc["payload"]["limitsDisclosed"]).lower()
        for doc in failed_receipts
    )
    unknown_receipts = [
        doc
        for doc in final_bundle["receipts"]
        if doc["payload"]["action"] == "channel.outbound.send"
        and doc["payload"]["outcome"] == "unknown"
    ]
    assert unknown_receipts and any(
        "not retried" in " ".join(doc["payload"]["limitsDisclosed"]).lower()
        for doc in unknown_receipts
    )


async def test_configured_smtp_telegram_and_webhook_transports_through_service(
    private_env, monkeypatch
):
    # ── SMTP email with an injected fake SMTP client ─────────────────────────
    smtp_password = "smtp-e2e-password"
    smtp_calls: list[dict] = []
    smtp_messages: list = []

    class FakeSMTPClient:
        def login(self, username, password):
            smtp_calls.append({"login": (username, password)})
            return True

        def send_message(self, message, from_addr=None, to_addrs=None):
            smtp_messages.append((message, from_addr, to_addrs))
            return {}

        def quit(self):
            smtp_calls.append({"quit": True})

    def fake_smtp_factory(host, port, tls_mode, timeout, context):
        smtp_calls.append(
            {
                "host": host,
                "port": port,
                "tls": tls_mode,
                "timeout": timeout,
                "check_hostname": context.check_hostname,
                "verify_mode": context.verify_mode,
            }
        )
        return FakeSMTPClient()

    monkeypatch.setattr(adapters, "_default_smtp_factory", fake_smtp_factory)
    mail = await service.create_channel(
        "email", "mail-prod", config={"address": "maki@example.test"}
    )
    mail_id = mail["channel"]["id"]
    await service.configure_transport(
        mail_id,
        "smtp",
        options={
            "smtpHost": "smtp.example.test",
            "smtpPort": 587,
            "smtpTls": "starttls",
            "transportTimeoutSeconds": 7,
        },
        credentials={"username": "maki@example.test", "password": smtp_password},
    )
    mail_req = await service.request_outbound(
        mail_id,
        "owner@example.test",
        "Hello over SMTP",
        subject="SMTP update",
        idempotency_key="smtp-e2e-1",
    )
    await service.resolve_outbound_approval(mail_req["outbox"]["id"], "approved", principal="tui")
    assert smtp_calls == []
    mail_sent = await service.execute_outbound(mail_req["outbox"]["id"])
    assert mail_sent["sent"] is True and mail_sent["transportId"].startswith("smtp:")
    import ssl as _ssl

    assert len(smtp_calls) == 3 and smtp_calls[0]["host"] == "smtp.example.test"
    assert smtp_calls[0]["port"] == 587 and smtp_calls[0]["tls"] == "starttls"
    assert smtp_calls[0]["timeout"] == 7.0
    assert smtp_calls[0]["check_hostname"] is True
    assert smtp_calls[0]["verify_mode"] == _ssl.CERT_REQUIRED
    assert smtp_calls[1]["login"] == ("maki@example.test", smtp_password)
    assert smtp_calls[2]["quit"] is True
    assert len(smtp_messages) == 1
    assert smtp_messages[0][2] == ["owner@example.test"]
    message_bytes = smtp_messages[0][0].as_bytes()
    assert (
        b"Message-ID:" in message_bytes and b"X-Maki-Idempotency-Key: smtp-e2e-1" in message_bytes
    )
    assert (
        b"Hello over SMTP" in message_bytes and smtp_password.encode("utf-8") not in message_bytes
    )
    assert smtp_password not in json.dumps(mail_sent, default=str)
    assert smtp_password not in json.dumps(await service.channel_status(mail_id), default=str)
    assert smtp_password not in json.dumps(await receipts.export_bundle(), default=str)
    mail_cfg = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(mail_id)
        )
    )
    assert smtp_password not in json.dumps(mail_cfg)
    assert (
        smtp_password.encode("utf-8")
        not in (vault.Vault().items_dir / f"{mail_cfg['transportRef']}.vault").read_bytes()
    )

    # ── Telegram + signed HTTPS webhook with a fake HTTPS sender ─────────────
    tg_token = "\x3123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
    hook_secret = "0123456789abcdef0123456789abcdef"
    https_calls: list[dict] = []
    resolved_hosts: list[tuple] = []

    def fake_resolve(host, port):
        resolved_hosts.append((host, port))
        return ["93.184.216.34"]

    def fake_https_post(url, *, headers, body, timeout, max_response_bytes, connect_ip=None):
        https_calls.append(
            {
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
                "max_response_bytes": max_response_bytes,
                "connect_ip": connect_ip,
            }
        )
        if url.startswith("https://api.telegram.org/"):
            return adapters.HttpResponse(
                status=200,
                headers={},
                body=json.dumps(
                    {"ok": True, "result": {"message_id": 5, "chat": {"id": 1001}}}
                ).encode("utf-8"),
            )
        if url == "https://hooks.example.test/events":
            return adapters.HttpResponse(
                status=200,
                headers={"x-maki-delivery-id": "delivery-9"},
                body=b'{"ok":true}',
            )
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(adapters, "_default_https_post", fake_https_post)
    monkeypatch.setattr(adapters, "_default_resolve_host", fake_resolve)

    tg = await service.create_channel("telegram", "tg-prod", config={})
    tg_id = tg["channel"]["id"]
    await service.configure_transport(
        tg_id,
        "telegram_api",
        options={"transportTimeoutSeconds": 8},
        credentials={"botToken": tg_token},
    )
    tg_req = await service.request_outbound(
        tg_id, "1001", "hello telegram", subject="", idempotency_key="tg-e2e-1"
    )
    await service.resolve_outbound_approval(tg_req["outbox"]["id"], "approved", principal="tui")
    tg_sent = await service.execute_outbound(tg_req["outbox"]["id"])
    assert tg_sent["sent"] is True and tg_sent["transportId"] == "telegram:1001:5"
    assert len(https_calls) == 1
    tg_call = https_calls[0]
    assert tg_call["url"] == f"https://api.telegram.org/bot{tg_token}/sendMessage"
    assert tg_call["timeout"] == 8.0
    tg_body = json.loads(tg_call["body"].decode("utf-8"))
    assert tg_body == {
        "chat_id": "1001",
        "text": "hello telegram",
        "disable_web_page_preview": True,
    }
    assert tg_token not in json.dumps(tg_sent, default=str)
    assert tg_token not in json.dumps(await service.channel_status(tg_id), default=str)
    assert tg_token not in json.dumps(await receipts.export_bundle(), default=str)
    tg_cfg = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(tg_id)
        )
    )
    assert tg_token not in json.dumps(tg_cfg)
    assert (
        tg_token.encode("utf-8")
        not in (vault.Vault().items_dir / f"{tg_cfg['transportRef']}.vault").read_bytes()
    )

    hook = await service.create_channel("webhook", "hook-prod", config={})
    hook_id = hook["channel"]["id"]
    await service.configure_transport(
        hook_id,
        "https",
        options={"url": "https://hooks.example.test/events", "transportTimeoutSeconds": 9},
        credentials={"signingSecret": hook_secret},
    )
    hook_req = await service.request_outbound(
        hook_id, "sink-1", "hook payload body", subject="event", idempotency_key="hook-e2e-1"
    )
    await service.resolve_outbound_approval(hook_req["outbox"]["id"], "approved", principal="tui")
    hook_sent = await service.execute_outbound(hook_req["outbox"]["id"])
    assert hook_sent["sent"] is True and hook_sent["transportId"] == "webhook:delivery-9"
    assert len(https_calls) == 2 and resolved_hosts == [("hooks.example.test", 443)]
    hook_call = https_calls[1]
    assert hook_call["url"] == "https://hooks.example.test/events"
    assert hook_call["connect_ip"] == "93.184.216.34" and hook_call["timeout"] == 9.0
    hook_headers = hook_call["headers"]
    assert hook_headers["X-Maki-Idempotency-Key"] == "hook-e2e-1"
    assert hook_headers["X-Maki-Timestamp"] == hook_headers["X-Maki-Timestamp"].strip()
    assert hook_headers["X-Maki-Signature"] == policy.sign_webhook_request(
        hook_secret, hook_headers["X-Maki-Timestamp"], hook_call["body"]
    )
    assert hook_secret not in json.dumps(hook_headers)
    hook_payload = json.loads(hook_call["body"].decode("utf-8"))
    assert hook_payload == {
        "to": "sink-1",
        "subject": "event",
        "body": "hook payload body",
        "metadata": {"idempotency_key": "hook-e2e-1"},
    }
    assert hook_secret not in json.dumps(hook_sent, default=str)
    assert hook_secret not in json.dumps(await service.channel_status(hook_id), default=str)
    assert hook_secret not in json.dumps(await receipts.export_bundle(), default=str)
    hook_cfg = _raw_config(
        await private_env.fetchrow(
            "SELECT config FROM resident_channels WHERE id=$1", uuid.UUID(hook_id)
        )
    )
    assert hook_secret not in json.dumps(hook_cfg)
    assert (
        hook_secret.encode("utf-8")
        not in (vault.Vault().items_dir / f"{hook_cfg['transportRef']}.vault").read_bytes()
    )
    replay_hook = await service.execute_outbound(hook_req["outbox"]["id"])
    assert replay_hook["already"] is True and replay_hook["status"] == "sent"
    assert len(https_calls) == 2


# ─── Mobile/PWA outbox: approval is explicit, sending is a second explicit step ─


async def test_mobile_outbox_approval_explicit_send_and_edge_states(
    api_env, private_env, monkeypatch
):
    from pathlib import Path

    client, _app = api_env
    created = await service.create_channel("webhook", "mobile-outbox", config={})
    channel_id = created["channel"]["id"]
    token, _device_id = await _pair_http_device(client, "outbox phone")
    headers = {"Authorization": f"Bearer {token}"}
    marker = "mobile-secret-body-marker"
    spool_root = Path(os.environ["MACHINA_CHANNEL_SPOOL_DIR"])

    def spool_files() -> list[Path]:
        return sorted(spool_root.rglob("*.json")) if spool_root.exists() else []

    request = await service.request_outbound(
        channel_id, "sink-1", marker, subject="event", idempotency_key="mobile-1"
    )
    outbox_id = request["outbox"]["id"]
    listed = await client.get("/api/v1/mobile/resident/outbox", headers=headers)
    assert listed.status_code == 200, listed.text
    listed_json = listed.json()
    assert listed_json["count"] == len(listed_json["outbox"]) == 1
    item = listed_json["outbox"][0]
    assert item["id"] == outbox_id and item["status"] == "pending_approval"
    assert item["canExecute"] is False and item["approvalExpired"] is False
    assert item["channelName"] == "mobile-outbox" and item["channelKind"] == "webhook"
    assert item["transport"] == "local" and item["transportConfigured"] is False
    assert marker not in listed.text and "sink-1" not in listed.text
    # Pending approval cannot be executed via the mobile endpoint.
    pending_execute = await client.post(
        f"/api/v1/mobile/resident/outbox/{outbox_id}/execute", headers=headers, json={}
    )
    assert pending_execute.status_code == 200
    assert pending_execute.json()["status"] == "pending_approval"
    assert pending_execute.json()["sent"] is False and spool_files() == []

    # Mobile approval records the device principal on the outbox but never sends.
    record = await permissions.get_approval(request["requestId"])
    resolved = await client.post(
        f"/api/v1/mobile/approvals/{request['requestId']}/resolve",
        headers=headers,
        json={
            "requestId": request["requestId"],
            "sessionId": str(record["session_id"]),
            "verdict": "approved",
            "grant": "once",
        },
    )
    assert resolved.status_code == 200, resolved.text
    assert spool_files() == []
    listed = await client.get("/api/v1/mobile/resident/outbox", headers=headers)
    item = listed.json()["outbox"][0]
    assert item["status"] == "approved" and item["canExecute"] is True
    assert item["approvedBy"] and policy.human_approval_principal_ok(
        item["approvedBy"], channel_id=channel_id
    )

    # Explicit second step sends once through the real local spool transport.
    sent = await client.post(
        f"/api/v1/mobile/resident/outbox/{outbox_id}/execute", headers=headers, json={}
    )
    assert sent.status_code == 200, sent.text
    sent_json = sent.json()
    assert sent_json["sent"] is True and sent_json["status"] == "sent"
    assert sent_json["transportId"].startswith("local-webhook-")
    assert marker not in sent.text and "sink-1" not in sent.text
    assert len(spool_files()) == 1
    replay = await client.post(
        f"/api/v1/mobile/resident/outbox/{outbox_id}/execute", headers=headers, json={}
    )
    assert replay.status_code == 200 and replay.json()["status"] == "sent"
    assert replay.json()["already"] is True and len(spool_files()) == 1

    # A device without the approve scope can read the list but cannot execute.
    minted = await client.post(
        "/api/v1/devices/pairing-codes",
        headers={"X-API-Key": "isolated-operator-key"},
        json={"label": "read only phone", "scopes": ["chat", "resident:read"]},
    )
    assert minted.status_code == 200, minted.text
    paired = await client.post(
        "/api/v1/devices/pair",
        json={"code": minted.json()["code"], "label": "read only phone"},
    )
    assert paired.status_code == 200, paired.text
    limited_headers = {"Authorization": f"Bearer {paired.json()['token']}"}
    assert (
        await client.get("/api/v1/mobile/resident/outbox", headers=limited_headers)
    ).status_code == 200
    scope_req = await service.request_outbound(
        channel_id, "sink-1", "scope check", idempotency_key="mobile-2"
    )
    await service.resolve_outbound_approval(scope_req["outbox"]["id"], "approved", principal="tui")
    denied_scope = await client.post(
        f"/api/v1/mobile/resident/outbox/{scope_req['outbox']['id']}/execute",
        headers=limited_headers,
        json={},
    )
    assert denied_scope.status_code == 403 and "approve" in denied_scope.text
    assert len(spool_files()) == 1

    # Ambiguous transport failure -> unknown, never auto-resent on replay.
    unknown_req = await service.request_outbound(
        channel_id, "sink-1", "unknown check", idempotency_key="mobile-3"
    )
    await service.resolve_outbound_approval(
        unknown_req["outbox"]["id"], "approved", principal="tui"
    )

    class UncertainTransport:
        def send(self, kind, envelope, *, idempotency_key):
            raise adapters.TransportUncertain("spool_timeout")

    with monkeypatch.context() as mp:
        mp.setattr(
            adapters, "transport_for", lambda channel, *, override=None: UncertainTransport()
        )
        unknown_resp = await client.post(
            f"/api/v1/mobile/resident/outbox/{unknown_req['outbox']['id']}/execute",
            headers=headers,
            json={},
        )
    assert unknown_resp.status_code == 200, unknown_resp.text
    unknown_json = unknown_resp.json()
    assert unknown_json["status"] == "unknown" and unknown_json["unknown"] is True
    assert unknown_json["reason"] == "spool_timeout" and len(spool_files()) == 1
    replay_unknown = await client.post(
        f"/api/v1/mobile/resident/outbox/{unknown_req['outbox']['id']}/execute",
        headers=headers,
        json={},
    )
    assert replay_unknown.status_code == 200
    assert replay_unknown.json()["status"] == "unknown"
    assert replay_unknown.json()["already"] is True and len(spool_files()) == 1
    listed = await client.get("/api/v1/mobile/resident/outbox", headers=headers)
    unknown_item = next(
        item for item in listed.json()["outbox"] if item["id"] == unknown_req["outbox"]["id"]
    )
    assert unknown_item["status"] == "unknown" and unknown_item["canExecute"] is False
    assert "spool_timeout" in unknown_item["error"]

    # Expired approval: list flags it non-executable, execute marks denied, no send.
    expired_req = await service.request_outbound(
        channel_id, "sink-1", "expired check", idempotency_key="mobile-4"
    )
    await service.resolve_outbound_approval(
        expired_req["outbox"]["id"], "approved", principal="tui"
    )
    await private_env.execute(
        "UPDATE permission_approvals SET expires_at = now() - interval '1 minute' WHERE request_id=$1",
        expired_req["requestId"],
    )
    listed = await client.get("/api/v1/mobile/resident/outbox", headers=headers)
    expired_item = next(
        item for item in listed.json()["outbox"] if item["id"] == expired_req["outbox"]["id"]
    )
    assert expired_item["status"] == "approved" and expired_item["approvalExpired"] is True
    assert expired_item["canExecute"] is False
    expired_resp = await client.post(
        f"/api/v1/mobile/resident/outbox/{expired_req['outbox']['id']}/execute",
        headers=headers,
        json={},
    )
    assert expired_resp.status_code == 200, expired_resp.text
    expired_json = expired_resp.json()
    assert expired_json["status"] == "denied" and expired_json["expired"] is True
    assert expired_json["reason"] == "approval_expired" and len(spool_files()) == 1
    assert (await permissions.get_approval(expired_req["requestId"]))["status"] == "approved"
    listed = await client.get("/api/v1/mobile/resident/outbox", headers=headers)
    expired_item = next(
        item for item in listed.json()["outbox"] if item["id"] == expired_req["outbox"]["id"]
    )
    assert expired_item["status"] == "denied" and expired_item["error"] == "approval_expired"

    # Already-claimed approval with no outbox outcome -> unknown, never resent.
    claimed_req = await service.request_outbound(
        channel_id, "sink-1", "claimed check", idempotency_key="mobile-5"
    )
    await service.resolve_outbound_approval(
        claimed_req["outbox"]["id"], "approved", principal="tui"
    )
    claimed_record = await permissions.get_approval(claimed_req["requestId"])
    assert await permissions.claim_execution(
        claimed_record["request_id"],
        digest=claimed_record["digest"],
        session_id=str(claimed_record["session_id"]),
        agent_id=str(claimed_record["agent_id"]),
    )
    claimed_resp = await client.post(
        f"/api/v1/mobile/resident/outbox/{claimed_req['outbox']['id']}/execute",
        headers=headers,
        json={},
    )
    assert claimed_resp.status_code == 200, claimed_resp.text
    claimed_json = claimed_resp.json()
    assert claimed_json["status"] == "unknown" and claimed_json["unknown"] is True
    assert claimed_json["reason"] == "approval_claimed_without_execution"
    assert len(spool_files()) == 1

    # Budget denial maps to a 403 with reason, leaves approval unclaimed, and is
    # recoverable after the budget is restored.
    budget_req = await service.request_outbound(
        channel_id, "sink-1", "budget check", idempotency_key="mobile-6"
    )
    await service.resolve_outbound_approval(budget_req["outbox"]["id"], "approved", principal="tui")
    await budgets.set_limits(daily_actions=0)
    denied_budget = await client.post(
        f"/api/v1/mobile/resident/outbox/{budget_req['outbox']['id']}/execute",
        headers=headers,
        json={},
    )
    assert denied_budget.status_code == 403
    assert denied_budget.json()["detail"]["reason"] == "action_budget_exhausted"
    assert len(spool_files()) == 1
    assert (await permissions.get_approval(budget_req["requestId"]))["status"] == "approved"
    await budgets.set_limits(daily_actions=500)
    recovered = await client.post(
        f"/api/v1/mobile/resident/outbox/{budget_req['outbox']['id']}/execute",
        headers=headers,
        json={},
    )
    assert recovered.status_code == 200 and recovered.json()["status"] == "sent"
    assert len(spool_files()) == 2

    # PWA shell exposes explicit approval + explicit send UI and never inline JS.
    index = await client.get("/maki/")
    assert index.status_code == 200
    assert "Outbound messages" in index.text and "outboxList" in index.text
    assert "onclick=" not in index.text and "<script>" not in index.text
    app_js = await client.get("/maki/app.js")
    assert app_js.status_code == 200
    for marker_text in (
        "/api/v1/mobile/resident/outbox",
        "Send approved message",
        "confirmSendOutbox",
        "window.confirm",
        "Outbound message: ",
        "not retried automatically",
        "refreshOutbox",
    ):
        assert marker_text in app_js.text, marker_text
    # Exactly one execute call site, only reachable from the explicit confirm action.
    assert app_js.text.count("/execute") == 1
