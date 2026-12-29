"""Run a real Shadow CLI read over a cancelled or fully committed graph."""

import pytest
from asgiref.sync import sync_to_async

from src.runs import persistence
from src.runs.services import create_run, request_cancel
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import work
from tests.integration.test_shadow_policies_cli import commands

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
http = fixtures.http
owner = fixtures.owner


@pytest.mark.parametrize("cancel", [False, True])
async def test_shadow_step_count_agrees_with_checkpoint(
    owner, workflow_factory, http, monkeypatch, tmp_path, cancel
):
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": k,
                "kind": "condition",
                "config": {"condition": {"path": "input.ok", "op": "truthy"}},
            }
            for k in ("a", "b")
        ],
        edges=[],
        limits={"max_parallel_nodes": 2},
    )
    run = await create_run(flow.pk, {"ok": True}, owner)
    save = persistence.save_progress

    async def pause(*args, **kwargs):
        event = kwargs.get("node_event")
        if event and event[0].value == "node_enter" and event[1]["node_id"] == "b":
            await request_cancel(run.pk, owner)
        return await save(*args, **kwargs)

    if cancel:
        monkeypatch.setattr(persistence, "save_progress", pause)
    await work(run)
    assert run.status == ("cancelled" if cancel else "completed")
    policy = tmp_path / "candidate.json"
    policy.write_text('{"limits":{"max_steps":1}}')
    (page,) = await sync_to_async(commands)(str(policy), "--run-id", str(run.pk))
    (record,) = page["runs"]
    assert record["processed"] == await run.event_records.acount()
    assert record["has_more"] is False
    expected = run.checkpoint["executed_steps"]
    assert (expected, max(0, expected - 1)) == (
        record["counters"]["steps"],
        record["candidate"]["deny"],
    )
