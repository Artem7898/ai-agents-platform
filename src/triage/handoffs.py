"""Durable, addressed pilot handoffs. The run lock serializes all journal writes."""

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone

from .access import _review_event, is_triage_run
from .models import TriageHandoff, TriageMembership
from .pilot_policy import load_policy
from .qualification import (
    PilotQualificationError,
    persisted_pilot_commands,
    pilot_creation_commands,
)
from .schemas import TriageDecisionV2


def frozen_route(run):
    # Finish a committed operator decision against the original route even if
    # the deployment has changed. Access to the resulting task is checked live.
    return (
        persisted_pilot_commands()
        .filter(run=run, payload__pilot_handoff__isnull=False)
        .values_list("payload__pilot_handoff", flat=True)
        .first()
    )


def check_sender(run, user):
    route = frozen_route(run)
    if route and route["recipient_id"] == user.pk:
        raise ValueError("A handoff requires a different recipient")
    return route


def deliver_locked(run, route):
    if route is None:
        return  # Legacy local disposition.
    _, created = TriageHandoff.objects.get_or_create(run=run, defaults=route)
    if created:
        _review_event(run, "triage_handoff_pending", route)


def route_completed_handoff(run):
    inputs = run.checkpoint.get("human_inputs") if isinstance(run.checkpoint, dict) else None
    approval = inputs.get("approval") if isinstance(inputs, dict) else None
    if not isinstance(approval, dict) or approval.get("action") != "handoff":
        return
    if not is_triage_run(run) or run.output_schema_snapshots["classify"]["version"] != 2:
        return
    route = frozen_route(run)
    if route is not None:
        TriageDecisionV2.model_validate(approval)
        deliver_locked(run, route)


def available_handoffs():
    """A handoff grants only the addressed projection, never run access."""
    if (
        not settings.TRIAGE_COMMERCIAL_PILOT_ENABLED
        or not settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256
    ):
        return TriageHandoff.objects.none()
    try:
        policy = load_policy()
    except PilotQualificationError:
        return TriageHandoff.objects.none()
    commands = pilot_creation_commands().filter(
        payload__pilot_policy_sha256=settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256,
        payload__pilot_handoff=policy.route(),
    )
    return TriageHandoff.objects.filter(
        run_id__in=commands.values("run_id"),
        run__workflow__owner_id=policy.owner_id,
        run__billing_owner_id=policy.owner_id,
        run__content_erasure__isnull=True,
        run__output_schema_snapshots__classify__id="ticket_classification",
        run__output_schema_snapshots__classify__version=2,
        run__status__in=("failed", "completed"),
        team_id=policy.team_id,
        team__owner_id=policy.owner_id,
        team__owner__is_active=True,
        recipient_id=policy.recipient_id,
        recipient__is_active=True,
        team__memberships__user_id=policy.recipient_id,
        team__memberships__active=True,
    )


def accept_locked(run, user):
    # Recheck after waiting for the run and workspace locks. A suspended
    # member keeps a pending delivery, but cannot read or acknowledge it.
    task = available_handoffs().get(run=run, recipient=user)
    if (
        not TriageMembership.objects.select_for_update()
        .filter(
            team_id=task.team_id,
            user=user,
            active=True,
            user__is_active=True,
            team__owner_id=run.workflow.owner_id,
            team__owner__is_active=True,
        )
        .exists()
    ):
        raise ObjectDoesNotExist("Handoff not found")
    if task.accepted_at is None:
        task.accepted_at = timezone.now()
        task.save(update_fields=["accepted_at"])
        _review_event(
            run,
            "triage_handoff_accepted",
            {"team_id": str(task.team_id), "recipient_id": task.recipient_id},
        )
    return task
