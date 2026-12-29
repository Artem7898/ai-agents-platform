"""Exercise opt-in fan-out through the real outbox, invocation ledger and checkpoints."""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from django.db import transaction
from django.db.models.signals import post_save

from src.runs.models import WorkflowRun
from src.runs.services import create_run, request_cancel
from src.usage.models import LLMInvocation, QuotaWindow
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import MODEL, calls, completion, failure, work
from tests.integration.test_parallel_recovery import interrupt_after

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
http = fixtures.http
owner = fixtures.owner


@pytest_asyncio.fixture
async def diamond(owner, agent_factory, workflow_factory, http, settings):
    settings.LLM_TRANSPORT_MAX_RETRIES = 0
    agent = await agent_factory(owner=owner, model_name="model")

    def ask(node_id, prompt):
        return {
            "id": node_id,
            "kind": "llm_call",
            "agent_id": str(agent.pk),
            "config": {"prompt_template": prompt},
        }

    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": "fork",
                "kind": "condition",
                "config": {"condition": {"path": "input.enabled", "op": "truthy"}},
            },
            ask("left", "left"),
            ask("right", "right"),
            ask("join", "{nodes.left.result}|{nodes.right.result}"),
        ],
        edges=[
            {"source": "fork", "target": "left", "condition": True},
            {"source": "fork", "target": "right", "condition": True},
            {"source": "left", "target": "join"},
            {"source": "right", "target": "join"},
        ],
        output_node_id="join",
        limits={"max_parallel_nodes": 2, "max_steps": 4, "max_output_tokens": 10},
    )
    run = await create_run(flow.pk, {"enabled": True}, owner)
    # Editing the definition after enqueue must not change the frozen scheduler.
    flow.limits = {"max_parallel_nodes": 1}
    await flow.asave(update_fields=["limits"])
    return run


@asynccontextmanager
async def overlapping(run, http, *, retry=False):
    """Neither HTTP request may return until both are durably dispatched."""
    prompts = []
    arrived = asyncio.Event()
    release = asyncio.Event()
    first_failure = asyncio.Event()
    loop = asyncio.get_running_loop()

    def observe(sender, instance, **kwargs):
        if instance.run_id == run.pk and instance.status == "failed":
            transaction.on_commit(lambda: loop.call_soon_threadsafe(first_failure.set))

    async def provider(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        prompts.append(prompt)
        if len(prompts) == 2:
            arrived.set()
        await release.wait()
        if retry and prompt == "left" and prompts.count("left") == 1:
            return failure(503)
        if retry and prompt == "right":
            # The healthy branch is still in flight when the refusal settles.
            await first_failure.wait()
        return completion(prompt.upper())

    http.post(MODEL).mock(side_effect=provider)
    post_save.connect(observe, sender=LLMInvocation, weak=False)
    try:
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            delivery = group.create_task(work(run))
            await arrived.wait()
            assert sorted(prompts) == ["left", "right"]
            saved = await WorkflowRun.objects.aget(pk=run.pk)
            assert saved.checkpoint["completed"] == ["fork"]
            assert saved.checkpoint["executed_steps"] == 3
            rows = await calls(run)
            assert len(rows) == 2
            assert all(row.execution_token == saved.execution_token for row in rows)
            assert all(row.status == "dispatched" and row.reservation_active for row in rows)
            entered = run.event_records.filter(event_type="node_enter")
            assert sorted([e.payload["node_id"] async for e in entered]) == [
                "fork",
                "left",
                "right",
            ]
            yield delivery, prompts
            release.set()
    finally:
        post_save.disconnect(observe, sender=LLMInvocation)


@pytest.mark.parametrize("mode", ["normal", "retry", "expired"])
async def test_fan_in_reuses_committed_branches_on_redelivery(diamond, http, settings, mode):
    run = diamond
    retry = mode == "retry"

    def before_join(saved):
        return set(saved.checkpoint.get("completed", [])) == {"fork", "left", "right"}

    with interrupt_after(WorkflowRun, run, settings, http, before_join, mode == "expired"):
        async with overlapping(run, http, retry=retry) as (delivery, prompts):
            window = await QuotaWindow.objects.aget()
            assert window.used_calls == 2 and window.used_tokens == 0
            assert window.reserved_tokens == sum(row.reserved_tokens for row in await calls(run))
    command = delivery.result()
    hold = 0
    if mode == "expired":
        assert command.status == "processing" and run.status == "running"
        assert before_join(run) and len(prompts) == 2
        assert await run.event_records.filter(event_type="node_exit").acount() == 3
        command = await work(run)
        assert command.attempts == 2
    elif retry:
        assert (command.status, command.attempts, command.last_error) == (
            "pending",
            1,
            "llm_http_503",
        )
        assert run.status == "running" and run.checkpoint["completed"] == ["fork", "right"]
        assert run.checkpoint["context"]["nodes"]["right"]["result"] == "RIGHT"
        failed = await run.llm_invocations.aget(status="failed")
        assert failed.node_id == "left" and failed.reservation_active
        hold = failed.reserved_tokens
        assert run.checkpoint["usage"]["budget_tokens"] == 10 + hold
        assert (await work(run)).attempts == 1 and len(prompts) == 2
        http.advance(2)
        command = await work(run)
        retried = await run.llm_invocations.aget(node_id="left", attempt=2)
        assert retried.execution_token != failed.execution_token

    assert (command.status, command.attempts) == ("completed", 1 if mode == "normal" else 2)
    assert run.status == "completed" and run.output_data == {"result": "LEFT|RIGHT"}
    assert prompts[2:] == (["left", "LEFT|RIGHT"] if retry else ["LEFT|RIGHT"])
    assert run.checkpoint["executed_steps"] == 4
    events = [e async for e in run.event_records.order_by("sequence")]
    assert not any(e.event_type == "node_failed" for e in events)
    for kind in ("node_enter", "node_exit"):
        assert Counter(e.payload["node_id"] for e in events if e.event_type == kind) == Counter(
            ["fork", "left", "right", "join"]
        )
    exits = [e for e in events if e.event_type == "node_exit"]
    join = next(
        e for e in events if e.event_type == "node_enter" and e.payload["node_id"] == "join"
    )
    assert exits[-2].sequence < join.sequence < exits[-1].sequence
    for event in exits:
        assert event.payload["node_id"] in event.context_snapshot["nodes"]
    usage = run.checkpoint["usage"]
    assert (usage["total_tokens"], usage["budget_tokens"], usage["unknown_calls"]) == (
        30,
        30 + hold,
        int(retry),
    )
    window = await QuotaWindow.objects.aget()
    assert (window.used_calls, window.used_tokens, window.reserved_tokens) == (
        len(prompts),
        30,
        hold,
    )


@pytest.mark.parametrize("shutdown", [False, True])
async def test_owner_cancel_or_worker_shutdown_never_dispatches_join(
    diamond, http, owner, settings, shutdown
):
    run = diamond
    async with overlapping(run, http) as (delivery, prompts):
        if shutdown:
            delivery.cancel()
            with pytest.raises(asyncio.CancelledError):
                await delivery
        else:
            await request_cancel(run.pk, owner)
    if shutdown:
        rows = await calls(run)
        assert all(row.status == "cancelled" and row.reservation_active for row in rows)
        http.advance(settings.OUTBOX_LEASE_SECONDS + 1)
        assert (await work(run)).attempts == 2
        assert run.status == "failed" and "llm_dispatch_unresolved" in run.checkpoint["error"]
        assert run.checkpoint["usage"]["budget_tokens"] == sum(row.reserved_tokens for row in rows)
    else:
        assert run.status == "cancelled" and delivery.result().status == "completed"
        assert not await run.event_records.filter(event_type="node_failed").aexists()
    assert not await run.event_records.filter(payload__node_id="join").aexists()
    assert len(prompts) == len(await calls(run)) == 2 and run.output_data is None
