"""Machina Receipts: portable, verifiable Work Receipt v0.1.

Public format namespace: ``work-receipt-v0.1`` (JSON Schema and spec under
``spec/work-receipt-v0.1/``). See ``docs/RECEIPTS.md`` for the user guide.
"""

from __future__ import annotations

from machina.receipts.canonical import SCHEMA_VERSION
from machina.receipts.rules import PROVENANCE_LEVELS

__all__ = ["PROVENANCE_LEVELS", "SCHEMA_VERSION"]
