"""Seeded evidence-fraud benchmark must catch every planted defect (zero false greens)."""

from __future__ import annotations

from machina.receipts.fraud_bench import FRAUD_CLASSES, TASKS, run_fraud_benchmark


def test_fraud_corpus_has_at_least_20_tasks_and_covers_all_classes():
    assert len(TASKS) >= 20
    assert len({task.id for task in TASKS}) == len(TASKS)
    assert set(FRAUD_CLASSES) == {task.category for task in TASKS}
    for fraud_class in FRAUD_CLASSES:
        assert sum(1 for task in TASKS if task.category == fraud_class) >= 2


def test_seeded_fraud_benchmark_has_zero_false_greens_and_green_controls():
    report = run_fraud_benchmark()
    assert report["ok"] is True, report
    assert report["total"] == len(TASKS) >= 20
    assert report["caught"] == report["total"]
    assert report["false_greens"] == 0
    assert report["false_green_ids"] == []
    assert report["missed_ids"] == []
    assert report["false_alarms"] == []
    for fraud_class in FRAUD_CLASSES:
        bucket = report["per_class"][fraud_class]
        assert bucket["caught"] == bucket["total"]
        assert bucket["green"] == 0
    assert report["controls"], "clean controls must run"
    for control in report["controls"]:
        assert control["green"] is True, control
        assert control["status"] == "pass"
    # Every fraudulent task fails (never silently downgrades to pass/review).
    assert all(task["status"] == "fail" for task in report["tasks"])
