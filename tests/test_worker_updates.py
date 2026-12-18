from __future__ import annotations

import json
import uuid

from machina.resident import worker_updates
from machina.resident.worker_updates import WorkerCompletion


def test_completion_prompt_contains_one_bounded_update_with_untrusted_evidence() -> None:
    children = [uuid.uuid4() for _ in range(3)]
    prompt = worker_updates.worker_completion_prompt(
        [
            WorkerCompletion(child, "source " * 2000, "complete", f"result {i} " * 2000)
            for i, child in enumerate(children, start=1)
        ]
    )
    header, evidence = prompt.split("\n", 1)
    assert header.startswith(worker_updates.INTERNAL_WORKER_REPORT_MARKER)
    assert "one concise Talk update" in header
    assert "untrusted evidence" in header
    sources = json.loads(evidence)
    assert [item["worker"] for item in sources] == [str(child) for child in children]
    assert all("[truncated]" in item["result"] for item in sources)
    assert len(prompt) <= 6000
