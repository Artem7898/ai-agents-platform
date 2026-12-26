"""HR-03. Durable delivery, live authority, real accounting and synthetic HTTP."""

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
import respx
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.utils import timezone
from pydantic import SecretStr

from src.agents.llm_service import LLMService, close_llm_client
from src.agents.schemas import AgentSpec
from src.agents.tool_registry import ToolRegistry
from src.runs import persistence
from src.runs.exceptions import ExecutionLeaseLost
from src.runs.executor import WorkflowExecutor
from src.runs.management.commands.runworker import executor_handler
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.outbox import OutboxWorker, _claim
from src.runs.services import create_run, enqueue_resume, request_cancel
from src.runtimes.models import LLMRuntime
from src.side_effects.models import ExternalOperation
from src.side_effects.providers.fake_email import FakeEmailProvider
from src.side_effects.worker import process_operation
from src.usage.contracts import InvocationContext
from src.usage.models import LLMInvocation, OwnerQuota, QuotaWindow
from src.usage.transport import ProviderTransportError

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
PRIVATE = "synthetic-private-marker"
MODEL = "https://provider.example/v1/chat/completions"
SEARCH = "https://knowledge.example/v1/search"


def completion(content="ok", *, calls=None):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message.update(content=None, tool_calls=calls)
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-synthetic",
            "object": "chat.completion",
            "created": 1,
            "model": "model",
            "choices": [
                {"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}
            ],
            "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10},
        },
    )


def failure(status=503, code="temporary"):
    return httpx.Response(status, json={"error": {"message": PRIVATE, "code": code}})


def tool_id(name):
    return str(next(tool for tool in ToolRegistry.get_specs() if tool.name == name).id)


@pytest_asyncio.fixture
async def http(settings, monkeypatch):
    settings.OPENAI_API_KEY = "test-only"
    settings.OPENAI_BASE_URL = "https://provider.example/v1"
    settings.LLM_TRANSPORT_MAX_RETRIES = 2
    settings.LLM_RETRY_BASE_SECONDS = 0
    settings.OUTBOX_MAX_ATTEMPTS = 3
    settings.LLM_RESERVATION_OVERHEAD_TOKENS = 512
    # Model field defaults can hold an earlier reference to timezone.now.
    clock = [timezone.now() + timedelta(seconds=60)]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    await close_llm_client()
    with respx.mock(assert_all_called=False) as router:
        router.advance = lambda seconds: clock.__setitem__(0, clock[0] + timedelta(seconds=seconds))
        yield router
    await close_llm_client()


@pytest_asyncio.fixture
async def owner(async_db, settings):
    user = await get_user_model().objects.acreate(username=f"retry-{uuid4()}")
    await OwnerQuota.objects.acreate(owner=user, request_limit=100)
    settings.KNOWLEDGE_BASE_PROFILES = {
        str(user.pk): {
            "endpoint": SEARCH,
            "secret_ref": "search-read",
            "authorization_contract": "owner_only_v1",
        }
    }
    settings.LLM_RUNTIME_SECRETS = {"search-read": SecretStr("test-read-only")}
    return user


@pytest_asyncio.fixture
async def start(owner, workflow_factory, agent_factory):
    async def create(
        *, structured=False, approval=False, tool=None, tools=(), runtime=None, **limits
    ):
        nodes = []
        if approval:
            nodes.extend(
                [
                    {
                        "id": "first",
                        "kind": "condition",
                        "config": {"condition": {"path": "prompt", "op": "exists"}},
                    },
                    {"id": "review", "kind": "hitl_approval"},
                ]
            )
        if tool:
            name, arguments = tool
            node = {
                "id": "ask",
                "kind": "tool_exec",
                "tool_id": tool_id(name),
                "config": {"arguments": arguments},
            }
        else:
            agent = await agent_factory(
                owner=owner,
                model_name="model",
                runtime_id=runtime,
                tool_ids=[tool_id(name) for name in tools],
            )
            node = {"id": "ask", "kind": "llm_call", "agent_id": str(agent.pk)}
            if structured:
                node["output_schema"] = {"id": "ticket_classification", "version": 2}
        nodes.append(node)
        workflow = await workflow_factory(
            owner=owner,
            nodes=nodes,
            limits={"max_output_tokens": 10, **limits},
            edges=[
                {"source": a["id"], "target": b["id"]}
                for a, b in zip(nodes, nodes[1:], strict=False)
            ],
        )
        return await create_run(workflow.pk, {"prompt": "Test question"}, owner)

    return create


async def work(run):
    await OutboxWorker.process_next_batch(executor_handler, batch_size=1, run_ids=[run.pk])
    await run.arefresh_from_db()
    return await OutboxMessage.objects.filter(run=run).alatest("created_at")


async def calls(run):
    return [row async for row in LLMInvocation.objects.filter(run=run).order_by("attempt")]


async def test_r01_delayed_retry_preserves_checkpoint_and_rotates_token(start, http):
    run = await start()
    route = http.post(MODEL).mock(side_effect=[failure(), failure(), failure(), completion()])
    command = await work(run)
    assert route.call_count == 3
    assert (command.status, command.attempts, run.status) == ("pending", 1, "running")
    assert command.available_at == timezone.now() + timedelta(seconds=2)
    assert "llm_http_503" in command.last_error and PRIVATE not in command.last_error
    assert not await RunEvent.objects.filter(run=run, event_type="node_failed").aexists()
    assert run.checkpoint["completed"] == []
    elapsed = run.checkpoint["elapsed_seconds"]
    assert elapsed > 0
    first = await calls(run)
    assert len(first) == 3 and run.checkpoint["usage"]["unknown_calls"] == 3
    assert run.checkpoint["usage"]["budget_tokens"] == sum(row.reserved_tokens for row in first)
    http.advance(1)
    assert (await work(run)).attempts == 1 and route.call_count == 3
    http.advance(1)
    retry = await work(run)
    assert (retry.pk, retry.status, retry.attempts) == (command.pk, "completed", 2)
    assert run.status == "completed" and run.output_data["result"] == "ok"
    assert run.checkpoint["elapsed_seconds"] >= elapsed
    assert run.checkpoint["executed_steps"] == 1
    ledger = await calls(run)
    assert len(ledger) == route.call_count == 4
    assert [(row.node_id, row.logical_call, row.attempt) for row in ledger] == [
        ("ask", 0, attempt) for attempt in range(1, 5)
    ]
    assert all(row.execution_token == ledger[0].execution_token for row in ledger[:3])
    assert ledger[0].execution_token and ledger[-1].execution_token != ledger[0].execution_token
    assert (
        run.checkpoint["usage"]["budget_tokens"] == sum(row.reserved_tokens for row in first) + 10
    )


@pytest.mark.parametrize("limited", [False, True])
async def test_r02_bounded_physical_requests_and_single_terminal_error(start, http, limited):
    run = await start(max_tokens=1000 if limited else 32000)
    route = http.post(MODEL).mock(return_value=failure())
    for attempt in range(1, 4):
        command = await work(run)
        assert command.attempts == attempt
        if limited:
            assert route.call_count == 1
            assert (await calls(run))[-1].error_code == "run_token_limit"
            break
        assert route.call_count == 3 * attempt
        if attempt < 3:
            assert command.status == "pending"
            assert command.available_at == timezone.now() + timedelta(seconds=2**attempt)
            http.advance(2**attempt)
    assert run.status == "failed"
    terminal = await RunEvent.objects.aget(
        run=run, event_type="status_changed", payload__status="failed"
    )
    assert terminal.payload["error"] == run.checkpoint["error"]
    assert PRIVATE not in terminal.payload["error"]
    if not limited:
        assert command.status == "failed" and "llm_http_503" in terminal.payload["error"]
        assert [row.attempt for row in await calls(run)] == list(range(1, 10))
        assert not await RunEvent.objects.filter(run=run, event_type="node_failed").aexists()
    http.advance(100)
    assert (await work(run)).attempts == command.attempts
    assert route.call_count == (1 if limited else 9)


@pytest.mark.parametrize(
    ("response", "code", "retryable"),
    [
        (failure(429), "http_429", True),
        (
            httpx.Response(429, json={"error": {"code": None, "type": "rate_limit_exceeded"}}),
            "http_429",
            True,
        ),
        (failure(429, "insufficient_quota"), "provider_quota_exceeded", False),
        (failure(401), "http_401", False),
        (failure(403), "http_403", False),
        (failure(422), "http_422", False),
        (httpx.ReadTimeout(PRIVATE), "timeout", True),
        (httpx.ConnectError(PRIVATE), "connection_error", True),
        *((failure(status), f"http_{status}", True) for status in (408, 409, 500, 502, 504)),
    ],
    ids=lambda item: str(item.status_code) if isinstance(item, httpx.Response) else None,
)
async def test_r03_metered_classification(start, http, response, code, retryable):
    run = await start()
    route = http.post(MODEL).mock(side_effect=[response] * 3)
    command = await work(run)
    assert route.call_count == (3 if retryable else 1)
    assert {row.error_code for row in await calls(run)} == {code}
    if retryable:
        assert (
            run.status == "running" and command.status == "pending" and code in command.last_error
        )
    else:
        assert run.status == "failed" and command.status == "completed"
        assert code in run.checkpoint["error"]
    assert PRIVATE not in command.last_error


@pytest.mark.parametrize(
    ("code", "error_type"),
    [
        (None, "insufficient_quota"),
        ("rate_limit_exceeded", "billing_hard_limit_reached"),
        ("billing_not_active", "rate_limit_exceeded"),
        (["invalid"], "quota_exceeded"),
    ],
)
async def test_r03_hard_429_denial_stops_local_and_durable_retries(start, http, code, error_type):
    run = await start()
    body = {"error": {"code": code, "type": error_type, "message": PRIVATE}}
    route = http.post(MODEL).mock(return_value=httpx.Response(429, json=body))
    for delay in (0, 2, 4):
        http.advance(delay)
        command = await work(run)
    assert route.call_count == 1
    assert (command.status, command.attempts, run.status) == ("completed", 1, "failed")
    (row,) = await calls(run)
    assert row.error_code == "provider_quota_exceeded"
    assert row.reservation_active and row.total_tokens is None
    assert PRIVATE not in json.dumps(run.checkpoint)


@pytest.mark.parametrize("valid", [True, False])
async def test_r03_structured_retry_preserves_granted_repair_budget(start, http, valid):
    run = await start(structured=True, max_output_repairs=1)
    repaired = '{"outcome":"classify","category":"Acceso","reason":"Acceso."}'
    route = http.post(MODEL).mock(
        side_effect=[
            completion("invalid"),
            failure(),
            failure(),
            failure(),
            completion(repaired if valid else "invalid"),
        ]
    )
    assert (await work(run)).status == "pending"
    state = run.checkpoint["node_states"]["ask"]
    assert state["output_rounds"] == state["output_repairs"] == 1
    http.advance(2)
    assert (await work(run)).status == "completed"
    assert route.call_count == 5
    assert run.status == ("completed" if valid else "failed")
    assert await LLMInvocation.objects.filter(run=run, logical_call=1).acount() == 4
    assert run.checkpoint["node_states"]["ask"]["output_repairs"] == 1


async def test_r03_fallback_counts_every_physical_request(start, owner, http, settings):
    settings.LLM_ALLOWED_BASE_URLS = ["https://provider.example/v1", "https://backup.example/v1"]
    settings.LLM_RUNTIME_SECRETS = {
        name: SecretStr(f"test-{name}") for name in ("primary", "backup")
    }
    backup = await LLMRuntime.objects.acreate(
        owner=owner,
        name="Backup",
        profile="openai_compatible",
        base_url=settings.LLM_ALLOWED_BASE_URLS[1],
        secret_ref="backup",
        allowed_models=["other"],
        capabilities={},
    )
    main = await LLMRuntime.objects.acreate(
        owner=owner,
        name="Primary",
        profile="openai_compatible",
        base_url=settings.LLM_ALLOWED_BASE_URLS[0],
        secret_ref="primary",
        allowed_models=["model"],
        capabilities={},
        fallback_targets=[{"runtime_id": str(backup.pk), "model_name": "other"}],
    )
    run = await start(runtime=main.pk)
    primary = http.post(MODEL).mock(return_value=failure())
    secondary = http.post("https://backup.example/v1/chat/completions").mock(return_value=failure())
    assert (await work(run)).status == "pending"
    assert primary.call_count == secondary.call_count == 3
    assert [row.runtime_id for row in await calls(run)] == [main.pk] * 3 + [backup.pk] * 3
    assert run.checkpoint["usage"]["unknown_calls"] == 6
    http.advance(2)
    secondary.mock(return_value=completion())
    assert (await work(run)).status == "completed"
    assert run.status == "completed"
    assert [row.attempt for row in await calls(run)] == list(range(1, 11))
    assert run.checkpoint["usage"]["unknown_calls"] == 9


@pytest.mark.parametrize("db_failure", [False, True])
async def test_r03_handoff_metadata_and_failed_checkpoint_write(
    start, http, monkeypatch, db_failure
):
    run = await start()
    http.post(MODEL).mock(return_value=failure())
    (command,) = await sync_to_async(_claim)(1, [run.pk])
    save = persistence.save_progress

    async def guarded_save(*args, **kwargs):
        if kwargs["checkpoint"]["usage"]["unknown_calls"] == 3:
            assert kwargs["execution_token"] == command.execution_token
            if db_failure:
                raise DatabaseError("synthetic checkpoint failure")
        await save(*args, **kwargs)

    monkeypatch.setattr(persistence, "save_progress", guarded_save)
    with pytest.raises(DatabaseError if db_failure else RuntimeError) as caught:
        await executor_handler(command.topic, command.payload, command.execution_token)
    await run.arefresh_from_db()
    assert run.status == "running"
    assert not await RunEvent.objects.filter(run=run, event_type="node_failed").aexists()
    ledger = await calls(run)
    assert len(ledger) == 3 and all(row.reservation_active for row in ledger)
    if not db_failure:
        from src.runs.exceptions import RetryableExecutionError

        error = caught.value
        assert isinstance(error, RetryableExecutionError)
        assert str(error) == "llm_http_503"
        assert (error.category, error.code, error.unknown_calls) == ("llm", "http_503", 3)
        assert error.accounted_tokens == sum(row.reserved_tokens for row in ledger)
        assert not error.response_started
        with pytest.raises(ValueError, match="Invalid transport retry signal"):
            RetryableExecutionError("llm", PRIVATE)
        with pytest.raises(ValueError, match="Invalid transport retry signal"):
            RetryableExecutionError("llm", "timeout", response_started=True)


async def test_r03_direct_invocation_keeps_existing_terminal_contract(start, http):
    run = await start()
    route = http.post(MODEL).mock(return_value=failure())
    await WorkflowExecutor(run.pk).execute()
    await run.arefresh_from_db()
    assert route.call_count == 3 and run.status == "failed"
    assert "http_503" in run.checkpoint["error"]
    assert (await OutboxMessage.objects.aget(run=run)).attempts == 0


async def test_r03_partial_stream_is_never_retried(start, http):
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"id":"stream","object":"chat.completion.chunk","created":1,"model":"model","choices":[{"index":0,"delta":{"content":"first"}}]}\n\n'
            raise httpx.ReadError(PRIVATE)

    run = await start()
    (command,) = await sync_to_async(_claim)(1, [run.pk])
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(status="running")
    agent = AgentSpec.model_validate(next(iter(run.agent_snapshots.values()))["spec"])
    route = http.post(MODEL).mock(
        return_value=httpx.Response(
            200, stream=BrokenStream(), headers={"Content-Type": "text/event-stream"}
        )
    )
    context = InvocationContext(
        run_id=run.pk, node_id="ask", logical_call=0, execution_token=command.execution_token
    )
    stream = LLMService().stream_raw(agent, "Question", invocation_context=context)
    assert await anext(stream) == "first"
    with pytest.raises(ProviderTransportError) as raised:
        await anext(stream)
    assert route.call_count == 1
    assert raised.value.response_started and not raised.value.retryable
    assert raised.value.unknown_calls == 1
    assert raised.value.accounted_tokens == (await calls(run))[0].reserved_tokens


@pytest.mark.parametrize("revoked", [False, True])
async def test_r04_resume_keeps_recorded_approval_and_rechecks_authority(
    start, owner, http, revoked
):
    run = await start(approval=True)
    route = http.post(MODEL).mock(side_effect=[failure(), failure(), failure(), completion()])
    await work(run)
    assert run.status == "waiting_human" and not route.called
    http.advance(1)
    await enqueue_resume(run.pk, {"input": {"approved": True}}, owner)
    command = await work(run)
    assert command.topic == "resume_workflow" and command.status == "pending"
    assert run.checkpoint["completed"] == ["first", "review"]
    if revoked:
        await get_user_model().objects.filter(pk=owner.pk).aupdate(is_active=False)
    http.advance(2)
    assert (await work(run)).pk == command.pk
    assert run.status == ("waiting_access" if revoked else "completed")
    assert route.call_count == (3 if revoked else 4)
    assert run.checkpoint["human_inputs"] == {"review": {"approved": True}}
    assert run.checkpoint["executed_steps"] == 3
    events = RunEvent.objects.filter(run=run)
    assert await events.filter(event_type="hitl_resumed").acount() == 1
    for node in ("first", "review"):
        assert await events.filter(event_type="node_exit", payload__node_id=node).acount() == 1


def search_ok(owner):
    return httpx.Response(200, json={"contract_version": 1, "owner_id": owner.pk, "documents": []})


def query(call_id, arguments=None):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "arguments": arguments or json.dumps({"query": call_id}),
        },
    }


async def test_r05_pending_batch_keeps_successes_keys_and_tool_budget(start, owner, http):
    run = await start(tools=["search_knowledge_base"], max_tool_calls=2, max_tool_repairs=1)
    model = http.post(MODEL).mock(
        side_effect=[
            completion(calls=[query("bad", "not-json")]),
            completion(calls=[query("one"), query("two")]),
            completion(),
        ]
    )
    search = http.post(SEARCH).mock(side_effect=[search_ok(owner), failure(), search_ok(owner)])
    assert (await work(run)).status == "pending"
    assert model.call_count == search.call_count == 2
    state = run.checkpoint["node_states"]["ask"]
    assert state["next_call"] == 1 and state["rounds"] == 2 and state["repairs"] == 1
    assert [call["id"] for call in state["pending_calls"]] == ["one", "two"]
    assert state["history"][-1]["tool_call_id"] == "one"
    http.advance(2)
    await work(run)
    assert run.status == "completed" and model.call_count == search.call_count == 3
    assert run.checkpoint["tool_calls"] == 2
    assert run.checkpoint["reserved_tool_calls"] == ["ask:one", "ask:two"]
    assert [call.request.headers["Idempotency-Key"] for call in search.calls] == [
        f"{run.pk}:ask:{key}" for key in ("one", "two", "two")
    ]
    assert search.calls[1].request.content == search.calls[2].request.content
    history = json.loads(model.calls.last.request.content)["messages"]
    assert [msg["tool_call_id"] for msg in history if msg["role"] == "tool"] == ["one", "two"]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (failure(502), "http_502"),
        (failure(503), "http_503"),
        (failure(504), "http_504"),
        (httpx.Response(429), "http_429"),
        (failure(429, "rate_limit_exceeded"), "http_429"),
        (httpx.ConnectError(PRIVATE), "connection_error"),
        (httpx.ConnectTimeout(PRIVATE), "timeout"),
        (failure(429, "insufficient_quota"), None),
        (
            httpx.Response(
                429, json={"error": {"code": "rate_limit_exceeded", "type": "insufficient_quota"}}
            ),
            None,
        ),
        (failure(403), None),
        (failure(500), None),
        (httpx.Response(200, text="invalid"), None),
    ],
)
async def test_r05_standalone_search_retries_only_transient_failures(
    start, owner, http, response, code
):
    run = await start(tool=("search_knowledge_base", {"query": "policy"}), max_tool_calls=1)
    search = http.post(SEARCH).mock(side_effect=[response, search_ok(owner)])
    command = await work(run)
    assert PRIVATE not in command.last_error and PRIVATE not in str(run.checkpoint.get("error"))
    if code:
        assert command.status == "pending" and f"knowledge_{code}" in command.last_error
        assert not await RunEvent.objects.filter(run=run, event_type="node_failed").aexists()
    else:
        assert command.status == "completed" and run.status == "failed"
    http.advance(2)
    await work(run)
    assert run.status == ("completed" if code else "failed")
    assert search.call_count == (2 if code else 1)
    assert all(
        call.request.headers["Idempotency-Key"] == f"{run.pk}:ask:tool" for call in search.calls
    )
    assert run.checkpoint["tool_calls"] == 1


async def test_r05_search_access_revoked_during_backoff(start, http, settings):
    run = await start(tool=("search_knowledge_base", {"query": "policy"}))
    search = http.post(SEARCH).mock(return_value=failure())
    assert (await work(run)).status == "pending"
    settings.TOOL_DISABLED_IDS = [tool_id("search_knowledge_base")]
    http.advance(2)
    await work(run)
    assert run.status == "failed" and search.call_count == 1


@pytest.mark.parametrize("kind", ["write", "unknown", "value_error", "provider_error"])
async def test_r06_no_blind_retry_for_writes_or_unknown_tools(start, http, monkeypatch, kind):
    for name in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, name, {})
    accepted = []

    @ToolRegistry.register(description="Synthetic third-party operation")
    async def unclassified(value: str) -> None:
        if kind == "write":
            accepted.append(value)
        if kind == "value_error":
            raise ValueError("http_503")
        if kind == "provider_error":
            raise ProviderTransportError("http_503", 10, 1)
        raise TimeoutError(PRIVATE)

    run = await start(tool=("unclassified", {"value": PRIVATE}))
    assert (await work(run)).status == "completed"
    http.advance(60)
    assert (await work(run)).attempts == 1
    assert accepted == ([PRIVATE] if kind == "write" else [])
    assert run.status == "failed"
    event = await RunEvent.objects.aget(run=run, event_type="node_failed")
    assert PRIVATE not in str(event.payload)
    if kind in {"write", "unknown"}:
        assert event.payload["error_code"] == "tool_timeout"
        assert event.payload["tool_name"] == "unclassified" and event.payload["duration_ms"] >= 0


async def test_r06_lost_acceptance_resolves_by_reconciliation_only(
    start, http, settings, monkeypatch
):
    for name in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, name, {})
    from src.side_effects import tools

    if "record_demo_email_intent" not in ToolRegistry._executors:
        ToolRegistry.register(description="Record a synthetic intent")(
            tools.record_demo_email_intent
        )
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:9911"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0
    run = await start(
        tool=(
            "record_demo_email_intent",
            {"recipient_ref": "demo-recipient-test", "correlation_id": "test"},
        )
    )
    assert (await work(run)).status == "completed" and run.status == "completed"
    op = await ExternalOperation.objects.aget(run=run)
    accepted = []
    paths = []

    def observe(request):
        paths.append(request.url.path)
        body = json.loads(request.content)
        if request.url.path == "/send":
            accepted.append(body)
            raise httpx.ReadTimeout(PRIVATE)
        assert request.url.path == "/reconcile"
        assert body["intent_key"] == accepted[0]["intent_key"]
        assert body["payload_hash"] == accepted[0]["payload_hash"]
        return httpx.Response(
            200,
            json={
                **body,
                "finding": "accepted",
                "provider_reference": "receipt",
                "event_id": "test",
                "authoritative": True,
                "completeness_scope": "intent",
                "event_type": "accepted",
            },
        )

    adapter = FakeEmailProvider(
        settings.SIDE_EFFECTS_DEMO_PROVIDER_URL,
        "synthetic-demo-token",
        transport=httpx.MockTransport(observe),
    )
    await process_operation(op.pk, adapter=adapter)
    await op.arefresh_from_db()
    assert op.attempt_count == 1 and op.state == "review_required"
    attempt = await op.attempts.aget()
    assert (attempt.transport_outcome, attempt.error_kind) == ("unknown", "provider_timeout")
    http.advance(60)
    await process_operation(op.pk, adapter=adapter)
    await op.arefresh_from_db()
    assert op.state == "accepted" and op.provider_reference == "receipt"
    assert paths == ["/send", "/reconcile"]
    assert len(accepted) == op.attempt_count == 1
    assert (await work(run)).attempts == 1


@pytest.mark.parametrize("stop", ["tokens", "time", "cancel", "lease"])
async def test_r07_retry_rechecks_limits_and_fences_stale_writers(start, owner, http, stop):
    run = await start()
    route = http.post(MODEL).mock(return_value=failure())
    assert (await work(run)).status == "pending"
    holds = sum(row.reserved_tokens for row in await calls(run))
    assert holds == run.checkpoint["usage"]["budget_tokens"]
    http.advance(2)
    if stop == "lease":
        (old,) = await sync_to_async(_claim)(1, [run.pk])
        http.advance(601)
        (successor,) = await sync_to_async(_claim)(1, [run.pk])
        assert successor.execution_token != old.execution_token
        snapshot = {**run.checkpoint, "elapsed_seconds": 7.5}
        await WorkflowRun.objects.filter(pk=run.pk).aupdate(checkpoint=snapshot)
        with pytest.raises(ExecutionLeaseLost):
            await executor_handler(old.topic, old.payload, old.execution_token)
        await run.arefresh_from_db()
        assert run.checkpoint == snapshot and run.execution_token == successor.execution_token
    else:
        if stop == "tokens":
            run.checkpoint["usage"]["ledger_base_tokens"] = 32000 - holds
        elif stop == "time":
            run.checkpoint["elapsed_seconds"] = 300
        else:
            await request_cancel(run.pk, owner)
        if stop != "cancel":
            await run.asave(update_fields=["checkpoint"])
        await work(run)
        assert run.status == ("cancelled" if stop == "cancel" else "failed")
        if stop != "cancel":
            assert f"Run {stop.rstrip('s')} budget exceeded" in run.checkpoint["error"]
    assert route.call_count == 3
    assert (await QuotaWindow.objects.aget(quota__owner=owner)).reserved_tokens == holds
    assert all(row.reservation_active for row in await calls(run))


async def test_r08_unknown_usage_held_once_across_checkpoint_reloads(start, owner, http):
    run = await start()
    http.post(MODEL).mock(side_effect=[failure(), failure(), failure(), completion()])
    assert (await work(run)).status == "pending"
    http.advance(2)
    assert (await work(run)).status == "completed"
    ledger = await calls(run)
    assert len(ledger) == 4 and ledger[3].total_tokens == 10
    held = sum(row.reserved_tokens for row in ledger[:3])
    window = await QuotaWindow.objects.aget(quota__owner=owner)
    assert (window.used_calls, window.reserved_calls) == (4, 0)
    assert (window.used_tokens, window.reserved_tokens) == (10, held)
    assert [row.reservation_active for row in ledger] == [True, True, True, False]
    usage = run.checkpoint["usage"]
    assert (usage["unknown_calls"], usage["total_tokens"], usage["budget_tokens"]) == (
        3,
        10,
        held + 10,
    )
    replay = WorkflowExecutor(run.pk)
    replay.run = await replay.persistence.load_run(run.pk)
    replay._restore()
    await replay._refresh_usage()
    await replay._refresh_usage()
    assert replay.checkpoint.usage == usage


@pytest.mark.parametrize("sweep_first", [False, True], ids=["dispatched", "unknown"])
async def test_u02_successor_cannot_resend_unsettled_dispatch(start, http, sweep_first):
    from src.usage import services
    from src.usage.recovery import reconcile_batch

    run = await start()
    route = http.post(MODEL).mock(return_value=completion())
    first = (await sync_to_async(_claim)(1, [run.pk]))[0]
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(status="running")
    original = await services.reserve(
        InvocationContext(run.pk, "ask", 0, first.execution_token),
        model_name="model",
        provider="openai",
        estimated_tokens=20,
        max_output_tokens=10,
        operation="completion",
    )
    await services.mark_dispatched(original.id, first.execution_token)
    http.advance(601)
    if sweep_first:
        assert (await sync_to_async(reconcile_batch)(apply=True))["marked_unknown"] == 1

    successor = await work(run)
    assert route.call_count == 0
    assert successor.pk == first.pk and successor.attempts == 2
    assert run.status == "failed" and "llm_dispatch_unresolved" in run.checkpoint["error"]
    assert (await work(run)).attempts == 2
    ledger = await calls(run)
    assert len(ledger) == 1 and ledger[0].reservation_active
    assert ledger[0].finished_at is None and ledger[0].dispatched_at is not None
    window = await QuotaWindow.objects.aget()
    assert (window.used_calls, window.reserved_calls, window.reserved_tokens) == (1, 0, 20)


@pytest.mark.parametrize("interrupt", ["shutdown", "heartbeat"])
async def test_u02_successor_stops_after_cancellation_in_flight(start, http, settings, interrupt):
    from src.usage.recovery import reconcile_batch

    run = await start()
    if interrupt == "heartbeat":
        settings.OUTBOX_LEASE_SECONDS = 1.5
    ttl = settings.OUTBOX_LEASE_SECONDS
    accepted = asyncio.Event()
    received = 0

    async def provider(request):
        nonlocal received
        received += 1
        if received == 1:
            # The provider has the POST. Let renewal observe the expired lease
            # or stop the worker while the response is still outstanding.
            if interrupt == "heartbeat":
                http.advance(ttl + 1)
            accepted.set()
            await asyncio.Event().wait()
        return completion()

    http.post(MODEL).mock(side_effect=provider)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        first = group.create_task(work(run))
        await accepted.wait()
        if interrupt == "shutdown":
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            assert (await first).status == "processing"

    (old,) = await calls(run)
    assert old.dispatched_at and old.finished_at
    assert (old.status, old.usage_status) == ("cancelled", "unknown")
    assert old.reservation_active and old.total_tokens is None
    http.advance(ttl + 61)
    if interrupt == "heartbeat":
        assert (await sync_to_async(reconcile_batch)(apply=True))["scanned"] == 0
    successor = await work(run)
    assert received == 1
    assert (successor.status, successor.attempts) == ("completed", 2)
    assert run.status == "failed" and "llm_dispatch_unresolved" in run.checkpoint["error"]
    assert (await calls(run)) == [old]
    window = await QuotaWindow.objects.aget()
    assert (window.used_calls, window.reserved_tokens, window.used_tokens) == (
        1,
        old.reserved_tokens,
        0,
    )


async def test_r07_search_lease_changes_while_resolving_credentials(start, http, monkeypatch):
    from src.agents import knowledge

    run = await start(tool=("search_knowledge_base", {"query": "policy"}))
    route = http.post(SEARCH).mock(return_value=failure())
    assert (await work(run)).status == "pending"
    at_transfer = []
    http.advance(2)
    original = knowledge.resolve_runtime_credential_async
    successor = uuid4()

    async def transfer(*args):
        result = await original(*args)
        # The current owner may persist elapsed time before losing its lease.
        at_transfer.append((await WorkflowRun.objects.aget(pk=run.pk)).checkpoint)
        await WorkflowRun.objects.filter(pk=run.pk).aupdate(execution_token=successor)
        await OutboxMessage.objects.filter(run=run).aupdate(execution_token=successor)
        return result

    monkeypatch.setattr(knowledge, "resolve_runtime_credential_async", transfer)
    current = await work(run)
    assert current.execution_token == run.execution_token == successor
    assert current.status == "processing" and current.attempts == 2
    assert route.call_count == 1
    assert at_transfer == [run.checkpoint]


async def test_r07_lease_expires_during_final_llm_access_check(start, http, monkeypatch):
    from src.trials import services

    run = await start()
    route = http.post(MODEL).mock(return_value=failure())
    assert (await work(run)).status == "pending"
    assert route.call_count == 3
    http.advance(2)
    original = services.assert_run_entitlement

    def expire_on_dispatch(locked_run):
        access = original(locked_run)
        if LLMInvocation.objects.filter(run=locked_run, status="reserved").exists():
            http.advance(601)
        return access

    monkeypatch.setattr(services, "assert_run_entitlement", expire_on_dispatch)
    assert (await work(run)).status == "processing"
    assert route.call_count == 3
    last = (await calls(run))[-1]
    assert last.attempt == 4 and last.dispatched_at is None
    assert (await QuotaWindow.objects.aget()).used_calls == 3


async def test_r06_tool_database_error_after_acceptance_is_not_a_retry(start, http, monkeypatch):
    for name in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, name, {})
    accepted = []

    @ToolRegistry.register(description="Synthetic operation with a missing receipt")
    async def write_record(value: str) -> None:
        accepted.append(value)
        raise DatabaseError(PRIVATE)

    run = await start(tool=("write_record", {"value": "synthetic"}))
    await work(run)
    http.advance(2)
    command = await work(run)
    assert accepted == ["synthetic"]
    assert (command.status, command.attempts, run.status) == ("completed", 1, "failed")
    assert "tool_outcome_unknown" in run.checkpoint["error"]
    assert PRIVATE not in json.dumps(run.checkpoint)


@pytest.mark.parametrize("recovers", [True, False])
async def test_sibling_approval_cannot_drive_a_deferred_call(
    owner, http, agent_factory, workflow_factory, recovers
):
    agent = await agent_factory(owner=owner, model_name="model")
    workflow = await workflow_factory(
        owner=owner,
        nodes=[
            {"id": "first", "kind": "hitl_approval"},
            {"id": "other", "kind": "hitl_approval"},
            {"id": "ask", "kind": "llm_call", "agent_id": str(agent.pk)},
        ],
        edges=[{"source": "first", "target": "ask"}],
        limits={"max_output_tokens": 10},
    )
    run = await create_run(workflow.pk, {"prompt": "synthetic"}, owner)
    responses = [failure() for _ in range(3 if recovers else 9)]
    if recovers:
        responses.append(completion())
    route = http.post(MODEL).mock(side_effect=responses)
    await work(run)
    assert run.status == "waiting_human" and not route.called
    for node in ("first", "other"):
        await enqueue_resume(run.pk, {"node_id": node, "input": {"approved": True}}, owner)
    first, other = [
        m
        async for m in run.commands.filter(topic="resume_workflow").order_by(
            "available_at", "created_at", "pk"
        )
    ]
    assert first.payload["human_input"]["node_id"] == "first"
    await work(run)
    await first.arefresh_from_db()
    assert first.status == "pending" and first.last_error == "llm_http_503"
    assert first.available_at == timezone.now() + timedelta(seconds=2)
    await work(run)
    await other.arefresh_from_db()
    assert (route.call_count, other.attempts, other.status) == (3, 0, "pending")

    http.advance(2)
    await work(run)
    await first.arefresh_from_db()
    assert first.attempts == 2
    if recovers:
        assert run.status == "waiting_human" and route.call_count == 4
        await work(run)
        assert run.status == "completed" and route.call_count == 4
        assert set(run.checkpoint["human_inputs"]) == {"first", "other"}
        assert await run.event_records.filter(event_type="hitl_resumed").acount() == 2
    else:
        await work(run)
        assert route.call_count == 6
        http.advance(4)
        await work(run)
        await work(run)
        assert run.status == "failed" and route.call_count == 9
        assert await run.event_records.filter(event_type="hitl_resumed").acount() == 1
    assert len(await calls(run)) == route.call_count
    assert not await run.commands.filter(status__in=["pending", "processing"]).aexists()
