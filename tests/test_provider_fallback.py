"""Frozen fallback destinations, live authority, and per-attempt accounting."""

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr, ValidationError

from src.agents import llm_service
from src.agents.schemas import AgentSpec
from src.runtimes.schemas import FrozenFallback, RuntimeCapabilities, RuntimeSpec
from src.usage.contracts import InvocationContext, QuotaExceeded
from src.usage.transport import MeteredCompletion, ProviderTransportError


def routed_specs():
    backup = RuntimeSpec(
        id=str(uuid4()),
        owner_id="1",
        name="Backup",
        profile="openai_compatible",
        base_url="https://backup.example/v1",
        secret_ref="backup",
        allowed_models=("backup-model",),
        capabilities=RuntimeCapabilities(structured_outputs=True, streaming=True),
        revision=1,
    )
    primary = RuntimeSpec(
        id=str(uuid4()),
        owner_id="1",
        name="Primary",
        profile="openai",
        base_url="https://primary.example/v1",
        secret_ref="primary",
        allowed_models=("primary-model",),
        capabilities=RuntimeCapabilities(
            structured_outputs=True,
            streaming=True,
            token_limit_parameter="max_completion_tokens",
        ),
        revision=1,
        fallback_targets=({"runtime_id": backup.id, "model_name": "backup-model"},),
        fallback_specs=(FrozenFallback(model_name="backup-model", runtime=backup),),
    )
    agent = AgentSpec(
        name="Route",
        model_name="primary-model",
        runtime_id=UUID(primary.id),
        system_prompt="Answer",
    )
    return primary, backup, agent


def context():
    return InvocationContext(run_id=uuid4(), node_id="answer", logical_call=0)


@pytest.fixture
def fake_route_client(monkeypatch):
    selected = []

    @asynccontextmanager
    async def client(runtime):
        selected.append(runtime.id)
        yield SimpleNamespace(api_key="never-a-real-key")

    monkeypatch.setattr(llm_service, "runtime_client", client)
    return selected


@pytest.mark.parametrize(
    "code", ["http_503", "http_500", "http_429", "connection_error", "timeout"]
)
async def test_transient_failure_meters_actual_backup_and_preserves_unknown_hold(
    monkeypatch,
    fake_route_client,
    code,
):
    primary, backup, agent = routed_specs()
    attempts = []

    async def metered(client, parameters, ctx, **kwargs):
        attempts.append((dict(parameters), kwargs))
        if len(attempts) == 1:
            raise ProviderTransportError(code, 200, 1)
        return MeteredCompletion("accepted", 7, 0)

    monkeypatch.setattr(llm_service, "metered_completion", metered)
    result, accounted, unknown = await llm_service._create_completion(
        SimpleNamespace(),
        {
            "model": "primary-model",
            "max_completion_tokens": 20,
            "messages": [{"role": "user", "content": "Hello"}],
        },
        primary,
        context(),
        20,
        "tools",
        agent,
    )
    assert (result, accounted, unknown) == ("accepted", 207, 1)
    assert fake_route_client == [backup.id]
    assert attempts[0][1]["runtime_id"] == UUID(primary.id)
    assert attempts[1][1]["runtime_id"] == UUID(backup.id)
    assert attempts[1][0]["model"] == "backup-model"
    assert attempts[1][0]["max_tokens"] == 20
    assert "max_completion_tokens" not in attempts[1][0]


@pytest.mark.parametrize(
    "code",
    [
        "http_400",
        "http_401",
        "http_403",
        "http_402",
        "http_404",
        "provider_quota_exceeded",
        "invalid_response",
    ],
)
async def test_auth_configuration_and_output_errors_never_fail_over(
    monkeypatch, fake_route_client, code
):
    primary, _, agent = routed_specs()

    async def metered(*args, **kwargs):
        raise ProviderTransportError(code, 200, 1)

    monkeypatch.setattr(llm_service, "metered_completion", metered)
    with pytest.raises(ProviderTransportError) as error:
        await llm_service._create_completion(
            SimpleNamespace(), {"model": "primary-model"}, primary, context(), 20, "tools", agent
        )
    assert error.value.code == code
    assert not fake_route_client


async def test_quota_denial_is_not_a_fallback_trigger(monkeypatch, fake_route_client):
    primary, _, agent = routed_specs()

    async def denied(*args, **kwargs):
        raise QuotaExceeded(uuid4(), scope="billing")

    monkeypatch.setattr(llm_service, "metered_completion", denied)
    with pytest.raises(QuotaExceeded):
        await llm_service._create_completion(
            SimpleNamespace(), {"model": "primary-model"}, primary, context(), 20, "tools", agent
        )
    assert not fake_route_client


async def test_conversation_with_tool_effects_is_not_rerouted(monkeypatch, fake_route_client):
    primary, _, agent = routed_specs()

    async def failed(*args, **kwargs):
        raise ProviderTransportError("http_503", 200, 1)

    monkeypatch.setattr(llm_service, "metered_completion", failed)
    with pytest.raises(ProviderTransportError):
        await llm_service._create_completion(
            SimpleNamespace(),
            {
                "model": "primary-model",
                "messages": [
                    {"role": "tool", "tool_call_id": "already-acted", "content": "saved"},
                ],
            },
            primary,
            context(),
            20,
            "tools",
            agent,
        )
    assert not fake_route_client


async def test_stream_can_fail_over_only_before_first_chunk(monkeypatch, fake_route_client):
    primary, backup, agent = routed_specs()
    attempts = []

    async def chunks(client, parameters, ctx, **kwargs):
        attempts.append(kwargs["runtime_id"])
        if len(attempts) == 1:
            raise ProviderTransportError("http_503", 200, 1)
        yield "first"

    monkeypatch.setattr(llm_service, "metered_stream", chunks)
    observed = [
        chunk
        async for chunk in llm_service._routed_metered_stream(
            SimpleNamespace(),
            {"model": "primary-model", "stream": True},
            primary,
            context(),
            agent,
            20,
        )
    ]
    assert observed == ["first"]
    assert attempts == [UUID(primary.id), UUID(backup.id)]


async def test_stream_never_fails_over_after_even_metadata_chunk(monkeypatch, fake_route_client):
    primary, _, agent = routed_specs()

    async def chunks(*args, **kwargs):
        yield "metadata-only"
        raise ProviderTransportError("connection_error", 200, 1, response_started=True)

    monkeypatch.setattr(llm_service, "metered_stream", chunks)
    observed = []
    with pytest.raises(ProviderTransportError) as error:
        async for chunk in llm_service._routed_metered_stream(
            SimpleNamespace(),
            {"model": "primary-model", "stream": True},
            primary,
            context(),
            agent,
            20,
        ):
            observed.append(chunk)
    assert observed == ["metadata-only"]
    assert error.value.response_started
    assert not fake_route_client


def test_nested_or_self_referencing_fallback_snapshot_is_rejected():
    primary, backup, _ = routed_specs()
    values = primary.model_dump(mode="json")
    values["fallback_specs"][0]["runtime"] = primary.model_dump(mode="json")
    with pytest.raises(ValidationError):
        RuntimeSpec.model_validate(values)
    values = primary.model_dump(mode="json")
    values["fallback_targets"][0]["runtime_id"] = primary.id
    with pytest.raises(ValidationError):
        RuntimeSpec.model_validate(values)
    assert backup.fallback_specs == ()


@pytest.mark.parametrize("header", ["x-portkey-api-key", "x-portkey-virtual-key"])
async def test_request_id_cannot_echo_gateway_header_secret(header):
    from src.runtimes.clients import _create_client
    from src.runtimes.secrets import ResolvedCredential
    from src.usage.transport import _request_credentials, _request_id

    primary = "fake-portkey-primary-sensitive"
    auxiliary = "fake-portkey-virtual-sensitive"
    credential = ResolvedCredential(
        value=SecretStr(primary),
        _version="test-version",
        headers={
            "x-portkey-api-key": SecretStr(primary),
            "x-portkey-virtual-key": SecretStr(auxiliary),
        },
    )
    client = _create_client("https://api.portkey.ai/v1", credential)
    try:
        assert client.api_key == "portkey-gateway"
        echoed = primary if header == "x-portkey-api-key" else auxiliary
        assert (
            _request_id(SimpleNamespace(_request_id=echoed), _request_credentials(client)) is None
        )
        assert (
            _request_id(
                SimpleNamespace(_request_id="safe-request-123"), _request_credentials(client)
            )
            == "safe-request-123"
        )
    finally:
        await client.close()


@pytest.mark.django_db(transaction=True)
async def test_executor_fallback_freezes_model_and_records_actual_target(
    settings,
    monkeypatch,
    agent_factory,
    workflow_factory,
):
    from django.contrib.auth import get_user_model

    import src.runtimes.clients as client_pool
    from src.agents.llm_service import close_llm_client
    from src.runs.management.commands.runworker import executor_handler
    from src.runs.outbox import OutboxWorker
    from src.runs.services import create_run
    from src.runtimes.models import LLMRuntime
    from src.usage.models import LLMInvocation

    settings.LLM_ALLOWED_BASE_URLS = ["https://primary.example/v1", "https://backup.example/v1"]
    settings.LLM_RUNTIME_SECRETS = {
        "primary": SecretStr("test-primary"),
        "backup": SecretStr("test-backup"),
    }
    settings.LLM_TRANSPORT_MAX_RETRIES = 0
    settings.LLM_MASK_CONTACTS_FOR_ALL_CALLS = True
    settings.BILLING_ENABLED = False
    owner = await get_user_model().objects.acreate(username=f"fallback-{uuid4().hex}")
    backup = await LLMRuntime.objects.acreate(
        owner=owner,
        name="Backup",
        profile="openai_compatible",
        base_url="https://backup.example/v1",
        secret_ref="backup",
        allowed_models=["backup-model"],
        capabilities={},
    )
    primary = await LLMRuntime.objects.acreate(
        owner=owner,
        name="Primary",
        profile="openai_compatible",
        base_url="https://primary.example/v1",
        secret_ref="primary",
        allowed_models=["primary-model"],
        capabilities={},
        fallback_targets=[{"runtime_id": str(backup.pk), "model_name": "backup-model"}],
    )
    agent = await agent_factory(owner=owner, model_name="primary-model", runtime_id=primary.pk)
    workflow = await workflow_factory(
        owner=owner,
        nodes=[{"id": "answer", "kind": "llm_call", "agent_id": str(agent.pk)}],
        edges=[],
    )
    run = await create_run(
        workflow.pk, {"prompt": "Classify the ticket from persona@example.test"}, owner
    )
    # A later edit cannot silently replace the frozen backup model.
    backup.allowed_models = ["backup-model", "new-model"]
    await backup.asave()
    observed = []

    def reply(request):
        body = json.loads(request.content)
        observed.append((request.url.host, body["model"], body["messages"][-1]["content"]))
        if request.url.host == "primary.example":
            return httpx.Response(503, json={"error": {"message": "test failure"}})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-fallback",
                "object": "chat.completion",
                "created": 1,
                "model": "backup-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Accepted"},
                    }
                ],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            },
        )

    def make_client(base_url, credential):
        return AsyncOpenAI(
            api_key=credential.value.get_secret_value(),
            base_url=base_url,
            max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)),
        )

    monkeypatch.setattr(client_pool, "_create_client", make_client)
    try:
        assert await OutboxWorker.process_next_batch(executor_handler) == 1
        await run.arefresh_from_db()
        assert run.status == "completed"
        assert observed == [
            ("primary.example", "primary-model", "Classify the ticket from [email]"),
            ("backup.example", "backup-model", "Classify the ticket from [email]"),
        ]
        records = [
            record async for record in LLMInvocation.objects.filter(run=run).order_by("attempt")
        ]
        assert [record.runtime_id for record in records] == [primary.pk, backup.pk]
        assert [record.model_name for record in records] == ["primary-model", "backup-model"]
        assert records[0].reservation_active and records[0].total_tokens is None
        assert records[1].total_tokens == 3
        assert run.runtime_snapshots[str(backup.pk)]["revision"] == 1
        assert (
            run.runtime_snapshots[str(primary.pk)]["fallback_specs"][0]["model_name"]
            == "backup-model"
        )
    finally:
        await close_llm_client()


@pytest.mark.django_db(transaction=True)
async def test_fallback_route_rejects_other_owner_and_revoked_consent(
    settings,
    agent_factory,
    workflow_factory,
):
    from asgiref.sync import sync_to_async
    from django.contrib.auth import get_user_model

    from src.runs.models import WorkflowRun
    from src.runs.services import create_run
    from src.runtimes.access import authorize_invocation_runtime, validate_fallback_targets
    from src.runtimes.models import LLMRuntime

    settings.LLM_ALLOWED_BASE_URLS = ["https://primary.example/v1", "https://backup.example/v1"]
    owner = await get_user_model().objects.acreate(username=f"owner-{uuid4().hex}")
    other = await get_user_model().objects.acreate(username=f"other-{uuid4().hex}")

    async def runtime(user, url, name):
        return await LLMRuntime.objects.acreate(
            owner=user,
            name=name,
            profile="openai_compatible",
            base_url=url,
            secret_ref="test",
            allowed_models=["model"],
            capabilities={},
        )

    primary = await runtime(owner, "https://primary.example/v1", "Primary")
    foreign = await runtime(other, "https://backup.example/v1", "Foreign")
    with pytest.raises(ValueError, match="unavailable"):
        await sync_to_async(validate_fallback_targets)(
            primary, [{"runtime_id": str(foreign.pk), "model_name": "model"}], owner.pk
        )
    backup = await runtime(owner, "https://backup.example/v1", "Backup")
    primary.fallback_targets = [{"runtime_id": str(backup.pk), "model_name": "model"}]
    await primary.asave()
    agent = await agent_factory(owner=owner, model_name="model", runtime_id=primary.pk)
    workflow = await workflow_factory(
        owner=owner,
        nodes=[{"id": "answer", "kind": "llm_call", "agent_id": str(agent.pk)}],
        edges=[],
    )
    run = await create_run(workflow.pk, {"prompt": "Hello"}, owner)
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(status="running")
    await run.arefresh_from_db()
    await sync_to_async(authorize_invocation_runtime)(run, "answer", backup.pk, "model")
    primary.fallback_targets = []
    await primary.asave()
    with pytest.raises(ValueError, match="consent"):
        await sync_to_async(authorize_invocation_runtime)(run, "answer", backup.pk, "model")


async def _running_route(settings, agent_factory, workflow_factory, *, max_tokens=32000):
    from django.contrib.auth import get_user_model

    from src.runs.models import WorkflowRun
    from src.runs.services import create_run
    from src.runtimes.models import LLMRuntime

    settings.LLM_ALLOWED_BASE_URLS = ["https://primary.example/v1", "https://backup.example/v1"]
    settings.LLM_RUNTIME_SECRETS = {
        "primary": SecretStr("test-primary"),
        "backup": SecretStr("test-backup"),
    }
    settings.LLM_TRANSPORT_MAX_RETRIES = 0
    settings.BILLING_ENABLED = False
    owner = await get_user_model().objects.acreate(username=f"deadline-{uuid4().hex}")
    backup = await LLMRuntime.objects.acreate(
        owner=owner,
        name="Backup",
        profile="openai_compatible",
        base_url="https://backup.example/v1",
        secret_ref="backup",
        allowed_models=["backup-model"],
        capabilities={},
    )
    primary = await LLMRuntime.objects.acreate(
        owner=owner,
        name="Primary",
        profile="openai_compatible",
        base_url="https://primary.example/v1",
        secret_ref="primary",
        allowed_models=["primary-model"],
        capabilities={},
        fallback_targets=[{"runtime_id": str(backup.pk), "model_name": "backup-model"}],
    )
    agent = await agent_factory(owner=owner, runtime_id=primary.pk, model_name="primary-model")
    workflow = await workflow_factory(
        owner=owner,
        nodes=[{"id": "answer", "kind": "llm_call", "agent_id": str(agent.pk)}],
        edges=[],
        limits={"max_tokens": max_tokens, "max_output_tokens": 100},
    )
    run = await create_run(workflow.pk, {"prompt": "Hello"}, owner)
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(status="running")
    run = await WorkflowRun.objects.select_related("workflow").aget(pk=run.pk)
    return owner, primary, backup, agent, run


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("destination", ["primary", "backup"])
@pytest.mark.parametrize("expiry_source", ["live_metadata", "leased_before_reauthorization"])
async def test_expired_account_grant_releases_unsent_reservation(
    settings,
    monkeypatch,
    agent_factory,
    workflow_factory,
    destination,
    expiry_source,
):
    from django.utils import timezone

    import src.usage.transport as transport
    from src.runtimes.models import ProviderConnection
    from src.usage.models import LLMInvocation

    owner, primary, backup, _, run = await _running_route(settings, agent_factory, workflow_factory)
    runtime = primary if destination == "primary" else backup
    model_name = "primary-model" if destination == "primary" else "backup-model"
    connection = await ProviderConnection.objects.acreate(
        owner=owner,
        runtime=runtime,
        name="Expiring account",
        provider_id="huggingface",
        auth_mode="oauth",
        status="verified",
        credential_expires_at=timezone.now() + timedelta(hours=1),
    )
    original_reserve = transport.reserve

    async def reserve_then_expire(ctx, **kwargs):
        result = await original_reserve(ctx, **kwargs)
        if expiry_source == "live_metadata":
            await ProviderConnection.objects.filter(pk=connection.pk).aupdate(
                credential_expires_at=timezone.now() - timedelta(seconds=1)
            )
        return result

    monkeypatch.setattr(transport, "reserve", reserve_then_expire)
    requests = []

    def should_not_send(request):
        requests.append(request)
        raise AssertionError("Expired credentials must not cross the network")

    client = AsyncOpenAI(
        api_key="fake-expiring-credential",
        base_url=runtime.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(should_not_send)),
    )
    if expiry_source == "leased_before_reauthorization":
        # Current DB metadata represents a newer grant; the old SDK lease does not.
        setattr(client, "_platform_credential_expires_at", timezone.now() - timedelta(seconds=1))
    try:
        with pytest.raises(ValueError, match="expired"):
            await transport.metered_completion(
                client,
                {"model": model_name, "messages": [{"role": "user", "content": "Hello"}]},
                InvocationContext(run.pk, "answer", 0),
                runtime_id=runtime.pk,
                provider="openai_compatible",
                max_output_tokens=10,
                operation="tools",
            )
        record = await LLMInvocation.objects.aget(run=run)
        assert record.dispatched_at is None
        assert record.status == "failed"
        assert not record.reservation_active
        assert not requests
    finally:
        await client.close()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("deny_backup", ["run_budget", "live_runtime_revocation"])
async def test_real_unknown_primary_hold_cannot_be_erased_to_send_backup(
    settings,
    monkeypatch,
    agent_factory,
    workflow_factory,
    deny_backup,
):
    import src.runtimes.clients as client_pool
    import src.usage.transport as transport
    from src.agents.llm_service import LLMService, close_llm_client
    from src.runtimes.access import get_run_runtime
    from src.runtimes.models import LLMRuntime
    from src.usage.models import LLMInvocation

    _, primary, backup, agent, run = await _running_route(
        settings,
        agent_factory,
        workflow_factory,
        max_tokens=1000 if deny_backup == "run_budget" else 32000,
    )
    requests = []

    def reply(request):
        requests.append(request.url.host)
        if request.url.host != "primary.example":
            raise AssertionError("Backup must be denied before its HTTP request")
        return httpx.Response(503, json={"error": {"message": "mock-unavailable"}})

    def make_client(base_url, credential):
        return AsyncOpenAI(
            api_key=credential.value.get_secret_value(),
            base_url=base_url,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)),
        )

    monkeypatch.setattr(client_pool, "_create_client", make_client)
    original_reserve = transport.reserve

    async def revoke_after_reservation(ctx, **kwargs):
        result = await original_reserve(ctx, **kwargs)
        if kwargs.get("runtime_id") == backup.pk:
            await LLMRuntime.objects.filter(pk=backup.pk).aupdate(enabled=False)
        return result

    if deny_backup == "live_runtime_revocation":
        monkeypatch.setattr(transport, "reserve", revoke_after_reservation)
    try:
        expected = QuotaExceeded if deny_backup == "run_budget" else ValueError
        with pytest.raises(expected):
            await LLMService().generate_with_tools(
                agent.to_spec(),
                "Hello",
                runtime=await get_run_runtime(run, agent.to_spec()),
                max_output_tokens=100,
                invocation_context=InvocationContext(run.pk, "answer", 0),
            )
        assert requests == ["primary.example"]
        records = [
            record async for record in LLMInvocation.objects.filter(run=run).order_by("attempt")
        ]
        assert len(records) == 2
        assert records[0].runtime_id == primary.pk and records[0].reservation_active
        assert records[0].dispatched_at is not None and records[0].total_tokens is None
        assert records[1].runtime_id == backup.pk and not records[1].reservation_active
        assert records[1].dispatched_at is None
        assert records[1].status == ("quota_denied" if deny_backup == "run_budget" else "failed")
    finally:
        await close_llm_client()


def test_known_provider_credit_denial_is_not_retryable_or_routable():
    from openai import RateLimitError

    from src.usage.transport import _error_code, _retryable

    error = RateLimitError(
        "safe-test",
        response=httpx.Response(
            429, request=httpx.Request("POST", "https://provider.example/v1/chat/completions")
        ),
        body={"code": "quota_exceeded"},
    )
    assert _error_code(error) == "provider_quota_exceeded"
    assert not _retryable(error)
    assert not llm_service._can_fail_over(ProviderTransportError(_error_code(error), 100, 1))


async def test_named_provider_cannot_lease_another_approved_provider_endpoint(settings):
    from src.runtimes.clients import RuntimeClientPool
    from src.runtimes.secrets import RuntimeConfigurationError

    settings.LLM_ALLOWED_BASE_URLS = ["https://api.openai.com/v1", "https://api.portkey.ai/v1"]
    runtime = RuntimeSpec(
        id=str(uuid4()),
        owner_id="1",
        name="Wrong binding",
        profile="openai_compatible",
        provider_id="portkey",
        base_url="https://api.openai.com/v1",
        secret_ref="never-read",
        allowed_models=("model",),
        capabilities=RuntimeCapabilities(),
        revision=1,
    )
    pool = RuntimeClientPool()
    try:
        with pytest.raises(RuntimeConfigurationError, match="not permitted"):
            async with pool.lease(runtime):
                pytest.fail("A provider key must not be leased to another endpoint")
    finally:
        await pool.close()
