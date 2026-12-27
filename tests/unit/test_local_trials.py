"""Local trial proof without any email, payment, or LLM provider I/O."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from src.accounts.models import Identity
from src.runs.executor import WorkflowExecutor
from src.runs.management.commands.runworker import executor_handler
from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.outbox import OutboxWorker, _claim, _finish
from src.runs.services import create_run_sync, enqueue_resume
from src.saas.models import Membership
from src.saas.services import create_workspace
from src.trials.contracts import TrialPolicyHold
from src.trials.models import TrialGrant
from src.trials.services import (
    assert_owner_entitlement,
    assert_provider_probe_allowed,
    require_member_capacity,
    require_workflow_capacity,
    resume_access_sync,
    start_trial,
    trial_status,
)
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def local_trial_settings(settings):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.BILLING_ENABLED = False


@pytest.fixture
def trial_case():
    user = get_user_model().objects.create_user(username="trial-owner", password="Password-123")
    workspace = create_workspace(user, "Trial workspace")
    Identity.objects.create(
        user=user, normalized_email="trial@example.test", verified_at=timezone.now()
    )
    trial = start_trial(workspace, user)
    workflow = Workflow.objects.create(
        owner=user,
        name="Local",
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "enabled", "op": "exists"}},
            }
        ],
        edges=[],
    )
    return SimpleNamespace(user=user, workspace=workspace, trial=trial, workflow=workflow)


def test_trial_explicit_once_and_exact_utc_duration(trial_case):
    case = trial_case
    assert case.trial.ends_at - case.trial.starts_at == timedelta(hours=14 * 24)
    later = case.trial.ends_at + timedelta(days=10)
    with patch("src.trials.services.timezone.now", return_value=later):
        assert start_trial(case.workspace, case.user).pk == case.trial.pk
    assert TrialGrant.objects.count() == 1
    assert not case.workspace.owner.billing_accounts.exists()


def test_trial_requires_verified_identity():
    user = get_user_model().objects.create_user(username="unverified")
    workspace = create_workspace(user, "Unverified")
    with pytest.raises(PermissionDenied):
        start_trial(workspace, user)
    assert not TrialGrant.objects.exists()


@pytest.mark.parametrize(
    "field,value", [("ends_at", timezone.now()), ("run_limit", 999), ("policy_version", "new")]
)
def test_trial_dates_and_policy_cannot_be_rewritten(trial_case, field, value):
    trial = trial_case.trial
    setattr(trial, field, value)
    with pytest.raises(ValidationError):
        trial.save()
    with pytest.raises(ValidationError):
        TrialGrant.objects.filter(pk=trial.pk).update(**{field: value})
    with pytest.raises(ValidationError):
        TrialGrant.objects.filter(pk=trial.pk).delete()


def test_end_boundary_is_exclusive_and_billing_disabled_is_no_bypass(trial_case):
    case = trial_case
    with (
        transaction.atomic(),
        patch("src.trials.services.timezone.now", return_value=case.trial.ends_at),
    ):
        with pytest.raises(TrialPolicyHold, match="trial_expired"):
            assert_owner_entitlement(case.user.pk)
    with patch(
        "src.trials.services.timezone.now",
        return_value=case.trial.ends_at - timedelta(microseconds=1),
    ):
        assert trial_status(case.workspace, case.user)["can_execute"] is True


def test_managed_execution_fails_closed_when_local_flag_disabled(trial_case, settings):
    settings.LOCAL_SAAS_ENABLED = False
    with transaction.atomic(), pytest.raises(TrialPolicyHold, match="managed_execution_disabled"):
        assert_owner_entitlement(trial_case.user.pk)


def test_legacy_owner_needs_no_trial():
    user = get_user_model().objects.create_user(username="legacy")
    workflow = Workflow.objects.create(
        owner=user,
        name="Legacy",
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "enabled", "op": "exists"}},
            }
        ],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, user)
    assert run.status == "pending"
    assert not TrialGrant.objects.exists()
    assert async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1) == 1
    run.refresh_from_db()
    assert run.status == "completed"


def test_idempotent_start_consumes_one_run(trial_case):
    case = trial_case
    first = create_run_sync(case.workflow.pk, {}, case.user, idempotency_key="first")
    second = create_run_sync(case.workflow.pk, {}, case.user, idempotency_key="first")
    case.trial.refresh_from_db()
    assert first.pk == second.pk
    assert case.trial.accepted_runs == 1
    assert first.saas_scope.workspace_id == case.workspace.pk
    assert first.commands.get().saas_authorization.actor_id == case.user.pk


def test_accepted_run_limit_rejects_before_creating_duplicate_state(trial_case):
    case = trial_case
    TrialGrant.objects.filter(pk=case.trial.pk).update(accepted_runs=case.trial.run_limit)
    with pytest.raises(TrialPolicyHold, match="trial_run_limit"):
        create_run_sync(case.workflow.pk, {}, case.user)
    assert not WorkflowRun.objects.exists()
    assert not OutboxMessage.objects.exists()


def test_expired_queued_run_is_held_without_burning_worker_attempt(trial_case):
    case = trial_case
    run = create_run_sync(case.workflow.pk, {"enabled": True}, case.user)
    with patch("src.trials.services.timezone.now", return_value=case.trial.ends_at):
        assert _claim(1) == []
    run.refresh_from_db()
    command = run.commands.get()
    assert run.status == "waiting_access"
    assert run.checkpoint == {}
    assert command.attempts == 0
    assert command.status == "completed"
    assert run.event_records.last().payload["reason"] == "trial_expired"


def test_same_run_can_resume_after_access_restored(trial_case):
    case = trial_case
    run = create_run_sync(case.workflow.pk, {"enabled": True}, case.user)
    with patch("src.trials.services.timezone.now", return_value=case.trial.ends_at):
        assert _claim(1) == []
    # Restore a temporary suspension / clock fixture; never extend trial dates.
    restored = resume_access_sync(run.pk, case.user, idempotency_key="access-1")
    duplicate = resume_access_sync(run.pk, case.user, idempotency_key="access-1")
    assert duplicate.pk == restored.pk == run.pk
    assert async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1) == 1
    run.refresh_from_db()
    case.trial.refresh_from_db()
    assert run.status == "completed"
    assert case.trial.accepted_runs == 1
    assert WorkflowRun.objects.count() == 1


def test_expired_worker_entitlement_is_hold_not_failed(trial_case):
    case = trial_case
    run = create_run_sync(case.workflow.pk, {}, case.user)
    command = _claim(1)[0]
    lease_end = case.trial.ends_at + timedelta(minutes=10)
    WorkflowRun.objects.filter(pk=run.pk).update(lease_expires_at=lease_end)
    OutboxMessage.objects.filter(pk=command.pk).update(lease_expires_at=lease_end)
    with patch("src.trials.services.timezone.now", return_value=case.trial.ends_at):
        async_to_sync(WorkflowExecutor(run.pk, execution_token=command.execution_token).execute)()
    assert _finish(command.pk, command.execution_token, None)
    run.refresh_from_db()
    command.refresh_from_db()
    assert run.status == "waiting_access"
    assert run.checkpoint["completed"] == []
    assert command.attempts == 0
    event = run.event_records.last()
    assert event.payload["held_command_id"] == str(command.pk)
    assert event.payload["reason"] == "trial_expired"
    resumed = resume_access_sync(run.pk, case.user)
    assert resumed.pk == run.pk
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    assert run.status == "completed"


def test_workspace_revocation_after_enqueue_holds_without_execution(trial_case):
    case = trial_case
    admin = get_user_model().objects.create_user(username="admin")
    membership = Membership.objects.create(workspace=case.workspace, user=admin, role="admin")
    run = create_run_sync(case.workflow.pk, {}, admin)
    membership.active = False
    membership.save()
    assert _claim(1) == []
    run.refresh_from_db()
    assert run.status == "waiting_access"
    with pytest.raises(PermissionDenied):
        resume_access_sync(run.pk, admin)


def test_concurrency_is_deferred_and_waiting_human_frees_capacity(trial_case):
    case = trial_case
    first = create_run_sync(case.workflow.pk, {}, case.user)
    second = create_run_sync(case.workflow.pk, {"next": True}, case.user)
    command = _claim(1)[0]
    assert command.run_id == first.pk
    assert _claim(1) == []
    assert second.commands.get().attempts == 0
    assert _finish(command.pk, command.execution_token, None)
    assert _claim(1)[0].run_id == second.pk


def test_grandfathered_run_not_retroactively_trial_gated():
    user = get_user_model().objects.create_user(username="oldowner")
    workflow = Workflow.objects.create(
        owner=user,
        name="Old",
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "enabled", "op": "exists"}},
            }
        ],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, user)
    create_workspace(user, "Opt-in later")
    assert async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1) == 1
    run.refresh_from_db()
    assert run.status == "completed"
    assert not TrialGrant.objects.exists()


def test_standalone_provider_probe_has_no_unmetered_trial_bypass(trial_case):
    with pytest.raises(TrialPolicyHold, match="managed_probe_requires_metering"):
        assert_provider_probe_allowed(trial_case.user.pk)


def test_workflow_and_member_limits(trial_case):
    case = trial_case
    with transaction.atomic(), pytest.raises(TrialPolicyHold, match="trial_workflow_limit"):
        require_workflow_capacity(case.user.pk)
    for index in range(2):
        member = get_user_model().objects.create_user(username=f"member{index}")
        Membership.objects.create(workspace=case.workspace, user=member, role="operator")
    with transaction.atomic(), pytest.raises(TrialPolicyHold, match="trial_member_limit"):
        require_member_capacity(case.workspace)


def test_hitl_expiry_preserves_approval_and_resume_same_run(trial_case):
    case = trial_case
    case.workflow.nodes = [
        {"id": "approve", "kind": "hitl_approval", "config": {}},
        {
            "id": "after",
            "kind": "condition",
            "config": {"condition": {"path": "enabled", "op": "exists"}},
        },
    ]
    case.workflow.edges = [{"source": "approve", "target": "after"}]
    case.workflow.save()
    run = create_run_sync(case.workflow.pk, {"enabled": True}, case.user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    assert run.status == "waiting_human"
    checkpoint = run.checkpoint
    async_to_sync(enqueue_resume)(
        run.pk, {"node_id": "approve", "input": {"approved": True}}, case.user
    )
    with patch("src.trials.services.timezone.now", return_value=case.trial.ends_at):
        assert _claim(1) == []
    run.refresh_from_db()
    assert run.status == "waiting_access"
    assert run.checkpoint == checkpoint
    assert run.checkpoint["waiting"] == ["approve"]
    resume_access_sync(run.pk, case.user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.checkpoint["human_inputs"]["approve"] == {"approved": True}
    assert WorkflowRun.objects.count() == 1
    case.trial.refresh_from_db()
    assert case.trial.accepted_runs == 1


@pytest.mark.postgresql
def test_concurrent_run_admission_serializes_trial_limit(trial_case):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import close_old_connections, connection

    if connection.vendor != "postgresql":
        pytest.skip("Row-lock admission proof requires PostgreSQL")
    case = trial_case
    TrialGrant.objects.filter(pk=case.trial.pk).update(accepted_runs=case.trial.run_limit - 1)

    def attempt(index):
        close_old_connections()
        try:
            user = get_user_model().objects.get(pk=case.user.pk)
            try:
                return str(create_run_sync(case.workflow.pk, {"index": index}, user).pk)
            except TrialPolicyHold as error:
                return error.code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, range(2)))
    assert outcomes.count("trial_run_limit") == 1
    assert WorkflowRun.objects.count() == 1
    case.trial.refresh_from_db()
    assert case.trial.accepted_runs == case.trial.run_limit


def test_trial_controls_are_csrf_protected_and_tenant_scoped(trial_case):
    from rest_framework.test import APIClient

    case = trial_case
    client = APIClient(enforce_csrf_checks=True)
    assert client.get("/console/api/trial/").status_code == 401
    client.force_login(case.user)
    assert client.get("/console/api/trial/").json()["state"] == "active"
    assert client.post("/console/api/trial/start/", {}, format="json").status_code == 403
    other = get_user_model().objects.create_user(username="outsider")
    outside = create_workspace(other, "Outside")
    assert client.get("/console/api/trial/", HTTP_X_WORKSPACE_ID=str(outside.pk)).status_code == 403


def test_trial_local_api_never_creates_billing_records(trial_case):
    from rest_framework.test import APIClient

    from src.billing.models import BillingPeriod, Invoice, PaymentReceipt

    case = trial_case
    client = APIClient()
    client.force_authenticate(case.user)
    response = client.post("/console/api/trial/start/", {}, format="json")
    assert response.status_code == 200
    assert response.json()["local_verification"] is True
    assert not BillingPeriod.objects.exists()
    assert not Invoice.objects.exists()
    assert not PaymentReceipt.objects.exists()


def test_closed_grandfathered_run_has_no_new_execution_right():
    from src.saas.services import close_workspace
    from src.trials.services import assert_run_entitlement

    user = get_user_model().objects.create_user(username="closing-old-owner")
    workflow = Workflow.objects.create(
        owner=user,
        name="Old",
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "enabled", "op": "exists"}},
            }
        ],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, user)
    workspace = create_workspace(user, "Close old")
    close_workspace(user, workspace)
    with transaction.atomic(), pytest.raises(TrialPolicyHold, match="workspace_execution_revoked"):
        assert_run_entitlement(run)


@pytest.mark.parametrize("trial_started", [False, True])
def test_historical_hitl_resume_after_enrollment_keeps_legacy_entitlement(trial_started):
    user = get_user_model().objects.create_user(username="historical-review-owner")
    workflow = Workflow.objects.create(
        owner=user,
        name="Historical review",
        nodes=[{"id": "approve", "kind": "hitl_approval"}],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    assert run.status == "waiting_human"
    original_checkpoint = run.checkpoint
    workspace = create_workspace(user, "Enrolled after review started")
    assert run.saas_grandfather.workspace_id == workspace.pk
    if trial_started:
        Identity.objects.create(
            user=user, normalized_email="historical@example.test", verified_at=timezone.now()
        )
        grant = start_trial(workspace, user)
        expired_at = grant.ends_at
    else:
        # Outbox available_at keeps its original default callable. Advance the
        # controlled clock beyond inserts instead of freezing just before them.
        expired_at = timezone.now() + timedelta(seconds=1)
    with patch("src.trials.services.timezone.now", return_value=expired_at):
        resumed = async_to_sync(enqueue_resume)(
            run.pk, {"node_id": "approve", "input": {"approved": True}}, user
        )
        assert resumed.pk == run.pk
        run.refresh_from_db()
        assert run.checkpoint == original_checkpoint
        assert async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1) == 1
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.checkpoint["human_inputs"]["approve"] == {"approved": True}
    assert WorkflowRun.objects.count() == 1


def test_new_managed_hitl_resume_still_requires_unexpired_entitlement(trial_case):
    case = trial_case
    case.workflow.nodes = [{"id": "approve", "kind": "hitl_approval"}]
    case.workflow.save()
    run = create_run_sync(case.workflow.pk, {}, case.user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    original_checkpoint = run.checkpoint
    with patch("src.trials.services.timezone.now", return_value=case.trial.ends_at):
        with pytest.raises(TrialPolicyHold, match="trial_expired"):
            async_to_sync(enqueue_resume)(run.pk, {"input": {"approved": True}}, case.user)
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert run.checkpoint == original_checkpoint
    assert run.commands.count() == 1


def test_historical_hitl_resume_is_denied_after_workspace_closure():
    from src.saas.services import close_workspace

    user = get_user_model().objects.create_user(username="closed-historical-review")
    workflow = Workflow.objects.create(
        owner=user,
        name="Historical closed review",
        nodes=[{"id": "approve", "kind": "hitl_approval"}],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    workspace = create_workspace(user, "Closed after opt-in")
    close_workspace(user, workspace)
    with pytest.raises(PermissionDenied):
        async_to_sync(enqueue_resume)(run.pk, {"input": {"approved": True}}, user)
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert run.commands.count() == 1


def test_parallel_hitl_recovery_replays_exact_held_decision_once(trial_case, monkeypatch):
    from src.agents.tool_registry import ToolRegistry, current_tool_idempotency_key

    for attribute in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attribute, dict(getattr(ToolRegistry, attribute)))
    effect_calls = []

    @ToolRegistry.register(description="Synthetic local recovery test effect")
    async def local_parallel_recovery_effect() -> dict:
        key = current_tool_idempotency_key()
        effect_calls.append(key)
        return {"saved": True, "operation_key": key}

    tool_id = ToolRegistry._definitions[local_parallel_recovery_effect.__name__].id
    case = trial_case
    case.workflow.nodes = [
        {"id": "one", "kind": "hitl_approval"},
        {"id": "two", "kind": "hitl_approval"},
        {"id": "save", "kind": "tool_exec", "tool_id": str(tool_id)},
    ]
    case.workflow.edges = [
        {"source": "one", "target": "save"},
        {"source": "two", "target": "save"},
    ]
    case.workflow.save()
    run = create_run_sync(case.workflow.pk, {}, case.user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    decisions = {
        "one": {"approved": True, "reference": "first-decision"},
        "two": {"approved": True, "reference": "second-decision"},
    }
    for node, decision in decisions.items():
        async_to_sync(enqueue_resume)(run.pk, {"node_id": node, "input": decision}, case.user)
    held_command = run.commands.filter(topic="resume_workflow").order_by("created_at").first()
    with patch("src.trials.services.timezone.now", return_value=case.trial.ends_at):
        assert _claim(1) == []
    run.refresh_from_db()
    assert run.status == "waiting_access"
    assert run.event_records.last().payload["held_command_id"] == str(held_command.pk)
    assert effect_calls == []
    resume_access_sync(run.pk, case.user)
    recovery_command = run.commands.order_by("-created_at").first()
    assert recovery_command.payload["human_input"]["node_id"] == "one"
    for _ in range(4):
        async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    case.trial.refresh_from_db()
    assert run.status == "completed"
    assert run.checkpoint["human_inputs"] == decisions
    assert effect_calls == [f"{run.pk}:save:tool"]
    assert WorkflowRun.objects.count() == 1
    assert case.trial.accepted_runs == 1


def test_suspended_historical_hitl_can_resume_without_starting_trial():
    from src.saas.services import update_workspace

    user = get_user_model().objects.create_user(username="suspended-historical-review")
    workflow = Workflow.objects.create(
        owner=user,
        name="Historical suspended review",
        nodes=[{"id": "approve", "kind": "hitl_approval"}],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, user)
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    async_to_sync(enqueue_resume)(run.pk, {"input": {"approved": True}}, user)
    workspace = create_workspace(user, "Temporarily suspended")
    update_workspace(user, workspace, active=False)
    assert _claim(1) == []
    run.refresh_from_db()
    assert run.status == "waiting_access"
    update_workspace(user, workspace, active=True)
    resumed = resume_access_sync(run.pk, user)
    assert resumed.pk == run.pk
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1)
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.checkpoint["human_inputs"]["approve"] == {"approved": True}
    assert not TrialGrant.objects.exists()
    assert WorkflowRun.objects.count() == 1


@pytest.mark.parametrize("old_marker", [False, True])
def test_access_resume_does_not_guess_missing_held_command(trial_case, old_marker):
    case = trial_case
    run = create_run_sync(case.workflow.pk, {}, case.user)
    WorkflowRun.objects.filter(pk=run.pk).update(status="waiting_access")
    if old_marker:
        run.event_records.create(
            sequence=2,
            event_type="status_changed",
            payload={"status": "waiting_access", "held_command_id": str(run.commands.get().pk)},
        )
        run.event_records.create(
            sequence=3,
            event_type="status_changed",
            payload={"status": "waiting_access", "reason": "missing_current_marker"},
        )
    with pytest.raises(TrialPolicyHold, match="run_hold_command_required"):
        resume_access_sync(run.pk, case.user)
    assert run.commands.count() == 1


def test_trial_last_run_remains_executable_when_new_runs_are_blocked(trial_case):
    case = trial_case
    limit = case.trial.run_limit
    TrialGrant.objects.filter(pk=case.trial.pk).update(accepted_runs=limit - 1)
    before = trial_status(case.workspace, case.user)
    assert before["usage"]["runs"] == limit - 1
    run = create_run_sync(case.workflow.pk, {"enabled": True}, case.user, idempotency_key="last")
    status = trial_status(case.workspace, case.user)
    assert status["usage"]["runs"] == status["limits"]["runs"] == limit
    assert status["state"] == "active" and status["can_execute"]
    with pytest.raises(TrialPolicyHold, match="trial_run_limit"):
        create_run_sync(case.workflow.pk, {}, case.user, idempotency_key="extra")
    assert async_to_sync(OutboxWorker.process_next_batch)(executor_handler, 1) == 1
    run.refresh_from_db()
    assert run.status == "completed"
    assert WorkflowRun.objects.count() == 1
