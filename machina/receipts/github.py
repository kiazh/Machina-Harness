"""GitHub PR surfaces: attach receipt, read base-branch policy, gate checks.

All external commands are fixed ``argv`` arrays executed without a shell
(``subprocess.run(argv, shell=False)`` or an injected runner with the same
contract). The gate reads policy from the PR base ref only, posts a row-by-row
comment and check run, and never merges, approves, or pushes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from machina.receipts.bundle import BundleError, load_bundle, receipt_summary_markdown
from machina.receipts.canonical import (
    canonical_json,
    redact_text,
)
from machina.receipts.policy import PolicyError, load_policy_from_git
from machina.receipts.signing import unsigned_receipt_hash
from machina.receipts.verify import verify_bundle

Runner = Callable[[list[str], str], str]
MAX_COMMENT_CHARS = 60_000
_PR_RE = re.compile(r"^[0-9]{1,10}$")
_COMMENT_START = "<!-- machina-work-receipt-json:start -->"
_COMMENT_END = "<!-- machina-work-receipt-json:end -->"
_COMMENT_MARKER = "<!-- machina-receipts-gate:v1 -->"
_MAX_COMMENT_JSON = 48_000


class GateError(RuntimeError):
    """PR attach/gate action failed."""


def _default_runner(argv: list[str], cwd: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        "GH_PROMPT_DISABLED": "1",
        "NO_COLOR": "1",
        "LC_ALL": "C",
    }
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        if key in os.environ:
            env[key] = os.environ[key]
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise GateError(detail[:500] or f"{argv[0]} failed")
    return (result.stdout or "").strip()


def _status_icon(status: str) -> str:
    return {"pass": "PASS", "fail": "FAIL", "warn": "WARN", "skip": "SKIP"}.get(status, "SKIP")


def render_pr_comment(result: dict[str, Any], receipt: dict[str, Any] | None = None) -> str:
    """Row-by-row PR comment markdown summarizing gate verification rows."""
    summary = result.get("summary") or {}
    status = str(result.get("status") or "fail")
    policy = result.get("policy") or {}
    source = policy.get("source") or {}
    lines = [
        f"{_COMMENT_MARKER}",
        f"## Machina Receipts Gate — {_status_icon(status)}",
        "",
        f"- **Receipt:** `{result.get('receipt_id') or '?'}` ({(result.get('receipt_version') or '')})",
        f"- **Receipt hash:** `{result.get('receipt_hash') or '?'}`",
        f"- **Provenance:** `{result.get('provenance_level') or '?'}`"
        + (
            f" → effective `{result.get('effective_provenance')}`"
            if result.get("effective_provenance")
            and result.get("effective_provenance") != result.get("provenance_level")
            else ""
        ),
        f"- **Policy:** `{policy.get('name') or '?'}` from `{source.get('ref') or source.get('path') or source.get('kind') or '?'}` "
        f"@ `{str(source.get('commit') or '')[:12]}` hash `{str(policy.get('policy_hash') or '')[:16]}…`",
        f"- **Rows:** {summary.get('pass', 0)} pass · {summary.get('fail', 0)} fail · "
        f"{summary.get('warn', 0)} warn · {summary.get('skip', 0)} skip",
        "",
        "| Row | Category | Status | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for row in result.get("rows") or []:
        detail = (
            redact_text(str(row.get("detail") or ""), limit=500)
            .replace("|", "\\|")
            .replace("\n", " ")
        )
        lines.append(
            f"| `{row.get('id')}` | {row.get('category')} | **{_status_icon(str(row.get('status') or 'skip'))}** | {detail} |"
        )
    lines.extend(
        [
            "",
            "A green gate means the receipt matched the base-branch policy row-by-row: signature/trust anchor, "
            "base-commit and file/diff binding, approval-claim binding, checks on the final diff, disclosures, and "
            "policy limits. It does not prove program correctness or replace human review. This action never auto-merges.",
            "",
        ]
    )
    return "\n".join(lines)


def render_receipt_comment_body(receipt: dict[str, Any], receipt_json: str | None = None) -> str:
    """Comment body posted by ``attach-pr`` containing the receipt JSON block."""
    payload = receipt_json or canonical_json(receipt)
    if len(payload) > _MAX_COMMENT_JSON:
        raise GateError(
            "receipt JSON is too large for a PR comment; attach the bundle as a build artifact instead"
        )
    body = (
        receipt_summary_markdown(receipt)
        + "\n"
        + _COMMENT_START
        + "\n```json\n"
        + payload
        + "\n```\n"
        + _COMMENT_END
        + "\n"
    )
    if len(body) > MAX_COMMENT_CHARS:
        raise GateError("PR comment exceeds GitHub size bound")
    return body


def extract_receipts_from_comment_bodies(bodies: list[str]) -> list[dict[str, Any]]:
    """Extract Work Receipt JSON documents from attach-pr comment bodies."""
    from machina.receipts.bundle import parse_strict_json

    found: list[dict[str, Any]] = []
    for body in bodies:
        if not isinstance(body, str):
            continue
        start = body.find(_COMMENT_START)
        end = body.find(_COMMENT_END, start + len(_COMMENT_START)) if start >= 0 else -1
        if start < 0 or end < 0:
            continue
        block = body[start + len(_COMMENT_START) : end]
        fence = re.search(r"```json\s*\n(.*?)\n```", block, re.S)
        candidate = fence.group(1) if fence else block.strip()
        try:
            parsed = parse_strict_json(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict) and parsed.get("receipt_version"):
            found.append(parsed)
    return found


def _pr_from_comments(comments: Any) -> list[str]:
    bodies: list[str] = []
    if not isinstance(comments, list):
        return bodies
    for item in comments:
        if isinstance(item, str):
            bodies.append(item)
        elif isinstance(item, dict):
            body = item.get("body")
            if isinstance(body, str):
                bodies.append(body)
    return bodies


def attach_receipt_to_pr(
    repo: str | Path,
    bundle_path: str | Path,
    *,
    pr_number: int | str | None = None,
    confirmed: bool = False,
    confirm_fn: Callable[[str], bool] | None = None,
    runner: Runner | None = None,
) -> dict[str, Any]:
    """Post a receipt bundle as a PR comment after explicit confirmation.

    The only external command is a fixed ``gh pr comment`` argv (never a
    shell). No commit, push, merge, approval, or edit occurs.
    """
    root = Path(repo).expanduser().resolve()
    pr_text = str(pr_number) if pr_number is not None else ""
    if pr_number is not None and not _PR_RE.fullmatch(pr_text):
        raise GateError("pr number must be a positive integer")
    loaded = load_bundle(bundle_path)
    receipt = loaded.receipt
    if not receipt.get("receipt_version"):
        raise GateError("bundle does not contain a Work Receipt")
    # Use the pretty receipt JSON already bundled so the comment matches the
    # signed document byte-for-byte when possible.
    if loaded.bundle_dir is not None:
        receipt_json = (loaded.bundle_dir / "receipt.json").read_text(encoding="utf-8").strip()
    else:
        receipt_json = canonical_json(receipt)
    if len(receipt_json) > _MAX_COMMENT_JSON:
        compressed = canonical_json(receipt)
        if len(compressed) > _MAX_COMMENT_JSON:
            raise GateError("receipt too large for a PR comment")
        receipt_json = compressed
    body = render_receipt_comment_body(receipt, receipt_json)
    prompt = (
        f"Attach Work Receipt {receipt.get('receipt_id')} to "
        f"{'PR #' + pr_text if pr_text else 'the current branch PR'} in {root}? "
        "This posts a comment containing the receipt JSON. No files are committed, pushed, merged, or approved."
    )
    if not confirmed:
        if confirm_fn is None:
            raise GateError(
                "explicit confirmation required: pass --confirm or answer an interactive prompt"
            )
        if not confirm_fn(prompt):
            raise GateError("aborted: operator did not confirm PR attachment")
    run = runner or _default_runner
    if not pr_text:
        resolved = run(["gh", "pr", "view", "--json", "number", "-q", ".number"], str(root)).strip()
        if not _PR_RE.fullmatch(resolved):
            raise GateError("could not resolve the pull request number for this branch")
        pr_text = resolved
    argv = ["gh", "pr", "comment", pr_text, "--body", body]
    output = run(argv, str(root))
    return {
        "pr": int(pr_text),
        "argv": argv[:4] + ["--body", f"<{len(body)} chars>"],
        "bytes": len(body.encode("utf-8")),
        "receiptId": receipt.get("receipt_id"),
        "receiptHash": unsigned_receipt_hash(receipt),
        "output": output[:500],
        "confirmed": True,
    }


def read_pr_context(
    repo: str | Path, pr_number: int | str, *, runner: Runner | None = None
) -> dict[str, Any]:
    """Read PR metadata and attached receipt JSON from comments (fixed gh argv)."""
    pr_text = str(pr_number)
    if not _PR_RE.fullmatch(pr_text):
        raise GateError("pr number must be a positive integer")
    run = runner or _default_runner
    root = str(Path(repo).expanduser().resolve())
    raw = run(
        [
            "gh",
            "pr",
            "view",
            pr_text,
            "--json",
            "number,baseRefName,headRefName,headRefOid,comments",
        ],
        root,
    )
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise GateError("gh pr view returned invalid JSON") from error
    if not isinstance(data, dict):
        raise GateError("gh pr view returned unexpected payload")
    comments = data.get("comments")
    bodies = _pr_from_comments(comments)
    return {
        "number": data.get("number") or int(pr_text),
        "baseRefName": str(data.get("baseRefName") or ""),
        "headRefName": str(data.get("headRefName") or ""),
        "headRefOid": str(data.get("headRefOid") or ""),
        "comments": bodies,
        "receipts": extract_receipts_from_comment_bodies(bodies),
    }


def post_pr_comment(
    repo: str | Path, pr_number: int | str, body: str, *, runner: Runner | None = None
) -> dict[str, Any]:
    pr_text = str(pr_number)
    if not _PR_RE.fullmatch(pr_text):
        raise GateError("pr number must be a positive integer")
    if len(body) > MAX_COMMENT_CHARS:
        raise GateError("PR comment exceeds GitHub size bound")
    run = runner or _default_runner
    root = str(Path(repo).expanduser().resolve())
    argv = ["gh", "pr", "comment", pr_text, "--body", body]
    output = run(argv, root)
    return {
        "posted": True,
        "pr": int(pr_text),
        "bytes": len(body.encode("utf-8")),
        "output": output[:500],
    }


def post_check_run(
    repo: str | Path,
    head_sha: str,
    result: dict[str, Any],
    *,
    name: str = "machina-receipts-gate",
    runner: Runner | None = None,
    repo_slug: str | None = None,
) -> dict[str, Any]:
    """Create a completed GitHub check run via fixed ``gh api`` argv."""
    if not re.fullmatch(r"[0-9a-f]{7,64}", str(head_sha or "")):
        raise GateError("head sha must be a hex commit id")
    run = runner or _default_runner
    root = str(Path(repo).expanduser().resolve())
    slug = repo_slug or os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug or ""):
        slug = run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], root
        ).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug or ""):
        raise GateError("could not resolve repository slug for check run")
    status = str(result.get("status") or "fail")
    conclusion = "success" if status == "pass" else "failure" if status == "fail" else "neutral"
    summary = render_pr_comment(result).replace(_COMMENT_MARKER + "\n", "")
    summary = summary[:60_000]
    title = f"Machina Receipts Gate: {status.upper()}"
    argv = [
        "gh",
        "api",
        "--method",
        "POST",
        f"repos/{slug}/check-runs",
        "-f",
        f"name={name}",
        "-f",
        f"head_sha={head_sha}",
        "-f",
        "status=completed",
        "-f",
        f"conclusion={conclusion}",
        "-f",
        f"output[title]={title}",
        "-f",
        f"output[summary]={summary}",
    ]
    run(argv, root)
    return {
        "posted": True,
        "slug": slug,
        "head_sha": head_sha,
        "conclusion": conclusion,
        "name": name,
    }


def _find_bundle_candidates(repo: Path) -> list[Path]:
    candidates: list[Path] = []
    receipts_dir = repo / ".machina" / "receipts"
    if receipts_dir.is_dir():
        for path in sorted(receipts_dir.glob("*/receipt.json")):
            candidates.append(path.parent)
        for path in sorted(receipts_dir.glob("*.json")):
            candidates.append(path)
    return candidates


def run_gate(
    *,
    repo: str | Path,
    bundle_path: str | Path | None,
    policy_path: str,
    base_ref: str | None = None,
    pr_number: int | str | None = None,
    post_comment: bool = False,
    post_check: bool = False,
    head_sha: str | None = None,
    reexecute: bool = False,
    runner: Runner | None = None,
    check_name: str = "machina-receipts-gate",
    repo_slug: str | None = None,
) -> dict[str, Any]:
    """Run the PR gate: base-branch policy, verification, optional comment/check.

    Never auto-merges or pushes. Returns a JSON-serializable result with the
    verification rows, rendered comment, and any posting outcomes.
    """
    root = Path(repo).expanduser()
    try:
        root = root.resolve()
    except OSError:
        pass
    run = runner or _default_runner
    notes: list[str] = []
    pr_context: dict[str, Any] | None = None
    effective_base = base_ref
    effective_head = head_sha
    if pr_number is not None:
        try:
            pr_context = read_pr_context(root, pr_number, runner=run)
            if not effective_base:
                effective_base = pr_context.get("baseRefName") or ""
            if not effective_head:
                effective_head = pr_context.get("headRefOid") or ""
        except GateError as error:
            notes.append(f"PR context unavailable: {redact_text(str(error), limit=200)}")
    # Environment fallback used by GitHub Actions.
    if not effective_base:
        effective_base = os.environ.get("GITHUB_BASE_REF", "").strip()
    if not effective_head:
        effective_head = (
            os.environ.get("GITHUB_HEAD_SHA", "").strip()
            or os.environ.get("GITHUB_SHA", "").strip()
        )
    if not effective_base:
        result_error = {
            "status": "fail",
            "passed": False,
            "summary": {
                "rows": 1,
                "pass": 0,
                "fail": 1,
                "warn": 0,
                "skip": 0,
                "status": "fail",
                "passed": False,
            },
            "rows": [
                {
                    "id": "gate.base_ref",
                    "category": "gate",
                    "status": "fail",
                    "detail": "base ref is required to read policy from the base branch",
                    "title": "gate.base_ref",
                }
            ],
            "receipt_id": "",
            "receipt_hash": "",
            "provenance_level": "",
            "effective_provenance": "",
            "policy": {"name": "", "policy_hash": "", "source": {}},
            "limits_disclosed": [],
        }
        return {
            "status": "fail",
            "verify": result_error,
            "comment": render_pr_comment(result_error),
            "posted": {},
            "policySource": {},
            "notes": notes,
            "exitCode": 1,
        }

    policy: dict[str, Any] | None = None
    policy_source: dict[str, Any] = {}
    policy_errors: list[dict[str, str]] = []
    policy_load_error = ""
    try:
        policy, policy_source = load_policy_from_git(root, effective_base, policy_path, runner=run)
    except PolicyError as error:
        policy_load_error = str(error)
        policy_errors.append({"path": "policy", "code": "policy_load_failed", "detail": str(error)})
    if policy is None:
        policy = {}

    resolved_bundle = Path(bundle_path).expanduser() if bundle_path else None
    if resolved_bundle is not None and not resolved_bundle.exists():
        resolved_bundle = None
    if resolved_bundle is None:
        for candidate in _find_bundle_candidates(root):
            resolved_bundle = candidate
            break
    comment_receipt: dict[str, Any] | None = None
    temp_receipt_path: Path | None = None
    if resolved_bundle is None and pr_context:
        receipts = pr_context.get("receipts") or []
        if receipts:
            comment_receipt = receipts[-1]
            fd, tmp_name = tempfile.mkstemp(prefix="machina-pr-receipt-", suffix=".json")
            os.close(fd)
            temp_receipt_path = Path(tmp_name)
            temp_receipt_path.write_text(canonical_json(comment_receipt), encoding="utf-8")
            resolved_bundle = temp_receipt_path
            notes.append("bundle read from PR comment marker")
    if resolved_bundle is None:
        missing_result = {
            "verify_version": "work-receipt-verify-v0.1",
            "receipt_version": "work-receipt-v0.1",
            "receipt_id": "",
            "receipt_hash": "",
            "policy": {
                "name": policy.get("name", ""),
                "policy_hash": policy_source.get("policy_hash", ""),
                "source": policy_source,
            },
            "status": "fail",
            "passed": False,
            "summary": {
                "rows": 1,
                "pass": 0,
                "fail": 1,
                "warn": 0,
                "skip": 0,
                "status": "fail",
                "passed": False,
            },
            "rows": [
                {
                    "id": "bundle.missing",
                    "category": "bundle",
                    "status": "fail",
                    "detail": "no receipt bundle was provided, committed under .machina/receipts/, or attached in a PR comment",
                    "title": "bundle.missing",
                }
            ],
            "provenance_level": "",
            "effective_provenance": "",
            "limits_disclosed": [],
        }
        if policy_load_error:
            missing_result["rows"].append(
                {
                    "id": "policy.load",
                    "category": "policy",
                    "status": "fail",
                    "detail": f"could not load policy from base ref {effective_base!r}: {redact_text(policy_load_error, limit=240)}",
                    "title": "policy.load",
                }
            )
            missing_result["summary"]["rows"] += 1
            missing_result["summary"]["fail"] += 1
        comment = render_pr_comment(missing_result)
        posted: dict[str, Any] = {}
        if post_comment and pr_number is not None:
            posted["comment"] = post_pr_comment(root, pr_number, comment, runner=run)
        if post_check and effective_head:
            posted["check"] = post_check_run(
                root,
                effective_head,
                missing_result,
                name=check_name,
                runner=run,
                repo_slug=repo_slug,
            )
        return {
            "status": "fail",
            "verify": missing_result,
            "comment": comment,
            "posted": posted,
            "policySource": policy_source,
            "notes": notes,
            "exitCode": 1,
        }

    try:
        verify_result = verify_bundle(
            resolved_bundle,
            policy=policy if policy else None,
            policy_source=policy_source
            or {"kind": "git", "ref": effective_base, "path": policy_path},
            repo=root,
            reexecute=reexecute,
        )
    except Exception as error:  # defensive: gate errors are failed rows, never crashes
        verify_result = {
            "verify_version": "work-receipt-verify-v0.1",
            "receipt_version": "work-receipt-v0.1",
            "receipt_id": "",
            "receipt_hash": "",
            "policy": {
                "name": policy.get("name", ""),
                "policy_hash": policy_source.get("policy_hash", ""),
                "source": policy_source,
            },
            "status": "fail",
            "passed": False,
            "summary": {
                "rows": 1,
                "pass": 0,
                "fail": 1,
                "warn": 0,
                "skip": 0,
                "status": "fail",
                "passed": False,
            },
            "rows": [
                {
                    "id": "gate.verify_error",
                    "category": "gate",
                    "status": "fail",
                    "detail": f"verification error: {type(error).__name__}",
                    "title": "gate.verify_error",
                }
            ],
            "provenance_level": "",
            "effective_provenance": "",
            "limits_disclosed": [],
        }
    if policy_errors and policy_load_error:
        verify_row = {
            "id": "policy.load",
            "category": "policy",
            "status": "fail",
            "detail": f"could not load policy from base ref {effective_base!r}: {redact_text(policy_load_error, limit=240)}",
            "title": "policy.load",
        }
        verify_result["rows"] = [*verify_result.get("rows", []), verify_row]
        from machina.receipts.reports import summarize_rows

        summary = summarize_rows(verify_result["rows"])
        verify_result.update(
            {"summary": summary, "status": summary["status"], "passed": summary["passed"]}
        )
    if comment_receipt is not None:
        # Provide the comment receipt to renderer for limits.
        receipt_for_comment = comment_receipt
    else:
        try:
            receipt_for_comment = load_bundle(resolved_bundle).receipt
        except BundleError:
            receipt_for_comment = None
    comment = render_pr_comment(verify_result, receipt_for_comment)
    posted = {}
    try:
        if post_comment and pr_number is not None:
            posted["comment"] = post_pr_comment(root, pr_number, comment, runner=run)
        if post_check and effective_head:
            posted["check"] = post_check_run(
                root,
                effective_head,
                verify_result,
                name=check_name,
                runner=run,
                repo_slug=repo_slug,
            )
    except GateError as error:
        notes.append(f"posting failed: {redact_text(str(error), limit=200)}")
        posted["error"] = str(error)[:300]
    if temp_receipt_path is not None:
        try:
            temp_receipt_path.unlink()
        except OSError:
            pass
    status = str(verify_result.get("status") or "fail")
    exit_code = 0 if status == "pass" else 2 if status == "review" else 1
    if posted.get("error"):
        exit_code = 1
    return {
        "status": status,
        "verify": verify_result,
        "comment": comment,
        "posted": posted,
        "policySource": policy_source,
        "notes": notes,
        "exitCode": exit_code,
    }


__all__ = [
    "GateError",
    "MAX_COMMENT_CHARS",
    "attach_receipt_to_pr",
    "extract_receipts_from_comment_bodies",
    "post_check_run",
    "post_pr_comment",
    "read_pr_context",
    "render_pr_comment",
    "render_receipt_comment_body",
    "run_gate",
]
