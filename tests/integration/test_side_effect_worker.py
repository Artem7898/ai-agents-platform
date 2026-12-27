"""Fenced coordination and provider observations, independent of outbox status."""

import json
import uuid
from datetime import timedelta

import httpx
import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from src.runs.models import WorkflowRun
from src.side_effects import services
from src.side_effects.models import ExternalOperation
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.side_effects.providers.fake_email import FakeEmailProvider, configured_provider_profile
from src.side_effects.worker import process_batch, process_operation
from src.workflows.models import Workflow

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def operation_factory(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:18232"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = "synthetic-test-credential-worker"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0
    settings.SIDE_EFFECTS_LEASE_SECONDS = 30
    owner = get_user_model().objects.create_user(username="external-worker-owner")
    owner.user_permissions.add(Permission.objects.get(codename="review_externaloperation"))
    tool_id = str(
        uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")
    )
    workflow = Workflow.objects.create(
        owner=owner,
        name="Synthetic worker fixture",
        nodes=[{"id": "notify", "kind": "tool_exec", "tool_id": tool_id}],
        edges=[],
    )

    def create(*, policy="strict"):
        profile = configured_provider_profile()
        run = WorkflowRun.objects.create(
            workflow=workflow,
            billing_owner=owner,
            workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
        )
        return services.create_operation(
            owner_id=owner.pk,
            run_id=run.pk,
            node_id="notify",
            intent_key=f"{run.pk}:notify:tool",
            provider="fake_email",
            payload={"recipient_ref": "demo-recipient-001", "correlation_id": str(run.pk)},
            policy=policy,
            supports_idempotent_dispatch=profile.capabilities.supports_idempotent_dispatch,
            idempotency_window_seconds=profile.capabilities.idempotency_window_seconds,
        )

    return create


def adapter(handler):
    profile = configured_provider_profile()
    return FakeEmailProvider(
        "http://127.0.0.1:18232",
        "synthetic-test-credential-worker",
        capabilities=profile.capabilities,
        transport=httpx.MockTransport(handler),
    )


def response(request, kind="accepted"):
    body = json.loads(request.content)
    return httpx.Response(
        200,
        json={
            "finding": kind,
            "intent_key": body["intent_key"],
            "payload_hash": body["payload_hash"],
            "provider_reference": "message-original" if kind == "accepted" else None,
            "event_id": str(uuid.uuid4()),
            "authoritative": kind != "unknown",
            "completeness_scope": "intent" if kind != "unknown" else "none",
            "event_type": {
                "accepted": "accepted",
                "not_accepted_proven": "not_accepted",
                "unknown": "unknown",
            }[kind],
        },
    )


async def authorize(operation):
    await operation.arefresh_from_db()
    return await sync_to_async(services.queue_decision, thread_sensitive=True)(
        operation_id=operation.pk,
        reviewer_id=operation.owner_id,
        decision="retry",
        reason="Synthetic operator review",
        expected_state_version=operation.state_version,
    )


async def test_disabled_worker_does_not_claim_or_contact_a_provider(operation_factory, settings):
    operation = await sync_to_async(operation_factory, thread_sensitive=True)()
    settings.SIDE_EFFECTS_ENABLED = False
    calls = []
    assert (
        await process_operation(
            operation.pk, adapter=adapter(lambda request: calls.append(request))
        )
        is False
    )
    assert await process_batch() == 0
    await operation.arefresh_from_db()
    assert operation.state == "intent_recorded" and operation.attempt_count == 0
    assert calls == []


async def test_first_send_records_the_provider_acceptance(operation_factory):
    operation = await sync_to_async(operation_factory, thread_sensitive=True)()
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return response(request)

    assert await process_operation(operation.pk, adapter=adapter(handler))
    await operation.arefresh_from_db()
    assert operation.state == "accepted"
    assert operation.provider_reference == "message-original"
    assert calls == ["/send"]
    assert await process_operation(operation.pk, adapter=adapter(handler)) is False
    assert calls == ["/send"]


async def test_strict_unknown_human_retry_is_rechecked_and_denied(operation_factory):
    operation = await sync_to_async(operation_factory, thread_sensitive=True)()
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/send":
            raise httpx.ReadTimeout("simulated lost acknowledgement", request=request)
        return response(request, "unknown")

    transport = adapter(handler)
    await process_operation(operation.pk, adapter=transport)
    await authorize(operation)
    await process_operation(operation.pk, adapter=transport)
    await operation.arefresh_from_db()
    assert calls == ["/send", "/reconcile"]
    assert operation.state == "review_required" and operation.attempt_count == 1
    assert await operation.decisions.filter(result="denied").acount() == 1


async def test_authoritative_rejection_allows_only_the_reviewed_retry(operation_factory):
    operation = await sync_to_async(operation_factory, thread_sensitive=True)()
    calls, accepted = [], []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/send" and calls.count("/send") > 1:
            accepted.append("message-original")
            return response(request)
        return response(request, "not_accepted_proven")

    transport = adapter(handler)
    await process_operation(operation.pk, adapter=transport)
    await operation.arefresh_from_db()
    assert operation.state == "not_accepted_proven"
    assert calls == ["/send"]
    await authorize(operation)
    await process_operation(operation.pk, adapter=transport)
    await operation.arefresh_from_db()
    assert operation.state == "accepted"
    assert calls == ["/send", "/reconcile", "/send"]
    assert accepted == ["message-original"]


async def test_late_acceptance_before_final_guard_prevents_an_extra_send(
    operation_factory, settings, monkeypatch
):
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 60
    operation = await sync_to_async(operation_factory, thread_sensitive=True)(
        policy="provider_idempotent"
    )
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return response(request, "unknown")

    transport = adapter(handler)
    await process_operation(operation.pk, adapter=transport)
    await authorize(operation)
    original = services.claim_dispatch

    def accepted_after_claim(*args, **kwargs):
        claim = original(*args, **kwargs)
        if claim is not None:
            services.record_evidence(
                operation.pk,
                ReconciliationFinding(
                    Finding.ACCEPTED,
                    provider_reference="message-original",
                    authoritative=True,
                    completeness_scope="intent",
                    event_type="accepted",
                ),
            )
        return claim

    monkeypatch.setattr(services, "claim_dispatch", accepted_after_claim)
    await process_operation(operation.pk, adapter=transport)
    await operation.arefresh_from_db()
    assert operation.state == "accepted"
    original_attempt = await operation.attempts.aget(attempt_no=1)
    retry = await operation.attempts.aget(attempt_no=2)
    assert original_attempt.transport_outcome == "unknown"
    assert (retry.transport_outcome, retry.error_kind) == ("not_sent", "late_acceptance")
    assert retry.dispatch_authorized_at is None and operation.lease_token is None
    assert calls == ["/send", "/reconcile"]


async def test_acceptance_after_final_local_guard_needs_provider_idempotency(
    operation_factory, settings, monkeypatch
):
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 60
    operation = await sync_to_async(operation_factory, thread_sensitive=True)(
        policy="provider_idempotent"
    )
    calls, mailbox = [], set()

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/send":
            mailbox.add(json.loads(request.content)["intent_key"])
            if calls.count("/send") == 1:
                raise httpx.ReadTimeout("simulated lost acknowledgement", request=request)
            return response(request)
        return response(request, "unknown")

    transport = adapter(handler)
    await process_operation(operation.pk, adapter=transport)
    await authorize(operation)
    original = services.begin_dispatch

    def receipt_after_guard(*args, **kwargs):
        current = original(*args, **kwargs)
        if current:
            services.record_evidence(
                operation.pk,
                ReconciliationFinding(
                    Finding.ACCEPTED,
                    provider_reference="message-original",
                    authoritative=True,
                    completeness_scope="intent",
                    event_type="accepted",
                ),
            )
        return current

    monkeypatch.setattr(services, "begin_dispatch", receipt_after_guard)
    await process_operation(operation.pk, adapter=transport)
    assert await operation.evidence.filter(source="provider", finding="accepted").acount() == 1
    await operation.arefresh_from_db()
    assert operation.state == "accepted"
    # The local guard cannot erase the distributed race. The second request
    # exists; only the provider's idempotency keeps one simulated acceptance.
    assert calls == ["/send", "/reconcile", "/send"]
    assert len(mailbox) == 1


async def test_rebinding_a_provider_holds_existing_intent_without_network(
    operation_factory, settings
):
    operation = await sync_to_async(operation_factory, thread_sensitive=True)()
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:18233"
    assert await process_operation(operation.pk)
    await operation.arefresh_from_db()
    assert operation.state == "held"
    assert operation.attempt_count == 0


async def test_retry_near_provider_key_expiry_is_held_at_the_final_guard(
    operation_factory, settings, monkeypatch
):
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 20
    operation = await sync_to_async(operation_factory, thread_sensitive=True)(
        policy="provider_idempotent"
    )
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return response(request, "unknown")

    transport = adapter(handler)
    await process_operation(operation.pk, adapter=transport)
    await authorize(operation)
    original = services.claim_dispatch

    def advance_after_claim(*args, **kwargs):
        claim = original(*args, **kwargs)
        if claim is not None:
            # The dispatch lease remains live, but there is insufficient time
            # left in the provider's key window for a bounded network request.
            late = claim.idempotency_expires_at - timedelta(seconds=5)
            monkeypatch.setattr(services.timezone, "now", lambda: late)
        return claim

    monkeypatch.setattr(services, "claim_dispatch", advance_after_claim)
    await process_operation(operation.pk, adapter=transport)
    await operation.arefresh_from_db()
    assert operation.state == "review_required"
    assert calls == ["/send", "/reconcile"]
    attempt = await operation.attempts.aget(attempt_no=2)
    assert attempt.transport_outcome == "not_sent"
    assert attempt.error_kind == "idempotency_window_expired"


async def test_explicit_empty_scope_never_processes_all_operations(operation_factory):
    operation = await sync_to_async(operation_factory, thread_sensitive=True)()
    assert await process_batch(operation_ids=[]) == 0
    await operation.arefresh_from_db()
    assert operation.attempt_count == 0
    assert await ExternalOperation.objects.acount() == 1
