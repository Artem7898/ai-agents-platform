"""Explicit per-run reviewer grants and live checks at enqueue and execution.

An assignment delegates one run, never its workflow, tools, runtime or billing.
Only the workflow owner can grant access through these service functions.
"""

import hashlib
import json
import uuid

from asgiref.sync import sync_to_async
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from pydantic import Field, StrictBool, field_validator

from src.accounts.revocation import account_is_active
from src.runs.exceptions import ExecutionLeaseLost
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.persistence import _assert_lease

from .models import TriageAssignment, TriageMembership, TriageReviewDecision, TriageTeam
from .schemas import StrictContract, TicketCategory

MANUAL_HANDOFF_EVENT = "triage_manual_review_handed_off"


class _LegacyOwnerRejectionV1(StrictContract):
    """Compatibility for a frozen V1 graph's false branch, never a confirmation."""

    approved: StrictBool
    category: TicketCategory
    note: str = Field(default="", max_length=1000)

    @field_validator("approved")
    @classmethod
    def require_rejection(cls, value: bool) -> bool:
        if value is not False:
            raise ValueError("The legacy rejection must contain the boolean false")
        return value


def is_triage_run(run):
    snapshots = run.output_schema_snapshots
    classify = snapshots.get("classify") if isinstance(snapshots, dict) else None
    return (
        isinstance(classify, dict)
        and classify.get("id") == "ticket_classification"
        and classify.get("version") in {1, 2}
    )


def visible_run_ids(user):
    if not user.is_authenticated or not user.is_active:
        return WorkflowRun.objects.none().values("pk")
    assignments = TriageAssignment.objects.filter(
        active=True,
        team__owner_id=F("run__workflow__owner_id"),
        team__memberships__user_id=user.pk,
        team__memberships__active=True,
        team__memberships__user__is_active=True,
    ).filter(Q(operator__isnull=True) | Q(operator_id=user.pk))
    return (
        WorkflowRun.objects.filter(
            Q(workflow__owner_id=user.pk) | Q(pk__in=assignments.values("run_id"))
        )
        .filter(
            Q(billing_owner_id__isnull=True) | Q(billing_owner_id=F("workflow__owner_id")),
            workflow__owner__is_active=True,
        )
        .values("pk")
    )


def require_review_access(run, user, *, lock=False):
    """Call under the locked run transaction when authorizing a command."""
    if not user.is_authenticated or not user.is_active:
        raise ObjectDoesNotExist("Triage run not found")
    if run.workflow.owner is None or not run.workflow.owner.is_active:
        raise ObjectDoesNotExist("Triage run not found")
    if run.billing_owner_id is not None and run.billing_owner_id != run.workflow.owner_id:
        raise ObjectDoesNotExist("Triage run not found")
    if run.workflow.owner_id == user.pk:
        return None
    if not is_triage_run(run):
        raise ObjectDoesNotExist("Triage run not found")
    assignments = TriageAssignment.objects.filter(
        run_id=run.pk, active=True, team__owner_id=run.workflow.owner_id
    ).filter(Q(operator__isnull=True) | Q(operator_id=user.pk))
    if lock:
        assignments = assignments.select_for_update(of=("self",))
    assignment = assignments.first()
    if assignment is None:
        raise ObjectDoesNotExist("Triage run not found")
    members = TriageMembership.objects.filter(
        team_id=assignment.team_id, user_id=user.pk, active=True, user__is_active=True
    )
    if lock:
        members = members.select_for_update()
    if not members.exists():
        raise ObjectDoesNotExist("Triage run not found")
    return assignment


def validate_review_input(run, user, envelope):
    """A reviewer grant covers the typed triage approval, not arbitrary HITL."""
    if not is_triage_run(run):
        return
    if envelope["node_id"] != "approval":
        if run.workflow.owner_id != user.pk:
            raise ObjectDoesNotExist("Triage approval not found")
        return
    from .schemas import ConfirmedCategoryV1, TriageDecisionV2

    version = run.output_schema_snapshots["classify"]["version"]
    value = envelope["input"]
    if (
        version == 1
        and run.workflow.owner_id == user.pk
        and isinstance(value, dict)
        and value.get("approved") is False
    ):
        # Existing owner-driven V1 proofs used a strict false decision to take
        # their frozen condition's no-write branch. Keep it separate from the
        # positive confirmation contract and unavailable to delegated reviewers.
        _LegacyOwnerRejectionV1.model_validate(value)
        return
    model = TriageDecisionV2 if version == 2 else ConfirmedCategoryV1
    model.model_validate(value)
    if version == 2 and value["action"] == "handoff":
        from .handoffs import check_sender

        check_sender(run, user)


def _input_hash(envelope):
    return hashlib.sha256(
        json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def record_decision(run, user, command, envelope):
    if not is_triage_run(run):
        return
    assignment = require_review_access(run, user, lock=True)
    decision = TriageReviewDecision.objects.create(
        run_id=run.pk,
        command_id=command.pk,
        actor=user,
        owner_id=run.workflow.owner_id,
        assignment_id=assignment.pk if assignment is not None else None,
        input_hash=_input_hash(envelope),
        node_id=envelope["node_id"],
    )
    command.payload = {**command.payload, "triage_decision_id": str(decision.pk)}
    command.save(update_fields=["payload", "updated_at"])
    _review_event(
        run,
        "triage_review_queued",
        {
            "decision_id": str(decision.pk),
            "actor_id": decision.actor_id,
            "node_id": envelope["node_id"],
        },
    )


def record_manual_handoff(run, user):
    """Record a local disposition while the caller holds the failed run lock."""
    require_review_access(run, user, lock=True)
    existing = RunEvent.objects.filter(run=run, event_type=MANUAL_HANDOFF_EVENT).first()
    if existing is not None:
        return existing
    from .handoffs import check_sender, deliver_locked

    route = check_sender(run, user)
    event = _review_event(run, MANUAL_HANDOFF_EVENT, {"actor_id": user.pk, "action": "handoff"})
    deliver_locked(run, route)
    return event


def record_review_revocation(run, decision):
    _review_event(
        run,
        "triage_review_revoked",
        {"decision_id": str(decision.pk), "actor_id": decision.actor_id},
    )


def check_queued_review(run, payload, command):
    """Caller holds the run lock. Check the original reviewer even on a replacement delivery."""
    decision_id = payload.get("triage_decision_id")
    if decision_id is None:
        # Historical commands use the owner's authority and the frozen input.
        issued_at = (
            command.authorization_issued_at or command.created_at
            if command is not None
            else run.created_at
        )
        owner = run.workflow.owner
        allowed = (
            owner is not None
            and run.billing_owner_id in {None, owner.pk}
            and account_is_active(owner.pk, issued_at=issued_at)
        )
        return allowed, None
    try:
        identifier = uuid.UUID(str(decision_id))
        decision = TriageReviewDecision.objects.select_related("actor").get(
            pk=identifier, run_id=run.pk
        )
    except (ValueError, TriageReviewDecision.DoesNotExist):
        raise ValueError("Invalid triage review authorization") from None
    if decision.input_hash != _input_hash(payload.get("human_input")):
        raise ValueError("Triage review input does not match its authorization")
    issued_at = (
        OutboxMessage.objects.filter(pk=decision.command_id)
        .values_list("authorization_issued_at", flat=True)
        .first()
        or decision.created_at
    )
    try:
        assignment = require_review_access(run, decision.actor, lock=True)
        allowed = (
            decision.owner_id == run.workflow.owner_id
            and (assignment.pk if assignment is not None else None) == decision.assignment_id
            and account_is_active(decision.actor_id, issued_at=issued_at)
            and account_is_active(decision.owner_id, issued_at=issued_at)
        )
    except ObjectDoesNotExist:
        allowed = False
    return allowed, decision


@sync_to_async(thread_sensitive=True)
def authorize_queued_decision(run_id, payload, *, execution_token=None):
    """Keep an unapplied review open. A suspended continuation needs a durable hold."""
    from src.trials.services import hold_run

    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().select_related("workflow").get(pk=run_id)
        if payload.get("triage_decision_id") is None and not is_triage_run(run):
            _assert_lease(run, execution_token)
            return True

        # All claim, heartbeat and finish writes serialize on the locked run.
        # Locking the message here would invert their message -> run order.
        command = None
        if execution_token is not None:
            command = OutboxMessage.objects.filter(
                run=run,
                status="processing",
                topic="resume_workflow",
                execution_token=execution_token,
            ).first()
        allowed, decision = check_queued_review(run, payload, command)
        # Assignment and membership locks can outlive the lease.
        _assert_lease(run, execution_token)
        if execution_token is not None and (
            command is None
            or command.payload != payload
            or not command.lease_expires_at
            or command.lease_expires_at <= timezone.now()
        ):
            raise ExecutionLeaseLost("Review command no longer owns this delivery")
        if allowed:
            return True

        if decision is None:
            _review_event(
                run,
                "triage_review_revoked",
                {"legacy_command": True, "reason": "owner_access_revoked"},
            )
        else:
            record_review_revocation(run, decision)
        # If the decision has already committed, consuming the retry would
        # strand a running workflow. The outbox resolves a requested cancellation.
        if (
            run.status in {"running", "pending"}
            and not run.cancel_requested
            and command is not None
        ):
            hold_run(run, "triage_review_revoked", command=command)
        return False


def _review_event(run, event_type, payload):
    # No model output, request text, category or note enters this log.
    sequence = (
        RunEvent.objects.filter(run=run)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
        or 0
    ) + 1
    return RunEvent.objects.create(
        run=run, sequence=sequence, event_type=event_type, payload=payload
    )


def _owner(user):
    if not user.is_authenticated or not user.is_active:
        raise ObjectDoesNotExist("Triage resource not found")


@transaction.atomic
def create_team(owner, name):
    _owner(owner)
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        raise ValueError("Team name must contain 1 to 120 characters")
    return TriageTeam.objects.create(owner=owner, name=name.strip())


@transaction.atomic
def set_membership(owner, team_id, user, *, active):
    _owner(owner)
    team = TriageTeam.objects.select_for_update().get(pk=team_id, owner=owner)
    if type(active) is not bool or (active and not user.is_active):
        raise ValueError("A reviewer must be active")
    membership, _ = TriageMembership.objects.get_or_create(team=team, user=user)
    membership.active = active
    membership.save(update_fields=["active"])
    return membership


@transaction.atomic
def assign_run(owner, run_id, team_id, operator=None):
    _owner(owner)
    run = (
        WorkflowRun.objects.select_for_update()
        .select_related("workflow")
        .get(pk=run_id, workflow__owner=owner)
    )
    if not is_triage_run(run):
        raise ValueError("Only a frozen triage run can be assigned")
    team = TriageTeam.objects.select_for_update().get(pk=team_id, owner=owner)
    if (
        operator is not None
        and not TriageMembership.objects.filter(
            team=team, user=operator, active=True, user__is_active=True
        ).exists()
    ):
        raise ValueError("The assigned operator must be an active team member")
    TriageAssignment.objects.filter(run=run, active=True).update(active=False)
    return TriageAssignment.objects.create(run=run, team=team, operator=operator, assigned_by=owner)
