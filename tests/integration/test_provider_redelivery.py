"""A new outbox lease must respect the previous provider outcome, even before checkpoint."""

import httpx
import pytest
from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models.signals import post_save

from src.agents.llm_service import LLMService
from src.agents.schemas import AgentSpec
from src.runs.models import WorkflowRun
from src.runs.outbox import _claim
from src.usage.contracts import InvocationContext
from src.usage.models import LLMInvocation
from src.usage.transport import ProviderTransportError
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import MODEL, calls, completion, failure, work

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
http = fixtures.http
owner = fixtures.owner
start = fixtures.start


@pytest.mark.parametrize(
    "status,code,retry",
    [
        (429, "insufficient_quota", False),
        (422, "invalid_request", False),
        (401, "denied", False),
        (200, None, False),
        (429, "rate_limit_exceeded", True),
        (503, "temporary", True),
    ],
)
async def test_new_lease_checks_committed_provider_result(
    start, http, settings, status, code, retry
):
    run = await start()
    first = completion("first") if status == 200 else failure(status, code)
    route = http.post(MODEL).mock(side_effect=[first, completion("second")])
    expired = False

    def after_commit():
        nonlocal expired
        expired = True
        http.advance(settings.OUTBOX_LEASE_SECONDS + 1)

    def on_write(sender, instance, **kwargs):
        if instance.run_id == run.pk and instance.finished_at and not expired:
            transaction.on_commit(after_commit)

    post_save.connect(on_write, sender=LLMInvocation, weak=False)
    try:
        await work(run)
    finally:
        post_save.disconnect(on_write, sender=LLMInvocation)
    assert expired and run.status == "running" and route.call_count == 1
    await work(run)
    rows = await calls(run)
    if retry:
        assert run.status == "completed" and run.output_data["result"] == "second"
        assert route.call_count == len(rows) == 2
    else:
        assert run.status == "failed" and route.call_count == len(rows) == 1
        assert await run.event_records.filter(event_type="node_failed").acount() == 1
        if status == 200:
            assert rows[0].total_tokens == 10
            assert "llm_response_not_checkpointed" in run.checkpoint["error"]
        else:
            assert "llm_permanent_provider_failure" in run.checkpoint["error"]


async def test_partial_stream_read_error_stays_terminal_after_lease_expiry(start, http, settings):
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"id":"s","object":"chat.completion.chunk","created":1,"model":"model","choices":[{"index":0,"delta":{"content":"first"}}]}\n\n'
            raise httpx.ReadError("synthetic connection loss")

    run = await start()
    (command,) = await sync_to_async(_claim)(1, [run.pk])
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(status="running")
    agent = AgentSpec.model_validate(next(iter(run.agent_snapshots.values()))["spec"])
    route = http.post(MODEL).mock(
        return_value=httpx.Response(
            200, stream=BrokenStream(), headers={"Content-Type": "text/event-stream"}
        )
    )
    context = InvocationContext(run.pk, "ask", 0, command.execution_token)
    stream = LLMService().stream_raw(agent, "Question", invocation_context=context)
    assert await anext(stream) == "first"
    with pytest.raises(ProviderTransportError) as error:
        await anext(stream)
    assert not error.value.retryable
    http.advance(settings.OUTBOX_LEASE_SECONDS + 1)
    await work(run)
    assert run.status == "failed" and route.call_count == 1
    (row,) = await calls(run)
    assert row.error_code == "partial_stream"
