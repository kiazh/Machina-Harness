"""Portable attestation exporters aligned with supply-chain standards.

Exports a work receipt as:

- an in-toto Statement wrapping the receipt predicate;
- SLSA-style provenance (predicate type ``https://slsa.dev/provenance/v1``);
- an in-toto test-result predicate;
- a CycloneDX ABOM profile (skills/plugins/MCP servers/agents/artifacts hashes).

These are *alignment profiles*, not certification claims: the code emits the
document shapes and explicit ``machina`` properties/notes; no SLSA level,
in-toto certification, or CycloneDX conformance is claimed.
"""

from __future__ import annotations

from typing import Any

from machina.receipts.canonical import SCHEMA_VERSION, normalize_hash, sha256_text

IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
WORK_RECEIPT_PREDICATE_TYPE = "https://machina.dev/attestations/work-receipt/v0.1"
SLSA_PROVENANCE_PREDICATE_TYPE = "https://slsa.dev/provenance/v1"
TEST_RESULT_PREDICATE_TYPE = "https://in-toto.io/attestation/test-result/v0.1"
CYCLONEDX_SPEC_VERSION = "1.6"
ABOM_PROFILE = "machina-work-receipt-abom-v0.1"

ALIGNMENT_NOTE = (
    "Alignment profile emitted by Machina Work Receipts v0.1. Shapes follow public "
    "in-toto/SLSA/CycloneDX profiles for tool interoperability; this is not a "
    "certification, conformance badge, or SLSA level claim."
)


def receipt_subject(receipt: dict[str, Any]) -> list[dict[str, Any]]:
    """Delivered files by SHA-256, sorted by path (deleted files excluded)."""
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    subjects: list[dict[str, Any]] = []
    for raw in workspace.get("files") or []:
        if not isinstance(raw, dict):
            continue
        after = normalize_hash(raw.get("after_sha256"))
        change = str(raw.get("change") or "")
        if after is None or change == "deleted":
            continue
        subjects.append(
            {
                "name": str(raw.get("path") or ""),
                "digest": {"sha256": after},
                "annotations": {
                    "machina.change": change,
                    "machina.binary": bool(raw.get("binary")),
                },
            }
        )
    subjects.sort(key=lambda item: item["name"])
    return subjects


def in_toto_statement(
    receipt: dict[str, Any], *, predicate_type: str, predicate: dict[str, Any]
) -> dict[str, Any]:
    return {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": receipt_subject(receipt),
        "predicateType": predicate_type,
        "predicate": predicate,
    }


def work_receipt_statement(receipt: dict[str, Any]) -> dict[str, Any]:
    """in-toto Statement wrapping the Work Receipt body as its predicate."""
    body = {
        key: value for key, value in receipt.items() if key not in ("signatures", "receipt_hash")
    }
    return in_toto_statement(
        receipt,
        predicate_type=WORK_RECEIPT_PREDICATE_TYPE,
        predicate={
            "receipt_version": SCHEMA_VERSION,
            "format": "work-receipt-v0.1",
            "receipt": body,
            "notes": [ALIGNMENT_NOTE],
        },
    )


def _authority(receipt: dict[str, Any]) -> dict[str, Any]:
    authority = receipt.get("authority") if isinstance(receipt.get("authority"), dict) else {}
    return {
        "mode": authority.get("mode"),
        "policy_snapshot_sha256": authority.get("policy_snapshot_sha256"),
        "approvals": len(authority.get("approvals") or []),
        "grants": len(authority.get("grants") or []),
        "sandbox": authority.get("sandbox"),
    }


def slsa_provenance(receipt: dict[str, Any]) -> dict[str, Any]:
    """SLSA-style provenance predicate over the delivered files."""
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    task = receipt.get("task") if isinstance(receipt.get("task"), dict) else {}
    producer = receipt.get("producer") if isinstance(receipt.get("producer"), dict) else {}
    context = receipt.get("context") if isinstance(receipt.get("context"), dict) else {}
    repo = str(workspace.get("repo") or workspace.get("workspace_name") or "")
    base_commit = str(workspace.get("base_commit") or "")
    resolved: list[dict[str, Any]] = []
    if repo or base_commit:
        resolved.append(
            {
                "uri": f"git+{repo}" if repo else "machina:workspace",
                "digest": {"gitCommit": base_commit} if base_commit else {},
                "annotations": {
                    "machina.baseRef": workspace.get("base_ref") or "",
                    "machina.workspaceHash": workspace.get("workspace_hash") or "",
                },
            }
        )
    byproducts = []
    for index, artifact in enumerate(context.get("artifacts_referenced") or []):
        if not isinstance(artifact, dict):
            continue
        digest = normalize_hash(artifact.get("content_sha256"))
        if digest:
            byproducts.append(
                {
                    "uri": f"machina:artifact/{artifact.get('artifact_id') or index}",
                    "digest": {"sha256": digest},
                    "annotations": {"machina.kind": str(artifact.get("kind") or "")},
                }
            )
    routes = []
    for route in context.get("routes") or []:
        if isinstance(route, dict):
            routes.append(
                {
                    "role": route.get("role") or "",
                    "provider": route.get("provider") or "",
                    "requestedModel": route.get("requested_model") or "",
                    "resolvedModel": route.get("resolved_model") or "",
                }
            )
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": receipt_subject(receipt),
        "predicateType": SLSA_PROVENANCE_PREDICATE_TYPE,
        "predicate": {
            "buildDefinition": {
                "buildType": "https://machina.dev/buildtypes/work-receipt/v0.1",
                "externalParameters": {
                    "task": {
                        "promptSha256": task.get("prompt_sha256"),
                        "sessionId": task.get("session_id"),
                        "turnId": task.get("turn_id"),
                    },
                    "workspace": {
                        "repository": repo,
                        "baseCommit": base_commit,
                        "baseRef": workspace.get("base_ref") or "",
                        "diffHash": workspace.get("diff_hash"),
                    },
                    "authority": _authority(receipt),
                },
                "internalParameters": {
                    "producer": producer,
                    "provenanceLevel": receipt.get("provenance_level"),
                    "routes": routes,
                    "limitsDisclosed": list(receipt.get("limits_disclosed") or []),
                },
                "resolvedDependencies": resolved,
            },
            "runDetails": {
                "builder": {
                    "id": "https://machina.dev/producers/machina",
                    "version": {
                        str(producer.get("name") or "machina"): str(producer.get("version") or "")
                    },
                },
                "metadata": {
                    "invocationId": receipt.get("receipt_id"),
                    "startedOn": task.get("started_at") or receipt.get("created_at"),
                    "finishedOn": task.get("finalized_at") or receipt.get("created_at"),
                },
                "byproducts": byproducts,
            },
            "machina": {
                "receiptVersion": SCHEMA_VERSION,
                "profile": "slsa-style-provenance-alignment",
                "note": ALIGNMENT_NOTE,
            },
        },
    }


def test_result_statement(receipt: dict[str, Any]) -> dict[str, Any]:
    """in-toto test-result-shaped predicate for checks recorded in the receipt."""
    checks = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
    tests: list[dict[str, Any]] = []
    passed = failed = skipped = 0
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            continue
        result = str(check.get("result") or "unknown")
        if result == "pass":
            passed += 1
        elif result == "fail":
            failed += 1
        else:
            skipped += 1
        tests.append(
            {
                "name": str(check.get("id") or f"check_{index}"),
                "command": str(check.get("command") or ""),
                "result": result,
                "exitCode": check.get("exit_code"),
                "durationMs": check.get("duration_ms"),
                "startedBy": check.get("started_by") or "",
                "declared": bool(check.get("declared")),
                "onFinalDiff": bool(check.get("on_final_diff")),
                "outputSha256": check.get("output_sha256"),
                "tamper": check.get("tamper") or {},
            }
        )
    overall = (
        "no-checks" if not tests else ("failed" if failed else ("passed" if passed else "unknown"))
    )
    return in_toto_statement(
        receipt,
        predicate_type=TEST_RESULT_PREDICATE_TYPE,
        predicate={
            "result": overall,
            "configuration": [
                {
                    "name": "work-receipt-policy",
                    "digest": {
                        "sha256": sha256_text(
                            str(
                                (receipt.get("authority") or {}).get("policy_snapshot_sha256") or ""
                            )
                        )
                    },
                }
            ],
            "tests": tests,
            "summary": {"passed": passed, "failed": failed, "skipped": skipped},
            "machina": {
                "receiptVersion": SCHEMA_VERSION,
                "profile": "in-toto-test-result-alignment",
                "note": ALIGNMENT_NOTE,
            },
        },
    )


def _component(
    *,
    kind: str,
    name: str,
    digest: str,
    version: str = "",
    extra_properties: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    cd_type = {
        "skill": "data",
        "agent": "data",
        "plugin": "library",
        "mcp_server": "application",
        "artifact": "file",
    }.get(kind, "library")
    properties = [
        {"name": "machina:component_kind", "value": kind},
        {"name": "machina:hash_basis", "value": "content"},
    ]
    properties.extend(extra_properties or [])
    component: dict[str, Any] = {
        "type": cd_type,
        "name": name[:256] or kind,
        "hashes": [{"alg": "SHA-256", "content": digest}],
        "properties": properties,
    }
    if version:
        component["version"] = version[:64]
    return component


def cyclonedx_abom(receipt: dict[str, Any]) -> dict[str, Any]:
    """CycloneDX ABOM profile over skills/plugins/MCP servers/agents/artifacts."""
    context = receipt.get("context") if isinstance(receipt.get("context"), dict) else {}
    components_src = (
        context.get("components") if isinstance(context.get("components"), dict) else {}
    )
    producer = receipt.get("producer") if isinstance(receipt.get("producer"), dict) else {}
    components: list[dict[str, Any]] = []
    for group in ("skills", "agents", "plugins", "mcp_servers"):
        for item in components_src.get(group) or []:
            if not isinstance(item, dict):
                continue
            digest = normalize_hash(item.get("content_sha256"))
            if not digest:
                continue
            components.append(
                _component(
                    kind=group.rstrip("s") if group != "mcp_servers" else "mcp_server",
                    name=str(item.get("name") or ""),
                    digest=digest,
                    version=str(item.get("version") or ""),
                    extra_properties=[
                        {"name": "machina:source", "value": str(item.get("source") or "")}
                    ]
                    if item.get("source")
                    else None,
                )
            )
    for artifact in context.get("artifacts_referenced") or []:
        if not isinstance(artifact, dict):
            continue
        digest = normalize_hash(artifact.get("content_sha256"))
        if not digest:
            continue
        components.append(
            _component(
                kind="artifact",
                name=str(artifact.get("artifact_id") or artifact.get("kind") or "artifact"),
                digest=digest,
                extra_properties=[
                    {"name": "machina:artifact_kind", "value": str(artifact.get("kind") or "")},
                    {
                        "name": "machina:bytes",
                        "value": str(int(artifact.get("content_bytes") or 0)),
                    },
                ],
            )
        )
    components.sort(key=lambda item: (item["name"], item["type"]))
    task = receipt.get("task") if isinstance(receipt.get("task"), dict) else {}
    return {
        "bomFormat": "CycloneDX",
        "specVersion": CYCLONEDX_SPEC_VERSION,
        "serialNumber": f"urn:uuid:00000000-0000-0000-0000-{str(receipt.get('receipt_id') or '0')[-12:].rjust(12, '0')}",
        "version": 1,
        "metadata": {
            "timestamp": receipt.get("created_at"),
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "name": str(producer.get("name") or "machina"),
                        "version": str(producer.get("version") or ""),
                    }
                ]
            },
            "component": {
                "type": "application",
                "name": f"work-receipt:{task.get('session_id') or 'unknown'}:{task.get('turn_id') or 'unknown'}",
                "hashes": [
                    {
                        "alg": "SHA-256",
                        "content": normalize_hash(receipt.get("receipt_hash") or "")
                        or sha256_text(str(receipt.get("receipt_id") or "")),
                    }
                ],
                "properties": [
                    {"name": "machina:receipt_version", "value": SCHEMA_VERSION},
                    {"name": "machina:abom_profile", "value": ABOM_PROFILE},
                    {
                        "name": "machina:provenance_level",
                        "value": str(receipt.get("provenance_level") or ""),
                    },
                ],
            },
        },
        "components": components,
        "properties": [
            {"name": "machina:alignment_note", "value": ALIGNMENT_NOTE},
            {"name": "machina:certified", "value": "false"},
        ],
    }


def export_attestations(receipt: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return all standards-profile documents keyed by bundle filename."""
    return {
        "in-toto-statement.json": work_receipt_statement(receipt),
        "slsa-provenance.json": slsa_provenance(receipt),
        "test-result.json": test_result_statement(receipt),
        "cyclonedx-abom.json": cyclonedx_abom(receipt),
    }


__all__ = [
    "ABOM_PROFILE",
    "ALIGNMENT_NOTE",
    "CYCLONEDX_SPEC_VERSION",
    "IN_TOTO_STATEMENT_TYPE",
    "SLSA_PROVENANCE_PREDICATE_TYPE",
    "TEST_RESULT_PREDICATE_TYPE",
    "WORK_RECEIPT_PREDICATE_TYPE",
    "cyclonedx_abom",
    "export_attestations",
    "in_toto_statement",
    "receipt_subject",
    "slsa_provenance",
    "test_result_statement",
    "work_receipt_statement",
]
