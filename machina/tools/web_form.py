"""Inspect and submit explicitly reviewed static public forms."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from machina.connectors.action_receipts import dispatch_once, previous_receipt, validate_key
from machina.connectors.http_transport import pinned_http_transport
from machina.connectors.mcp_client import _classify_host
from machina.connectors.models import CallOutcome
from machina.core.exceptions import ToolError
from machina.tools.agents import active_agent_scope
from machina.tools.base import registry

_MAX_BODY = 192_000
_MAX_FIELDS = 32
_MAX_FIELD = 2_000
_INPUT_TYPES = {"text", "email", "url", "tel", "textarea"}
_CSRF_FIELDS = frozenset(
    {
        "csrf",
        "_csrf",
        "csrf_token",
        "csrfmiddlewaretoken",
        "authenticity_token",
        "__requestverificationtoken",
    }
)
_NAME = re.compile(r"[\w.\[\]-]{1,80}", re.ASCII)
_HEX = re.compile(r"[0-9a-f]{64}")


def _public_origin(url: str) -> tuple[str, int]:
    if not isinstance(url, str) or not url or len(url) > 2048 or not url.isprintable():
        raise ToolError("A public HTTPS form URL is required")
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or "\\" in url
        ):
            raise ValueError
        if parsed.port == 0:
            raise ValueError
        return parsed.hostname, parsed.port or 443
    except ValueError as error:
        raise ToolError("Use a public HTTPS URL without credentials or a fragment") from error


@dataclass
class Form:
    action: str
    fields: dict[str, tuple[str, bool]] = field(default_factory=dict)
    hidden: dict[str, str] = field(default_factory=dict)
    supported: bool = True

    @property
    def revision(self) -> str:
        # Anti-CSRF values may rotate when the form is fetched again. Other
        # hidden fields can select the listing or account and belong to the review.
        hidden = sorted(
            (name, None if name.casefold() in _CSRF_FIELDS else value)
            for name, value in self.hidden.items()
        )
        model = json.dumps(
            [self.action, sorted(self.fields.items()), hidden],
            separators=(",", ":"),
        )
        return hashlib.sha256(model.encode()).hexdigest()


class Forms(HTMLParser):
    def __init__(self, html: str, url: str):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.origin = _public_origin(url)
        self.forms: list[Form] = []
        self.current: Form | None = None
        self.has_base = False
        self.feed(html)
        if self.has_base:
            self.forms.clear()

    def handle_starttag(self, tag, values):
        attrs = dict(values)
        if tag == "base" and "href" in attrs:
            self.has_base = True
        if tag == "form":
            action = urljoin(self.url, attrs.get("action") or self.url)
            try:
                supported = self.origin == _public_origin(action)
            except ToolError:
                supported = False
            self.current = Form(
                action,
                supported=supported
                and "onsubmit" not in attrs
                and (attrs.get("method") or "").lower() == "post"
                and (attrs.get("enctype") or "application/x-www-form-urlencoded").lower()
                == "application/x-www-form-urlencoded",
            )
            return
        form = self.current
        if form is not None and ((tag == "fieldset" and "disabled" in attrs) or tag == "script"):
            form.supported = False
        if tag not in {"input", "textarea", "select", "button"} or form is None:
            return
        if any(self._alters_action(attr) for attr in attrs) or "form" in attrs:
            form.supported = False
        if "disabled" in attrs:
            return
        kind = (attrs.get("type") or "text").lower() if tag == "input" else tag
        name = attrs.get("name")
        if tag == "button" or kind in {"button", "reset", "submit"}:
            if name:
                form.supported = False
            return
        if (
            not name
            or not _NAME.fullmatch(name)
            or name in form.fields
            or name in form.hidden
            or len(form.fields) + len(form.hidden) >= _MAX_FIELDS
        ):
            form.supported = False
            return
        if kind == "hidden":
            hidden_value = attrs.get("value") or ""
            if len(hidden_value) > _MAX_FIELD:
                form.supported = False
            else:
                form.hidden[name] = hidden_value
        elif kind in _INPUT_TYPES:
            form.fields[name] = (kind, "required" in attrs)
        else:
            form.supported = False

    def handle_endtag(self, tag):
        if tag == "form" and self.current is not None:
            if 0 < len(self.current.fields) and len(self.forms) < 16:
                self.forms.append(self.current)
            self.current = None

    @staticmethod
    def _alters_action(attribute: str) -> bool:
        return attribute in {"formaction", "formmethod", "formenctype", "formtarget"}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=pinned_http_transport(
            httpx, lambda host: _classify_host(host, local_access=False)
        ),
        follow_redirects=False,
        trust_env=False,
        timeout=12.0,
    )


async def _body(response: httpx.Response) -> str:
    if "text/html" not in response.headers.get("content-type", "").lower():
        raise ToolError("The site did not return an HTML page")
    data = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=8192):
        data.extend(chunk)
        if len(data) > _MAX_BODY:
            raise ToolError("The page exceeded the form reader's size limit")
    return data.decode("utf-8", "replace")


async def _form_page(client: httpx.AsyncClient, url: str) -> str:
    async with asyncio.timeout(15), client.stream("GET", url) as response:
        if not response.is_success:
            raise ToolError("The form page could not be read directly")
        return await _body(response)


def _matches_confirmation(html: str, marker: str) -> bool:
    from machina.tools.builtins import extract_text_from_html

    expected = " ".join(marker.split())
    lines = extract_text_from_html("<body>" + html + "</body>", _MAX_BODY).splitlines()
    return any(" ".join(line.split()) == expected for line in lines)


async def _confirmed(
    client: httpx.AsyncClient, response: httpx.Response, action: str, marker: str
) -> bool:
    if response.is_success:
        return _matches_confirmation(await _body(response), marker)
    if response.status_code == 303 and response.headers.get("location"):
        receipt_url = urljoin(action, response.headers["location"])
        if _public_origin(receipt_url) == _public_origin(action):
            async with client.stream("GET", receipt_url) as receipt:
                if receipt.is_success:
                    return _matches_confirmation(await _body(receipt), marker)
    return False


def submit_spec(args: dict) -> dict:
    url, action = args.get("url"), args.get("action")
    if _public_origin(url) != _public_origin(action):
        raise ToolError("The form action must be on the original site")
    revision, fields = args.get("revision"), args.get("fields")
    marker = args.get("confirmation")
    receipt_key = args.get("receipt_key")
    validate_key(receipt_key)
    if (
        not isinstance(revision, str)
        or not _HEX.fullmatch(revision)
        or not isinstance(fields, dict)
        or not 0 < len(fields) <= _MAX_FIELDS
        or any(
            not isinstance(name, str)
            or not _NAME.fullmatch(name)
            or not isinstance(value, str)
            or len(value) > _MAX_FIELD
            for name, value in fields.items()
        )
        or not isinstance(marker, str)
        or not 8 <= len(marker.strip()) <= 160
        or not marker.isprintable()
        or not receipt_key
    ):
        raise ToolError(
            "Provide reviewed fields, the inspected revision, a confirmation marker and a receipt key"
        )
    try:
        field_bytes = sum(len(value.encode()) for value in fields.values())
    except UnicodeEncodeError as error:
        raise ToolError("Form fields must contain valid UTF-8 text") from error
    normalized_marker = " ".join(marker.split())
    if field_bytes > 16_000 or any(
        normalized_marker in " ".join(value.split()) for value in fields.values()
    ):
        raise ToolError("The values exceed the form limit or include the expected confirmation")
    return {
        "operation": "tool.web_form_submit",
        "capabilities": ["web_form_submission"],
        "network": [url, action],
        "content": json.dumps(
            {
                name: args[name]
                for name in ("url", "action", "revision", "fields", "confirmation", "receipt_key")
            },
            sort_keys=True,
        ),
        "timeout": 45,
    }


@registry.register(
    description="Inspect static HTTPS forms on one public page. Returns actions, field names and revisions. Sign-in pages, uploads and dynamic controls need a browser.",
    effects=("net",),
)
async def web_form_inspect(url: str) -> str:
    _public_origin(url)
    async with _client() as client:
        forms = Forms(await _form_page(client, url), url).forms
    return json.dumps(
        {
            "untrusted_page": True,
            "forms": [
                {
                    "action": form.action,
                    "revision": form.revision,
                    "supported": form.supported,
                    "fields": [
                        {"name": name, "type": kind, "required": required}
                        for name, (kind, required) in form.fields.items()
                    ],
                }
                for form in forms
            ],
        }
    )


class _SubmissionResult(str):
    """Keep failure/unknown metadata through tool_batch's result conversion.

    ``tool_batch`` stringifies tool results for the transcript but reads
    ``is_error``/``outcome_unknown`` from the original object before doing so.
    A plain dict-like JSON string would make an ambiguous POST look completed.
    """

    is_error: bool
    outcome_unknown: bool

    def __new__(cls, text: str, *, is_error: bool, outcome_unknown: bool):
        instance = super().__new__(cls, text)
        instance.is_error = is_error
        instance.outcome_unknown = outcome_unknown
        return instance


def _submission_report(result: CallOutcome, confirmation: str) -> _SubmissionResult:
    confirmed = result.ok and result.confirmed
    unknown = bool(result.outcome_unknown) or (not result.ok and not confirmed)
    payload = {
        "confirmed": confirmed,
        "receipt_id": result.receipt_id,
        "replayed": result.replayed,
        "outcome_unknown": unknown,
        "confirmation": confirmation if confirmed else None,
        "message": result.text or result.error,
    }
    text = json.dumps(payload, ensure_ascii=False)
    return _SubmissionResult(text, is_error=not result.ok or unknown, outcome_unknown=unknown)


@registry.register(
    description="Submit one reviewed static HTTPS form. Supply its inspected action and revision, exact verified field values, the complete line of a known service confirmation, and a stable receipt key. An uncertain result must be checked with the service before submitting again.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Inspected public HTTPS page URL"},
            "action": {"type": "string", "description": "Reviewed form action on the same origin"},
            "revision": {"type": "string", "description": "Revision from web_form_inspect"},
            "fields": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Exact verified field values",
            },
            "confirmation": {"type": "string", "description": "Expected confirmation line"},
            "receipt_key": {"type": "string", "description": "Stable idempotency key"},
        },
        "required": ["url", "action", "revision", "fields", "confirmation", "receipt_key"],
        "additionalProperties": False,
    },
    effects=("net",),
)
async def web_form_submit(
    url: str,
    action: str,
    revision: str,
    fields: dict[str, str],
    confirmation: str,
    receipt_key: str,
) -> str:
    from machina.permissions import store as permissions
    from machina.permissions.broker import get_execution_context, inherited_full_authority_is_live
    from machina.permissions.policy import build_request, decide

    agent_id, session = await active_agent_scope()
    spec = submit_spec(
        {
            "url": url,
            "action": action,
            "revision": revision,
            "fields": fields,
            "confirmation": confirmation,
            "receipt_key": receipt_key,
        }
    )
    snapshot = get_execution_context() or {}
    if snapshot.get("session_id") != str(session):
        raise ToolError("Submitting a form requires an approved session")
    request = build_request(
        **spec,
        tool="web_form_submit",
        agent_id=agent_id,
        session_id=str(session),
        mode=snapshot["mode"],
        backend=snapshot["backend"],
        workspace=snapshot["workspace_root"],
    )
    if snapshot.get("digest") != request.digest:
        raise ToolError("The form submission changed after approval")

    previous = await previous_receipt(session, receipt_key, request.digest)
    if previous is not None:
        return _submission_report(previous, confirmation)

    async with _client() as client:
        page = await _form_page(client, url)
        if _matches_confirmation(page, confirmation):
            raise ToolError(
                "The form page already shows the expected confirmation. Check for an existing submission."
            )
        forms = [
            form
            for form in Forms(page, url).forms
            if form.supported and form.action == action and form.revision == revision
        ]
        if len(forms) != 1:
            raise ToolError("The reviewed form is unavailable or changed")
        form = forms[0]
        if set(fields) - form.fields.keys() or any(
            required and not fields.get(name) for name, (_, required) in form.fields.items()
        ):
            raise ToolError("The form fields do not match the reviewed form")
        approval = snapshot.get("approval_id")
        if approval:
            allowed = await permissions.live_execution_claim(approval, request)
        else:
            allowed = (
                decide(request, await permissions.list_grants(str(session), fresh=True)).verdict
                == "allowed"
            )
        if not allowed or (
            request.mode == "full" and not await inherited_full_authority_is_live(fresh=True)
        ):
            raise ToolError("Permission expired or was revoked before submission")

        async def send() -> CallOutcome:
            try:
                async with asyncio.timeout(20):
                    async with client.stream(
                        "POST", action, data={**form.hidden, **fields}
                    ) as result:
                        if await _confirmed(client, result, action, confirmation):
                            return CallOutcome(ok=True, confirmed=True)
            except (httpx.HTTPError, TimeoutError, ToolError):
                pass
            return CallOutcome(
                ok=False,
                outcome_unknown=True,
                error="The service did not return verified confirmation. Check its history before submitting again.",
            )

        result = await dispatch_once(str(session), receipt_key, request.digest, send)
    return _submission_report(result, confirmation)
