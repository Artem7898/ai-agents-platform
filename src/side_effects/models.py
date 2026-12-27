"""Separate lifecycle for external operations; existing outbox rows are untouched."""

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.utils import timezone

from .schemas import OperationPolicy, OperationState


class TransitionReason(models.TextChoices):
    INTENT_RECORDED = "intent_recorded", "Intent recorded"
    BASELINE_IMPORTED = "baseline_imported", "Existing state imported; earlier history unavailable"
    LEASE_EXPIRED = "lease_expired", "Worker lease expired"
    PROVIDER_BINDING_CHANGED = "provider_binding_changed", "Provider binding changed"
    RETRY_DENIED = "retry_denied", "Retry safety check denied dispatch"
    OWNER_AUTHORIZATION_CHANGED = (
        "owner_authorization_changed",
        "Intent owner authorization changed",
    )
    DISPATCH_BUDGET_EXHAUSTED = "dispatch_budget_exhausted", "Dispatch budget exhausted"
    REVOCATION_REQUESTED = "revocation_requested", "Approval revocation recorded"
    DISPATCH_AUTHORIZED = "dispatch_authorized", "Local dispatch authorized"
    DISPATCH_CLAIMED = "dispatch_claimed", "Dispatch claimed"
    DISPATCH_GUARD_DENIED = "dispatch_guard_denied", "Final dispatch guard denied request"
    DISPATCH_OBSERVED = "dispatch_observed", "Dispatch result observed"
    PROVIDER_EVIDENCE_OBSERVED = "provider_evidence_observed", "Provider evidence observed"
    PROVIDER_EVIDENCE_CONFLICT = "provider_evidence_conflict", "Conflicting provider evidence"
    RECONCILIATION_BUDGET_EXHAUSTED = (
        "reconciliation_budget_exhausted",
        "Reconciliation budget exhausted",
    )
    RECONCILIATION_CLAIMED = "reconciliation_claimed", "Reconciliation claimed"
    RECONCILIATION_OBSERVED = "reconciliation_observed", "Reconciliation result observed"
    RETRY_PREPARED = "retry_prepared", "Retry prepared after reconciliation"
    REVIEW_QUEUED = "review_queued", "Operator review queued"
    REVIEW_HOLD = "review_hold", "Operator requested hold"
    ACCESS_POLICY_HELD = "access_policy_held", "Workspace access policy held dispatch"


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("External audit records are append-only")

    def delete(self):
        raise ValueError("External audit records are append-only")

    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ):
        if update_conflicts:
            raise ValueError("External audit records are append-only")
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=False,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class AppendOnlyModel(models.Model):
    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError("External audit records are append-only")
        kwargs["force_insert"] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("External audit records are append-only")


class OperationQuerySet(models.QuerySet):
    IMMUTABLE = {
        "owner",
        "owner_id",
        "run",
        "run_id",
        "node_id",
        "intent_key",
        "provider",
        "recipient_ref",
        "payload",
        "payload_hash",
        "policy",
        "supports_idempotent_dispatch",
        "requires_initial_approval",
        "idempotency_window_seconds",
        "provider_binding_hash",
    }

    def update(self, **kwargs):
        if self.IMMUTABLE.intersection(kwargs):
            raise ValueError("External intent identity and payload are immutable")
        return super().update(**kwargs)

    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ):
        if update_conflicts:
            raise ValueError("External intent identity and payload are immutable")
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=False,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class ExternalOperation(models.Model):
    if TYPE_CHECKING:
        owner_id: int
        run_id: uuid.UUID
        pending_decision_id: uuid.UUID | None
        current_approval_id: uuid.UUID | None
        attempts: models.Manager["ExternalAttempt"]
        transitions: models.Manager["OperationTransition"]
        revocations: models.Manager["ApprovalRevocation"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    run = models.ForeignKey(
        "runs.WorkflowRun", on_delete=models.PROTECT, related_name="external_operations"
    )
    node_id = models.CharField(max_length=128)
    intent_key = models.CharField(max_length=512, unique=True)
    provider = models.CharField(max_length=32, default="fake_email")
    provider_binding_hash = models.CharField(max_length=64)
    recipient_ref = models.CharField(max_length=64)
    payload = models.JSONField()
    payload_hash = models.CharField(max_length=64)
    policy = models.CharField(
        max_length=32, choices=[(s.value, s.name) for s in OperationPolicy], default="strict"
    )
    supports_idempotent_dispatch = models.BooleanField(default=False)
    idempotency_window_seconds = models.FloatField(default=0)
    idempotency_expires_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(
        max_length=32,
        choices=[(s.value, s.name) for s in OperationState],
        default="intent_recorded",
        db_index=True,
    )
    state_version = models.PositiveIntegerField(default=0)
    provider_reference = models.CharField(max_length=128, null=True, blank=True)
    last_evidence_at = models.DateTimeField(null=True, blank=True)
    unknown_since = models.DateTimeField(null=True, blank=True)
    last_reconciled_at = models.DateTimeField(null=True, blank=True)
    last_finding = models.CharField(max_length=32, default="unknown")
    attempt_count = models.PositiveIntegerField(default=0)
    reconciliation_count = models.PositiveIntegerField(default=0)
    lease_token = models.UUIDField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    next_reconcile_at = models.DateTimeField(null=True, blank=True)
    requires_initial_approval = models.BooleanField(default=False)
    # Unlike pending_decision, this pointer survives use and read-only lookups.
    current_approval = models.ForeignKey(
        "side_effects.HumanDecision",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="approved_operations",
    )
    pending_decision = models.ForeignKey(
        "side_effects.HumanDecision",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="pending_operations",
    )
    retry_ready = models.BooleanField(default=False)
    access_hold_reason = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    objects = OperationQuerySet.as_manager()

    class Meta:
        ordering = ["created_at", "id"]
        permissions = [("review_externaloperation", "Can review external operation outcomes")]
        indexes = [
            models.Index(fields=["state", "next_reconcile_at"], name="effects_reconcile_due_idx")
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            kwargs["force_insert"] = True
        else:
            fields = OperationQuerySet.IMMUTABLE - {"owner", "run"}
            previous = type(self).objects.filter(pk=self.pk).values(*fields).first()
            if previous and any(previous[key] != getattr(self, key) for key in fields):
                raise ValueError("External intent identity and payload are immutable")
        return super().save(*args, **kwargs)


class ExternalOperationAuthority(AppendOnlyModel):
    """Originating workflow actor, retained after its execution lease ends.

    This does not grant a permanent send permission. Every new physical send
    checks the command's immutable workspace grant and the actor's live role.
    """

    operation = models.OneToOneField(
        ExternalOperation, on_delete=models.PROTECT, related_name="workspace_authority"
    )
    command = models.ForeignKey(
        "runs.OutboxMessage", on_delete=models.PROTECT, related_name="external_authorities"
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    def save(self, *args, **kwargs):
        if self.command.run_id != self.operation.run_id:
            raise ValueError("An external operation authority must retain its originating run")
        return super().save(*args, **kwargs)


class ExternalAttempt(models.Model):
    if TYPE_CHECKING:
        authorization_id: uuid.UUID | None

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(
        ExternalOperation, on_delete=models.PROTECT, related_name="attempts"
    )
    attempt_no = models.PositiveIntegerField()
    worker_token = models.UUIDField()
    # Legacy sent_at is the insertion time, never proof of network activity.
    sent_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    dispatch_authorized_at = models.DateTimeField(null=True, blank=True)
    response_at = models.DateTimeField(null=True, blank=True)
    transport_outcome = models.CharField(max_length=32, default="pending")
    provider_reference = models.CharField(max_length=128, null=True, blank=True)
    error_kind = models.CharField(max_length=64, default="", blank=True)
    authorization = models.ForeignKey(
        "side_effects.HumanDecision",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="authorized_attempts",
    )

    class Meta:
        ordering = ["attempt_no"]
        constraints = [
            models.UniqueConstraint(
                fields=["operation", "attempt_no"], name="effects_unique_attempt"
            )
        ]


class ProviderEvidence(AppendOnlyModel):
    if TYPE_CHECKING:
        operation_id: uuid.UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(
        ExternalOperation, on_delete=models.PROTECT, related_name="evidence"
    )
    provider = models.CharField(max_length=32)
    provider_binding_hash = models.CharField(max_length=64)
    external_event_id = models.CharField(max_length=128)
    event_type = models.CharField(max_length=64)
    finding = models.CharField(max_length=32)
    provider_reference = models.CharField(max_length=128, null=True, blank=True)
    observed_at = models.DateTimeField(auto_now_add=True)
    provider_occurred_at = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=32)
    evidence_hash = models.CharField(max_length=64)
    is_authoritative = models.BooleanField(default=False)
    completeness_scope = models.CharField(max_length=32, default="none")

    class Meta:
        ordering = ["observed_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_binding_hash", "external_event_id"],
                name="effects_unique_provider_event",
            )
        ]


class HumanDecision(AppendOnlyModel):
    if TYPE_CHECKING:
        reviewer_id: int
        operation_id: uuid.UUID
        request_id: uuid.UUID | None

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(
        ExternalOperation, on_delete=models.PROTECT, related_name="decisions"
    )
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    decision = models.CharField(max_length=16)
    reason = models.CharField(max_length=512)
    expected_state_version = models.PositiveIntegerField()
    reconciliation_count_at_request = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    result = models.CharField(max_length=32)
    request = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="outcome"
    )

    class Meta:
        ordering = ["created_at", "id"]


class ApprovalRevocation(AppendOnlyModel):
    """One local withdrawal per grant. Provider observations are independent."""

    if TYPE_CHECKING:
        operation_id: uuid.UUID
        approval_id: uuid.UUID
        attempt_id: uuid.UUID | None
        actor_id: int

    class Reason(models.TextChoices):
        CHANGED_MIND = "changed_mind"
        INCORRECT_CONTENT = "incorrect_content"
        INCORRECT_RECIPIENT = "incorrect_recipient"
        OTHER = "other"

    class Effect(models.TextChoices):
        BLOCKED = "blocked_before_dispatch"
        DISPATCHED = "revoked_after_dispatch"
        ACCEPTED = "already_accepted"
        UNCERTAIN = "prior_outcome_uncertain"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(
        ExternalOperation, on_delete=models.PROTECT, related_name="revocations"
    )
    approval = models.OneToOneField(
        HumanDecision, on_delete=models.PROTECT, related_name="revocation"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    requested_at = models.DateTimeField(default=timezone.now, editable=False)
    reason_code = models.CharField(max_length=32, choices=Reason.choices)
    attempt = models.ForeignKey(ExternalAttempt, on_delete=models.PROTECT, null=True, blank=True)
    phase_at_request = models.CharField(max_length=32)
    local_effect = models.CharField(max_length=32, choices=Effect.choices)
    state_version = models.PositiveIntegerField()

    class Meta:
        ordering = ["state_version"]
        constraints = [
            models.UniqueConstraint(
                fields=["operation", "state_version"], name="effects_unique_revocation_version"
            )
        ]


class OperationTransition(AppendOnlyModel):
    """Versioned local history, not independent proof of provider delivery.

    Existing operations receive one explicit baseline row during migration.
    That row never invents events for the versions preceding its import.
    """

    if TYPE_CHECKING:
        operation_id: uuid.UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.ForeignKey(
        ExternalOperation, on_delete=models.PROTECT, related_name="transitions"
    )
    state_version = models.PositiveIntegerField()
    from_state = models.CharField(
        max_length=32, choices=[(s.value, s.name) for s in OperationState], null=True, blank=True
    )
    to_state = models.CharField(max_length=32, choices=[(s.value, s.name) for s in OperationState])
    reason_code = models.CharField(max_length=40, choices=TransitionReason.choices)
    payload_hash = models.CharField(max_length=64)
    provider_binding_hash = models.CharField(max_length=64)
    provider_reference = models.CharField(max_length=128, null=True, blank=True)
    attempt_id = models.UUIDField(null=True, blank=True)
    evidence_id = models.UUIDField(null=True, blank=True)
    decision_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["state_version"]
        constraints = [
            models.UniqueConstraint(
                fields=["operation", "state_version"], name="effects_unique_transition_version"
            )
        ]


class SolanaLedger(models.Model):
    """One isolated synthetic payer. Only the public key survives preparation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payer = models.CharField(max_length=44, unique=True)
    starting_lamports = models.PositiveBigIntegerField()
    balance_lamports = models.PositiveBigIntegerField()
    committed_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    authorized_at = models.DateTimeField(null=True)


class SolanaTransfer(AppendOnlyModel):
    """A signed, immutable intent committed before any transfer is authorized."""

    ledger = models.ForeignKey(SolanaLedger, on_delete=models.PROTECT, related_name="transfers")
    position = models.PositiveSmallIntegerField()
    intent_key = models.CharField(max_length=512)
    payload = models.BinaryField(max_length=512)
    signature = models.CharField(max_length=88, unique=True)
    signed_transaction = models.BinaryField()
    prepared_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("ledger", "intent_key"), name="solana_ledger_intent"),
            models.UniqueConstraint(fields=("ledger", "position"), name="solana_ledger_position"),
        ]


class SolanaReceipt(AppendOnlyModel):
    """The synthetic debit and this provider record share one SQL transaction."""

    transfer = models.OneToOneField(
        SolanaTransfer, on_delete=models.PROTECT, related_name="receipt"
    )
    successful = models.BooleanField()
    metadata = models.BinaryField()
    evidence_hash = models.CharField(max_length=64)
    recipient = models.CharField(max_length=44)
    recipient_balance_lamports = models.PositiveBigIntegerField()
    payer_balance_lamports = models.PositiveBigIntegerField()
    fee_lamports = models.PositiveBigIntegerField()
    committed_at = models.DateTimeField(default=timezone.now)


class SolanaAcknowledgement(AppendOnlyModel):
    """Separate worker checkpoint. A missing acknowledgement never cancels a receipt."""

    receipt = models.OneToOneField(
        SolanaReceipt, on_delete=models.PROTECT, related_name="acknowledgement"
    )
    recovered = models.BooleanField()
    acknowledged_at = models.DateTimeField(default=timezone.now)
