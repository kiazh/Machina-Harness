"""Research depth and continuation policy for delegated workers.

The 2026-11-30 hotel failure was a shallow-work failure, not a capability
failure: a worker read a Google AI overview and the first result page, returned
a truncated summary, and the coordinator relayed it with "Want me to send a
worker back?". These pure helpers make the standard explicit in the worker's
assignment and let the orchestrator send a partial research result back for
more evidence instead of accepting it.

Nothing here talks to a model, a database, or the network. The orchestrator
owns the bounded retry loop; this module only decides whether another round is
warranted and what it should ask for.
"""

from __future__ import annotations

import re

__all__ = [
    "MAX_RESEARCH_CONTINUATIONS",
    "RESEARCH_STANDARD",
    "TOOL_CHOICE_RULE",
    "assignment_text",
    "is_research_task",
    "research_contract",
    "research_continuation",
    "research_gap_summary",
]

# Two continuations on the same child is enough to finish a normal comparison
# and still bounds a worker that keeps stalling.
MAX_RESEARCH_CONTINUATIONS = 2

# Terminal is a first-class research route, not the last resort. The route is
# chosen by speed and reliability, not by tool category: a static page, API,
# JSON document, PDF, or download belongs in the shell, while a real browser is
# reserved for JavaScript, interaction, or a visible window.
TOOL_CHOICE_RULE = (
    "Choose the fastest reliable route for the job. Prefer terminal/shell (curl, "
    "wget, python3, jq, pdftotext, yt-dlp, rg, or a bounded headless browser) for "
    "public static pages, APIs, JSON/XML, PDFs, downloads, text extraction, and "
    "pagination. Use web_search/web_extract for quick public lookups. Use "
    "web_browse/OpenCLI only when the page needs JavaScript, a real browser "
    "session, clicks/typing, or a visible window. Never open a browser to read a "
    "page curl can read; never use desktop control for something shell can do. "
    "Examples: an API or JSON endpoint -> curl | jq; a public HTML article -> "
    "curl or web_extract; a PDF -> curl + pdftotext; YouTube metadata/transcripts "
    "-> yt-dlp; paginated results -> loop the URL and params in shell; only "
    "escalate to web_browse or desktop when the static result is an app shell or "
    "the task needs interaction."
)

RESEARCH_STANDARD = (
    TOOL_CHOICE_RULE
    + " Research standard: restate the objective and its constraints (subject, dates, "
    "guests, budget, location) before searching. Start with a fast static fetch "
    "(terminal/curl or web_extract); if the result is sparse, an app shell, or "
    "JavaScript-rendered, escalate to web_browse, OpenCLI, or desktop. Record which "
    "route (tool and URL) produced each number. Use at least three query variants "
    "(broad, specific, and site:/exact) and open the actual result pages; search "
    "snippets, AI overviews, and search summaries are leads, never evidence. For a "
    "comparison gather at least five candidates or both pages of the result list, "
    "whichever is smaller; paginate, sort, and filter instead of stopping at the "
    "first page, and treat pagination cursors as opaque values to follow until there "
    "is no next page. Stay bounded: open at most eight result or property pages in "
    "total, never re-open a page you already read, and stop as soon as you have five "
    "candidates with live totals. If a page fails twice, mark it unverified and move "
    "on. For prices record the live price, taxes and fees, the total for "
    "the stated stay (or 2 nights), room/type, cancellation policy, dates, URL, and "
    "the time you read it; label every estimate. Cross-check each number against the "
    "actual page; if a read is cut off, scroll, paginate, or re-open it before "
    'reporting. Return a ranked table with links and a short "what I could not '
    'verify" line. Never ask the parent or user whether to continue: finish the '
    "remaining work or state one concrete blocker."
)

_CONTRACT = """## Research Standard (required for this assignment)

{standard}

Apply it now. Do not stop after one search page, a search-engine answer box, or an
AI overview. Keep going until the objective is met, then return the evidence. If
this is one parallel track in a broader comparison, cover only your assigned
source or candidate group and return the same schema so the coordinator can merge
the tracks without a second search.
"""

_RESEARCH_CUES = re.compile(
    r"\b(find|finds|search|searches|look for|looking for|research|compare|comparison|"
    r"shortlist|option|options|best|alternative|alternatives|recommend|recommendations|"
    r"review|reviews|quote|quotes)\b"
)
_RESEARCH_NOUNS = re.compile(
    r"\b(hotels?|flights?|airfares?|airlines?|apartments?|rentals?|restaurants?|"
    r"listings?|jobs?|shopping|prices?|pricing|rates?|availability|deals?|tickets?|"
    r"products?|laptops?|phones?|cameras?|cars?|insurance|mortgages?|subscriptions?|"
    r"venues?|courses?|providers?|vendors?|services?|destinations?|travel|tours?|"
    r"activities|accommodation|accommodations)\b"
)
_LOCAL_NOISE = re.compile(
    r"\b(file|files|code|function|functions|class|classes|module|modules|repo|"
    r"repository|test|tests|bug|bugs|error|errors|log|logs|config|script|scripts|"
    r"directory|directories|folder|workspace|line|lines|dependency|dependencies|"
    r"import|imports)\b"
)
_PRICE_TASK = re.compile(
    r"\b(price|prices|pricing|rate|rates|cost|costs|cheap|cheaper|cheapest|budget|"
    r"fare|fares|nightly|per night|total|deal|deals|quote|quotes)\b"
)
_WEB_CONTEXT = re.compile(
    r"\b(web|online|internet|website|websites|site|sites|page|pages|http|https|"
    r"booking|bookings)\b"
)
# An explicit desktop/browser action is not market research. The research
# contract would otherwise tell a simple "open Chrome and read the page" worker
# to use curl/web_search and keep collecting sources.
_ACTION_TASK = re.compile(
    r"\b(computer|resident_desktop_run|resident_desktop_press|opencli|launch\s+chrome|"
    r"open\s+chrome|click|type|keypress|key\s*combo|press)\b"
)
_ASSIGNMENT = re.compile(r"## Assignment\s*\n(.*?)(?=\n## |\Z)", re.DOTALL)
_SUPPLIED_FILE = re.compile(
    r"\b(?:in|from|read|using|use)\s+[`'\" ]*[\w./-]+\.(?:txt|csv|md|json|tsv)\b",
    re.IGNORECASE,
)

_PARTIAL_MARKERS = (
    "first page",
    "first result page",
    "only the first",
    "cut off",
    "cut short",
    "truncated",
    "ai overview",
    "ai summary",
    "google overview",
    "google summary",
    "search summary",
    "search snippet",
    "only snippets",
    "snippet only",
    "snippets only",
    "partial result",
    "partial results",
    "incomplete result",
    "incomplete results",
    "could not load the rest",
    "couldn t load the rest",
    "did not open the pages",
    "didn t open the pages",
    "rest of the results",
    "ran out of room",
    "read cut off",
)

_CONTINUE_QUESTION = re.compile(
    r"\b(want me to|should i|shall i|would you like me to|would you like|"
    r"do you want me to|may i|can i go ahead|let me know if you want)\b"
)

# A genuine blocking need returns to the coordinator as a real question. These
# are checked before the completeness rules, so a worker asking for dates does
# not get pushed to invent them.
_BLOCKERS = (
    re.compile(
        r"\b(?:requires?|needs?|awaiting|pending)\b[^.\n]{0,30}"
        r"\b(?:approval|permission|authorization|consent)\b"
    ),
    re.compile(
        r"\b(?:approval|permission|authorization)\b[^.\n]{0,25}"
        r"\b(?:required|needed|to continue|before)\b"
    ),
    # A member discount or a link that merely mentions signing in is not a
    # blocker; the worker must say it needs a session to proceed.
    re.compile(
        r"\b(?:requires?|needs?|must|asks? (?:me )?to|asked? (?:me )?to|cannot|can t|could not|couldn t)\b"
        r"[^.\n]{0,40}\b(?:sign|log)\s?in\b"
    ),
    re.compile(r"\b(?:sign|log)\s?in\b[^.\n]{0,30}\b(?:required|needed|to continue|first)\b"),
    re.compile(r"\bcaptcha\b|\bmfa\b|\b2fa\b|\btwo factor\b|\bverification code\b"),
    re.compile(
        r"\b(?:need|need to know|tell me|what s|what is|what|which|share|confirm)\b"
        r"[^.\n]{0,60}\b(?:dates?|check in|check out|guests?|budget|city|destination)\b"
    ),
    re.compile(
        r"\b(?:which|what)\s+(?:hotel|flight|listing|item|option|property|one)\b"
        r"[^.\n]{0,40}\b(?:do you|would you|should|prefer)\b"
    ),
)
_NEGATED = re.compile(r"\b(?:no|not|without|never)\s+(?:\w+\s+){0,3}$")
_URL = re.compile(r"https?://[^\s)\]<>\"']+")
_CURRENCY = re.compile(
    r"(?:US\$|CA\$|AU\$|[$€£¥₩₹])\s?\d"
    r"|\b\d[\d,.]*\s?(?:USD|EUR|GBP|JPY|CAD|AUD|SGD|KRW|INR)\b"
    r"|\b(?:USD|EUR|GBP|JPY|CAD|AUD|SGD|KRW|INR)\s?\d"
)


def _normal(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def assignment_text(message: str) -> str:
    """Return the worker assignment from a delegation prompt.

    A delegated worker's prompt includes shared project context and the
    research contract. Intent classification must use the assignment only:
    context can contain "fix"/"bug" from an unrelated operator message, which
    used to put a desktop worker into the lean repair loop.
    """
    text = message or ""
    if not text.lstrip().startswith("# Delegation Prompt"):
        return text
    match = _ASSIGNMENT.search(text)
    return match.group(1).strip() if match else text


def is_research_task(task: str) -> bool:
    """True when the assignment is discovery, comparison, or market research.

    Local code work that happens to use "find" or "search" stays out: a file,
    repository, test, or function is not a source list. Explicit desktop or
    browser actions are also out; they are instructions to operate the UI, not
    requests to collect a source-backed comparison.
    """
    text = _normal(task)
    if not text:
        return False
    if _SUPPLIED_FILE.search(task) and not _WEB_CONTEXT.search(text):
        return False
    if _ACTION_TASK.search(text) and not _RESEARCH_NOUNS.search(text):
        return False
    if _RESEARCH_NOUNS.search(text):
        return True
    if not _RESEARCH_CUES.search(text):
        return False
    return not _LOCAL_NOISE.search(text)


def research_contract(task: str) -> str:
    """The standard appended to a research worker's delegation prompt."""
    return _CONTRACT.format(standard=RESEARCH_STANDARD)


def _needs_sources(task: str) -> bool:
    text = _normal(task)
    return bool(_RESEARCH_NOUNS.search(text) or _WEB_CONTEXT.search(text))


def _is_price_task(task: str) -> bool:
    return bool(_PRICE_TASK.search(_normal(task)))


def _blocker(text: str) -> str | None:
    lowered = (text or "").lower()
    for pattern in _BLOCKERS:
        for match in pattern.finditer(lowered):
            prefix = lowered[max(0, match.start() - 16) : match.start()]
            if _NEGATED.search(prefix):
                continue
            return match.group(0).strip()
    return None


def _distinct_urls(text: str) -> int:
    return len({url.rstrip(".,;:!?)]}\"'") for url in _URL.findall(text or "")})


def _gap_reasons(task: str, response: str) -> list[str]:
    text = response or ""
    flat = _normal(text)
    reasons: list[str] = []
    if any(marker in flat for marker in _PARTIAL_MARKERS):
        reasons.append("the previous read was partial or cut off")
    if _CONTINUE_QUESTION.search(flat[-240:]):
        reasons.append("the result ended by asking whether to continue instead of finishing")
    if _needs_sources(task) and _distinct_urls(text) < 2:
        reasons.append("fewer than two distinct source URLs were returned")
    if _is_price_task(task):
        if not _CURRENCY.search(text):
            reasons.append("no live currency amount was returned")
        if not _URL.search(text):
            reasons.append("no source URL backs the price")
    return reasons


def research_gap_summary(task: str, response: str) -> str | None:
    """A short evidence-gap note, or ``None`` when the result is usable.

    A named blocker is never an evidence gap: the coordinator must see the real
    question, not a retry against a missing fact or an approval boundary.
    """
    if not is_research_task(task):
        return None
    if _blocker(response):
        return None
    reasons = _gap_reasons(task, response)
    return "; ".join(reasons) if reasons else None


def research_continuation(task: str, response: str, round_no: int) -> str | None:
    """Return a follow-up prompt when a partial research result needs another run.

    ``round_no`` counts completed continuation rounds: 0 is the first response,
    so rounds 0 and 1 can continue and round 2 is the ceiling. A genuine
    blocker (approval, sign-in/CAPTCHA/MFA, or a missing user fact) returns
    ``None`` and goes back to the coordinator as a real question.
    """
    if round_no >= MAX_RESEARCH_CONTINUATIONS:
        return None
    if not is_research_task(task):
        return None
    if _blocker(response):
        return None
    reasons = _gap_reasons(task, response)
    if not reasons:
        return None
    missing = "\n".join(f"- {reason}" for reason in reasons)
    return (
        "Continue the same assignment. This is not a new task and you must not ask "
        "whether to continue or restate the request.\n"
        f"Your previous result is incomplete:\n{missing}\n"
        "Do the missing work now with the fastest reliable route: a static fetch "
        "through terminal/curl or web_extract for public pages and APIs, escalating "
        "to web_browse, OpenCLI, or desktop only when the page needs JavaScript or "
        "interaction. Do not switch to a browser when static HTTP already works, and "
        "do not repeat a read you already have. Run the additional query variants, "
        "follow the next-page links or cursors, and cross-check every number against "
        "the page. Record which route produced each number. Then return the completed "
        'ranked table with links and the short "what I could not verify" line. If '
        "one concrete blocker makes the rest impossible, state only that blocker."
    )
