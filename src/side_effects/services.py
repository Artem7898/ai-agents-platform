"""Short database transactions for intents, fenced leases and reviewed retries.

No transaction in this module performs network I/O. Provider observations are
trusted only through the configured adapter, never through the public review
API. A human authorization is a request to re-check, not permission to bypass
provider evidence or a current lease.
"""

import hashlib
import json
import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone
from pydantic import ValidationError

from src.runs.models import OutboxMessage, WorkflowRun

from .models import (
    ApprovalRevocation,
    ExternalAttempt,
    ExternalOperation,
    ExternalOperationAuthority,
    HumanDecision,
    OperationTransition,
    ProviderEvidence,
    TransitionReason,
)
from .providers.base import Finding, ReconciliationFinding
from .schemas import OperationPolicy, OperationState, SyntheticEmailPayload
from .state_machine import proven_finding, safe_retry, state_for_finding

_TOOL_ID = str(
    uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")
)


class SideEffectError(ValueError):
    """Safe diagnostic errors: messages never contain payload/provider bodies."""


class FeatureDisabled(SideEffectError):
    pass


class IntentConflict(SideEffectError):
    pass


class StateConflict(SideEffectError):
    def __init__(self, message="External operation state changed", *, decision_id=None):
        self.decision_id = decision_id
        super().__init__(message)


class PermissionDenied(SideEffectError):
    pass


class RevocationConflict(StateConflict):
    pass


class StaleLease(StateConflict):
    pass


class UnsafeRetry(StateConflict):
    pass


@dataclass(frozen=True, slots=True)
class OperationClaim:
    operation_id: uuid.UUID
    token: uuid.UUID
    intent_key: str
    provider: str
    provider_binding_hash: str
    payload: dict[str, Any]
    payload_hash: str
    provider_reference: str | None
    policy: str
    supports_idempotent_dispatch: bool
    idempotency_expires_at: datetime | None
    state_version: int
    attempt_id: uuid.UUID | None = None
    approval_id: uuid.UUID | None = None


DispatchClaim = OperationClaim
ReconciliationClaim = OperationClaim
ClaimGuard = Callable[[ExternalOperation], bool]


def _enabled() -> None:
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        raise FeatureDisabled("External operation reconciliation is disabled")


def canonical_payload_bytes(payload: dict) -> bytes:
    try:
        parsed = SyntheticEmailPayload.model_validate(payload)
    except ValidationError:
        raise SideEffectError("The synthetic email payload is invalid") from None
    return json.dumps(
        parsed.model_dump(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def _clear_lease(operation: ExternalOperation) -> None:
    operation.lease_token = None
    operation.lease_expires_at = None


def _transition(
    operation: ExternalOperation,
    *,
    from_state: str | None,
    reason_code: TransitionReason,
    evidence_id=None,
    decision_id=None,
    attempt_id=None,
) -> None:
    OperationTransition.objects.create(
        operation=operation,
        state_version=operation.state_version,
        from_state=from_state,
        to_state=OperationState(operation.state).value,
        reason_code=TransitionReason(reason_code).value,
        payload_hash=operation.payload_hash,
        provider_binding_hash=operation.provider_binding_hash,
        provider_reference=operation.provider_reference,
        evidence_id=evidence_id,
        decision_id=decision_id,
        attempt_id=attempt_id,
    )


def _save(
    operation: ExternalOperation,
    *,
    reason_code: TransitionReason,
    evidence_id=None,
    decision_id=None,
    attempt_id=None,
) -> None:
    """Commit the state/version and its append-only transition as one write."""
    with transaction.atomic():
        previous = ExternalOperation.objects.select_for_update().get(pk=operation.pk)
        if previous.state_version != operation.state_version:
            raise StateConflict()
        operation.state_version += 1
        operation.save()
        _transition(
            operation,
            from_state=previous.state,
            reason_code=reason_code,
            evidence_id=evidence_id,
            decision_id=decision_id,
            attempt_id=attempt_id,
        )


def _claim(operation: ExternalOperation, attempt_id=None) -> OperationClaim:
    assert operation.lease_token is not None
    return OperationClaim(
        operation_id=operation.id,
        token=operation.lease_token,
        intent_key=operation.intent_key,
        provider=operation.provider,
        provider_binding_hash=operation.provider_binding_hash,
        payload=json.loads(canonical_payload_bytes(operation.payload)),
        payload_hash=operation.payload_hash,
        provider_reference=operation.provider_reference,
        policy=operation.policy,
        supports_idempotent_dispatch=operation.supports_idempotent_dispatch,
        idempotency_expires_at=operation.idempotency_expires_at,
        state_version=operation.state_version,
        approval_id=operation.current_approval_id if attempt_id else None,
        attempt_id=attempt_id,
    )


def _locked_operation(operation_id, *, reviewer_id=None, nowait=False, lock_owner=False):
    """Lock the run, optional reviewer, workspace, then operation."""
    from src.accounts.revocation import AccountAccessRevoked, lock_active_accounts
    from src.saas.access import workspace_for_owner

    reference = ExternalOperation.objects.only("run_id", "owner_id").get(pk=operation_id)
    if connection.vendor == "postgresql" and reviewer_id is None:
        # The operation mutates neither the workflow nor its owner. A shared
        # lock still excludes ownership changes but lets another dispatch on
        # a different run of the same workflow proceed. Django has no FOR SHARE.
        run = WorkflowRun.objects.select_for_update(nowait=nowait).get(pk=reference.run_id)
        with connection.cursor() as cursor:
            if nowait:
                cursor.execute(
                    "SELECT id FROM workflows_workflow WHERE id = %s FOR SHARE NOWAIT",
                    [run.workflow_id],
                )
            else:
                cursor.execute(
                    "SELECT id FROM workflows_workflow WHERE id = %s FOR SHARE", [run.workflow_id]
                )
    else:
        run = (
            WorkflowRun.objects.select_for_update(nowait=nowait)
            .select_related("workflow")
            .get(pk=reference.run_id)
        )
    if lock_owner:
        # Lock even an inactive owner so a live claim can be safely stopped.
        get_user_model().objects.select_for_update(nowait=nowait).get(pk=reference.owner_id)
    if reviewer_id is not None:
        try:
            lock_active_accounts(reviewer_id)
        except AccountAccessRevoked:
            raise PermissionDenied("External operation reviewer permission is required") from None
    if nowait:
        from src.saas.models import Workspace

        # A busy workspace must never be mistaken for an unmanaged operation.
        workspace = (
            Workspace.objects.select_related("owner")
            .select_for_update(nowait=True, of=("self",))
            .filter(owner_id=reference.owner_id)
            .first()
        )
    else:
        workspace = workspace_for_owner(reference.owner_id, for_update=True)
    operation = ExternalOperation.objects.select_for_update(nowait=nowait).get(pk=operation_id)
    return operation, run, workspace


def _locked_observation(operation_id, if_available: ClaimGuard | None) -> ExternalOperation:
    if if_available is None:
        return ExternalOperation.objects.select_for_update().get(pk=operation_id)
    # Expiring and reclaiming an operation writes two versions in one transaction.
    # PostgreSQL can recheck the run FK at COMMIT. Take the usual ordered locks
    # with NOWAIT up front, without requiring send authority for a lookup.
    operation, _, _ = _locked_operation(operation_id, nowait=True)
    if not if_available(operation):
        raise StateConflict()
    return operation


def _dispatch_access_denial(operation, run, workspace, *, authorization_time=None):
    """New effects need live access; observations and settlement never call this."""
    from django.core.exceptions import PermissionDenied as WorkspacePermissionDenied

    from src.accounts.revocation import account_was_revoked
    from src.saas.access import authorize_command_live, workspace_for_run
    from src.trials.contracts import TrialPolicyHold
    from src.trials.services import assert_owner_entitlement

    decision = operation.pending_decision
    issued_at = authorization_time or (
        decision.created_at
        if decision and decision.decision in {"approve", "retry"}
        else operation.created_at
    )
    if account_was_revoked(operation.owner_id, issued_at=issued_at):
        return "account_access_revoked"
    if workspace is None:
        return None
    if not workspace.active or workspace.closed_at is not None:
        return "workspace_inactive"
    try:
        scope = workspace_for_run(run)
        if scope is None or workspace.enrollment_mode != "managed":
            return None  # Explicit historical grandfathering retains its ledger.
        authority = (
            ExternalOperationAuthority.objects.select_related("command")
            .filter(operation=operation)
            .first()
        )
        if authority is None or authority.command.run_id != run.pk:
            return "workspace_operation_authority_missing"
        authorize_command_live(authority.command)
        assert_owner_entitlement(workspace.owner_id)
    except WorkspacePermissionDenied as error:
        return getattr(error, "code", "workspace_execution_revoked")
    except TrialPolicyHold as error:
        return error.code
    return None


def _hold_access(operation, code):
    operation.state = OperationState.HELD
    operation.access_hold_reason = code
    operation.retry_ready = False
    operation.next_reconcile_at = None
    _clear_lease(operation)
    _outcome(operation, "denied")
    _save(operation, reason_code=TransitionReason.ACCESS_POLICY_HELD)


def create_operation(
    *,
    owner_id: int,
    run_id,
    node_id: str,
    intent_key: str,
    provider: str,
    payload: dict,
    policy: str = "strict",
    supports_idempotent_dispatch: bool = False,
    idempotency_window_seconds: float = 0,
    provider_binding_hash: str | None = None,
) -> ExternalOperation:
    _enabled()
    raw = canonical_payload_bytes(payload)
    normalized = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if provider != "fake_email":
        raise SideEffectError("Only the synthetic email provider is available")
    try:
        policy = OperationPolicy(policy).value
    except (TypeError, ValueError) as exc:
        raise SideEffectError("External operation policy is invalid") from exc
    if (
        type(supports_idempotent_dispatch) is not bool
        or not isinstance(idempotency_window_seconds, (int, float))
        or isinstance(idempotency_window_seconds, bool)
        or not math.isfinite(idempotency_window_seconds)
        or not 0 <= idempotency_window_seconds <= 86400
    ):
        raise SideEffectError("Provider idempotency capability is invalid")
    if supports_idempotent_dispatch != (idempotency_window_seconds > 0):
        raise SideEffectError("Provider idempotency requires a bounded window")
    from .providers.fake_email import configured_provider_profile

    profile = configured_provider_profile()
    if (
        (provider_binding_hash is not None and provider_binding_hash != profile.binding_hash)
        or profile.capabilities.supports_idempotent_dispatch != supports_idempotent_dispatch
        or profile.capabilities.idempotency_window_seconds != idempotency_window_seconds
    ):
        raise IntentConflict("Provider configuration does not match the operation capability")
    provider_binding_hash = profile.binding_hash
    if (
        type(owner_id) is not int
        or not get_user_model().objects.filter(pk=owner_id, is_active=True).exists()
    ):
        raise PermissionDenied("An active owned workflow is required")
    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().select_related("workflow").get(pk=run_id)
        if run.workflow.owner_id != owner_id or run.billing_owner_id not in (None, owner_id):
            raise PermissionDenied("The external operation requires an owned workflow run")
        if intent_key != f"{run.id}:{node_id}:tool":
            raise IntentConflict("External intent must use the trusted workflow key")
        node = next(
            (node for node in run.workflow_snapshot.get("nodes", []) if node.get("id") == node_id),
            None,
        )
        if node is None or node.get("kind") != "tool_exec" or str(node.get("tool_id")) != _TOOL_ID:
            raise PermissionDenied("The frozen workflow does not authorize the managed email tool")
        if (
            run.cancel_requested or run.status in {"cancelled", "failed", "completed"}
        ) and not ExternalOperation.objects.filter(intent_key=intent_key).exists():
            raise PermissionDenied("New external intents require a nonterminal workflow run")
        from src.saas.access import workspace_for_run

        workspace = workspace_for_run(run, for_update=True)
        origin_command = None
        if (
            workspace is not None
            and workspace.enrollment_mode == "managed"
            and not ExternalOperation.objects.filter(intent_key=intent_key).exists()
        ):
            from src.trials.services import assert_run_entitlement

            assert_run_entitlement(run)
            commands = list(
                OutboxMessage.objects.filter(run=run, execution_token=run.execution_token)[:2]
            )
            if run.execution_token is None or len(commands) != 1:
                raise PermissionDenied("A managed intent requires its executing workflow command")
            origin_command = commands[0]
        initial_review = getattr(settings, "SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL", False)
        operation, created = ExternalOperation.objects.get_or_create(
            intent_key=intent_key,
            defaults={
                "owner_id": owner_id,
                "requires_initial_approval": initial_review,
                "state": OperationState.HELD if initial_review else OperationState.INTENT_RECORDED,
                "run": run,
                "node_id": node_id,
                "provider": provider,
                "provider_binding_hash": provider_binding_hash,
                "payload": normalized,
                "payload_hash": digest,
                "recipient_ref": normalized["recipient_ref"],
                "policy": policy,
                "supports_idempotent_dispatch": supports_idempotent_dispatch,
                "idempotency_window_seconds": idempotency_window_seconds,
            },
        )
        if not created and any(
            (
                operation.owner_id != owner_id,
                operation.run_id != run.id,
                operation.node_id != node_id,
                operation.provider != provider,
                operation.provider_binding_hash != provider_binding_hash,
                operation.payload_hash != digest,
                operation.policy != policy,
                operation.supports_idempotent_dispatch != supports_idempotent_dispatch,
                operation.idempotency_window_seconds != idempotency_window_seconds,
            )
        ):
            raise IntentConflict("The intent key already identifies different immutable data")
        if created:
            if origin_command is not None:
                ExternalOperationAuthority.objects.create(
                    operation=operation, command=origin_command
                )
            _transition(operation, from_state=None, reason_code=TransitionReason.INTENT_RECORDED)
        return operation


def _outcome(operation: ExternalOperation, result: str) -> None:
    if not operation.pending_decision_id:
        return
    request = operation.pending_decision
    if not HumanDecision.objects.filter(request=request).exists():
        HumanDecision.objects.create(
            operation=operation,
            reviewer_id=request.reviewer_id,
            decision=request.decision,
            reason=request.reason,
            expected_state_version=request.expected_state_version,
            reconciliation_count_at_request=request.reconciliation_count_at_request,
            result=result,
            applied_at=timezone.now(),
            request=request,
        )
    if (
        request.pk == operation.current_approval_id
        and result in {"superseded", "denied"}
        and operation.state != OperationState.ACCEPTED
    ):
        operation.current_approval = None
    operation.pending_decision = None


def current_approval(operation: ExternalOperation) -> HumanDecision | None:
    """The exact retained grant, including an applied or withdrawn grant."""
    return operation.current_approval


def possible_dispatches(operation_id):
    """Only an explicit local stop or a new pre-commit claim rules out a send."""
    return (
        ExternalAttempt.objects.filter(operation_id=operation_id)
        .exclude(transport_outcome="not_sent")
        .exclude(
            operation__state=OperationState.CLAIMED,
            attempt_no=F("operation__attempt_count"),
            claimed_at__isnull=False,
            dispatch_authorized_at__isnull=True,
        )
    )


def has_possible_dispatch(operation: ExternalOperation) -> bool:
    # Lists can annotate this predicate. Locked service reads always query afresh.
    advisory = getattr(operation, "possible_dispatch", None)
    if advisory is not None:
        return advisory
    return possible_dispatches(operation.pk).exists()


def _has_revocations(operation: ExternalOperation) -> bool:
    advisory = getattr(operation, "has_revocations", None)
    return advisory if advisory is not None else operation.revocations.exists()


def can_approve(operation: ExternalOperation) -> bool:
    return (
        operation.state in {OperationState.HELD, OperationState.REVIEW_REQUIRED}
        and operation.pending_decision_id is None
        and (operation.requires_initial_approval or _has_revocations(operation))
        and not has_possible_dispatch(operation)
    )


def late_dispatches(operation_id):
    # A final refusal from /send closes this attempt. A snapshot of absence
    # cannot fence a sender that already committed permission to send.
    # Only current-format claims prove the final guard has not been crossed.
    # Older attempts have neither timestamp and must remain uncertain.
    return (
        ExternalAttempt.objects.filter(operation_id=operation_id)
        .exclude(transport_outcome__in=("not_sent", "not_accepted_proven"))
        .exclude(claimed_at__isnull=False, dispatch_authorized_at=None)
    )


def _late_effect_possible(operation: ExternalOperation) -> bool:
    return late_dispatches(operation.pk).exists()


def revocation_blocks_retry(operation: ExternalOperation) -> bool:
    return operation.revocations.exists() and (
        operation.last_finding != Finding.NOT_ACCEPTED_PROVEN
        or not has_possible_dispatch(operation)
        or _late_effect_possible(operation)
    )


def _grant_matches(operation: ExternalOperation, grant: HumanDecision, *, claimed=False) -> bool:
    """Re-read the append-only authorization, not an advisory queue snapshot."""
    if (
        grant.pk != operation.current_approval_id
        or grant.operation_id != operation.pk
        or grant.reviewer_id != operation.owner_id
        or grant.request_id is not None
        or grant.result != "queued"
        or grant.decision not in {"approve", "retry"}
        or ApprovalRevocation.objects.filter(approval=grant).exists()
        or not operation.transitions.filter(
            decision_id=grant.pk,
            state_version=grant.expected_state_version + 1,
            reason_code=TransitionReason.REVIEW_QUEUED,
            payload_hash=operation.payload_hash,
            provider_binding_hash=operation.provider_binding_hash,
        ).exists()
    ):
        return False
    if claimed:
        return HumanDecision.objects.filter(request=grant, result="applied").exists()
    return not (
        HumanDecision.objects.filter(request=grant).exists()
        or ExternalAttempt.objects.filter(authorization=grant).exists()
    )


def _stop_claim(operation, attempt, error_kind, now):
    attempt.transport_outcome = "not_sent"
    attempt.error_kind = error_kind
    attempt.response_at = now
    attempt.save(update_fields=["transport_outcome", "error_kind", "response_at"])
    _clear_lease(operation)
    operation.retry_ready = False


def _rest_after_stop(operation, now):
    """Preserve prior uncertainty and lookup budgets across a local stop."""
    operation.retry_ready = False
    if operation.unknown_since or _late_effect_possible(operation):
        operation.state = OperationState.REVIEW_REQUIRED
        operation.unknown_since = operation.unknown_since or now
        operation.last_finding = Finding.UNKNOWN
        limit = getattr(settings, "SIDE_EFFECTS_MAX_RECONCILIATIONS", 5)
        if operation.reconciliation_count < limit:
            operation.next_reconcile_at = operation.next_reconcile_at or now
        else:
            operation.next_reconcile_at = None
    else:
        operation.next_reconcile_at = None
        operation.state = (
            OperationState.NOT_ACCEPTED_PROVEN
            if operation.last_finding == Finding.NOT_ACCEPTED_PROVEN
            and has_possible_dispatch(operation)
            else OperationState.HELD
        )


def request_revocation(operation_id, approval_id, actor_id: int, reason_code: str):
    """Withdraw one approval under the same row lock as the final dispatch commit."""
    _enabled()
    if not isinstance(reason_code, str) or reason_code not in ApprovalRevocation.Reason.values:
        raise SideEffectError("Invalid revocation reason")
    with transaction.atomic():
        operation, run, _ = _locked_operation(operation_id, reviewer_id=actor_id)
        actor: Any = get_user_model().objects.get(pk=actor_id)
        if (
            operation.owner_id != actor_id
            or run.workflow.owner_id != actor_id
            or run.billing_owner_id not in (None, actor_id)
            or not actor.has_perm("side_effects.review_externaloperation")
        ):
            raise PermissionDenied("Revocation requires the original owner and reviewer")
        grant = HumanDecision.objects.get(operation=operation, pk=approval_id, reviewer_id=actor_id)
        previous = ApprovalRevocation.objects.filter(approval=grant).first()
        if previous:
            if previous.reason_code != reason_code:
                raise RevocationConflict("revocation_conflict")
            return previous, False
        if (
            operation.current_approval_id != grant.pk
            or grant.request_id is not None
            or grant.result != "queued"
            or grant.decision not in {"approve", "retry"}
        ):
            raise RevocationConflict("approval_not_current")

        attempt = operation.attempts.select_for_update().filter(authorization=grant).first()
        phase = operation.state
        now = timezone.now()
        effects = ApprovalRevocation.Effect
        if phase == OperationState.ACCEPTED:
            effect = effects.ACCEPTED
        elif operation.pending_decision_id == grant.pk:
            effect = effects.BLOCKED
            _outcome(operation, "revoked")
            operation.retry_ready = False
            if phase != OperationState.RECONCILING:
                _rest_after_stop(operation, now)
        elif attempt is None:
            raise RevocationConflict("approval_not_current")
        elif (
            phase == OperationState.CLAIMED
            and attempt.worker_token == operation.lease_token
            and attempt.claimed_at is not None
            and attempt.dispatch_authorized_at is None
            and attempt.transport_outcome == "pending"
        ):
            effect = effects.BLOCKED
            _stop_claim(operation, attempt, "approval_revoked", now)
            _rest_after_stop(operation, now)
        elif attempt.dispatch_authorized_at is not None:
            effect = effects.DISPATCHED
        elif attempt.transport_outcome == "not_sent":
            effect = effects.BLOCKED
        else:
            effect = effects.UNCERTAIN

        # A lookup completed before withdrawal may have observed an empty
        # intent while a sender was still paused after its commit. Preserve
        # the raw observation but do not advertise it as a final refusal.
        if operation.last_finding == Finding.NOT_ACCEPTED_PROVEN and _late_effect_possible(
            operation
        ):
            operation.last_finding = Finding.UNKNOWN
            operation.unknown_since = operation.unknown_since or now
            # Preserve a local hold or live lookup. Only a stale terminal
            # refusal needs to re-enter the bounded observation queue.
            if phase == OperationState.NOT_ACCEPTED_PROVEN:
                _rest_after_stop(operation, now)

        # Never clear a live observation lease, or overwrite a provider receipt.
        operation.retry_ready = False
        _save(
            operation,
            reason_code=TransitionReason.REVOCATION_REQUESTED,
            decision_id=grant.pk,
            attempt_id=attempt.pk if attempt else None,
        )
        event = ApprovalRevocation.objects.create(
            operation=operation,
            approval=grant,
            actor=actor,
            requested_at=now,
            reason_code=reason_code,
            attempt=attempt,
            phase_at_request=phase,
            local_effect=effect,
            state_version=operation.state_version,
        )
        return event, True


def _expire(operation: ExternalOperation, now: datetime) -> bool:
    if operation.state not in {
        OperationState.CLAIMED,
        OperationState.DISPATCHING,
        OperationState.RECONCILING,
    }:
        return False
    if operation.lease_expires_at and operation.lease_expires_at > now:
        return False
    if operation.state == OperationState.CLAIMED:
        attempt = operation.attempts.select_for_update().get(
            worker_token=operation.lease_token,
            attempt_no=operation.attempt_count,
            transport_outcome="pending",
            claimed_at__isnull=False,
            dispatch_authorized_at=None,
        )
        _stop_claim(operation, attempt, "claim_expired", now)
        _rest_after_stop(operation, now)
        _save(
            operation,
            reason_code=TransitionReason.LEASE_EXPIRED,
            decision_id=attempt.authorization_id,
            attempt_id=attempt.pk,
        )
        return True
    if operation.state == OperationState.DISPATCHING:
        ExternalAttempt.objects.filter(
            operation=operation, worker_token=operation.lease_token, transport_outcome="pending"
        ).update(transport_outcome="unknown", response_at=now, error_kind="lease_expired")
    operation.state = OperationState.OUTCOME_UNKNOWN
    operation.last_finding = Finding.UNKNOWN
    operation.unknown_since = operation.unknown_since or now
    operation.retry_ready = False
    operation.next_reconcile_at = now
    _clear_lease(operation)
    _save(operation, reason_code=TransitionReason.LEASE_EXPIRED)
    return True


def expire_to_unknown(operation_id) -> ExternalOperation:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        _expire(operation, timezone.now())
        return operation


def hold_for_provider_change(
    operation_id, *, if_available: ClaimGuard | None = None
) -> ExternalOperation:
    """Configuration rebinding cannot turn a different provider's absence into proof."""
    _enabled()
    with transaction.atomic():
        operation = _locked_observation(operation_id, if_available)
        now = timezone.now()
        if operation.state == OperationState.ACCEPTED:
            return operation
        if (
            operation.lease_token
            and operation.lease_expires_at
            and operation.lease_expires_at > now
        ):
            return operation
        _expire(operation, now)
        operation.state = OperationState.HELD
        operation.retry_ready = False
        operation.next_reconcile_at = None
        _clear_lease(operation)
        _outcome(operation, "denied")
        _save(operation, reason_code=TransitionReason.PROVIDER_BINDING_CHANGED)
        return operation


def _lease(operation: ExternalOperation) -> None:
    operation.lease_token = uuid.uuid4()
    operation.lease_expires_at = timezone.now() + timedelta(
        seconds=float(getattr(settings, "SIDE_EFFECTS_LEASE_SECONDS", 30))
    )


def _spent_attempts(operation: ExternalOperation) -> int:
    # Only explicitly stopped attempts are free. Never refund a timeout/unknown.
    return operation.attempt_count - operation.attempts.filter(transport_outcome="not_sent").count()


def dispatch_budget_exhausted(operation: ExternalOperation) -> bool:
    """Use the same budget for review advice and the locked claim decision."""
    limit = int(getattr(settings, "SIDE_EFFECTS_MAX_ATTEMPTS", 3))
    return operation.attempt_count >= limit and _spent_attempts(operation) >= limit


def claim_dispatch(
    operation_id, *, expected_version: int | None = None, if_available: ClaimGuard | None = None
) -> DispatchClaim | None:
    _enabled()
    with transaction.atomic():
        operation, run, workspace = _locked_operation(operation_id, nowait=if_available is not None)
        if if_available is not None and not if_available(operation):
            raise StateConflict()
        _expire(operation, timezone.now())
        if expected_version is not None and operation.state_version != expected_version:
            raise StateConflict()
        grant = operation.pending_decision
        initial = operation.state == OperationState.INTENT_RECORDED
        if initial:
            if grant is None:
                if (
                    operation.requires_initial_approval
                    or operation.attempt_count
                    or operation.current_approval_id
                    or operation.revocations.exists()
                ):
                    return None
            elif grant.decision != "approve" or has_possible_dispatch(operation):
                return None
        elif (
            operation.state != OperationState.RETRY_AUTHORIZED
            or not operation.retry_ready
            or not grant
        ):
            return None

        access_denial = _dispatch_access_denial(operation, run, workspace)
        if access_denial:
            _hold_access(operation, access_denial)
            return None
        if grant is not None:
            if not _grant_matches(operation, grant) or not (
                _reviewer_current(operation, grant) if initial else _retry_safe(operation, grant)
            ):
                operation.retry_ready = False
                operation.state = OperationState.REVIEW_REQUIRED
                _outcome(operation, "denied")
                _save(operation, reason_code=TransitionReason.RETRY_DENIED, decision_id=grant.pk)
                return None
        if not _owner_current(operation):
            operation.state = OperationState.HELD
            operation.retry_ready = False
            operation.next_reconcile_at = None
            _outcome(operation, "denied")
            _save(operation, reason_code=TransitionReason.OWNER_AUTHORIZATION_CHANGED)
            return None
        if dispatch_budget_exhausted(operation):
            operation.state = OperationState.HELD
            operation.retry_ready = False
            _outcome(operation, "denied")
            _save(operation, reason_code=TransitionReason.DISPATCH_BUDGET_EXHAUSTED)
            return None
        _lease(operation)
        now = timezone.now()
        if (
            operation.idempotency_expires_at is None
            and operation.supports_idempotent_dispatch
            and not has_possible_dispatch(operation)
        ):
            operation.idempotency_expires_at = now + timedelta(
                seconds=operation.idempotency_window_seconds
            )
        operation.attempt_count += 1
        # Preserve the legacy path only for an unreviewed initial intent.
        operation.state = OperationState.CLAIMED if grant else OperationState.DISPATCHING
        operation.access_hold_reason = ""
        operation.retry_ready = False
        attempt = ExternalAttempt.objects.create(
            operation=operation,
            attempt_no=operation.attempt_count,
            worker_token=operation.lease_token,
            authorization=grant,
            claimed_at=now,
        )
        _outcome(operation, "applied")
        _save(
            operation,
            reason_code=TransitionReason.DISPATCH_CLAIMED,
            decision_id=attempt.authorization_id,
            attempt_id=attempt.pk,
        )
        return _claim(operation, attempt.id)


def _live_dispatch(operation, token, state):
    return (
        operation.state == state
        and operation.lease_token == token
        and operation.lease_expires_at is not None
        and operation.lease_expires_at > timezone.now()
    )


def _deny_dispatch(operation, attempt, error_kind, access_denial=None):
    now = timezone.now()
    _stop_claim(operation, attempt, error_kind, now)
    if access_denial:
        _hold_access(operation, access_denial)
        return
    if attempt.authorization is not None:
        HumanDecision.objects.create(
            operation=operation,
            reviewer_id=attempt.authorization.reviewer_id,
            decision=attempt.authorization.decision,
            reason="Authorization or evidence was no longer current at the dispatch guard",
            expected_state_version=operation.state_version,
            result="denied",
            applied_at=now,
        )
    operation.state = OperationState.REVIEW_REQUIRED
    operation.next_reconcile_at = None
    _save(
        operation,
        reason_code=TransitionReason.DISPATCH_GUARD_DENIED,
        decision_id=attempt.authorization_id,
        attempt_id=attempt.pk,
    )


def is_dispatch_current(operation_id, token) -> bool:
    """Legacy final guard. It can never authorize a human-approved attempt."""
    _enabled()
    if not connection.get_autocommit():
        raise RuntimeError("Dispatch requires its own committed transaction")
    with transaction.atomic():
        operation, run, workspace = _locked_operation(operation_id)
        if (
            not _live_dispatch(operation, token, OperationState.DISPATCHING)
            or operation.requires_initial_approval
            or operation.current_approval_id is not None
        ):
            return False
        attempt = ExternalAttempt.objects.select_for_update().get(
            operation=operation, worker_token=token
        )
        if attempt.authorization_id or attempt.dispatch_authorized_at or not attempt.claimed_at:
            return False
        denial = _dispatch_access_denial(operation, run, workspace)
        owner = _owner_current(operation)
        if not _live_dispatch(operation, token, OperationState.DISPATCHING):
            return False
        if denial or not owner:
            _deny_dispatch(
                operation,
                attempt,
                "access_policy_denied" if denial else "intent_owner_changed",
                denial,
            )
            return False
        attempt.dispatch_authorized_at = timezone.now()
        attempt.save(update_fields=["dispatch_authorized_at"])
        return True


def begin_dispatch(
    operation_id, attempt_id, token, *, payload: bytes, intent_key: str, provider_binding_hash: str
) -> bool:
    """Commit a single local permission. Reading DISPATCHING never repeats it."""
    from .providers.fake_email import configured_provider_profile

    _enabled()
    if not connection.get_autocommit():
        raise RuntimeError("Dispatch requires its own committed transaction")
    with transaction.atomic(durable=True):
        operation, run, workspace = _locked_operation(operation_id, lock_owner=True)
        if not _live_dispatch(operation, token, OperationState.CLAIMED):
            return False
        attempt = (
            operation.attempts.select_for_update()
            .filter(
                pk=attempt_id,
                attempt_no=operation.attempt_count,
                worker_token=token,
                transport_outcome="pending",
                claimed_at__isnull=False,
                dispatch_authorized_at=None,
            )
            .first()
        )
        if not attempt or not attempt.authorization_id:
            return False
        grant = attempt.authorization
        profile = configured_provider_profile()
        if (
            profile.binding_hash != provider_binding_hash
            or provider_binding_hash != operation.provider_binding_hash
            or profile.provider != operation.provider
            or intent_key != operation.intent_key
            or intent_key != f"{operation.run_id}:{operation.node_id}:tool"
            or not isinstance(payload, bytes)
            or canonical_payload_bytes(operation.payload) != payload
            or hashlib.sha256(payload).hexdigest() != operation.payload_hash
            or operation.recipient_ref != operation.payload.get("recipient_ref")
            or not _grant_matches(operation, grant, claimed=True)
        ):
            return False

        error_kind = ""
        if grant.decision == "approve" and has_possible_dispatch(operation):
            return False
        if _spent_attempts(operation) > int(getattr(settings, "SIDE_EFFECTS_MAX_ATTEMPTS", 3)):
            error_kind = "dispatch_budget_exhausted"
        denial = _dispatch_access_denial(
            operation, run, workspace, authorization_time=grant.created_at
        )
        if denial:
            error_kind = "access_policy_denied"
        elif not _reviewer_current(operation, grant):
            error_kind = "review_authorization_revoked"
        elif grant.decision == "retry" and not _retry_safe(operation, grant):
            error_kind = (
                "idempotency_window_expired"
                if operation.last_finding == Finding.UNKNOWN and operation.last_reconciled_at
                else "provider_evidence_changed"
            )
        # All potentially blocking access checks precede this clock read.
        if not _live_dispatch(operation, token, OperationState.CLAIMED):
            return False
        if error_kind:
            _deny_dispatch(operation, attempt, error_kind, denial)
            return False
        attempt.dispatch_authorized_at = timezone.now()
        attempt.save(update_fields=["dispatch_authorized_at"])
        operation.state = OperationState.DISPATCHING
        _save(
            operation,
            reason_code=TransitionReason.DISPATCH_AUTHORIZED,
            decision_id=grant.pk,
            attempt_id=attempt.pk,
        )
    return True


def heartbeat(operation_id, token) -> bool:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        if (
            operation.lease_token != token
            or not operation.lease_expires_at
            or operation.lease_expires_at <= timezone.now()
            or operation.state
            not in {OperationState.CLAIMED, OperationState.DISPATCHING, OperationState.RECONCILING}
        ):
            return False
        operation.lease_expires_at = timezone.now() + timedelta(
            seconds=float(getattr(settings, "SIDE_EFFECTS_LEASE_SECONDS", 30))
        )
        operation.save(update_fields=["lease_expires_at", "updated_at"])
        return True


def _fenced(operation: ExternalOperation, token, state: OperationState) -> None:
    if (
        operation.state != state
        or operation.lease_token != token
        or not operation.lease_expires_at
        or operation.lease_expires_at <= timezone.now()
    ):
        raise StaleLease("The external operation lease is no longer current")


def _evidence(
    operation: ExternalOperation, finding: ReconciliationFinding, source: str
) -> tuple[ProviderEvidence, bool]:
    if source not in {"dispatch", "reconciliation", "provider", "webhook"}:
        raise SideEffectError("Evidence source is invalid")
    data = {
        "operation": operation,
        "provider": operation.provider,
        "provider_binding_hash": operation.provider_binding_hash,
        "event_type": finding.event_type,
        "finding": finding.finding.value,
        "provider_reference": finding.provider_reference,
        "provider_occurred_at": finding.provider_occurred_at,
        "source": source,
        "is_authoritative": finding.authoritative,
        "completeness_scope": finding.completeness_scope,
    }

    def internal_digest(occurred: datetime | None) -> str:
        fields = {key: value for key, value in data.items() if key != "source"}
        fields["operation"] = str(operation.id)
        fields["provider_occurred_at"] = occurred.isoformat() if occurred else None
        encoded = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    # Provider-supplied byte commitments stay strict. For internally generated
    # digests, the same instant must not depend on the sender's UTC offset.
    occurred = finding.provider_occurred_at
    canonical = occurred.astimezone(UTC) if occurred else None
    digest = finding.evidence_hash or internal_digest(canonical)
    evidence, created = ProviderEvidence.objects.get_or_create(
        provider=operation.provider,
        provider_binding_hash=operation.provider_binding_hash,
        external_event_id=finding.external_event_id,
        defaults={**data, "evidence_hash": digest},
    )
    if not created and any(
        (
            evidence.operation_id != operation.id,
            # A replay of the original pre-UTC observation remains valid.
            evidence.evidence_hash != digest
            and (
                bool(finding.evidence_hash) or evidence.evidence_hash != internal_digest(occurred)
            ),
            evidence.finding != finding.finding.value,
            evidence.provider_reference != finding.provider_reference,
            evidence.provider_occurred_at != canonical,
            evidence.is_authoritative != finding.authoritative,
            evidence.completeness_scope != finding.completeness_scope,
            evidence.event_type != finding.event_type,
        )
    ):
        raise IntentConflict("A provider event identifier has conflicting evidence")
    return evidence, created


def _apply(
    operation: ExternalOperation, finding: ReconciliationFinding, evidence: ProviderEvidence
) -> None:
    operation.last_evidence_at = max(
        filter(None, [operation.last_evidence_at, evidence.observed_at])
    )
    # Keep the raw evidence even when a late request is still possible.
    proven = proven_finding(
        finding,
        late_effect_possible=(
            finding.finding == Finding.NOT_ACCEPTED_PROVEN and _late_effect_possible(operation)
        ),
    )
    # Once positive acceptance is proven, later absence/rejection cannot erase it.
    if operation.state == OperationState.ACCEPTED:
        return
    operation.last_finding = proven
    operation.state = state_for_finding(proven)
    operation.retry_ready = False
    if proven == Finding.ACCEPTED:
        operation.access_hold_reason = ""
        operation.provider_reference = finding.provider_reference
        operation.unknown_since = None
        operation.next_reconcile_at = None
        _outcome(operation, "superseded")
    elif proven == Finding.NOT_ACCEPTED_PROVEN:
        operation.unknown_since = None
        operation.next_reconcile_at = None
    else:
        operation.unknown_since = operation.unknown_since or timezone.now()
        max_reconciliations = int(getattr(settings, "SIDE_EFFECTS_MAX_RECONCILIATIONS", 5))
        operation.next_reconcile_at = (
            (
                timezone.now()
                + timedelta(
                    seconds=float(getattr(settings, "SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS", 5))
                )
            )
            if operation.reconciliation_count < max_reconciliations
            else None
        )
    _clear_lease(operation)


def _require_evidence_review(
    operation: ExternalOperation, attempt: ExternalAttempt | None = None
) -> ExternalOperation:
    """Isolate a conflicting event while holding the fenced operation lock.

    No new evidence is trusted or attached. Even an idempotent provider must
    not inherit a retry grant from a lookup with a conflicting event ID.
    """
    now = timezone.now()
    reason = TransitionReason.PROVIDER_EVIDENCE_CONFLICT
    if attempt is not None:
        attempt.transport_outcome = Finding.UNKNOWN
        attempt.response_at = now
        attempt.error_kind = reason
        attempt.save(update_fields=["transport_outcome", "response_at", "error_kind"])
    decision_id = operation.pending_decision_id
    operation.state = OperationState.REVIEW_REQUIRED
    operation.last_finding = Finding.UNKNOWN
    operation.unknown_since = operation.unknown_since or now
    operation.retry_ready = False
    operation.next_reconcile_at = None
    operation.last_reconciled_at = None
    _clear_lease(operation)
    _outcome(operation, "denied")
    _save(
        operation,
        reason_code=reason,
        attempt_id=attempt.pk if attempt else None,
        decision_id=decision_id,
    )
    return operation


def complete_attempt(operation_id, token, finding: ReconciliationFinding) -> ExternalOperation:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        _fenced(operation, token, OperationState.DISPATCHING)
        attempt = ExternalAttempt.objects.get(operation=operation, worker_token=token)
        try:
            evidence, _ = _evidence(operation, finding, "dispatch")
        except IntentConflict:
            return _require_evidence_review(operation, attempt)
        attempt.response_at = timezone.now()
        attempt.transport_outcome = proven_finding(finding).value
        attempt.provider_reference = finding.provider_reference
        attempt.error_kind = finding.error_kind
        attempt.save(
            update_fields=["response_at", "transport_outcome", "provider_reference", "error_kind"]
        )
        _apply(operation, finding, evidence)
        _save(
            operation,
            reason_code=TransitionReason.DISPATCH_OBSERVED,
            evidence_id=evidence.pk,
        )
        return operation


def record_evidence(
    operation_id, finding: ReconciliationFinding, *, source: str = "provider"
) -> ExternalOperation:
    """Internal trusted-adapter entry point, not a public client evidence API."""
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        evidence, created = _evidence(operation, finding, source)
        if not created:
            # A replayed notification cannot invalidate a later fenced lookup.
            # Live dispatch/reconciliation completions still settle their leases
            # even if the provider returns a previously recorded event ID.
            return operation
        if proven_finding(finding) == Finding.ACCEPTED:
            if operation.state == OperationState.CLAIMED:
                # Evidence settles the intent, but this particular claim
                # demonstrably never crossed the dispatch boundary.
                attempt = operation.attempts.select_for_update().get(
                    attempt_no=operation.attempt_count,
                    worker_token=operation.lease_token,
                    dispatch_authorized_at=None,
                    transport_outcome="pending",
                )
                _stop_claim(operation, attempt, "late_acceptance", timezone.now())
            _apply(operation, finding, evidence)
            # This proves acceptance but does not prove whether a concurrent
            # claim had already reached the network. Retain that distinction.
            ExternalAttempt.objects.filter(operation=operation, transport_outcome="pending").update(
                transport_outcome="acceptance_observed",
                response_at=timezone.now(),
                error_kind="late_acceptance",
            )
        else:
            operation.last_evidence_at = max(
                filter(None, [operation.last_evidence_at, evidence.observed_at])
            )
            # Asynchronous absence/rejection is not the current fenced query.
            # It neither revokes an active lease nor authorizes a later send.
            operation.retry_ready = False
            operation.last_reconciled_at = None
        _save(
            operation,
            reason_code=TransitionReason.PROVIDER_EVIDENCE_OBSERVED,
            evidence_id=evidence.pk,
        )
        return operation


def claim_reconciliation(
    operation_id, *, if_available: ClaimGuard | None = None
) -> ReconciliationClaim | None:
    _enabled()
    with transaction.atomic():
        operation = _locked_observation(operation_id, if_available)
        now = timezone.now()
        _expire(operation, now)
        if operation.state not in {
            OperationState.OUTCOME_UNKNOWN,
            OperationState.REVIEW_REQUIRED,
            OperationState.RETRY_AUTHORIZED,
            OperationState.NOT_ACCEPTED_PROVEN,
        }:
            return None
        requested = operation.pending_decision_id is not None
        maximum = int(getattr(settings, "SIDE_EFFECTS_MAX_RECONCILIATIONS", 5))
        baseline = operation.pending_decision.reconciliation_count_at_request if requested else 0
        if operation.reconciliation_count - baseline >= maximum:
            if requested:
                _outcome(operation, "denied")
            # This also covers the last *automatic* lookup crashing before its
            # result is saved. Leaving its expired due marker would repeatedly
            # select this old row and starve newer intents in small batches.
            if (
                operation.state != OperationState.REVIEW_REQUIRED
                or operation.retry_ready
                or operation.next_reconcile_at is not None
                or requested
            ):
                operation.state = OperationState.REVIEW_REQUIRED
                operation.retry_ready = False
                operation.next_reconcile_at = None
                _clear_lease(operation)
                _save(operation, reason_code=TransitionReason.RECONCILIATION_BUDGET_EXHAUSTED)
            return None
        if not requested and operation.next_reconcile_at and operation.next_reconcile_at > now:
            return None
        operation.state = OperationState.RECONCILING
        operation.retry_ready = False
        operation.reconciliation_count += 1
        _lease(operation)
        _save(operation, reason_code=TransitionReason.RECONCILIATION_CLAIMED)
        return _claim(operation)


def apply_reconciliation(operation_id, token, finding: ReconciliationFinding) -> ExternalOperation:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        _fenced(operation, token, OperationState.RECONCILING)
        try:
            evidence, _ = _evidence(operation, finding, "reconciliation")
        except IntentConflict:
            return _require_evidence_review(operation)
        _apply(operation, finding, evidence)
        operation.last_reconciled_at = timezone.now()
        if operation.pending_decision_id and operation.pending_decision.decision == "reconcile":
            _outcome(operation, "applied")
        _save(
            operation,
            reason_code=TransitionReason.RECONCILIATION_OBSERVED,
            evidence_id=evidence.pk,
        )
        return operation


def _owner_current(operation: ExternalOperation) -> bool:
    if not get_user_model().objects.filter(pk=operation.owner_id, is_active=True).exists():
        return False
    run = WorkflowRun.objects.select_related("workflow").get(pk=operation.run_id)
    return run.workflow.owner_id == operation.owner_id and run.billing_owner_id in (
        None,
        operation.owner_id,
    )


def _reviewer_current(operation: ExternalOperation, request: HumanDecision) -> bool:
    from src.accounts.revocation import account_was_revoked

    reviewer: Any = get_user_model().objects.filter(pk=request.reviewer_id, is_active=True).first()
    if (
        reviewer is None
        or not reviewer.has_perm("side_effects.review_externaloperation")
        or operation.owner_id != request.reviewer_id
        or (
            request.decision in {"approve", "retry"}
            and account_was_revoked(reviewer.pk, issued_at=request.created_at)
        )
    ):
        return False
    return _owner_current(operation)


def _retry_safe(operation: ExternalOperation, request: HumanDecision) -> bool:
    if (
        request is None
        or request.decision != "retry"
        or operation.last_reconciled_at is None
        or operation.last_reconciled_at < request.created_at
        or operation.reconciliation_count <= request.reconciliation_count_at_request
        or operation.current_approval_id != request.pk
        or ApprovalRevocation.objects.filter(approval=request).exists()
        or revocation_blocks_retry(operation)
        # A retry may have been prepared from an unsafe negative lookup
        # before this worker was upgraded. Recheck under the operation lock.
        or (
            operation.last_finding == Finding.NOT_ACCEPTED_PROVEN
            and _late_effect_possible(operation)
        )
    ):
        return False
    if not _reviewer_current(operation, request):
        return False
    now = timezone.now()
    if operation.last_finding == Finding.UNKNOWN:
        from .providers.fake_email import REQUEST_TIMEOUT_SECONDS

        if (
            operation.idempotency_expires_at is None
            or now + timedelta(seconds=REQUEST_TIMEOUT_SECONDS) >= operation.idempotency_expires_at
        ):
            return False
    return safe_retry(
        finding=Finding(operation.last_finding),
        policy=operation.policy,
        supports_idempotent_dispatch=operation.supports_idempotent_dispatch,
        idempotency_expires_at=operation.idempotency_expires_at,
        now=now,
    )


def prepare_authorized_retry(
    operation_id, *, if_available: ClaimGuard | None = None
) -> ExternalOperation:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update(
            nowait=if_available is not None
        ).get(pk=operation_id)
        if if_available is not None and not if_available(operation):
            raise StateConflict()
        if (
            operation.state == OperationState.ACCEPTED
            or operation.pending_decision_id is None
            or operation.pending_decision.decision != "retry"
        ):
            return operation
        if operation.state in {
            OperationState.CLAIMED,
            OperationState.DISPATCHING,
            OperationState.RECONCILING,
        }:
            return operation
        if _retry_safe(operation, operation.pending_decision):
            operation.state = OperationState.RETRY_AUTHORIZED
            operation.retry_ready = True
        else:
            operation.state = OperationState.REVIEW_REQUIRED
            operation.retry_ready = False
            _outcome(operation, "denied")
        _save(
            operation,
            reason_code=TransitionReason.RETRY_PREPARED
            if operation.retry_ready
            else TransitionReason.RETRY_DENIED,
        )
        return operation


def queue_decision(
    *, operation_id, reviewer_id: int, decision: str, reason: str, expected_state_version: int
) -> HumanDecision:
    _enabled()
    reviewer: Any = get_user_model().objects.filter(pk=reviewer_id, is_active=True).first()
    if reviewer is None or not reviewer.has_perm("side_effects.review_externaloperation"):
        raise PermissionDenied("External operation reviewer permission is required")
    if (
        decision not in {"approve", "retry", "hold", "reconcile"}
        or not isinstance(reason, str)
        or not 1 <= len(reason.strip()) <= 512
        or type(expected_state_version) is not int
        or expected_state_version < 0
    ):
        raise SideEffectError("Review requires a valid decision, reason and state version")
    conflict = False
    with transaction.atomic():
        operation, run, workspace = _locked_operation(operation_id, reviewer_id=reviewer_id)
        reviewer = get_user_model().objects.get(pk=reviewer_id)
        if (
            not reviewer.has_perm("side_effects.review_externaloperation")
            or operation.owner_id != reviewer_id
            or run.workflow.owner_id != reviewer_id
            or run.billing_owner_id not in (None, reviewer_id)
        ):
            raise PermissionDenied("Review requires the owned workflow operation")
        access_denial = (
            _dispatch_access_denial(operation, run, workspace, authorization_time=timezone.now())
            if decision in {"approve", "retry"}
            else None
        )
        if operation.state_version != expected_state_version:
            result = "stale"
            conflict = True
        elif (
            access_denial
            or (decision == "approve" and not can_approve(operation))
            or (decision == "retry" and revocation_blocks_retry(operation))
            or (
                decision in {"retry", "reconcile"}
                and (operation.requires_initial_approval or operation.revocations.exists())
                and not has_possible_dispatch(operation)
            )
            or operation.state == OperationState.ACCEPTED
            or operation.state
            in {
                OperationState.CLAIMED,
                OperationState.DISPATCHING,
                OperationState.RECONCILING,
            }
        ):
            result = "denied"
        else:
            result = "held" if decision == "hold" else "queued"
        row = HumanDecision.objects.create(
            operation=operation,
            reviewer=reviewer,
            decision=decision,
            reason=reason.strip(),
            expected_state_version=expected_state_version,
            reconciliation_count_at_request=operation.reconciliation_count,
            result=result,
            applied_at=timezone.now() if result != "queued" else None,
        )
        if result in {"held", "queued"}:
            _outcome(operation, "superseded")
            operation.retry_ready = False
            _clear_lease(operation)
            if decision == "hold":
                operation.state = OperationState.HELD
                operation.next_reconcile_at = None
            else:
                if decision in {"approve", "retry"}:
                    operation.access_hold_reason = ""
                    operation.current_approval = row
                operation.pending_decision = row
                operation.state = {
                    "approve": OperationState.INTENT_RECORDED,
                    "retry": OperationState.RETRY_AUTHORIZED,
                    "reconcile": OperationState.OUTCOME_UNKNOWN,
                }[decision]
                operation.next_reconcile_at = None if decision == "approve" else timezone.now()
            _save(
                operation,
                reason_code=TransitionReason.REVIEW_HOLD
                if decision == "hold"
                else TransitionReason.REVIEW_QUEUED,
                decision_id=row.pk,
            )
    if conflict:
        raise StateConflict(decision_id=row.id)
    return row
