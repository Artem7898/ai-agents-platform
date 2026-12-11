"""Real executor and ledger integration; only provider HTTP is replaced."""

import json
import uuid
from datetime import timedelta

import httpx
import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.utils import timezone
from openai import AsyncOpenAI

import src.agents.llm_service as llm_module
from src.agents.models import Agent
from src.agents.tool_registry import ToolRegistry
from src.runs.executor import WorkflowExecutor
from src.runs.management.commands.runworker import executor_handler
from src.runs.models import WorkflowRun
from src.runs.outbox import OutboxWorker
from src.runs.schemas import RunCheckpoint
from src.runs.services import create_run
from src.saas.services import create_workspace
from src.trials.models import TrialGrant
from src.usage import services
from src.usage.contracts import InvocationContext
from src.usage.models import LLMInvocation, LLMRate
from src.workflows.models import Workflow

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]


def completion(*, usage=True, invalid=False, content="answer"):
    body = {
        "id": "chatcmpl-metered",
        "object": "chat.completion",
        "created": 1,
        "model": "model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }
    if usage:
        body["usage"] = {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}
    if invalid:
        body["choices"][0]["message"] = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "bad-call",
                    "type": "function",
                    "function": {"name": "search_knowledge_base", "arguments": "not-json"},
                }
            ],
        }
    return httpx.Response(200, json=body)


@pytest_asyncio.fixture
async def run_factory(async_db):
    async def create(
        *,
        max_tokens=32000,
        checkpoint=None,
        max_tool_repairs=2,
        tool_ids=None,
        prompt="Hello",
        managed=False,
        output_schema=None,
    ):
        owner = await get_user_model().objects.acreate(username=f"engine-{uuid.uuid4()}")
        if managed:
            workspace = await sync_to_async(create_workspace)(owner, "Private workspace")
            now = timezone.now()
            await TrialGrant.objects.acreate(
                workspace=workspace,
                started_by=owner,
                starts_at=now,
                ends_at=now + timedelta(days=14),
            )
            await LLMRate.objects.acreate(
                model_name="model",
                version="fixture",
                currency="USD",
                input_per_million=1,
                output_per_million=1,
            )
        agent = await Agent.objects.acreate(
            owner=owner,
            name="Metered",
            model_name="model",
            status="active",
            system_prompt="Answer briefly",
            tool_ids=tool_ids or [],
        )
        node = {"id": "ask", "kind": "llm_call", "agent_id": str(agent.pk)}
        if output_schema is not None:
            node["output_schema"] = output_schema
        workflow = await Workflow.objects.acreate(
            owner=owner,
            name=f"workflow-{uuid.uuid4()}",
            nodes=[node],
            edges=[],
            limits={
                "max_tokens": max_tokens,
                "max_output_tokens": 10,
                "max_tool_repairs": max_tool_repairs,
            },
        )
        run = await create_run(workflow.pk, {"prompt": prompt}, owner)
        if checkpoint is not None:
            await WorkflowRun.objects.filter(pk=run.pk).aupdate(checkpoint=checkpoint)
        return owner, run

    return create


@pytest.fixture
def provider(monkeypatch, settings):
    settings.LLM_RETRY_BASE_SECONDS = 0
    clients = []
    received = []
    responses = []

    def handle(request):
        received.append(request)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def connect():
        client = AsyncOpenAI(
            api_key="test-only-key",
            base_url="https://provider.example/v1",
            max_retries=2,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
        clients.append(client)
        return client

    monkeypatch.setattr(llm_module, "get_llm_client", connect)
    return responses, received, clients


@pytest_asyncio.fixture(autouse=True)
async def close_provider_clients(provider):
    yield
    for client in provider[2]:
        await client.close()


async def test_real_workflow_records_frozen_owner_and_reported_usage(run_factory, provider):
    owner, run = await run_factory()
    provider[0].append(completion())
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    call = await LLMInvocation.objects.aget(run=run)
    assert run.billing_owner_id == getattr(call, "owner_id") == owner.pk
    assert run.status == "completed"
    assert run.output_data["result"] == "answer"
    assert (call.status, call.total_tokens, call.reservation_active) == ("succeeded", 10, False)
    assert run.checkpoint["usage"]["budget_tokens"] == 10
    assert run.checkpoint["usage"]["total_tokens"] == 10
    assert len(provider[1]) == 1


@pytest.mark.parametrize("scope", ["legacy", "managed", "triage"])
async def test_workflow_privacy_scope_applies_before_provider_dispatch(
    scope, settings, run_factory, provider
):
    settings.LLM_MASK_CONTACTS_FOR_ALL_CALLS = False
    settings.DEBUG = scope == "managed"
    settings.LOCAL_SAAS_ENABLED = scope == "managed"
    prompt = "Contact reporter@example.test at +34 612 345 678."
    output_schema = {"id": "ticket_classification", "version": 2} if scope == "triage" else None
    _, run = await run_factory(prompt=prompt, managed=scope == "managed", output_schema=output_schema)
    if output_schema is not None:
        provider[0].extend([
            completion(content='{"outcome":"reporter@example.test"}'),
            completion(content='{"outcome":"classify","category":"Acceso","reason":"Acceso."}'),
        ])
    else:
        provider[0].append(completion())

    assert await OutboxWorker.process_next_batch(executor_handler, run_ids=[run.pk]) == 1
    await run.arefresh_from_db()

    assert run.status == "completed"
    assert run.input_data["prompt"] == prompt
    assert run.checkpoint["node_states"]["ask"]["history"][0]["content"] == prompt
    expected_prompt = prompt if scope == "legacy" else "Contact [email] at [phone]."
    assert len(provider[1]) == (2 if output_schema else 1)
    for request in provider[1]:
        messages = json.loads(request.content)["messages"]
        assert messages[1]["content"] == expected_prompt
    if output_schema is not None:
        repair = json.loads(provider[1][1].content)
        assert "response_format" in repair
        assert "reporter@example.test" not in provider[1][1].content.decode()


async def test_invalid_tool_arguments_still_persist_usage_in_failed_run(run_factory, provider):
    search = next(spec for spec in ToolRegistry.get_specs() if spec.name == "search_knowledge_base")
    _, run = await run_factory(max_tool_repairs=0, tool_ids=[str(search.id)])
    provider[0].append(completion(invalid=True))
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    call = await LLMInvocation.objects.aget(run=run)
    assert call.total_tokens == 10
    assert call.status == "succeeded"
    assert run.status == "failed"
    assert "repair budget exhausted" in run.checkpoint["error"]
    assert run.checkpoint["usage"]["budget_tokens"] == 10
    assert run.checkpoint["usage"]["total_tokens"] == 10


async def test_transient_failure_and_success_both_count_in_checkpoint(run_factory, provider):
    _, run = await run_factory()
    provider[0].extend([httpx.Response(503, json={"error": "unavailable"}), completion()])
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    calls = [call async for call in LLMInvocation.objects.filter(run=run).order_by("attempt")]
    assert run.status == "completed"
    assert len(provider[1]) == len(calls) == 2
    assert calls[0].reservation_active
    assert calls[0].total_tokens is None
    assert run.checkpoint["usage"]["budget_tokens"] == calls[0].reserved_tokens + 10
    assert run.checkpoint["usage"]["total_tokens"] == 10
    assert run.checkpoint["usage"]["unknown_calls"] == 1


async def test_missing_usage_is_held_and_projected_without_fabricated_total(run_factory, provider):
    _, run = await run_factory()
    provider[0].append(completion(usage=False))
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    call = await LLMInvocation.objects.aget(run=run)
    assert run.status == "completed"
    assert call.total_tokens is None
    assert call.reservation_active
    assert run.checkpoint["usage"]["budget_tokens"] == call.reserved_tokens
    assert run.checkpoint["usage"]["unknown_calls"] == 1
    assert run.checkpoint["usage"]["total_tokens"] == 0


@pytest.mark.parametrize("unknown", [False, True])
async def test_restarted_worker_honors_uncheckpointed_provider_spend(
    run_factory, provider, unknown
):
    _, run = await run_factory(max_tokens=1000)
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(status="running")
    reserved = await services.reserve(
        InvocationContext(run.pk, "ask", 0),
        model_name="model",
        provider="openai",
        estimated_tokens=1000,
        max_output_tokens=10,
        operation="tools",
    )
    await services.mark_dispatched(reserved.id)
    await services.finalize(
        reserved.id,
        status="unknown" if unknown else "succeeded",
        usage=None
        if unknown
        else {"prompt_tokens": 999, "completion_tokens": 1, "total_tokens": 1000},
    )
    # The provider completed, but the previous process died before checkpointing.
    assert run.checkpoint == {}
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    assert provider[1] == []
    assert run.status == "failed"
    assert run.checkpoint["usage"]["budget_tokens"] == 1000
    assert run.checkpoint["usage"]["unknown_calls"] == int(unknown)
    assert "token budget" in run.checkpoint["error"]


async def test_run_budget_checks_retries_before_second_http_request(run_factory, provider):
    _, run = await run_factory(max_tokens=1000)
    provider[0].append(httpx.Response(503, json={"error": "unavailable"}))
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    calls = [call async for call in LLMInvocation.objects.filter(run=run).order_by("attempt")]
    assert run.status == "failed"
    assert len(provider[1]) == 1
    assert len(calls) == 2
    assert calls[1].status == "quota_denied"
    assert run.checkpoint["usage"]["budget_tokens"] == calls[0].reserved_tokens
    assert run.checkpoint["usage"]["unknown_calls"] == 1


async def test_legacy_checkpoint_spend_becomes_durable_baseline(run_factory, provider):
    checkpoint = RunCheckpoint(
        context={"input": {"prompt": "Hello"}, "nodes": {}}, usage={"total_tokens": 999}
    ).model_dump(mode="json")
    _, run = await run_factory(max_tokens=1000, checkpoint=checkpoint)
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    assert provider[1] == []
    assert run.status == "failed"
    assert run.checkpoint["usage"]["ledger_base_tokens"] == 999
    assert run.checkpoint["usage"]["budget_tokens"] == 999
    assert run.checkpoint["usage"]["total_tokens"] == 999


async def test_human_resume_rebuilds_totals_without_double_counting(run_factory, provider):
    _, run = await run_factory()
    snapshot = run.workflow_snapshot
    snapshot["nodes"].extend(
        [
            {"id": "approve", "kind": "hitl_approval"},
            {**snapshot["nodes"][0], "id": "ask_again"},
        ]
    )
    snapshot["edges"] = [
        {"source": "ask", "target": "approve"},
        {"source": "approve", "target": "ask_again"},
    ]
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(workflow_snapshot=snapshot)
    provider[0].extend([completion(), completion()])
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    assert run.status == "waiting_human"
    assert run.checkpoint["usage"]["budget_tokens"] == 10
    await WorkflowExecutor(run.pk).resume({"node_id": "approve", "input": {"approved": True}})
    await run.arefresh_from_db()
    assert run.status == "completed"
    assert len(provider[1]) == 2
    assert run.checkpoint["usage"]["ledger_base_tokens"] == 0
    assert run.checkpoint["usage"]["budget_tokens"] == 20
    assert run.checkpoint["usage"]["total_tokens"] == 20


async def _revoke_frozen_llm_authority(run, owner, reason):
    agent_id = run.workflow_snapshot["nodes"][0]["agent_id"]
    if reason == "owner_inactive":
        await get_user_model().objects.filter(pk=owner.pk).aupdate(is_active=False)
    elif reason == "agent_inactive":
        await Agent.objects.filter(pk=agent_id).aupdate(status="archived")
    else:
        other = await get_user_model().objects.acreate(username=f"different-owner-{uuid.uuid4()}")
        if reason == "workflow_owner_changed":
            await Workflow.objects.filter(pk=run.workflow_id).aupdate(owner=other)
        elif reason == "billing_owner_changed":
            await WorkflowRun.objects.filter(pk=run.pk).aupdate(billing_owner=other)
        elif reason == "agent_owner_changed":
            await Agent.objects.filter(pk=agent_id).aupdate(owner=other)
        else:
            raise AssertionError("Unknown test revocation")


@pytest.mark.parametrize(
    "reason",
    [
        "owner_inactive",
        "agent_inactive",
        "workflow_owner_changed",
        "billing_owner_changed",
        "agent_owner_changed",
    ],
)
async def test_revoked_workflow_llm_authority_sends_no_provider_request(
    run_factory, provider, reason
):
    owner, run = await run_factory()
    await _revoke_frozen_llm_authority(run, owner, reason)
    provider[0].append(completion())
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    assert run.status == "failed"
    assert provider[1] == []
    assert not await LLMInvocation.objects.filter(run=run).aexists()
    expected = (
        "does not belong to the workflow owner"
        if reason == "workflow_owner_changed"
        else "authority is no longer active"
    )
    assert expected in run.checkpoint["error"]


@pytest.mark.parametrize(
    "reason",
    [
        "owner_inactive",
        "agent_inactive",
        "workflow_owner_changed",
        "billing_owner_changed",
        "agent_owner_changed",
    ],
)
async def test_revocation_after_reservation_stops_http_and_releases_unsent_holds(
    run_factory, provider, reason, monkeypatch
):
    from src.usage import transport
    from src.usage.models import OwnerQuota, QuotaWindow

    owner, run = await run_factory()
    quota = await OwnerQuota.objects.acreate(owner=owner, token_limit=100_000, request_limit=10)
    original = transport.mark_dispatched
    reserved = []

    async def revoke_before_final_guard(invocation_id, execution_token):
        row = await LLMInvocation.objects.aget(pk=invocation_id)
        assert row.status == "reserved" and row.reservation_active
        reserved.append(row.pk)
        await _revoke_frozen_llm_authority(run, owner, reason)
        await original(invocation_id, execution_token)

    monkeypatch.setattr(transport, "mark_dispatched", revoke_before_final_guard)
    provider[0].append(completion())
    await WorkflowExecutor(run.pk).execute()
    assert len(reserved) == 1 and provider[1] == []
    row = await LLMInvocation.objects.aget(pk=reserved[0])
    assert row.status == "failed" and row.dispatched_at is None
    assert not row.reservation_active
    assert row.total_tokens is None and row.prompt_tokens is None
    window = await QuotaWindow.objects.aget(quota=quota)
    assert (
        window.reserved_tokens,
        window.reserved_calls,
        window.used_tokens,
        window.used_calls,
    ) == (0, 0, 0, 0)


@pytest.mark.parametrize("reason", ["owner_inactive", "agent_inactive"])
async def test_revocation_between_physical_retries_prevents_second_http(
    run_factory, provider, reason, monkeypatch
):
    from src.usage import transport

    owner, run = await run_factory()

    async def revoke_during_backoff(attempt):
        assert attempt == 0 and len(provider[1]) == 1
        await _revoke_frozen_llm_authority(run, owner, reason)

    monkeypatch.setattr(transport, "_retry_delay", revoke_during_backoff)
    provider[0].extend([httpx.Response(503, json={"error": "unavailable"}), completion()])
    await WorkflowExecutor(run.pk).execute()
    assert len(provider[1]) == 1
    rows = [row async for row in LLMInvocation.objects.filter(run=run)]
    assert len(rows) == 1
    # An earlier physical request's uncertain spend is retained; only unsent
    # reservations are releasable after revocation.
    assert rows[0].dispatched_at is not None and rows[0].reservation_active
    assert rows[0].total_tokens is None
    await run.arefresh_from_db()
    assert run.status == "failed"


async def test_live_authority_check_preserves_frozen_model_configuration(run_factory, provider):
    _, run = await run_factory()
    agent_id = run.workflow_snapshot["nodes"][0]["agent_id"]
    await Agent.objects.filter(pk=agent_id).aupdate(
        model_name="a-new-model", system_prompt="A new prompt after the run was created"
    )
    provider[0].append(completion())
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    assert run.status == "completed" and len(provider[1]) == 1
    request = json.loads(provider[1][0].content)
    assert request["model"] == "model"
    assert any(message["content"] == "Answer briefly" for message in request["messages"])
    assert "A new prompt after" not in provider[1][0].content.decode()
