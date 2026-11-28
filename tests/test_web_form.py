from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

from machina.connectors.action_receipts import receipt_status
from machina.core.exceptions import ToolError
from machina.permissions import broker
from machina.permissions import store as permissions
from machina.permissions.policy import build_request
from machina.permissions.tools import action_for_tool
from machina.tools import agents, web_form

PAGE = "https://jobs.example.test/roles/analyst"
ACTION = "https://jobs.example.test/applications"
FORM = """
<form method="post" action="/applications">
  <input type="hidden" name="csrf" value="one-time-token">
  <input type="hidden" name="role_id" value="7">
  <input type="email" name="email" required>
  <input type="text" name="name" required>
  <button>Submit</button>
</form>
"""


def test_form_parser_rejects_cross_origin_and_dynamic_controls():
    assert web_form.Forms(FORM, PAGE).forms[0].supported
    assert (
        not web_form.Forms(
            FORM.replace("/applications", "https://another.example.test/submit"), PAGE
        )
        .forms[0]
        .supported
    )
    assert (
        not web_form.Forms(FORM.replace("<button>", '<button formaction="/unreviewed">'), PAGE)
        .forms[0]
        .supported
    )
    assert not web_form.Forms(FORM.replace('type="email"', 'type="file"'), PAGE).forms[0].supported
    assert not web_form.Forms('<base href="https://another.example.test/">' + FORM, PAGE).forms


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "redirect",
        "external_redirect",
        "changed",
        "hidden_changed",
        "csrf_rotated",
        "revoked",
        "ambiguous",
        "negated",
        "marker_present_before_submit",
    ],
)
async def test_public_form_uses_approved_revision_and_one_receipt(
    disposable_postgres, monkeypatch, tmp_path, scenario
):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(agents, "db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    sent = []
    page = FORM
    page_reads = 0

    def handle(request):
        nonlocal page_reads
        if request.method == "GET":
            if scenario == "redirect" and str(request.url) == ACTION + "/receipt":
                return httpx.Response(200, html="<p>Application received</p>")
            assert str(request.url) == PAGE
            page_reads += 1
            return httpx.Response(200, html=page)
        assert str(request.url) == ACTION
        sent.append(parse_qs(request.content.decode()))
        if scenario == "ambiguous":
            # The write happened, but the only matching string is hidden in a script.
            return httpx.Response(
                200, html="<script>let confirmation = 'Application received'</script>"
            )
        if scenario == "negated":
            return httpx.Response(200, html="<p>Application received: No. Retry later.</p>")
        if scenario in {"redirect", "external_redirect"}:
            return httpx.Response(
                303,
                headers={
                    "location": ACTION + "/receipt"
                    if scenario == "redirect"
                    else "https://external.example.test/receipt",
                },
            )
        return httpx.Response(200, html="<p>Application received</p>")

    monkeypatch.setattr(
        web_form,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=False),
    )
    scoped_session = agents.current_session_id.set(session)
    scoped_agent = agents.current_agent_id.set("harness")
    try:
        inspected = json.loads(await web_form.web_form_inspect(PAGE))["forms"][0]
        assert inspected["supported"]
        assert {item["name"] for item in inspected["fields"]} == {"email", "name"}
        args = {
            "url": PAGE,
            "action": ACTION,
            "revision": inspected["revision"],
            "fields": {"email": "fixture@example.test", "name": "Example Applicant"},
            "confirmation": "Application received",
            "receipt_key": "prototype-analyst:7",
        }
        request = build_request(
            **action_for_tool("web_form_submit", args),
            tool="web_form_submit",
            workspace=str(tmp_path),
            session_id=str(session),
            agent_id="harness",
            mode="ask",
        )
        with pytest.raises(broker.NeedsApproval):
            await broker.permission_broker.guard(request)
        assert sent == []
        await permissions.resolve_decision(request.request_id, "approved", "tui")
        await broker.permission_broker.guard(request)
        if scenario in {"changed", "hidden_changed", "revoked", "marker_present_before_submit"}:
            if scenario == "changed":
                page = FORM.replace('name="email"', 'name="preferred_email"')
            elif scenario == "hidden_changed":
                page = FORM.replace('name="role_id" value="7"', 'name="role_id" value="81"')
            elif scenario == "marker_present_before_submit":
                page = "<p>Application received</p>" + FORM
            else:
                assert await permissions.complete_execution(request.request_id, "cancelled")
            with pytest.raises(ToolError, match="changed|revoked|already shows"):
                await web_form.web_form_submit(**args)
            assert sent == []
        else:
            if scenario == "csrf_rotated":
                page = FORM.replace("one-time-token", "rotated-token")
            first = json.loads(await web_form.web_form_submit(**args))
            assert page_reads == 2
            page = "<p>This position is no longer open.</p>"
            second = json.loads(await web_form.web_form_submit(**args))
            assert first["confirmed"] is (scenario in {"success", "redirect", "csrf_rotated"})
            assert first["outcome_unknown"] is (
                scenario in {"ambiguous", "external_redirect", "negated"}
            )
            assert second["replayed"] and first["receipt_id"] == second["receipt_id"]
            assert second["confirmed"] == first["confirmed"]
            assert page_reads == 2
            status = await receipt_status(session, args["receipt_key"])
            assert status["status"] == ("confirmed" if first["confirmed"] else "unknown")
            assert status["verify_in_service"] is first["outcome_unknown"]
            assert sent == [
                {
                    "csrf": ["rotated-token" if scenario == "csrf_rotated" else "one-time-token"],
                    "role_id": ["7"],
                    "email": ["fixture@example.test"],
                    "name": ["Example Applicant"],
                }
            ]
    finally:
        agents.current_agent_id.reset(scoped_agent)
        agents.current_session_id.reset(scoped_session)
        broker.clear_execution_context()


@pytest.mark.asyncio
async def test_receipt_migration_preserves_existing_acknowledgements(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    session = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await database.execute(
        """ALTER TABLE connector_action_receipts DROP CONSTRAINT connector_action_receipts_status_check;
           ALTER TABLE connector_action_receipts ADD CONSTRAINT connector_action_receipts_status_check
             CHECK (status IN ('dispatching','acknowledged','rejected','unknown'));
           UPDATE schema_meta SET value='2026-11-28.1' WHERE key='runtime_schema_version';"""
    )
    from hashlib import sha256

    await database.execute(
        """INSERT INTO connector_action_receipts (session_id,key_hash,digest,status)
           VALUES ($1,$2,'fixture','acknowledged')""",
        session,
        sha256(b"legacy").hexdigest(),
    )
    previous = await receipt_status(session, "legacy")
    await database.initialize_runtime_schema()
    assert await receipt_status(session, "legacy") == previous
    assert previous["verify_in_service"] is True
    await database.execute(
        """INSERT INTO connector_action_receipts (session_id,key_hash,digest,status)
           VALUES ($1,$2,'fixture','confirmed')""",
        session,
        sha256(b"verified").hexdigest(),
    )
    recovered = await receipt_status(session, "verified")
    assert recovered["status"] == "confirmed"
    assert recovered["verify_in_service"] is False
