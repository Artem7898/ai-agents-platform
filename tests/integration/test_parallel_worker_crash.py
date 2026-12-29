"""A replacement worker must respect committed outcomes before dispatching fresh work."""

import asyncio
import signal
import sys
from datetime import datetime

import pytest
import respx
from asgiref.sync import sync_to_async
from django.conf import settings as django_settings
from django.db import connection, transaction
from django.db.models.signals import post_save
from django.utils import timezone
from pydantic import SecretStr

from src.runs.models import WorkflowRun
from src.runs.services import create_run
from src.runs.shadow import ShadowPolicy, ShadowStream
from src.usage.models import LLMInvocation
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import (
    MODEL,
    SEARCH,
    completion,
    failure,
    query,
    search_ok,
    tool_id,
    work,
)
from tests.integration.test_usage_recovery import worker_environment

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="Requires POSIX SIGKILL"),
]
http = fixtures.http
owner = fixtures.owner
start = fixtures.start


def first_result(stage):
    return {
        "422": failure(422, "invalid_request"),
        "429": failure(429, "insufficient_quota"),
        "200": completion(),
        "503": failure(503),
        "next_call": completion(calls=[query("first"), query("second")]),
        "output_rounds": completion("invalid"),
    }[stage]


def run_to_commit():
    """Called in a child interpreter. Pause at the actual transaction boundary."""
    run_id, stamp, stage = sys.argv[1:]
    assert connection.vendor == "postgresql" and connection.settings_dict["NAME"].startswith(
        "test_"
    )
    clock = datetime.fromisoformat(stamp)
    timezone.now = lambda: clock
    django_settings.OPENAI_API_KEY = "test-only"
    django_settings.OPENAI_BASE_URL = "https://provider.example/v1"
    django_settings.LLM_TRANSPORT_MAX_RETRIES = 0
    run = WorkflowRun.objects.get(pk=run_id)
    django_settings.KNOWLEDGE_BASE_PROFILES = {
        str(run.billing_owner_id): {
            "endpoint": SEARCH,
            "secret_ref": "search-read",
            "authorization_contract": "owner_only_v1",
        }
    }
    django_settings.LLM_RUNTIME_SECRETS = {"search-read": SecretStr("test-only")}

    def pause():
        print("COMMITTED", flush=True)
        sys.stdin.read()

    def reached(sender, instance, **kwargs):
        if sender is LLMInvocation:
            if instance.run_id == run.pk and instance.finished_at:
                transaction.on_commit(pause)
        elif instance.pk == run.pk:
            state = instance.checkpoint.get("node_states", {}).get("ask", {})
            if state.get(stage) == 1:
                transaction.on_commit(pause)

    model = LLMInvocation if stage.isdecimal() else WorkflowRun
    post_save.connect(reached, sender=model, weak=False)
    owner = run.billing_owner

    async def search(request):
        if stage.isdecimal() or stage == "output_rounds":
            # An unfinished tool in the same group as the settling LLM.
            await asyncio.Event().wait()
        return search_ok(owner)

    with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
        mock.post(MODEL).mock(return_value=first_result(stage))
        mock.post(SEARCH).mock(side_effect=search)
        asyncio.run(work(run))
    raise AssertionError("Worker finished before the requested commit")


async def crash_after_commit(run, stage, http, settings):
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import django; django.setup(); "
        "from tests.integration.test_parallel_worker_crash import run_to_commit; run_to_commit()",
        str(run.pk),
        timezone.now().isoformat(),
        stage,
        env=worker_environment(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(40):
            while line := await child.stdout.readline():
                if line.strip() == b"COMMITTED":
                    break
            else:
                pytest.fail("Child exited without committing the requested transition")
    finally:
        if child.returncode is None:
            child.kill()
        await child.wait()
    assert child.returncode == -signal.SIGKILL
    await run.arefresh_from_db()
    assert run.status == "running"
    assert await run.commands.filter(status="processing", attempts=1).acount() == 1
    http.advance(settings.OUTBOX_LEASE_SECONDS + 1)


@pytest.mark.parametrize("status", ["422", "429", "200", "503"])
@pytest.mark.parametrize("crash", [False, True])
async def test_check_prior_group_before_starting_newly_ready_nodes(
    workflow_factory, owner, agent_factory, settings, http, status, crash
):
    settings.LLM_TRANSPORT_MAX_RETRIES = 0
    agent = await agent_factory(owner=owner, model_name="model")

    def ask(name):
        return {
            "id": name,
            "kind": "llm_call",
            "agent_id": str(agent.pk),
            "config": {"prompt_template": name},
        }

    # The first pass runs gate and blocked. A fresh traversal after gate commits
    # sees both children ahead of blocked in declaration order.
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": "gate",
                "kind": "condition",
                "config": {"condition": {"path": "input.x", "op": "truthy"}},
            },
            ask("child1"),
            ask("child2"),
            ask("blocked"),
        ],
        edges=[{"source": "gate", "target": node} for node in ("child1", "child2")],
        limits={"max_parallel_nodes": 2, "max_output_tokens": 10},
    )
    run = await create_run(flow.pk, {"x": True}, owner)
    if crash:
        await crash_after_commit(run, status, http, settings)
    responses = [] if crash else [first_result(status)]
    route = http.post(MODEL).mock(
        side_effect=[*responses, completion(), completion(), completion()]
    )
    command = await work(run)
    if status == "503" and not crash:
        assert command.status == "pending"
        http.advance(3)
        command = await work(run)
    assert command.attempts == (2 if crash or status == "503" else 1)
    assert await run.llm_invocations.acount() == route.call_count + int(crash)
    if status == "503" or (status == "200" and not crash):
        assert run.status == "completed"
        succeeded = run.llm_invocations.filter(status="succeeded").order_by("node_id")
        assert [r.node_id async for r in succeeded] == ["blocked", "child1", "child2"]
        return
    assert run.status == "failed"
    assert [r.node_id async for r in run.llm_invocations.all()] == ["blocked"]
    assert route.call_count == int(not crash)
    if crash:
        reason = (
            "llm_response_not_checkpointed" if status == "200" else "llm_permanent_provider_failure"
        )
        assert reason in run.checkpoint["error"]


@pytest.mark.parametrize(
    ("stage", "reason"),
    [
        ("422", "llm_permanent_provider_failure"),
        ("output_rounds", "Structured output repair budget exhausted"),
    ],
)
async def test_redelivery_checks_the_whole_interrupted_group_before_retrying_a_peer(
    workflow_factory, owner, agent_factory, settings, http, stage, reason
):
    agent = await agent_factory(owner=owner, model_name="model")
    ask = {"id": "ask", "kind": "llm_call", "agent_id": str(agent.pk)}
    if stage == "output_rounds":
        ask["output_schema"] = {"id": "ticket_classification", "version": 2}
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": "lookup",
                "kind": "tool_exec",
                "tool_id": tool_id("search_knowledge_base"),
                "config": {"arguments": {"query": "synthetic"}},
            },
            ask,
        ],
        limits={"max_parallel_nodes": 2, "max_output_tokens": 10, "max_output_repairs": 0},
    )
    run = await create_run(flow.pk, {"prompt": "synthetic"}, owner)
    await crash_after_commit(run, stage, http, settings)
    assert run.checkpoint["reserved_tool_calls"] == ["lookup:tool"]
    assert "done" not in run.checkpoint["node_states"]["lookup"]
    search = http.post(SEARCH).mock(return_value=search_ok(owner))
    model = http.post(MODEL).mock(return_value=completion())
    assert (await work(run)).attempts == 2
    assert run.status == "failed" and reason in run.checkpoint["error"]
    assert search.call_count == model.call_count == 0


@pytest.mark.parametrize("stage", ["next_call", "output_rounds"])
async def test_committed_shadow_evidence_survives_worker_loss(start, owner, settings, http, stage):
    tool = stage == "next_call"
    run = await start(
        tools=["search_knowledge_base"] if tool else [],
        structured=not tool,
        max_tool_calls=2,
        max_output_repairs=0,
    )
    await crash_after_commit(run, stage, http, settings)
    model = http.post(MODEL).mock(return_value=completion())
    search = http.post(SEARCH).mock(return_value=search_ok(owner))
    command = await work(run)
    assert command.attempts == 2
    assert run.status == ("completed" if tool else "failed")
    assert model.call_count == search.call_count == int(tool)
    if tool:
        assert search.calls[0].request.headers["Idempotency-Key"].endswith(":ask:second")
    event = "tool_call" if tool else "output_validation_failed"
    assert await run.event_records.filter(event_type=event).acount() == (2 if tool else 1)

    @sync_to_async
    def compare():
        return ShadowStream(run.pk).compare(
            ShadowPolicy(), ShadowPolicy(limits={"max_tool_calls": 1}), limit=100, examples=5
        )

    page = await compare()
    assert page["candidate"]["deny"] == 1
    assert page["changed"] == int(tool)
