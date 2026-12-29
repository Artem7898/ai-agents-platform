"""The demo destination ledger; its unique key is the final deduplication boundary."""

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models


class TriageReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.CharField(max_length=512, unique=True)
    run_id = models.UUIDField(db_index=True)
    workflow_id = models.UUIDField()
    node_id = models.CharField(max_length=128)
    ticket_id = models.CharField(max_length=64)
    payload = models.JSONField()
    payload_hash = models.CharField(max_length=64)
    category = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def as_receipt(self) -> dict:
        return {
            "receipt_id": str(self.id),
            "idempotency_key": self.idempotency_key,
            "run_id": str(self.run_id),
            "ticket_id": self.ticket_id,
            "category": self.category,
            "payload_hash": self.payload_hash,
            "created_at": self.created_at.isoformat(),
        }


class TriageSinkAttempt(models.Model):
    idempotency_key = models.CharField(max_length=512, db_index=True)
    payload_hash = models.CharField(max_length=64)
    outcome = models.CharField(
        max_length=16,
        choices=[("created", "Created"), ("replayed", "Replayed"), ("conflict", "Conflict")],
    )
    receipt = models.ForeignKey(TriageReceipt, on_delete=models.PROTECT, related_name="attempts")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class TriageTeam(models.Model):
    """An owner explicitly delegates triage access; staff status grants nothing."""

    if TYPE_CHECKING:
        owner_id: int

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="triage_teams"
    )
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            if original.owner_id != self.owner_id:
                raise ValueError("A triage team's owner is immutable")
        return super().save(*args, **kwargs)


class TriageMembership(models.Model):
    team = models.ForeignKey(TriageTeam, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="triage_memberships"
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["team", "user"], name="triage_unique_team_member")
        ]


class _AssignmentQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if set(kwargs) != {"active"} or type(kwargs["active"]) is not bool:
            raise ValueError("Assignment identity and actor are immutable")
        return super().update(**kwargs)


class TriageAssignment(models.Model):
    if TYPE_CHECKING:
        team_id: uuid.UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(
        "runs.WorkflowRun", on_delete=models.CASCADE, related_name="triage_assignments"
    )
    team = models.ForeignKey(TriageTeam, on_delete=models.PROTECT, related_name="assignments")
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="triage_assignments",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="triage_assignments_made"
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = _AssignmentQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run"], condition=models.Q(active=True), name="triage_one_active_assignment"
            )
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            if any(
                getattr(original, field) != getattr(self, field)
                for field in ("run_id", "team_id", "operator_id", "assigned_by_id")
            ):
                raise ValueError("Assignment identity and actor are immutable")
        return super().save(*args, **kwargs)


class _DecisionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("Triage review decisions are append-only")

    def delete(self):
        raise ValueError("Triage review decisions are append-only")


class TriageReviewDecision(models.Model):
    """Minimal immutable provenance. The approved text stays in the run command."""

    if TYPE_CHECKING:
        actor_id: int

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run_id = models.UUIDField(db_index=True)
    command_id = models.UUIDField(unique=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="triage_decisions"
    )
    owner_id = models.PositiveBigIntegerField()
    assignment_id = models.UUIDField(null=True, blank=True)
    input_hash = models.CharField(max_length=64)
    node_id = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = _DecisionQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Triage review decisions are append-only")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Triage review decisions are append-only")


MEETING_CASE_COUNT = 4


class TriageDemoMeeting(models.Model):
    """Identify the original batch of synthetic runs for a local demonstration."""

    if TYPE_CHECKING:
        owner_id: int
        workflow_id: uuid.UUID

    id = models.UUIDField(primary_key=True, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    workflow = models.ForeignKey("workflows.Workflow", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class TriageDemoCase(models.Model):
    """Associate an ordinary triage run with its synthetic operator guidance."""

    if TYPE_CHECKING:
        run_id: uuid.UUID

    meeting = models.ForeignKey(TriageDemoMeeting, on_delete=models.CASCADE, related_name="cases")
    run = models.OneToOneField("runs.WorkflowRun", on_delete=models.CASCADE)
    ticket_id = models.CharField(max_length=64)
    expected_action = models.CharField(
        max_length=16,
        choices=[("confirm", "Confirm"), ("handoff", "Handoff"), ("reject", "Reject")],
    )
    expected_category = models.CharField(max_length=32, null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["meeting", "ticket_id"], name="triage_demo_unique_meeting_ticket"
            )
        ]


class TriageHandoff(models.Model):
    """One internal delivery per run. The ticket and note stay on the run."""

    if TYPE_CHECKING:
        run_id: uuid.UUID
        team_id: uuid.UUID
        recipient_id: int

    run = models.OneToOneField(
        "runs.WorkflowRun", primary_key=True, on_delete=models.CASCADE, related_name="pilot_handoff"
    )
    team = models.ForeignKey(TriageTeam, on_delete=models.PROTECT)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["recipient", "accepted_at", "created_at"], name="triage_handoff_inbox"
            )
        ]
