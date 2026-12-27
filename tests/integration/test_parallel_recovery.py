"""Recovery at node boundaries and between parallel human approvals."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta

import pytest
from asgiref.sync import sync_to_async
from django.db import connection, connections, transaction
from django.db.models.signals import post_save

from src.agents.tool_registry import ToolRegistry
from src.runs.models import RunEvent, WorkflowRun
from src.runs.outbox import _claim
from src.runs.services import create_run, enqueue_resume
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import MODEL, completion, failure, work

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
http = fixtures.http
owner = fixtures.owner
start = fixtures.start


@contextmanager
def interrupt_after(sender, run, settings, http, when, interrupt):
    """Observe a committed transition once and advance the fixture's clock."""
    fired = []

    def advance():
        if not fired:
            fired.append(True)
            http.advance(settings.OUTBOX_LEASE_SECONDS + 1)

    def observe(sender, instance, **kw):
        pk = instance.pk if sender is WorkflowRun else instance.run_id
        if interrupt and pk == run.pk and when(instance):
            transaction.on_commit(advance)

    post_save.connect(observe, sender=sender, weak=False)
    try:
        yield
    finally:
        post_save.disconnect(observe, sender=sender)
    assert bool(fired) == interrupt


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("kind", ["reset", "bad_result"])
async def test_no_redispatch_after_logged_tool_failure(
    start, http, settings, monkeypatch, interrupt, kind
):
    for field in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, field, {})
    writes = []

    @ToolRegistry.register(description="Record one synthetic delivery")
    async def record_delivery(item: str):
        writes.append(item)
        if len(writes) == 1:
            if kind == "reset":
                raise ConnectionResetError("synthetic response lost")
            return {item}
        return "saved"

    run = await start(tool=("record_delivery", {"item": "synthetic"}))
    with interrupt_after(
        RunEvent, run, settings, http, lambda event: event.event_type == "node_failed", interrupt
    ):
        await work(run)
    failure = await run.event_records.aget(event_type="node_failed")
    assert run.status == "failed"
    assert "synthetic response lost" not in str(failure.payload)
    assert (await work(run)).status == "completed"
    assert (run.status, writes) == ("failed", ["synthetic"])


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("boundary", ["entered", "waiting", "completed", "skipped"])
async def test_node_history_survives_committed_checkpoint(
    workflow_factory, owner, http, settings, interrupt, boundary
):
    workflow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "input.route", "op": "truthy"}},
            },
            {"id": "review", "kind": "hitl_approval"},
            {"id": "unused", "kind": "hitl_approval"},
        ],
        edges=[
            {"source": "check", "target": "review", "condition": True},
            {"source": "check", "target": "unused", "condition": False},
        ],
    )
    run = await create_run(workflow.pk, {"route": True}, owner)

    def crossed(row):
        cp = row.checkpoint
        return bool(
            {
                "entered": cp.get("node_states", {}).get("review", {}).get("entered"),
                "waiting": "review" in cp.get("waiting", []),
                "completed": "check" in cp.get("completed", []),
                "skipped": "unused" in cp.get("skipped", []),
            }[boundary]
        )

    with interrupt_after(WorkflowRun, run, settings, http, crossed, interrupt):
        await work(run)
    await work(run)
    assert run.status == "waiting_human" and run.checkpoint["waiting"] == ["review"]
    await enqueue_resume(run.pk, {"input": {"approved": True}}, owner, idempotency_key="yes")
    await work(run)
    assert run.status == "completed"
    events = [
        (e.payload["node_id"], e.event_type)
        async for e in run.event_records.order_by("sequence")
        if "node_id" in e.payload
    ]
    assert events == [
        ("check", "node_enter"),
        ("check", "node_exit"),
        ("review", "node_enter"),
        ("review", "hitl_waiting"),
        ("unused", "node_skipped"),
        ("review", "hitl_resumed"),
        ("review", "node_exit"),
    ]


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("max_attempts,left_attempts,retries", [(2, 2, 0), (3, 3, 2), (3, 2, 2)])
async def test_parallel_approval_lost_ack_then_sibling_retry(
    workflow_factory,
    owner,
    agent_factory,
    settings,
    http,
    interrupt,
    max_attempts,
    left_attempts,
    retries,
):
    settings.OUTBOX_MAX_ATTEMPTS = max_attempts
    settings.LLM_TRANSPORT_MAX_RETRIES = retries
    agent = await agent_factory(owner=owner, model_name="model")
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {"id": "left", "kind": "hitl_approval"},
            {"id": "right", "kind": "hitl_approval"},
            {"id": "one", "kind": "llm_call", "agent_id": str(agent.pk)},
            {"id": "two", "kind": "llm_call", "agent_id": str(agent.pk)},
        ],
        edges=[{"source": "left", "target": "one"}, {"source": "right", "target": "two"}],
        limits={"max_output_tokens": 10},
    )
    run = await create_run(flow.pk, {"prompt": "synthetic"}, owner)
    route = http.post(MODEL).mock(
        side_effect=[
            *[failure() for _ in range((left_attempts - 1) * (retries + 1))],
            completion("one"),
            *[failure() for _ in range(retries + 1)],
            completion("two"),
        ]
    )
    await work(run)
    assert run.status == "waiting_human" and not route.called
    for node in ["left", "right"]:
        await enqueue_resume(run.pk, {"node_id": node, "input": {"choice": node}}, owner)
    left, right = [
        m
        async for m in run.commands.filter(topic="resume_workflow").order_by(
            "available_at", "created_at", "pk"
        )
    ]
    assert left.payload["human_input"]["node_id"] == "left"
    for retry in range(1, left_attempts):
        await work(run)
        await left.arefresh_from_db()
        assert left.status == "pending" and left.last_error == "llm_http_503"
        http.advance(2**retry)
    with interrupt_after(
        WorkflowRun,
        run,
        settings,
        http,
        lambda row: row.status == "waiting_human" and row.checkpoint["waiting"] == ["right"],
        interrupt,
    ):
        await work(run)
    assert run.status == "waiting_human"
    assert run.checkpoint["human_inputs"] == {"left": {"choice": "left"}}
    assert run.checkpoint["context"]["nodes"]["one"]["result"] == "one"
    # The queued right command sorts before the expired left retry. Claiming
    # it must retire the applied left delivery while the checkpoint still
    # proves that the left branch reached the next wait.
    await work(run)
    await left.arefresh_from_db()
    assert left.status == "completed" and left.attempts == left_attempts
    assert not left.last_error and left.execution_token is None
    await right.arefresh_from_db()
    assert right.attempts == 1 and right.last_error == "llm_http_503"
    assert run.status == "running"
    requests_before_backoff = route.call_count
    await work(run)
    early_requests = route.call_count - requests_before_backoff
    http.advance(2)
    await work(run)
    await work(run)
    await left.arefresh_from_db()
    await right.arefresh_from_db()
    assert run.checkpoint["human_inputs"] == {
        "left": {"choice": "left"},
        "right": {"choice": "right"},
    }
    assert await run.event_records.filter(event_type="hitl_resumed").acount() == 2
    assert run.status == "completed" and run.output_data["results"] == {"one": "one", "two": "two"}
    assert early_requests == 0
    assert left.status == right.status == "completed"
    assert left.attempts == left_attempts and right.attempts == 2


async def test_sibling_cannot_displace_an_unapplied_or_locked_approval(
    workflow_factory, owner, http, settings
):
    """A worker died before committing the first input, not after it."""
    if not connection.features.has_select_for_update_skip_locked:
        pytest.skip("Needs independent SKIP LOCKED transactions")
    workflow = await workflow_factory(
        owner=owner,
        nodes=[{"id": name, "kind": "hitl_approval"} for name in ("first", "other")],
    )
    run = await create_run(workflow.pk, {}, owner)
    await work(run)
    await enqueue_resume(run.pk, {"node_id": "first", "input": {"approved": True}}, owner)
    (first,) = await sync_to_async(_claim)(1, [run.pk])
    await enqueue_resume(run.pk, {"node_id": "other", "input": {"approved": True}}, owner)
    other = await run.commands.aget(payload__human_input__node_id="other")
    await run.commands.filter(pk=other.pk).aupdate(
        available_at=first.available_at - timedelta(seconds=1)
    )
    http.advance(settings.OUTBOX_LEASE_SECONDS + 1)

    def claim_in_another_connection():
        try:
            return _claim(1, [run.pk])
        finally:
            connections.close_all()

    @sync_to_async
    def poll_with_locked_predecessor():
        with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
            run.commands.select_for_update().get(pk=first.pk)
            assert pool.submit(claim_in_another_connection).result(timeout=5) == []

    await poll_with_locked_predecessor()
    (retry,) = await sync_to_async(_claim)(1, [run.pk])
    assert retry.pk == first.pk and retry.attempts == 2
    await other.arefresh_from_db()
    assert other.status == "pending" and other.attempts == 0
    await run.arefresh_from_db()
    assert not run.checkpoint["human_inputs"]
