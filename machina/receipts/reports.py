"""Human, SARIF, and static HTML renderers for Work Receipt verification."""

from __future__ import annotations

import html
import json
from typing import Any

from machina.receipts.canonical import SCHEMA_VERSION

VERIFY_VERSION = "work-receipt-verify-v0.1"
ROW_STATUSES = ("pass", "fail", "warn", "skip")


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {status: 0 for status in ROW_STATUSES}
    for row in rows:
        status = str(row.get("status") or "skip")
        counts[status if status in counts else "skip"] += 1
    if counts["fail"]:
        status = "fail"
    elif counts["warn"]:
        status = "review"
    else:
        status = "pass"
    return {
        "rows": len(rows),
        "pass": counts["pass"],
        "fail": counts["fail"],
        "warn": counts["warn"],
        "skip": counts["skip"],
        "status": status,
        "passed": status == "pass",
    }


def render_human(result: dict[str, Any]) -> str:
    """Deterministic human-readable verification report."""
    summary = result.get("summary") or {}
    lines = [
        f"Work Receipt verification: {str(result.get('status') or 'unknown').upper()}",
        f"  receipt: {result.get('receipt_id') or '?'} ({result.get('receipt_version') or SCHEMA_VERSION})",
        f"  receipt hash: {result.get('receipt_hash') or '?'}",
        f"  provenance: {result.get('provenance_level') or '?'}"
        + (
            f" -> effective {result.get('effective_provenance')}"
            if result.get("effective_provenance")
            and result.get("effective_provenance") != result.get("provenance_level")
            else ""
        ),
        f"  policy: {(result.get('policy') or {}).get('name') or '?'} "
        f"[{str((result.get('policy') or {}).get('policy_hash') or '')[:16]}]",
        f"  rows: pass={summary.get('pass', 0)} fail={summary.get('fail', 0)} "
        f"warn={summary.get('warn', 0)} skip={summary.get('skip', 0)}",
        "",
    ]
    labels = {"pass": "PASS", "fail": "FAIL", "warn": "WARN", "skip": "SKIP"}
    for row in result.get("rows") or []:
        status = str(row.get("status") or "skip")
        lines.append(
            f"[{labels.get(status, status.upper())}] {row.get('id')}: {row.get('detail') or ''}".rstrip()
        )
    limits = result.get("limits_disclosed") or []
    if limits:
        lines.append("")
        lines.append("Limits disclosed:")
        for item in limits:
            lines.append(f"  - {item}")
    return "\n".join(lines) + "\n"


def to_sarif(result: dict[str, Any]) -> dict[str, Any]:
    """SARIF 2.1.0 static analysis result for CI code-scanning surfaces."""
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for row in result.get("rows") or []:
        rule_id = str(row.get("id") or "unknown")
        status = str(row.get("status") or "skip")
        if rule_id not in rules:
            rules[rule_id] = {
                "id": rule_id,
                "name": rule_id.replace(".", "_"),
                "shortDescription": {
                    "text": str(row.get("title") or row.get("category") or rule_id)
                },
                "defaultConfiguration": {
                    "level": "error"
                    if status == "fail"
                    else "warning"
                    if status == "warn"
                    else "note"
                },
                "properties": {"category": str(row.get("category") or "verification")},
            }
        if status not in ("fail", "warn"):
            continue
        level = "error" if status == "fail" else "warning"
        results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {"text": str(row.get("detail") or row.get("message") or rule_id)},
                "properties": {"machinaStatus": status, "category": str(row.get("category") or "")},
            }
        )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "machina-receipts",
                        "informationUri": "https://machina.dev/work-receipts",
                        "rules": [rules[key] for key in sorted(rules)],
                    }
                },
                "results": results,
                "invocations": [
                    {
                        "executionSuccessful": result.get("status") != "fail",
                        "properties": {
                            "machinaStatus": result.get("status"),
                            "effectiveProvenance": result.get("effective_provenance"),
                        },
                    }
                ],
                "properties": {
                    "receiptId": result.get("receipt_id"),
                    "receiptHash": result.get("receipt_hash"),
                    "policyHash": (result.get("policy") or {}).get("policy_hash"),
                    "effectiveProvenance": result.get("effective_provenance"),
                },
            }
        ],
    }


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _badge(status: str) -> str:
    status = status if status in ROW_STATUSES else "skip"
    return f'<span class="badge {status}">{_esc(status.upper())}</span>'


def render_html(
    result: dict[str, Any],
    receipt: dict[str, Any] | None = None,
    *,
    title: str = "Machina Work Receipt verification",
) -> str:
    """Self-contained static HTML report (no scripts, no external resources)."""
    summary = result.get("summary") or {}
    status = str(result.get("status") or "unknown")
    rows_html = []
    for row in result.get("rows") or []:
        rows_html.append(
            "<tr>"
            f"<td>{_esc(row.get('id'))}</td>"
            f"<td>{_esc(row.get('category'))}</td>"
            f"<td>{_badge(str(row.get('status') or 'skip'))}</td>"
            f"<td>{_esc(row.get('detail'))}</td>"
            "</tr>"
        )
    limits = (receipt or {}).get("limits_disclosed") or result.get("limits_disclosed") or []
    limits_html = "".join(f"<li>{_esc(item)}</li>" for item in limits)
    receipt_details = ""
    if receipt:
        task = receipt.get("task") or {}
        workspace = receipt.get("workspace") or {}
        authority = receipt.get("authority") or {}
        usage = receipt.get("usage") or {}
        cost = usage.get("cost") or {}
        disclosures = receipt.get("disclosures") or {}
        checks = receipt.get("checks") or []
        actions = receipt.get("actions") or []
        receipt_details = f"""
<section>
<h2>Receipt</h2>
<dl>
<dt>Receipt</dt><dd><code>{_esc(receipt.get("receipt_id"))}</code> ({_esc(receipt.get("receipt_version"))})</dd>
<dt>Provenance</dt><dd>{_esc(receipt.get("provenance_level"))} via {_esc((receipt.get("provenance") or {}).get("capture"))}</dd>
<dt>Task</dt><dd>session <code>{_esc(task.get("session_id"))}</code> / turn <code>{_esc(task.get("turn_id"))}</code>; prompt sha256 <code>{_esc(task.get("prompt_sha256"))}</code></dd>
<dt>Workspace</dt><dd>{_esc(workspace.get("repo") or workspace.get("workspace_name"))} base <code>{_esc(workspace.get("base_commit"))}</code>; {_esc((workspace.get("stats") or {}).get("files", len(workspace.get("files") or [])))} file(s); diff hash <code>{_esc(workspace.get("diff_hash"))}</code></dd>
<dt>Authority</dt><dd>mode {_esc(authority.get("mode"))}; {len(authority.get("approvals") or [])} approval(s); {len(authority.get("grants") or [])} grant(s)</dd>
<dt>Actions / checks</dt><dd>{len(actions)} action(s); {len(checks)} check(s)</dd>
<dt>Usage</dt><dd>{_esc(usage.get("requests", 0))} request(s); tokens {_esc((usage.get("tokens") or {}).get("total"))}; cost {_esc("known" if cost.get("known") else "unknown")} {_esc(cost.get("usd"))}</dd>
<dt>Disclosures</dt><dd>{_esc(", ".join(disclosures.get("flags") or []) or "none")}</dd>
</dl>
</section>"""
    policy = result.get("policy") or {}
    rows_table = "".join(rows_html) or '<tr><td colspan="4">No rows.</td></tr>'
    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>
:root {{ color-scheme: light dark; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif; }}
body {{ margin: 0 auto; max-width: 1040px; padding: 24px; line-height: 1.45; }}
header {{ border-bottom: 2px solid currentColor; padding-bottom: 12px; margin-bottom: 20px; }}
h1 {{ margin: 0 0 6px; font-size: 1.5rem; }}
h2 {{ font-size: 1.1rem; margin-top: 24px; }}
code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.9em; word-break: break-all; }}
table {{ border-collapse: collapse; width: 100%; font-size: 0.92rem; }}
th, td {{ border: 1px solid #8884; padding: 6px 8px; text-align: left; vertical-align: top; }}
th {{ background: #8881; }}
.badge {{ display: inline-block; padding: 1px 6px; border-radius: 4px; font-weight: 700; font-size: 0.8rem; }}
.badge.pass {{ background: #1a7f3733; color: #1a7f37; }}
.badge.fail {{ background: #cf222e33; color: #cf222e; }}
.badge.warn {{ background: #9a670033; color: #9a6700; }}
.badge.skip {{ background: #8882; }}
.status {{ font-weight: 700; font-size: 1.1rem; }}
dl {{ display: grid; grid-template-columns: 180px 1fr; gap: 4px 12px; }}
dt {{ font-weight: 600; }}
dd {{ margin: 0; }}
.meta {{ color: #888; font-size: 0.9rem; }}
footer {{ margin-top: 28px; border-top: 1px solid #8884; padding-top: 12px; font-size: 0.85rem; color: #888; }}
</style>
</head>
<body>
<header>
<h1>{_esc(title)}</h1>
<div class="status">Status: {_badge(status)} &nbsp; pass={_esc(summary.get("pass", 0))} fail={_esc(summary.get("fail", 0))} warn={_esc(summary.get("warn", 0))} skip={_esc(summary.get("skip", 0))}</div>
<div class="meta">Receipt <code>{_esc(result.get("receipt_id"))}</code> · hash <code>{_esc(result.get("receipt_hash"))}</code> · effective provenance {_esc(result.get("effective_provenance"))}</div>
<div class="meta">Policy {_esc(policy.get("name"))} · hash <code>{_esc(policy.get("policy_hash"))}</code> · source {_esc((policy.get("source") or {}).get("kind"))} {_esc((policy.get("source") or {}).get("ref") or (policy.get("source") or {}).get("path") or "")}</div>
</header>
<section>
<h2>Verification rows</h2>
<table>
<thead><tr><th>Row</th><th>Category</th><th>Status</th><th>Detail</th></tr></thead>
<tbody>{rows_table}</tbody>
</table>
</section>
{receipt_details}
<section>
<h2>What this proves / does not prove</h2>
<p>A passing gate means the checks listed in the receipt matched the policy and ran on the final bytes recorded here (and, with re-execution, were rerun independently in a clean temporary copy). It does <strong>not</strong> prove the program is correct, secure, or complete.</p>
<ul>{limits_html or "<li>No limit disclosures were present in the receipt.</li>"}</ul>
</section>
<footer>Generated by Machina Work Receipts v0.1 ({_esc(VERIFY_VERSION)}). Static report: no external resources, no scripts, no telemetry.</footer>
</body>
</html>
"""
    return document


def render_receipt_viewer_html(receipt: dict[str, Any]) -> str:
    """Static bundle viewer for a receipt before/without a verifier result."""
    summary = {
        "status": "pass",
        "pass": 0,
        "fail": 0,
        "warn": 0,
        "skip": 0,
    }
    result = {
        "status": "unknown",
        "summary": summary,
        "rows": [],
        "receipt_id": receipt.get("receipt_id"),
        "receipt_hash": receipt.get("receipt_hash"),
        "provenance_level": receipt.get("provenance_level"),
        "effective_provenance": receipt.get("provenance_level"),
        "policy": {"name": "(not verified here)", "policy_hash": "", "source": {}},
        "limits_disclosed": receipt.get("limits_disclosed") or [],
    }
    # Summary counts remain zero here; the viewer states it is not a verification.
    document = render_html(result, receipt, title="Machina Work Receipt (bundle viewer)")
    return document.replace(
        'Status: <span class="badge skip">SKIP</span>',
        'Status: <span class="badge skip">UNVERIFIED BUNDLE VIEW</span>',
    )


def render_json(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


__all__ = [
    "ROW_STATUSES",
    "VERIFY_VERSION",
    "render_human",
    "render_html",
    "render_json",
    "render_receipt_viewer_html",
    "summarize_rows",
    "to_sarif",
]
