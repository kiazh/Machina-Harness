"""Offline CLI tests for the `machina resident` operator surface."""

from __future__ import annotations

import json

from click.testing import CliRunner

from machina.cli.lazy import _SPECS, lazy_app
from machina.resident import receipts


def test_resident_cli_group_is_registered_in_lazy_table():
    assert "resident" in _SPECS
    spec = _SPECS["resident"]
    assert spec.module == "machina.cli.resident"
    runner = CliRunner()
    result = runner.invoke(lazy_app, ["resident", "--help"])
    assert result.exit_code == 0, result.output
    for word in ("receipts", "vault", "budget", "channels", "voice"):
        assert word in result.output
    # Help lists the operator subcommands without importing a command module at static-help time.
    for sub, expected in (
        ("receipts", "verify"),
        ("vault", "rotate"),
        ("budget", "set"),
        ("channels", "outbox-execute"),
        ("voice", "speak"),
    ):
        invoked = runner.invoke(lazy_app, ["resident", sub, "--help"])
        assert invoked.exit_code == 0, (sub, invoked.output)
        assert expected in invoked.output


def test_receipts_verify_cli_accepts_valid_bundle_and_rejects_tampering(tmp_path):
    def unsigned_doc(seq: int, prev: str, outcome: str = "ok") -> dict:
        payload = {
            "receiptVersion": receipts.RECEIPT_FORMAT,
            "receiptId": f"cli-{seq}",
            "profile": "default",
            "createdAt": "2026-12-20T00:00:00+00:00",
            "kind": "action",
            "action": "cli.test",
            "subject": "cli",
            "sessionId": None,
            "grantId": None,
            "approval": {"id": "", "digest": "", "claimed": False},
            "budget": {},
            "actionDetail": {},
            "artifact": {"sha256": "", "size": 0},
            "outcome": outcome,
            "limitsDisclosed": receipts.receipt_limits(),
            "redaction": {"mode": "redacted", "fieldsRedacted": 0},
            "provenance": {
                "label": "unsigned-local",
                "level": "runtime_bound",
                "producer": "machina-resident",
                "surface": "cli-test",
            },
            "payload": {},
        }
        payload_hash = receipts.compute_payload_hash(payload)
        chain_hash = receipts.compute_chain_hash(prev, payload_hash)
        return {
            "format": receipts.RECEIPT_FORMAT,
            "seq": seq,
            "prevHash": prev,
            "payloadHash": payload_hash,
            "chainHash": chain_hash,
            "signature": "",
            "signatureStatus": "unsigned-local",
            "signerKeyId": "",
            "payload": payload,
        }

    first = unsigned_doc(1, receipts.GENESIS_HASH)
    second = unsigned_doc(2, first["chainHash"], outcome="created")
    bundle = {
        "format": receipts.BUNDLE_FORMAT,
        "version": 1,
        "exportedAt": "2026-12-20T00:00:00+00:00",
        "profile": "default",
        "chainStart": {"seq": 1, "prevHash": receipts.GENESIS_HASH},
        "head": {"seq": 2, "chainHash": second["chainHash"]},
        "count": 2,
        "receipts": [first, second],
    }
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    runner = CliRunner()
    valid = runner.invoke(lazy_app, ["resident", "receipts", "verify", str(path)])
    assert valid.exit_code == 0, valid.output
    data = json.loads(valid.output)
    assert data["valid"] is True and data["checked"] == 2 and data["unsigned"] == 2

    tampered = json.loads(json.dumps(bundle))
    tampered["receipts"][1]["payload"]["outcome"] = "forged"
    path.write_text(json.dumps(tampered), encoding="utf-8")
    invalid = runner.invoke(lazy_app, ["resident", "receipts", "verify", str(path)])
    assert invalid.exit_code == 1
    assert json.loads(invalid.output)["valid"] is False

    missing = runner.invoke(
        lazy_app, ["resident", "receipts", "verify", str(tmp_path / "missing.json")]
    )
    assert missing.exit_code == 1


def test_cli_destructive_commands_require_explicit_confirmation():
    runner = CliRunner()
    # Missing --confirm and ambiguous flags fail before touching the vault or DB.
    for args in (
        ["resident", "vault", "export"],
        ["resident", "vault", "delete"],
        ["resident", "vault", "rotate"],
        ["resident", "vault", "delete", "--all"],
        ["resident", "voice", "set"],
        ["resident", "channels", "outbox-resolve", "abc"],
        ["resident", "channels", "outbox-resolve", "abc", "--approve", "--deny"],
    ):
        result = runner.invoke(lazy_app, args)
        assert result.exit_code == 1, (args, result.output)
        if "vault" in args:
            assert "confirm" in result.output.lower()
