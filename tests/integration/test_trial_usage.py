"""Physical attempts retain their original trial and independent cost holds."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.utils import timezone

from src.billing.models import (
    BillingAccount,
    BillingPeriod,
    Invoice,
    PaymentReceipt,
    PlanVersion,
    Subscription,
)
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runtimes.models import LLMRuntime, ProviderConnection
from src.saas.models import Membership, SaasCommandAuthorization, SaasRunScope, Workspace
from src.trials.contracts import TrialPolicyHold
from src.trials.models import TrialGrant
from src.usage import services
from src.usage.contracts import InvocationContext
from src.usage.models import LLMInvocation, LLMRate, OwnerQuota, QuotaWindow
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)
USAGE = {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}


@pytest.fixture
def trial_account(settings, request):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.BILLING_ENABLED = False
    settings.BILLING_MODE = "test"
    settings.LLM_ALLOWED_BASE_URLS = ["http://127.0.0.1:11434/v1", "https://api.openai.com/v1"]
    now = timezone.now()
    owner = get_user_model().objects.create_user(username=f"trial-ledger-{uuid.uuid4()}")
    workspace = Workspace.objects.create(
        owner=owner, name="Local ledger", enrollment_mode="managed", enrolled_at=now
    )
    Membership.objects.create(workspace=workspace, user=owner, role="owner")
    grant = TrialGrant.objects.create(
        workspace=workspace,
        started_by=owner,
        starts_at=now - timedelta(minutes=1),
        ends_at=now - timedelta(minutes=1) + timedelta(days=14),
        **getattr(request, "param", {}),
    )
    workflow = Workflow.objects.create(
        name="Trial metering",
        owner=owner,
        nodes=[{"id": "start", "kind": "hitl_approval"}],
        edges=[],
    )
    token = uuid.uuid4()
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        status="running",
        workflow_snapshot={"limits": {"max_tokens": 500000}},
        execution_token=token,
        lease_expires_at=grant.ends_at + timedelta(hours=1),
    )
    SaasRunScope.objects.create(run=run, workspace=workspace, owner=owner)
    command = OutboxMessage.objects.create(
        run=run,
        topic="run_workflow",
        payload={"run_id": str(run.pk)},
        status="processing",
        execution_token=token,
        lease_expires_at=run.lease_expires_at,
    )
    SaasCommandAuthorization.objects.create(
        command=command, workspace=workspace, actor=owner, action="runs_execute"
    )
    return SimpleNamespace(owner=owner, workspace=workspace, grant=grant, run=run, token=token)


def local_runtime(account):
    runtime = LLMRuntime.objects.create(
        owner=account.owner,
        name="Local",
        profile="ollama",
        base_url="http://127.0.0.1:11434/v1",
        allowed_models=["test-model"],
    )
    account.run.runtime_snapshots = {str(runtime.pk): runtime.to_spec().model_dump(mode="json")}
    account.run.save(update_fields=["runtime_snapshots"])
    return runtime


def admit(account, *, runtime=None, estimate=20, logical_call=1):
    return async_to_sync(services.reserve)(
        InvocationContext(account.run.pk, "answer", logical_call, account.token),
        model_name="test-model",
        runtime_id=runtime.pk if runtime else None,
        provider="ollama" if runtime and runtime.profile == "ollama" else "openai",
        estimated_tokens=estimate,
        max_output_tokens=10,
        operation="chat",
    )


def dispatch(account, reservation):
    async_to_sync(services.mark_dispatched)(reservation.id, execution_token=account.token)


def settle(account, reservation, *, status="succeeded", usage=None):
    async_to_sync(services.finalize)(
        reservation.id, status=status, usage=usage, execution_token=account.token
    )


def rate(*, runtime=None, input_price="100000", output_price="200000", currency="USD"):
    return LLMRate.objects.create(
        runtime=runtime,
        model_name="test-model",
        version=f"v-{uuid.uuid4()}",
        currency=currency,
        input_per_million=Decimal(input_price),
        output_per_million=Decimal(output_price),
    )


def paid_period(account):
    """Independent local payment evidence; no service or actual money is used."""
    now = timezone.now()
    plan = PlanVersion.objects.create(
        code="ledger-paid",
        version=uuid.uuid4().hex,
        name="Paid contract",
        price_minor=100,
        currency="USD",
        included_tokens=1000000,
        included_requests=10000,
        overage_per_million_tokens_minor=0,
        overage_per_request_minor=0,
    )
    billing = BillingAccount.objects.create(owner=account.owner, mode="test")
    subscription = Subscription.objects.create(
        account=billing, plan=plan, status="active", anchor_day=now.day
    )
    period = BillingPeriod.objects.create(
        subscription=subscription,
        plan=plan,
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=40),
        paid_at=now,
    )
    invoice = Invoice.objects.create(
        period=period,
        kind="base",
        status="paid",
        amount_minor=100,
        currency="USD",
        settlement_kind="payment",
        paid_at=now,
    )
    PaymentReceipt.objects.create(
        invoice=invoice,
        provider="local-contract",
        merchant_account="local-contract",
        mode="test",
        external_payment_id=str(uuid.uuid4()),
        amount_minor=100,
        currency="USD",
        evidence_ref="local-fixture",
        recorded_by=account.owner,
    )
    return period


def test_local_trial_is_not_a_paid_period_and_billing_flag_does_not_disable_it(
    trial_account,
    settings,
):
    settings.BILLING_ENABLED = True
    runtime = local_runtime(trial_account)
    reservation = admit(trial_account, runtime=runtime)
    dispatch(trial_account, reservation)
    dispatch(trial_account, reservation)
    settle(trial_account, reservation, usage=USAGE)
    settle(trial_account, reservation, usage=USAGE)
    row = LLMInvocation.objects.get(pk=reservation.id)
    trial_account.grant.refresh_from_db()
    assert row.trial_grant_id == trial_account.grant.pk
    assert row.trial_funding == "local"
    assert row.billing_period_id is None and row.trial_settled_platform_cost == 0
    assert (trial_account.grant.used_calls, trial_account.grant.reserved_calls) == (1, 0)
    assert (trial_account.grant.used_tokens, trial_account.grant.reserved_tokens) == (10, 0)
    assert not BillingPeriod.objects.exists() and not Invoice.objects.exists()


def test_byok_counts_platform_usage_without_spending_platform_cost_budget(trial_account):
    runtime = LLMRuntime.objects.create(
        owner=trial_account.owner,
        name="Customer key",
        secret_ref="test_byok",
        allowed_models=["test-model"],
    )
    ProviderConnection.objects.create(
        owner=trial_account.owner, runtime=runtime, provider_id="openai", name="Customer"
    )
    reservation = admit(trial_account, runtime=runtime)
    dispatch(trial_account, reservation)
    settle(trial_account, reservation, usage=USAGE)
    row = LLMInvocation.objects.get(pk=reservation.id)
    trial_account.grant.refresh_from_db()
    assert row.trial_funding == "byok" and row.trial_settled_platform_cost == 0
    assert trial_account.grant.used_calls == 1 and trial_account.grant.used_tokens == 10
    assert trial_account.grant.used_platform_cost == 0


@pytest.mark.parametrize("currency", [None, "EUR"])
def test_platform_trial_rejects_unknown_or_non_usd_rate_with_durable_denial(
    trial_account,
    currency,
):
    if currency:
        rate(currency=currency)
    with pytest.raises(TrialPolicyHold) as error:
        admit(trial_account)
    assert error.value.code == "trial_rate_required"
    row = LLMInvocation.objects.get(run=trial_account.run)
    assert row.status == "quota_denied" and not row.reservation_active
    assert not row.trial_cost_reservation_active
    assert RunEvent.objects.filter(run=trial_account.run, event_type="llm.quota_denied").exists()
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.reserved_calls == trial_account.grant.reserved_tokens == 0


def test_platform_trial_enforces_conservative_cost_cap(trial_account):
    rate(input_price="1000000", output_price="1000000")
    with pytest.raises(TrialPolicyHold) as error:
        admit(trial_account)
    assert error.value.code == "trial_cost_limit"
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.reserved_platform_cost == 0


@pytest.mark.parametrize("trial_account", [{"call_limit": 1}], indirect=True)
def test_outstanding_trial_call_reservation_blocks_then_unsent_release_allows_retry(trial_account):
    runtime = local_runtime(trial_account)
    first = admit(trial_account, runtime=runtime)
    with pytest.raises(TrialPolicyHold) as error:
        admit(trial_account, runtime=runtime, logical_call=2)
    assert error.value.code == "trial_call_limit"
    trial_account.grant.refresh_from_db()
    assert (trial_account.grant.used_calls, trial_account.grant.reserved_calls) == (0, 1)
    settle(trial_account, first, status="cancelled")
    retry = admit(trial_account, runtime=runtime, logical_call=2)
    assert retry.attempt == 2
    trial_account.grant.refresh_from_db()
    assert (trial_account.grant.used_calls, trial_account.grant.reserved_calls) == (0, 1)


@pytest.mark.parametrize("trial_account", [{"token_limit": 30}], indirect=True)
def test_actual_trial_usage_is_not_clamped_to_token_reservation(trial_account):
    runtime = local_runtime(trial_account)
    reservation = admit(trial_account, runtime=runtime, estimate=5)
    dispatch(trial_account, reservation)
    settle(trial_account, reservation, usage={"total_tokens": 40})
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.used_tokens == 40
    assert trial_account.grant.reserved_tokens == 0
    with pytest.raises(TrialPolicyHold) as error:
        admit(trial_account, runtime=runtime, logical_call=2)
    assert error.value.code == "trial_token_limit"


def test_partial_cost_hold_settles_on_original_trial_after_expiry_and_upgrade(
    trial_account,
    monkeypatch,
):
    rate()
    reservation = admit(trial_account)
    dispatch(trial_account, reservation)
    settle(trial_account, reservation, usage={"total_tokens": 10})
    row = LLMInvocation.objects.get(pk=reservation.id)
    trial_account.grant.refresh_from_db()
    assert not row.reservation_active and row.trial_cost_reservation_active
    assert trial_account.grant.reserved_tokens == 0
    assert trial_account.grant.reserved_platform_cost == Decimal("4")
    period = paid_period(trial_account)
    monkeypatch.setattr(timezone, "now", lambda: trial_account.grant.ends_at + timedelta(seconds=1))
    settle(trial_account, reservation, usage=USAGE)
    settle(trial_account, reservation, usage=USAGE)
    row.refresh_from_db()
    trial_account.grant.refresh_from_db()
    period.refresh_from_db()
    assert row.trial_grant_id == trial_account.grant.pk and row.billing_period_id is None
    assert row.trial_settled_platform_cost == Decimal("1.6")
    assert not row.trial_cost_reservation_active
    assert trial_account.grant.used_platform_cost == Decimal("1.6")
    assert trial_account.grant.reserved_platform_cost == 0
    assert period.used_tokens == period.used_calls == period.reserved_tokens == 0
    next_attempt = admit(trial_account, logical_call=2)
    next_row = LLMInvocation.objects.get(pk=next_attempt.id)
    assert next_row.trial_grant_id is None and next_row.billing_period_id == period.pk


def test_expired_original_reservation_cannot_dispatch_on_new_paid_period(
    trial_account,
    monkeypatch,
):
    rate()
    reservation = admit(trial_account)
    paid_period(trial_account)
    monkeypatch.setattr(timezone, "now", lambda: trial_account.grant.ends_at + timedelta(seconds=1))
    with pytest.raises(TrialPolicyHold) as error:
        dispatch(trial_account, reservation)
    assert error.value.code == "trial_expired"
    settle(trial_account, reservation, status="failed")
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.used_calls == trial_account.grant.reserved_calls == 0
    assert trial_account.grant.reserved_tokens == trial_account.grant.reserved_platform_cost == 0


def test_upgrade_changes_future_admission_without_moving_existing_trial_attempt(trial_account):
    rate()
    original = admit(trial_account)
    period = paid_period(trial_account)
    upgraded = admit(trial_account, logical_call=2)
    dispatch(trial_account, original)
    settle(trial_account, original, usage=USAGE)
    dispatch(trial_account, upgraded)
    settle(trial_account, upgraded, usage=USAGE)
    first = LLMInvocation.objects.get(pk=original.id)
    second = LLMInvocation.objects.get(pk=upgraded.id)
    assert first.trial_grant_id == trial_account.grant.pk and first.billing_period_id is None
    assert second.trial_grant_id is None and second.billing_period_id == period.pk
    trial_account.grant.refresh_from_db()
    period.refresh_from_db()
    assert trial_account.grant.used_calls == period.used_calls == 1
    assert trial_account.grant.used_tokens == period.used_tokens == 10


def test_unknown_send_retains_holds_until_independent_not_sent_reconciliation(trial_account):
    rate()
    reservation = admit(trial_account)
    dispatch(trial_account, reservation)
    settle(trial_account, reservation, status="unknown")
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.used_calls == 1
    assert trial_account.grant.reserved_tokens == 20
    assert trial_account.grant.reserved_platform_cost == Decimal("4")
    WorkflowRun.objects.filter(pk=trial_account.run.pk).update(execution_token=None)
    async_to_sync(services.reconcile)(reservation.id, not_sent=True)
    async_to_sync(services.reconcile)(reservation.id, not_sent=True)
    trial_account.grant.refresh_from_db()
    row = LLMInvocation.objects.get(pk=reservation.id)
    assert not row.reservation_active and not row.trial_cost_reservation_active
    assert trial_account.grant.used_calls == trial_account.grant.reserved_calls == 0
    assert trial_account.grant.reserved_tokens == trial_account.grant.reserved_platform_cost == 0


def test_physical_fallback_attempt_has_its_own_trial_reservation(trial_account):
    runtime = local_runtime(trial_account)
    primary = admit(trial_account, runtime=runtime)
    dispatch(trial_account, primary)
    settle(trial_account, primary, status="failed")
    rate()
    fallback = admit(trial_account)
    dispatch(trial_account, fallback)
    settle(trial_account, fallback, usage=USAGE)
    assert fallback.attempt == 2
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.used_calls == 2
    assert trial_account.grant.reserved_tokens == 20  # uncertain primary remains held
    assert trial_account.grant.used_tokens == 10
    assert trial_account.grant.used_platform_cost == Decimal("1.6")


def test_total_only_reconciliation_can_later_settle_original_cost_hold(trial_account):
    rate()
    reservation = admit(trial_account)
    dispatch(trial_account, reservation)
    settle(trial_account, reservation, status="unknown")
    WorkflowRun.objects.filter(pk=trial_account.run.pk).update(execution_token=None)
    async_to_sync(services.reconcile)(reservation.id, total_tokens=10)
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.used_tokens == 10
    assert trial_account.grant.reserved_tokens == 0
    assert trial_account.grant.reserved_platform_cost == Decimal("4")
    async_to_sync(services.reconcile)(reservation.id, **USAGE)
    async_to_sync(services.reconcile)(reservation.id, **USAGE)
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.used_platform_cost == Decimal("1.6")
    assert trial_account.grant.reserved_platform_cost == 0
    assert trial_account.grant.used_tokens == 10
    with pytest.raises(ValueError, match="conflicts"):
        async_to_sync(services.reconcile)(reservation.id, **{**USAGE, "prompt_tokens": 3})


@pytest.mark.postgresql
def test_admission_rechecks_deadline_after_waiting_for_owner_quota_lock(
    trial_account,
    monkeypatch,
):
    if connection.vendor != "postgresql":
        pytest.skip("Requires independent PostgreSQL row locks")
    runtime = local_runtime(trial_account)
    quota = OwnerQuota.objects.create(owner=trial_account.owner, token_limit=1000)
    observed = Event()
    clock = [timezone.now()]
    original = __import__(
        "src.trials.services", fromlist=["assert_run_entitlement"]
    ).assert_run_entitlement

    def observe(run):
        result = original(run)
        observed.set()
        return result

    monkeypatch.setattr("src.trials.services.assert_run_entitlement", observe)
    monkeypatch.setattr(timezone, "now", lambda: clock[0])

    def worker():
        try:
            with pytest.raises(TrialPolicyHold) as error:
                admit(trial_account, runtime=runtime)
            return error.value.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            OwnerQuota.objects.select_for_update().get(pk=quota.pk)
            pending = pool.submit(worker)
            assert observed.wait(10), "Worker must reach quota admission"
            clock[0] = trial_account.grant.ends_at
        assert pending.result(timeout=10) == "trial_expired"
    row = LLMInvocation.objects.get(run=trial_account.run)
    assert row.status == "quota_denied" and row.dispatched_at is None
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.reserved_tokens == trial_account.grant.reserved_calls == 0


@pytest.mark.postgresql
@pytest.mark.parametrize("funding", ["local", "byok", "platform"])
@pytest.mark.parametrize("outcome", ["reserved", "total", "partial"])
def test_u06_recovery_keeps_original_trial_and_rate(trial_account, monkeypatch, funding, outcome):
    from src.usage.recovery import reconcile_batch

    runtime = None
    if funding == "local":
        runtime = local_runtime(trial_account)
    elif funding == "byok":
        runtime = LLMRuntime.objects.create(
            owner=trial_account.owner,
            name="Synthetic",
            secret_ref="test_byok",
            allowed_models=["test-model"],
        )
        ProviderConnection.objects.create(
            owner=trial_account.owner, runtime=runtime, provider_id="openai", name="Customer"
        )
    original = rate(runtime=runtime)
    reservation = admit(trial_account, runtime=runtime)
    grant = trial_account.grant

    def counts():
        grant.refresh_from_db()
        return (
            grant.reserved_calls,
            grant.used_calls,
            grant.reserved_tokens,
            grant.used_tokens,
            grant.reserved_platform_cost,
            grant.used_platform_cost,
        )

    held = Decimal(4) if funding == "platform" else Decimal(0)
    assert counts() == (1, 0, 20, 0, held, 0)
    if outcome != "reserved":
        dispatch(trial_account, reservation)
        assert counts() == (0, 1, 20, 0, held, 0)
    period = paid_period(trial_account)
    rate(runtime=runtime, input_price="200000", output_price="300000")
    after = trial_account.run.lease_expires_at + timedelta(seconds=1)
    monkeypatch.setattr(timezone, "now", lambda: after)
    assert (
        reconcile_batch(apply=True)["released" if outcome == "reserved" else "marked_unknown"] == 1
    )
    assert reconcile_batch(apply=True)["scanned"] == 0
    item = LLMInvocation.objects.get(pk=reservation.id)
    assert item.trial_grant_id == grant.pk and item.billing_period_id is None
    assert item.rate_id == original.pk and item.trial_funding == funding
    if outcome == "reserved":
        assert counts() == (0, 0, 0, 0, 0, 0)
        assert item.trial_settled_platform_cost == 0
    else:
        assert counts() == (0, 1, 20, 0, held, 0)
        usage = {"total_tokens": 10} if outcome == "total" else {"prompt_tokens": 4}
        settle(trial_account, reservation, usage=usage)
        assert reconcile_batch(apply=True)["scanned"] == 0
        assert counts() == (
            (0, 1, 0, 10, held, 0) if outcome == "total" else (0, 1, 20, 0, held, 0)
        )
        for _ in range(2):
            settle(trial_account, reservation, usage=USAGE)
        item.refresh_from_db()
        assert item.cost == Decimal("1.6")
        assert counts() == (0, 1, 0, 10, 0, Decimal("1.6") if funding == "platform" else 0)
    assert not item.reservation_active and not item.trial_cost_reservation_active
    period.refresh_from_db()
    assert (
        period.reserved_calls,
        period.used_calls,
        period.reserved_tokens,
        period.used_tokens,
    ) == (0, 0, 0, 0)


def _admit_across_lock(account, locked_row, monkeypatch, before, after):
    """Advance time only once PostgreSQL confirms admission is waiting on our lock."""
    clock = before
    ready = Event()
    worker_pid = None

    def worker():
        nonlocal worker_pid
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                worker_pid = cursor.fetchone()[0]
            ready.set()
            return admit(account)
        finally:
            connections.close_all()

    monkeypatch.setattr(timezone, "now", lambda: clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            type(locked_row).objects.select_for_update().get(pk=locked_row.pk)
            pending = pool.submit(worker)
            assert ready.wait(15)
            with connection.cursor() as cursor:
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    cursor.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker_pid]
                    )
                    if cursor.fetchone()[0]:
                        break
                    sleep(0.01)
                else:
                    pytest.fail("Worker did not block on the held admission row")
            clock = after
        return pending.result(timeout=15)


@pytest.mark.postgresql
@pytest.mark.parametrize(
    "lock, start, end",
    [
        ("quota", -1, 1),
        ("quota", 0, 1),
        ("window", -1, 0),
        ("window", -1, 121),
    ],
)
def test_rate_and_window_are_frozen_together_after_admission_locks(
    trial_account, monkeypatch, lock, start, end
):
    if connection.vendor != "postgresql":
        pytest.skip("Requires independent PostgreSQL row locks")
    rate(input_price="10000", output_price="20000")
    quota = OwnerQuota.objects.create(owner=trial_account.owner, token_limit=20, period_seconds=60)
    boundary = quota.created_at + timedelta(seconds=quota.period_seconds)
    previous = QuotaWindow.objects.create(
        quota=quota, starts_at=quota.created_at, ends_at=boundary, used_tokens=20
    )
    current = LLMRate.objects.create(
        model_name="test-model",
        version="effective-on-rollover",
        currency="USD",
        input_per_million=Decimal(100000),
        output_per_million=Decimal(200000),
        effective_from=boundary,
    )
    reservation = _admit_across_lock(
        trial_account,
        quota if lock == "quota" else previous,
        monkeypatch,
        boundary + timedelta(seconds=start),
        boundary + timedelta(seconds=end),
    )
    row = LLMInvocation.objects.select_related("quota_window").get(pk=reservation.id)
    assert row.started_at == boundary + timedelta(seconds=end)
    assert row.quota_window.starts_at <= row.started_at < row.quota_window.ends_at
    assert row.quota_window.reserved_tokens == 20
    previous.refresh_from_db()
    assert (previous.used_tokens, previous.reserved_tokens) == (20, 0)
    assert row.rate_id == current.pk and row.input_per_million == current.input_per_million
    assert row.trial_reserved_platform_cost == Decimal("4")
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.reserved_platform_cost == Decimal("4")


@pytest.mark.postgresql
@pytest.mark.parametrize("trial_account", [{"platform_cost_limit_minor": 300}], indirect=True)
def test_rate_rollover_enforces_trial_cost_cap_before_reserving(trial_account, monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("Requires independent PostgreSQL row locks")
    rate(input_price="10000", output_price="20000")
    quota = OwnerQuota.objects.create(owner=trial_account.owner, token_limit=1000)
    boundary = quota.created_at + timedelta(seconds=60)
    current = LLMRate.objects.create(
        model_name="test-model",
        version="effective-on-rollover",
        currency="USD",
        input_per_million=Decimal(100000),
        output_per_million=Decimal(200000),
        effective_from=boundary,
    )
    with pytest.raises(TrialPolicyHold, match="trial_cost_limit"):
        _admit_across_lock(
            trial_account, quota, monkeypatch, boundary - timedelta(seconds=1), boundary
        )
    row = LLMInvocation.objects.get(run=trial_account.run)
    assert row.status == "quota_denied" and row.error_code == "trial_cost_limit"
    assert row.rate_id == current.pk
    assert not row.reservation_active and not row.trial_cost_reservation_active
    trial_account.grant.refresh_from_db()
    assert trial_account.grant.reserved_platform_cost == 0
    assert row.quota_window.reserved_tokens == trial_account.grant.reserved_tokens == 0


def test_usage_evidence_cannot_reopen_a_released_trial_hold(trial_account):
    rate()
    reservation = admit(trial_account)
    settle(trial_account, reservation, status="failed")
    WorkflowRun.objects.filter(pk=trial_account.run.pk).update(execution_token=None)
    for usage in (USAGE, {"total_tokens": 10}):
        with pytest.raises(ValueError, match="undispatched"):
            async_to_sync(services.reconcile)(reservation.id, **usage)
    row = LLMInvocation.objects.get(pk=reservation.id)
    assert row.status == "failed" and row.usage_status == "unknown"
    assert row.total_tokens is None and row.cost is None
    assert not row.trial_cost_reservation_active
    assert row.trial_settled_platform_cost == 0
    grant = trial_account.grant
    grant.refresh_from_db()
    assert grant.reserved_tokens == grant.used_tokens == 0
    assert grant.reserved_calls == grant.used_calls == 0
    assert grant.reserved_platform_cost == grant.used_platform_cost == 0
