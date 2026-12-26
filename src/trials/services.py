"""Local entitlement decisions. Callers serialize admission on the workspace.

No provider I/O, emails, checkout sessions or fabricated payments live here.
Legacy owners opt in explicitly through the separate SaaS enrollment service.
"""

import hashlib
import uuid
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal
from typing import TypeGuard

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from src.saas.models import Workspace

from .contracts import AccessGrant, TrialPolicyHold
from .models import TrialGrant


def _managed(workspace: Workspace | None) -> TypeGuard[Workspace]:
    return workspace is not None and workspace.enrollment_mode == "managed"


def _lock_trial(workspace):
    return TrialGrant.objects.select_for_update().filter(workspace=workspace).first()


def _trial_denial(trial):
    # Read after serialization: a row-lock wait may cross the end timestamp.
    now = timezone.now()
    if trial is None:
        return "trial_not_started"
    if now < trial.starts_at or now >= trial.ends_at:
        return "trial_expired"
    if trial.used_calls >= trial.call_limit:
        return "trial_call_limit"
    if trial.used_tokens >= trial.token_limit:
        return "trial_token_limit"
    if trial.used_platform_cost >= Decimal(trial.platform_cost_limit_minor) / 100:
        return "trial_platform_cost_limit"
    return None


def _paid_period(owner_id):
    """Require existing payment evidence, independently of BILLING_ENABLED.

    Test-mode evidence is useful for local contract checks; it is not a payment
    by a real service. This function never creates or marks an invoice paid.
    """
    from src.billing.entitlements import has_outstanding_debt
    from src.billing.models import BillingAccount, BillingPeriod, Subscription

    account = (
        BillingAccount.objects.select_for_update()
        .filter(owner_id=owner_id, mode=getattr(settings, "BILLING_MODE", "test"))
        .first()
    )
    if account is None or account.blocked:
        return None
    now = timezone.now()
    if has_outstanding_debt(account, now):
        return None
    subscription = Subscription.objects.filter(account=account, status="active").first()
    if subscription is None:
        return None
    period = (
        BillingPeriod.objects.select_for_update(of=("self",))
        .select_related("plan")
        .filter(
            subscription=subscription,
            starts_at__lte=now,
            ends_at__gt=now,
            paid_at__isnull=False,
            closed_at__isnull=True,
            invoices__kind="base",
            invoices__status="paid",
            invoices__settlement_kind="payment",
            invoices__amount_minor__gt=0,
            invoices__currency=F("plan__currency"),
            invoices__payments__amount_minor=F("invoices__amount_minor"),
            invoices__payments__currency=F("invoices__currency"),
            invoices__payments__mode=account.mode,
        )
        .order_by("-starts_at", "pk")
        .first()
    )
    now = timezone.now()
    if (
        period is None
        or not period.starts_at <= now < period.ends_at
        or has_outstanding_debt(account, now)
    ):
        return None
    return period


def assert_owner_entitlement(owner_id):
    from src.saas.access import require_local_saas, workspace_for_owner

    workspace = workspace_for_owner(owner_id, for_update=True)
    if not _managed(workspace):
        return AccessGrant()
    try:
        require_local_saas()
    except PermissionDenied:
        raise TrialPolicyHold("managed_execution_disabled") from None
    if not workspace.active or workspace.closed_at is not None:
        raise TrialPolicyHold("workspace_inactive")
    trial = _lock_trial(workspace)
    period = _paid_period(owner_id)
    if period is not None:
        return AccessGrant(workspace, None, period)
    denial = _trial_denial(trial)
    if denial is None:
        return AccessGrant(workspace, trial, None)
    raise TrialPolicyHold(denial)


def assert_run_entitlement(run):
    from src.saas.access import assert_run_execution_actor, workspace_for_run

    try:
        workspace = workspace_for_run(run, for_update=True)
        assert_run_execution_actor(run)
        if workspace is None:
            return AccessGrant()
    except PermissionDenied as error:
        raise TrialPolicyHold(getattr(error, "code", "workspace_execution_revoked")) from None
    return assert_owner_entitlement(workspace.owner_id)


def assert_original_trial_dispatch(run, trial):
    """Do not transfer an admitted reservation to a later paid entitlement."""
    from src.saas.access import assert_run_execution_actor, require_local_saas, workspace_for_run

    try:
        require_local_saas()
        workspace = workspace_for_run(run, for_update=True)
        assert_run_execution_actor(run)
    except PermissionDenied as error:
        raise TrialPolicyHold(getattr(error, "code", "workspace_execution_revoked")) from None
    if (
        not _managed(workspace)
        or not workspace.active
        or workspace.closed_at is not None
        or trial.workspace_id != workspace.pk
    ):
        raise TrialPolicyHold("workspace_execution_revoked")
    # Existing reservations have already consumed capacity. Only deadline and
    # authority are checked here; another reservation must not invalidate them.
    now = timezone.now()
    if not trial.starts_at <= now < trial.ends_at:
        raise TrialPolicyHold("trial_expired")


def assert_provider_probe_allowed(owner_id):
    from src.saas.access import workspace_for_owner

    if _managed(workspace_for_owner(owner_id)):
        # Standalone probes do not have a run/physical-attempt ledger yet.
        raise TrialPolicyHold("managed_probe_requires_metering")


def require_member_capacity(workspace):
    from src.saas.models import Membership

    trial = _lock_trial(workspace)
    limit = trial.member_limit if trial else int(getattr(settings, "TRIAL_MEMBER_LIMIT", 3))
    if Membership.objects.filter(workspace=workspace, active=True).count() >= limit:
        raise TrialPolicyHold("trial_member_limit")


def require_workflow_capacity(owner_id, *, exclude_id=None):
    from src.saas.access import workspace_for_owner
    from src.workflows.models import Workflow

    workspace = workspace_for_owner(owner_id, for_update=True)
    if not _managed(workspace):
        return
    trial = _lock_trial(workspace)
    limit = trial.workflow_limit if trial else int(getattr(settings, "TRIAL_WORKFLOW_LIMIT", 1))
    query = Workflow.objects.filter(owner_id=owner_id)
    if exclude_id is not None:
        query = query.exclude(pk=exclude_id)
    if query.count() >= limit:
        raise TrialPolicyHold("trial_workflow_limit")


@transaction.atomic
def start_trial(workspace, user):
    from src.accounts.services import require_verified_identity
    from src.saas.access import require_local_saas, workspace_for_owner

    require_local_saas()
    workspace = workspace_for_owner(workspace.owner_id, for_update=True)
    if (
        not _managed(workspace)
        or not workspace.active
        or workspace.closed_at is not None
        or workspace.owner_id != user.pk
    ):
        raise PermissionDenied("Only the active managed workspace owner can start the trial")
    require_verified_identity(user)
    existing = _lock_trial(workspace)
    if existing is not None:
        return existing
    now = timezone.now()
    defaults = {
        name: int(getattr(settings, "TRIAL_" + name.upper(), value))
        for name, value in {
            "run_limit": 200,
            "call_limit": 1000,
            "token_limit": 200000,
            "member_limit": 3,
            "workflow_limit": 1,
            "concurrent_command_limit": 1,
            "platform_cost_limit_minor": 500,
        }.items()
    }
    if any(value < 1 for value in defaults.values()):
        raise TrialPolicyHold("trial_policy_invalid")
    return TrialGrant.objects.create(
        workspace=workspace,
        started_by=user,
        starts_at=now,
        ends_at=now + timedelta(days=14),
        policy_version="local-trial-v1",
        **defaults,
    )


def admit_run(owner_id):
    access = assert_owner_entitlement(owner_id)
    if access.trial is not None:
        if access.trial.accepted_runs >= access.trial.run_limit:
            raise TrialPolicyHold("trial_run_limit")
        access.trial.accepted_runs += 1
        access.trial.save(update_fields=["accepted_runs"])
    return access


@sync_to_async(thread_sensitive=True)
def authorize_execution(run_id):
    from src.runs.models import WorkflowRun

    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().get(pk=run_id)
        return assert_run_entitlement(run)


def hold_run(run, code, *, command):
    """Caller owns the run lock. Keep input/checkpoints/operation keys intact."""
    from src.runs.services import _append_status

    if run.status not in {"completed", "failed", "cancelled", "waiting_access"}:
        run.status = "waiting_access"
        run.save(update_fields=["status", "updated_at"])
        if command.run_id != run.pk:
            raise TrialPolicyHold("run_hold_command_mismatch")
        _append_status(run, "waiting_access", reason=code, held_command_id=str(command.pk))


def command_capacity_available(run, command):
    """Caller holds command/run locks; workspace lock serializes claimers."""
    from src.runs.models import OutboxMessage
    from src.saas.access import workspace_for_run

    workspace = workspace_for_run(run, for_update=True)
    if not _managed(workspace):
        return True
    trial = _lock_trial(workspace)
    limit = trial.concurrent_command_limit if trial else 1
    return (
        OutboxMessage.objects.filter(
            run__saas_scope__workspace=workspace,
            status="processing",
            lease_expires_at__gt=timezone.now(),
        )
        .exclude(pk=command.pk)
        .count()
        < limit
    )


def _settle_held_command(run, command_id):
    """Reproduce a missed access-hold ACK before replacing its exact delivery."""
    from src.runs.models import OutboxMessage

    # The caller owns the run lock. A heartbeat or ACK may already own the
    # message and be waiting on this run, so never wait in the reverse order.
    query = OutboxMessage.objects.filter(run=run, pk=command_id)
    command = query.select_for_update(skip_locked=True).first()
    if command is None:
        if query.exists():
            raise TrialPolicyHold("run_command_still_finishing")
        raise TrialPolicyHold("run_command_required")
    if command.status == "completed":
        if (
            run.execution_token
            or run.lease_expires_at
            or command.execution_token
            or command.lease_expires_at
        ):
            raise TrialPolicyHold("run_hold_command_mismatch")
        return command

    if (
        command.status != "processing"
        or not command.execution_token
        or command.execution_token != run.execution_token
        or not command.lease_expires_at
        or not run.lease_expires_at
    ):
        raise TrialPolicyHold("run_hold_command_mismatch")
    now = timezone.now()
    if command.lease_expires_at > now or run.lease_expires_at > now:
        raise TrialPolicyHold("run_command_still_finishing")

    # Match the normal waiting_access ACK. Only this held attempt is free.
    command.status = "completed"
    command.attempts = max(0, command.attempts - 1)
    command.last_error = ""
    command.execution_token = command.lease_expires_at = None
    command.save(
        update_fields=[
            "status",
            "attempts",
            "last_error",
            "execution_token",
            "lease_expires_at",
            "updated_at",
        ]
    )
    run.execution_token = run.lease_expires_at = None
    run.save(update_fields=["execution_token", "lease_expires_at", "updated_at"])
    return command


@transaction.atomic
def resume_access_sync(run_id, user, *, idempotency_key=None):
    from src.accounts.revocation import AccountAccessRevoked, lock_active_accounts
    from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
    from src.runs.services import _append_status, _check_visible
    from src.saas.access import (
        authorize_run_actor,
        record_command_authorization,
        require_command_account_access,
        workspace_for_run,
    )

    run = WorkflowRun.objects.select_for_update().select_related("workflow").get(pk=run_id)
    _check_visible(run, user)
    lock_active_accounts(run.workflow.owner_id, user.pk)
    authorize_run_actor(run, user, action="runs_resume")
    if workspace_for_run(run, for_update=True) is not None:
        assert_owner_entitlement(run.billing_owner_id)
    if idempotency_key is not None:
        digest = hashlib.sha256(str(idempotency_key).encode()).hexdigest()
        existing = OutboxMessage.objects.filter(
            run=run, dedupe_key=f"access:{run.pk}:{digest}"[:128]
        ).first()
        if existing is not None:
            return run
        if RunEvent.objects.filter(
            run=run,
            event_type="status_changed",
            payload__access_request_digest=digest,
            payload__actor_id=user.pk,
        ).exists():
            return run
    if run.status != "waiting_access" or run.cancel_requested:
        raise TrialPolicyHold("run_not_waiting_access")
    if run.execution_token and run.lease_expires_at and run.lease_expires_at > timezone.now():
        raise TrialPolicyHold("run_command_still_finishing")
    held = (
        RunEvent.objects.filter(
            run=run,
            event_type="status_changed",
            payload__status="waiting_access",
        )
        .order_by("-sequence")
        .first()
    )
    if held is None:
        raise TrialPolicyHold("run_hold_command_required")
    try:
        command_id = uuid.UUID(str(held.payload["held_command_id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise TrialPolicyHold("run_hold_command_required") from None
    previous = _settle_held_command(run, command_id)
    payload = dict(previous.payload)
    topic = previous.topic
    waiting = run.checkpoint.get("waiting", [])
    waiting_for_input = (
        topic == "resume_workflow" and payload.get("human_input", {}).get("node_id") in waiting
    )
    if topic == "resume_workflow" and not waiting_for_input:
        from src.triage.access import check_queued_review, is_triage_run

        if is_triage_run(run):
            # Keep the audited decision for the worker's live review check.
            # The executor recognizes an already committed decision on resume.
            allowed, _ = check_queued_review(run, payload, previous)
            if not allowed:
                raise TrialPolicyHold("triage_review_revoked")
        else:
            topic = "run_workflow"
            payload = {"run_id": str(run.pk)}
    digest = hashlib.sha256(str(idempotency_key or uuid.uuid4()).encode()).hexdigest()
    if waiting_for_input:
        from src.saas.models import SaasCommandAuthorization
        from src.triage.access import record_review_revocation
        from src.triage.models import TriageReviewDecision

        decision = TriageReviewDecision.objects.filter(command_id=previous.pk).first()
        actor_id = SaasCommandAuthorization.objects.filter(command=previous).values_list(
            "actor_id", flat=True
        ).first() or (decision.actor_id if decision is not None else None)
        try:
            require_command_account_access(previous, actor_id=actor_id)
        except AccountAccessRevoked:
            # A restored account can reopen the node for a fresh decision.
            if decision is not None:
                record_review_revocation(run, decision)
            run.status = "waiting_human"
            run.save(update_fields=["status", "updated_at"])
            _append_status(
                run,
                run.status,
                reason="access_restored_approval_required",
                access_request_digest=digest,
                actor_id=user.pk,
            )
            return run
    command = OutboxMessage.objects.create(
        run=run,
        authorized_by=user,
        topic=topic,
        payload=payload,
        attempts=previous.attempts,
        dedupe_key=f"access:{run.pk}:{digest}"[:128],
    )
    record_command_authorization(command, user, action="runs_resume")
    run.status = "waiting_human" if waiting_for_input else "pending"
    run.save(update_fields=["status", "updated_at"])
    _append_status(run, run.status, reason="access_restored", run_id=str(run.pk))
    return run


resume_access = sync_to_async(resume_access_sync, thread_sensitive=True)


@transaction.atomic
def trial_status(workspace, user):
    from src.accounts.services import identity_is_verified
    from src.saas.access import (
        ROLE_ACTIONS,
        local_saas_enabled,
        require_workspace_role,
        workspace_for_owner,
    )

    workspace = workspace_for_owner(workspace.owner_id, for_update=True)
    if not _managed(workspace):
        return {"state": "legacy", "can_start": False, "can_execute": True}
    membership = require_workspace_role(workspace, user, "workspace_read")
    show_cost = "billing_read" in ROLE_ACTIONS[membership.role]
    trial = _lock_trial(workspace)
    denial = _trial_denial(trial)
    paid = _paid_period(workspace.owner_id)
    state = (
        "paid"
        if paid
        else "not_started"
        if trial is None
        else (
            "active" if denial is None else "expired" if denial == "trial_expired" else "exhausted"
        )
    )

    def minor(value):
        return int((Decimal(value) * 100).to_integral_value(rounding=ROUND_CEILING))

    limits = {
        key: getattr(trial, attribute)
        if trial
        else int(getattr(settings, "TRIAL_" + attribute.upper(), default))
        for key, attribute, default in (
            ("runs", "run_limit", 200),
            ("calls", "call_limit", 1000),
            ("tokens", "token_limit", 200000),
            ("members", "member_limit", 3),
            ("workflows", "workflow_limit", 1),
            ("concurrent_commands", "concurrent_command_limit", 1),
            ("platform_cost_minor", "platform_cost_limit_minor", 500),
        )
        if key != "platform_cost_minor" or show_cost
    }
    usage = {
        "runs": trial.accepted_runs if trial else 0,
        "calls": trial.used_calls if trial else 0,
        "reserved_calls": trial.reserved_calls if trial else 0,
        "tokens": trial.used_tokens if trial else 0,
        "reserved_tokens": trial.reserved_tokens if trial else 0,
    }
    if show_cost:
        usage.update(
            platform_cost_minor=minor(trial.used_platform_cost) if trial else 0,
            reserved_platform_cost_minor=minor(trial.reserved_platform_cost) if trial else 0,
        )
    return {
        "workspace_id": str(workspace.pk),
        "state": state,
        "starts_at": trial.starts_at.isoformat() if trial else None,
        "ends_at": trial.ends_at.isoformat() if trial else None,
        "policy_version": trial.policy_version if trial else "local-trial-v1",
        "can_start": (
            local_saas_enabled()
            and workspace.active
            and workspace.closed_at is None
            and trial is None
            and workspace.owner_id == user.pk
            and identity_is_verified(user)
        ),
        "can_execute": (
            local_saas_enabled()
            and workspace.active
            and workspace.closed_at is None
            and workspace.owner.is_active
            and (denial is None or paid is not None)
        ),
        "local_verification": True,
        "reason": None if paid else denial,
        "limits": limits,
        "usage": usage,
    }
