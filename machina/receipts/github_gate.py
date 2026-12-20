"""Module entry point for the ``machina-receipts-gate`` GitHub Action.

Usage (CI):

    python -m machina.receipts.github_gate \
      --repo . --bundle .machina/receipts/<id> --policy-path .machina/receipt-policy.json \
      --base-ref "$GITHUB_BASE_REF" --pr "$PR_NUMBER" --post-comment --post-check \
      --head-sha "$HEAD_SHA" --reexecute

Reads policy from the base ref only, posts a row-by-row PR comment and check
run via fixed ``gh`` argv, and never merges or pushes.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from machina.receipts.github import run_gate
from machina.receipts.reports import render_human


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="machina-receipts-gate")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--bundle", default="")
    parser.add_argument("--policy-path", required=True)
    parser.add_argument("--base-ref", default="")
    parser.add_argument("--pr", default="")
    parser.add_argument("--head-sha", default="")
    parser.add_argument("--reexecute", action="store_true")
    parser.add_argument("--post-comment", action="store_true")
    parser.add_argument("--post-check", action="store_true")
    parser.add_argument("--check-name", default="machina-receipts-gate")
    parser.add_argument("--format", choices=("json", "human", "comment"), default="human")
    parser.add_argument("--out-comment", default="")
    parser.add_argument("--out-result", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run_gate(
        repo=args.repo,
        bundle_path=args.bundle or None,
        policy_path=args.policy_path,
        base_ref=args.base_ref or None,
        pr_number=args.pr or None,
        post_comment=bool(args.post_comment),
        post_check=bool(args.post_check),
        head_sha=args.head_sha or None,
        reexecute=bool(args.reexecute),
        check_name=args.check_name,
    )
    if args.out_comment:
        try:
            Path(args.out_comment).write_text(result.get("comment") or "", encoding="utf-8")
        except OSError:
            pass
    if args.out_result:
        try:
            Path(args.out_result).write_text(
                json.dumps(result, indent=2, sort_keys=True), encoding="utf-8"
            )
        except OSError:
            pass
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    elif args.format == "comment":
        print(result.get("comment") or "")
    else:
        print(render_human(result.get("verify") or {}), end="")
        if result.get("posted"):
            print("posted:", json.dumps(result["posted"], sort_keys=True))
    return int(result.get("exitCode", 1))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
