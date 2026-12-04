"""Reduce prior, scoped RSI episodes into small token-economy decisions."""

from __future__ import annotations

from collections import Counter, defaultdict

from machina.core.terminal_evidence import PYTEST_FORMS

# Leave editing, verification, discovery, approvals and resident controls on
# their existing surfaces. Computer use is optional for coding turns.
OPTIONAL_TOOL = "computer"


def learn_economy(rows) -> dict:
    """Rows are newest first and already restricted to one workspace and domain."""
    latest: dict[str, dict[str, str]] = defaultdict(dict)
    verified_lengths: list[int] = []
    verified_sessions: set[str] = set()
    unused_sessions: Counter[str] = Counter()
    optional_used = False
    for session, evidence, iterations, reward in rows:
        optional_used |= bool(evidence.get("computer_used"))
        if reward is not None and reward < 0:
            continue
        runs = evidence.get("pytest", {})
        for form, outcome in runs.items():
            if form in PYTEST_FORMS and outcome in {"passed", "unavailable"}:
                latest[form].setdefault(session, outcome)
        if evidence.get("verified") and iterations > 0:
            verified_lengths.append(iterations)
            verified_sessions.add(session)
        if evidence.get("computer_offered") and not evidence.get("computer_used"):
            unused_sessions[session] += 1

    result: dict = {}
    working = {
        form: len(outcomes)
        for form, outcomes in latest.items()
        if len(outcomes) >= 3 and set(outcomes.values()) == {"passed"}
    }
    # A hint replaces an observed source of waste. Ordinary successful tests
    # alone do not add prompt text.
    unavailable = {
        form for form, outcomes in latest.items() if set(outcomes.values()) == {"unavailable"}
    }
    if working and unavailable:
        result["pytest_form"] = max(working, key=lambda form: (working[form], -len(form), form))
    if len(verified_lengths) >= 5 and len(verified_sessions) >= 3:
        ordered = sorted(verified_lengths)
        p75 = ordered[(3 * len(ordered) - 1) // 4]
        result["loop_after"] = max(12, 2 * p75)
    if not optional_used and len(unused_sessions) >= 3 and sum(unused_sessions.values()) >= 5:
        result["defer_computer"] = True
    return result


def observe_economy(tool_calls: list[dict], *, computer_offered: bool, completed: bool) -> dict:
    runs: dict[str, str] = {}
    verified = False
    computer_used = False
    for entry in tool_calls:
        tool = entry.get("tool")
        if tool in {"write_file", "edit_file"}:
            verified = False
        if tool == OPTIONAL_TOOL:
            computer_used = True
        if tool != "terminal":
            continue
        # A later shell action could have changed source or invalidated the
        # check. Only a final recognized, passing test feeds the envelope.
        verified = False
        test = entry.get("pytest_evidence")
        if isinstance(test, dict) and test.get("form") in PYTEST_FORMS:
            outcome = test.get("outcome")
            if outcome in {"passed", "unavailable"}:
                runs[test["form"]] = outcome
                verified = outcome == "passed"
    return {
        "pytest": runs,
        "verified": completed and verified,
        "computer_offered": computer_offered,
        "computer_used": computer_used,
    }
