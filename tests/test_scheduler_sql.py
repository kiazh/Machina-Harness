import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest

from machina.core import scheduler


@pytest.mark.asyncio
async def test_scheduler_fences_expired_claim_and_resumes_paused_run(
    disposable_postgres, monkeypatch
):
    monkeypatch.setattr(scheduler, "db", disposable_postgres)
    store = scheduler.JobStore()
    session_id = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('test') RETURNING id"
    )
    initial = await store.create(
        name="regular check",
        kind="interval",
        session_id=session_id,
        prompt="Check results",
        interval_seconds=60,
    )

    claims = await asyncio.gather(
        store.claim_due(initial.next_run_at), store.claim_due(initial.next_run_at)
    )
    (first,) = [claim for claim in claims if claim is not None]
    assert first.claim_token is not None
    second = await store.claim_due(first.next_run_at + timedelta(seconds=1))
    assert second is not None and second.claim_token != first.claim_token
    assert not await store.renew_lease(initial.id, first.claim_token)
    assert not await store.finish(initial.id, claim_token=first.claim_token)

    assert await store.finish(initial.id, claim_token=second.claim_token, paused_for=str(uuid4()))
    assert await store.claim_due(second.next_run_at + timedelta(days=1)) is None
    resumed = await store.resume_job(initial.id)
    assert resumed is not None and resumed.status == "idle"
    third = await store.claim_due()
    assert third is not None and third.claim_token not in {first.claim_token, second.claim_token}
    assert await store.finish(initial.id, claim_token=third.claim_token)
