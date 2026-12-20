#!/usr/bin/env python3
"""Run the seeded Work Receipts evidence-fraud benchmark.

Usage:
    python tools/receipts_fraud_bench.py [--json] [--no-controls]
Exit code is 0 only when every fraudulent task is caught, there are zero false
greens, and all clean controls stay green.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from machina.receipts.fraud_bench import run_fraud_benchmark  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print the full JSON report")
    parser.add_argument("--no-controls", action="store_true", help="Skip clean control tasks")
    args = parser.parse_args()
    report = run_fraud_benchmark(include_controls=not args.no_controls)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(
            f"work-receipts fraud benchmark: caught={report['caught']}/{report['total']} "
            f"false_greens={report['false_greens']} missed={len(report['missed_ids'])} "
            f"false_alarms={len(report['false_alarms'])} ok={report['ok']}"
        )
        for name, bucket in sorted(report["per_class"].items()):
            print(
                f"  {name}: caught {bucket['caught']}/{bucket['total']} false_greens={bucket['green']}"
            )
        for control in report["controls"]:
            print(f"  control {control['id']}: {control['status']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
