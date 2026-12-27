"""Regression checks for lease expiry, cumulative usage and independent cost holds."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.utils import timezone
from openai import AsyncOpenAI
from rest_framework.test import APIClient

from src.accounts.deletion import _idle_owned_runs
from src.billing import services as plans
from src.billing.models import Invoice
from src.core.privacy import erase_locked_run_content, erase_run_content
from src.runs.exceptions import ExecutionLeaseLost
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.trials import services as trials
from src.usage import recovery, transport
from src.usage.contracts import InvocationContext
from src.usage.models import LLMInvocation, OwnerQuota, QuotaWindow
from tests.integration import test_billing_services as subscriptions
from tests.integration import test_trial_usage as attempts
from tests.integration.test_trial_usage import admit, dispatch, rate, settle

trial_account = attempts.trial_account
billing = subscriptions.billing
clock = subscriptions.clock
pytestmark = pytest.mark.django_db(transaction=True)
DETAILS = {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12}
TOTAL = {"total_tokens": 12}


@pytest.fixture
def staff():
    actor = get_user_model().objects.create_user(username="synthetic-finance", is_staff=True)
    client = APIClient(raise_request_exception=False)
    client.force_authenticate(user=actor)
    return client


def post(staff, attempt, evidence):
    return staff.post(
        f"/api/v1/llm-calls/{attempt.id}/reconcile/", evidence, format="json"
    ).status_code


@pytest.mark.postgresql
@pytest.mark.parametrize("expired", [False, True], ids=["live", "expires_under_lock"])
def test_admission_lease_fence(trial_account, monkeypatch, expired):
    a = trial_account
    rate(input_price="50000", output_price="100000")
    now = [timezone.now()]
    end = now[0] + timedelta(seconds=20)
    WorkflowRun.objects.filter(pk=a.run.pk).update(lease_expires_at=end)
    OutboxMessage.objects.filter(run=a.run).update(lease_expires_at=end)
    quota = OwnerQuota.objects.create(owner=a.owner, request_limit=1)
    gate = Event()
    original = trials.assert_run_entitlement

    def observe(run):
        result = original(run)
        gate.set()
        return result

    monkeypatch.setattr(trials, "assert_run_entitlement", observe)
    monkeypatch.setattr(timezone, "now", lambda: now[0])

    def resume():
        try:
            return admit(a, estimate=17)
        except ExecutionLeaseLost:
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as executor:
        with transaction.atomic():
            OwnerQuota.objects.select_for_update().get(pk=quota.pk)
            pending = executor.submit(resume)
            assert gate.wait(10)
            now[0] = end if expired else end - timedelta(microseconds=1)
        reservation = pending.result(timeout=10)
    if expired:
        assert reservation is None
        assert not LLMInvocation.objects.filter(run=a.run).exists()
        assert not QuotaWindow.objects.filter(quota=quota).exists()
        a.grant.refresh_from_db()
        assert (
            a.grant.reserved_tokens,
            a.grant.reserved_calls,
            a.grant.reserved_platform_cost,
        ) == (0, 0, 0)
        # A successor can immediately acquire the only slot without a recovery sweep.
        a.token = uuid.uuid4()
        expires = end + timedelta(minutes=1)
        WorkflowRun.objects.filter(pk=a.run.pk).update(
            execution_token=a.token, lease_expires_at=expires
        )
        OutboxMessage.objects.filter(run=a.run).update(
            execution_token=a.token, lease_expires_at=expires
        )
        reservation = admit(a, estimate=17)
    assert reservation is not None
    dispatch(a, reservation)
    settle(a, reservation, usage=DETAILS)
    a.grant.refresh_from_db()
    assert (a.grant.used_tokens, a.grant.reserved_calls) == (12, 0)


def stale_attempt(a):
    rate()
    attempt = admit(a, estimate=17)
    dispatch(a, attempt)
    past = timezone.now() - timedelta(seconds=2)
    WorkflowRun.objects.filter(pk=a.run.pk).update(lease_expires_at=past)
    OutboxMessage.objects.filter(run=a.run).update(lease_expires_at=past)
    assert recovery.reconcile_batch(apply=True, min_age_seconds=0)["marked_unknown"] == 1
    return attempt


@pytest.mark.parametrize("sequence", ["repeat", "enriched", "late", "late_after_total"])
def test_trial_cost_after_recovery(trial_account, staff, sequence):
    a = trial_account
    attempt = stale_attempt(a)
    if sequence != "late":
        assert post(staff, attempt, TOTAL) == 200
        assert post(staff, attempt, TOTAL) == 200
        assert post(staff, attempt, {"total_tokens": 13}) == 409
    if sequence == "repeat":
        return
    if sequence == "enriched":
        assert post(staff, attempt, DETAILS) == 200
        assert post(staff, attempt, DETAILS) == 200
    else:
        settle(a, attempt, usage=DETAILS)
        settle(a, attempt, usage=DETAILS)
        assert RunEvent.objects.filter(run=a.run, event_type="llm.finalized").count() == 1
        row = LLMInvocation.objects.get(pk=attempt.id)
        assert (row.status, row.usage_status) == (
            ("succeeded", "reported") if sequence == "late" else ("unknown", "reconciled")
        )
    a.grant.refresh_from_db()
    assert (a.grant.used_tokens, a.grant.used_calls, a.grant.reserved_tokens) == (12, 1, 0)
    assert a.grant.used_platform_cost == Decimal("1.70")
    assert a.grant.reserved_platform_cost == 0
    if sequence != "late":
        count = RunEvent.objects.filter(run=a.run).count()
        assert post(staff, attempt, TOTAL) == 200
        assert post(staff, attempt, {**TOTAL, "prompt_tokens": 7}) == 200
        assert post(staff, attempt, {**TOTAL, "prompt_tokens": 6}) == 409
        assert RunEvent.objects.filter(run=a.run).count() == count
        row = LLMInvocation.objects.get(pk=attempt.id)
        assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (7, 5, 12)


def test_late_trial_response_must_match_original_attempt_and_reviewed_counts(trial_account, staff):
    a = trial_account
    attempt = stale_attempt(a)
    assert post(staff, attempt, {**TOTAL, "prompt_tokens": 7}) == 200
    original = a.token
    a.token = uuid.uuid4()
    with pytest.raises(ExecutionLeaseLost):
        settle(a, attempt, usage=DETAILS)
    a.token = original
    for usage in ({**DETAILS, "total_tokens": 13}, {**DETAILS, "prompt_tokens": 6}):
        with pytest.raises(ValueError):
            settle(a, attempt, usage=usage)
    assert post(staff, attempt, {**TOTAL, "completion_tokens": 6}) == 409
    assert post(staff, attempt, {"not_sent": True}) == 409
    a.grant.refresh_from_db()
    assert (
        a.grant.used_calls,
        a.grant.used_tokens,
        a.grant.used_platform_cost,
        a.grant.reserved_platform_cost,
    ) == (1, 12, 0, Decimal("3.40"))
    assert post(staff, attempt, {**TOTAL, "completion_tokens": 5}) == 200
    a.grant.refresh_from_db()
    assert (a.grant.used_platform_cost, a.grant.reserved_platform_cost) == (Decimal("1.70"), 0)


@pytest.mark.parametrize(
    ("delta", "expected_status"),
    [(0, 200), (1, 409), (2, 400)],
    ids=["max", "sum_overflow", "field_overflow"],
)
def test_token_total_boundary(staff, trial_account, delta, expected_status):
    a = trial_account
    rate(input_price="0", output_price="0")
    OwnerQuota.objects.create(owner=a.owner, token_limit=200)
    first = admit(a)
    dispatch(a, first)
    settle(a, first, usage={"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1})
    second = admit(a, logical_call=2)
    dispatch(a, second)
    settle(a, second, status="unknown")
    WorkflowRun.objects.filter(pk=a.run.pk).update(execution_token=None)
    status = post(staff, second, {"total_tokens": 2**63 - 2 + delta})
    a.grant.refresh_from_db()
    window = QuotaWindow.objects.get(quota__owner=a.owner)
    assert window.used_tokens == a.grant.used_tokens == (1 if delta else 2**63 - 1)
    if delta:
        row = LLMInvocation.objects.get(pk=second.id)
        assert row.reservation_active and row.total_tokens is None
        assert post(staff, second, DETAILS) == 200
    assert status == expected_status


@pytest.mark.parametrize("shift", [0, 1], ids=["exact_boundary", "one_us_later"])
def test_restart_after_cancellation(billing, clock, shift):
    period = subscriptions.funded(billing)
    params = dict(owner_id=billing[0].pk, subscription_id=period.subscription_id)
    future = plans.renew_subscription(**params)
    plans.cancel_subscription(**params)
    assert Invoice.objects.get(period=future, kind="base").status == "void"
    clock[0] = period.ends_at + timedelta(microseconds=shift)
    if shift == 0:
        # Existing contract explicitly specifies a safe conflict for a void slot.
        subscriptions.assert_error("period_conflict", subscriptions.start, billing=billing)
        assert Invoice.objects.get(period=future, kind="base").status == "void"
        return
    restart = subscriptions.start(billing)
    assert restart.starts_at == clock[0]
    assert Invoice.objects.get(period=restart, kind="base").status == "open"


@pytest.mark.parametrize("usage", [None, TOTAL, DETAILS], ids=["unknown", "cost_only", "complete"])
def test_retention_plan_for_trial(trial_account, usage):
    """Preserve both active cost and active token reservations through the lock-time recheck."""
    a = trial_account
    rate()
    attempt = admit(a, estimate=17)
    dispatch(a, attempt)
    settle(a, attempt, usage=usage)
    row = LLMInvocation.objects.get(pk=attempt.id)
    assert row.reservation_active is (usage is None)
    assert row.trial_cost_reservation_active is (usage != DETAILS)
    a.grant.refresh_from_db()
    assert a.grant.reserved_platform_cost == (0 if usage == DETAILS else Decimal("3.40"))
    OutboxMessage.objects.filter(run=a.run).update(
        status="completed", execution_token=None, lease_expires_at=None
    )
    WorkflowRun.objects.filter(pk=a.run.pk).update(
        status="waiting_human", execution_token=None, lease_expires_at=None
    )
    idle = _idle_owned_runs(a.owner.pk).filter(pk=a.run.pk).exists()
    WorkflowRun.objects.filter(pk=a.run.pk).update(
        status="completed", updated_at=timezone.now() - timedelta(days=35)
    )
    preview = erase_run_content(retention_days=30, owner_id=a.owner.pk, apply=False)
    assert preview["mode"] == "dry_run" and preview["erased"] == []
    expected = usage == DETAILS
    assert (idle, str(a.run.pk) in preview["eligible"]) == (expected, expected)

    if not expected:
        operator = get_user_model().objects.create_user(username="test-operator", is_staff=True)
        with transaction.atomic():
            locked = WorkflowRun.objects.select_for_update().get(pk=a.run.pk)
            assert not erase_locked_run_content(
                locked, cutoff=timezone.now() - timedelta(days=30), operator=operator
            )
        settle(a, attempt, usage=DETAILS)
        assert erase_run_content(retention_days=30, apply=True, operator=operator)["erased"] == [
            str(a.run.pk)
        ]


@pytest.mark.parametrize("trailer", [None, {}, TOTAL], ids=["null", "empty", "total"])
def test_stream_preserves_final_counters(trial_account, trailer):
    """A synthetic gateway appends metadata after its final, complete usage chunk."""
    a = trial_account
    rate(input_price="1000", output_price="2000")

    def handler(request):
        assert request.url.host == "synthetic.invalid"
        chunks = [
            {
                "id": "test-call",
                "model": "test-model",
                "object": "chat.completion.chunk",
                "created": 1,
                "choices": [],
                "usage": counters,
            }
            for counters in (None, DETAILS, trailer)
        ]
        data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        return httpx.Response(
            200,
            text=data + "data: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    async def drain():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            async with AsyncOpenAI(
                api_key="synthetic",
                base_url="https://synthetic.invalid/v1",
                http_client=http,
            ) as client:
                stream = transport.metered_stream(
                    client,
                    {"model": "test-model", "messages": [], "stream": True},
                    InvocationContext(a.run.pk, "answer", 1, a.token),
                    runtime_id=None,
                    provider="openai",
                    max_output_tokens=10,
                )
                return [transport.normalized_usage(chunk) async for chunk in stream]

    reports = async_to_sync(drain)()
    assert len(reports) == 3 and reports[1] == DETAILS
    a.grant.refresh_from_db()
    row = LLMInvocation.objects.get(run=a.run)
    assert row.status == "succeeded" and a.grant.used_calls == 1
    received = row.prompt_tokens, row.completion_tokens, row.total_tokens
    assert (received, a.grant.reserved_tokens, a.grant.reserved_platform_cost) == ((7, 5, 12), 0, 0)
    assert a.grant.used_tokens == 12
    assert a.grant.used_platform_cost == Decimal("0.017")


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [
        (DETAILS, DETAILS, (7, 5, 12)),
        ({**TOTAL, "completion_tokens": 5}, {**TOTAL, "prompt_tokens": 7}, (7, 5, 12)),
        (DETAILS, {"total_tokens": 13}, (None, None, 13)),
        (DETAILS, {**TOTAL, "prompt_tokens": 6}, (6, None, 12)),
        ({**TOTAL, "prompt_tokens": 7}, {**TOTAL, "completion_tokens": 6}, (None, 6, 12)),
    ],
)
def test_stream_compatible_snapshots_are_merged_without_double_counting(
    previous, current, expected
):
    usage = transport._stream_usage(None, SimpleNamespace(usage=previous))
    merged = transport._stream_usage(usage, SimpleNamespace(usage=current))
    assert tuple(merged[key] for key in transport.TOKEN_FIELDS) == expected


def test_leap_year_and_consent_at_exact_close(billing, clock):
    """Two time zones identify a single UTC boundary. Charge once at the consent cap."""
    clock[0] = datetime(2028, 1, 31, 23, 59, 59, tzinfo=UTC)
    period = subscriptions.funded(billing, cap=4)
    owner_id = billing[0].pk
    cutoff = datetime.fromisoformat("2028-03-01T08:59:59+09:00")
    assert period.ends_at == cutoff
    renewal = plans.renew_subscription(owner_id=owner_id, subscription_id=period.subscription_id)
    assert renewal.starts_at == cutoff
    assert renewal.ends_at == datetime(2028, 3, 31, 23, 59, 59, tzinfo=UTC)
    period.used_tokens = 111
    period.used_calls = 3
    period.save(update_fields=["used_tokens", "used_calls"])
    clock[0] = cutoff - timedelta(microseconds=1)
    subscriptions.assert_error(
        "period_not_ended", plans.issue_overage, owner_id=owner_id, period_id=period.pk
    )
    clock[0] = cutoff
    invoice = plans.issue_overage(owner_id=owner_id, period_id=period.pk)
    # Tariff in the fixture is 0.1 minor units/token after 100 and 3 per call after 2.
    # ceil(11 * 0.1 + 1 * 3) = 5. Consent limits the invoice to 4.
    assert (invoice.raw_overage_minor, invoice.amount_minor) == (5, 4)
    again = plans.issue_overage(owner_id=owner_id, period_id=period.pk)
    assert again.pk == invoice.pk
