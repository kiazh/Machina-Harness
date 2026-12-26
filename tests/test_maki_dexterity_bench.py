"""Maki real-cursor dexterity benchmark fixtures, scoring, and server contracts."""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "maki" / "bench" / "dexterity.py"
_spec = importlib.util.spec_from_file_location("maki_dexterity_bench", MODULE_PATH)
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_triage_rules_cover_all_inbox_messages() -> None:
    expected = bench.expected_triage(bench.INBOX_SEED)
    assert len(expected) == 10
    by_kind: dict[str, set[str]] = {}
    for eid, plan in expected.items():
        by_kind.setdefault(plan["kind"], set()).add(eid)
        assert plan["read"] is True
    assert by_kind == {
        "recruiting": {"e1", "e6"},
        "finance": {"e2", "e10"},
        "archive": {"e4", "e7"},
        "keep": {"e3", "e5", "e8", "e9"},
    }
    assert expected["e1"] == {
        "folder": "inbox",
        "labels": ["Recruiting"],
        "starred": True,
        "read": True,
        "kind": "recruiting",
    }
    assert expected["e2"] == {
        "folder": "archive",
        "labels": ["Finance"],
        "starred": False,
        "read": True,
        "kind": "finance",
    }
    assert expected["e4"]["folder"] == "archive" and expected["e4"]["labels"] == []
    assert expected["e3"]["folder"] == "inbox" and expected["e3"]["labels"] == []


def _http(base: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_fixture_server_job_submission_and_inbox_actions() -> None:
    server = bench.BenchServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert _http(base, "/api/health") == (200, {"ok": True})
        assert _http(base, "/api/reset", {"scenario": "job"})[0] == 200
        assert _http(base, "/api/job/state")[1]["submission"] is None

        code, payload = _http(base, "/api/job/submit", {"firstName": "Alex"})
        assert code == 400 and payload["ok"] is False
        assert "lastName" in payload["errors"] and "consent" in payload["errors"]

        submitted = {key: value for key, value in bench.PROFILE.items()}
        code, payload = _http(base, "/api/job/submit", submitted)
        assert code == 200 and payload == {"ok": True, "receiptId": "NL-2027-0001"}
        stored = _http(base, "/api/job/state")[1]["submission"]
        for key, value in bench.PROFILE.items():
            assert stored[key] == value
        assert stored["receiptId"] == "NL-2027-0001"

        assert _http(base, "/api/reset", {"scenario": "inbox"})[0] == 200
        emails = _http(base, "/api/inbox/state")[1]["emails"]
        assert len(emails) == 10
        assert all(
            not item["read"]
            and item["folder"] == "inbox"
            and not item["starred"]
            and item["labels"] == []
            for item in emails
        )

        code, opened = _http(base, "/api/inbox/open", {"id": "e1"})
        assert code == 200 and opened["email"]["read"] is True
        assert (
            _http(base, "/api/inbox/action", {"id": "e1", "action": "star"})[1]["email"]["starred"]
            is True
        )
        labelled = _http(
            base, "/api/inbox/action", {"id": "e1", "action": "label", "label": "Recruiting"}
        )[1]["email"]
        assert labelled["labels"] == ["Recruiting"]
        archived = _http(base, "/api/inbox/action", {"id": "e1", "action": "archive"})[1]["email"]
        assert archived["folder"] == "archive"
        assert (
            _http(base, "/api/inbox/action", {"id": "e1", "action": "label", "label": "Bogus"})[0]
            == 400
        )
        assert _http(base, "/api/inbox/open", {"id": "missing"})[0] == 404

        assert _http(base, "/api/reset", {"scenario": "all"})[0] == 200
        assert _http(base, "/api/job/state")[1]["submission"] is None
        assert _http(base, "/api/inbox/state")[1]["emails"][0]["read"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_fixture_pages_have_benchmark_targets_and_no_external_scripts() -> None:
    job = (ROOT / "maki" / "bench" / "fixtures" / "job.html").read_text(encoding="utf-8")
    inbox = (ROOT / "maki" / "bench" / "fixtures" / "inbox.html").read_text(encoding="utf-8")
    for target in (
        "first-name",
        "last-name",
        "email",
        "phone",
        "location",
        "linkedin",
        "resume-button",
        "resume-option-alex",
        "Alex_Morgan_Resume_2027.pdf",
        "work-auth-yes",
        "sponsor-no",
        "start-immediate",
        "why",
        "consent",
        "submit",
        "confirmation",
        "receipt-id",
    ):
        assert target in job, target
    for target in (
        "dataset.emailId",
        "action-star",
        "label-Recruiting",
        "label-Finance",
        "action-archive",
        "reading-subject",
    ):
        assert target in inbox, target
    for page in (job, inbox):
        assert "<script src=" not in page and "<link" not in page
        assert "http://" not in page.replace("http://www.w3.org", "")
