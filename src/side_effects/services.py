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
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.utils import timezone
from pydantic import ValidationError

from src.runs.models import OutboxMessage, WorkflowRun

from .models import (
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
    )


def _save(
    operation: ExternalOperation,
    *,
    reason_code: TransitionReason,
    evidence_id=None,
    decision_id=None,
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
        attempt_id=attempt_id,
    )


def _locked_operation(operation_id, *, reviewer_id=None, nowait=False):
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
        decision.created_at if decision and decision.decision == "retry" else operation.created_at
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
        operation, created = ExternalOperation.objects.get_or_create(
            intent_key=intent_key,
            defaults={
                "owner_id": owner_id,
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
    operation.pending_decision = None


def _expire(operation: ExternalOperation, now: datetime) -> bool:
    if operation.state not in {OperationState.DISPATCHING, OperationState.RECONCILING}:
        return False
    if operation.lease_expires_at and operation.lease_expires_at > now:
        return False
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


def claim_dispatch(
    operation_id, *, expected_version: int | None = None, if_available: ClaimGuard | None = None
) -> DispatchClaim | None:
    _enabled()
    with transaction.atomic():
        operation, run, workspace = _locked_operation(operation_id, nowait=if_available is not None)
        if if_available is not None and not if_available(operation):
            raise StateConflict()
        now = timezone.now()
        _expire(operation, now)
        if expected_version is not None and operation.state_version != expected_version:
            raise StateConflict()
        if operation.state == OperationState.INTENT_RECORDED:
            if operation.attempt_count != 0 or operation.pending_decision_id:
                return None
        elif operation.state == OperationState.RETRY_AUTHORIZED:
            if not operation.retry_ready or not operation.pending_decision_id:
                return None
            if not _retry_safe(operation, now):
                operation.retry_ready = False
                operation.state = OperationState.REVIEW_REQUIRED
                _outcome(operation, "denied")
                _save(operation, reason_code=TransitionReason.RETRY_DENIED)
                return None
        else:
            return None
        access_denial = _dispatch_access_denial(operation, run, workspace)
        if access_denial:
            _hold_access(operation, access_denial)
            return None
        now = timezone.now()
        if operation.state == OperationState.RETRY_AUTHORIZED and not _retry_safe(operation, now):
            operation.retry_ready = False
            operation.state = OperationState.REVIEW_REQUIRED
            _outcome(operation, "denied")
            _save(operation, reason_code=TransitionReason.RETRY_DENIED)
            return None
        if not _owner_current(operation):
            operation.state = OperationState.HELD
            operation.retry_ready = False
            operation.next_reconcile_at = None
            _outcome(operation, "denied")
            _save(operation, reason_code=TransitionReason.OWNER_AUTHORIZATION_CHANGED)
            return None
        policy_not_sent = ExternalAttempt.objects.filter(
            operation=operation, transport_outcome="not_sent", error_kind="access_policy_denied"
        ).count()
        if operation.attempt_count - policy_not_sent >= int(
            getattr(settings, "SIDE_EFFECTS_MAX_ATTEMPTS", 3)
        ):
            operation.state = OperationState.HELD
            _outcome(operation, "denied")
            _save(operation, reason_code=TransitionReason.DISPATCH_BUDGET_EXHAUSTED)
            return None
        _lease(operation)
        if operation.attempt_count == 0 and operation.supports_idempotent_dispatch:
            operation.idempotency_expires_at = now + timedelta(
                seconds=operation.idempotency_window_seconds
            )
        operation.attempt_count += 1
        operation.state = OperationState.DISPATCHING
        operation.access_hold_reason = ""
        operation.retry_ready = False
        attempt = ExternalAttempt.objects.create(
            operation=operation,
            attempt_no=operation.attempt_count,
            worker_token=operation.lease_token,
            authorization=operation.pending_decision,
        )
        _outcome(operation, "applied")
        _save(
            operation,
            reason_code=TransitionReason.DISPATCH_CLAIMED,
            decision_id=attempt.authorization_id,
        )
        return _claim(operation, attempt.id)


def is_dispatch_current(operation_id, token) -> bool:
    _enabled()
    with transaction.atomic():
        operation, run, workspace = _locked_operation(operation_id)
        now = timezone.now()
        if (
            operation.state != OperationState.DISPATCHING
            or operation.lease_token != token
            or not operation.lease_expires_at
            or operation.lease_expires_at <= now
        ):
            return False
        attempt = ExternalAttempt.objects.select_related("authorization").get(
            operation=operation, worker_token=token
        )
        access_denial = _dispatch_access_denial(operation, run, workspace)
        if access_denial:
            attempt.transport_outcome = "not_sent"
            attempt.error_kind = "access_policy_denied"
            attempt.response_at = timezone.now()
            attempt.save(update_fields=["transport_outcome", "error_kind", "response_at"])
            _hold_access(operation, access_denial)
            return False
        # Entitlement/billing serialization can cross the side-effect lease or
        # provider idempotency boundary. A pre-lock clock is not send authority.
        now = timezone.now()
        if not operation.lease_expires_at or operation.lease_expires_at <= now:
            return False
        error_kind = ""
        if attempt.authorization is None and not _owner_current(operation):
            error_kind = "intent_owner_changed"
        if attempt.authorization is not None and not _reviewer_current(
            operation, attempt.authorization
        ):
            error_kind = "review_authorization_revoked"
        if attempt.authorization is not None and (
            operation.last_reconciled_at is None
            or operation.last_reconciled_at < attempt.authorization.created_at
        ):
            # A later observation can invalidate the fresh lookup after the
            # retry claim but before this final local network guard.
            error_kind = "provider_evidence_changed"
        if attempt.authorization is not None and operation.last_finding == Finding.UNKNOWN:
            from .providers.fake_email import REQUEST_TIMEOUT_SECONDS

            if (
                operation.idempotency_expires_at is None
                or now + timedelta(seconds=REQUEST_TIMEOUT_SECONDS)
                >= operation.idempotency_expires_at
            ):
                error_kind = "idempotency_window_expired"
        if error_kind:
            attempt.transport_outcome = "not_sent"
            attempt.error_kind = error_kind
            attempt.response_at = now
            attempt.save(update_fields=["transport_outcome", "error_kind", "response_at"])
            if attempt.authorization is not None:
                HumanDecision.objects.create(
                    operation=operation,
                    reviewer_id=attempt.authorization.reviewer_id,
                    decision="retry",
                    reason="Authorization or evidence was no longer current at the dispatch guard",
                    expected_state_version=operation.state_version,
                    result="denied",
                    applied_at=now,
                )
            operation.state = OperationState.REVIEW_REQUIRED
            operation.retry_ready = False
            operation.next_reconcile_at = None
            _clear_lease(operation)
            _save(
                operation,
                reason_code=TransitionReason.DISPATCH_GUARD_DENIED,
                decision_id=attempt.authorization_id,
            )
            return False
        return True


def heartbeat(operation_id, token) -> bool:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        if (
            operation.lease_token != token
            or not operation.lease_expires_at
            or operation.lease_expires_at <= timezone.now()
            or operation.state not in {OperationState.DISPATCHING, OperationState.RECONCILING}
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
) -> ProviderEvidence:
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
    fingerprint = {key: value for key, value in data.items() if key != "source"}
    digest = (
        finding.evidence_hash
        or hashlib.sha256(
            json.dumps(
                {
                    **fingerprint,
                    "operation": str(operation.id),
                    "provider_occurred_at": finding.provider_occurred_at.isoformat()
                    if finding.provider_occurred_at
                    else None,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    )
    evidence, created = ProviderEvidence.objects.get_or_create(
        provider=operation.provider,
        provider_binding_hash=operation.provider_binding_hash,
        external_event_id=finding.external_event_id,
        defaults={**data, "evidence_hash": digest},
    )
    if not created and any(
        (
            evidence.operation_id != operation.id,
            evidence.evidence_hash != digest,
            evidence.finding != finding.finding.value,
            evidence.provider_reference != finding.provider_reference,
            evidence.is_authoritative != finding.authoritative,
            evidence.completeness_scope != finding.completeness_scope,
            evidence.event_type != finding.event_type,
        )
    ):
        raise IntentConflict("A provider event identifier has conflicting evidence")
    return evidence


def _apply(
    operation: ExternalOperation, finding: ReconciliationFinding, *, source: str
) -> ProviderEvidence:
    evidence = _evidence(operation, finding, source)
    operation.last_evidence_at = max(
        filter(None, [operation.last_evidence_at, evidence.observed_at])
    )
    proven = proven_finding(finding)
    # Once positive acceptance is proven, later absence/rejection cannot erase it.
    if operation.state == OperationState.ACCEPTED:
        return evidence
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
    return evidence


def complete_attempt(operation_id, token, finding: ReconciliationFinding) -> ExternalOperation:
    _enabled()
    with transaction.atomic():
        operation = ExternalOperation.objects.select_for_update().get(pk=operation_id)
        _fenced(operation, token, OperationState.DISPATCHING)
        attempt = ExternalAttempt.objects.get(operation=operation, worker_token=token)
        attempt.response_at = timezone.now()
        attempt.transport_outcome = proven_finding(finding).value
        attempt.provider_reference = finding.provider_reference
        attempt.error_kind = finding.error_kind
        attempt.save(
            update_fields=["response_at", "transport_outcome", "provider_reference", "error_kind"]
        )
        evidence = _apply(operation, finding, source="dispatch")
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
        if proven_finding(finding) == Finding.ACCEPTED:
            evidence = _apply(operation, finding, source=source)
            # This proves acceptance but does not prove whether a concurrent
            # claim had already reached the network. Retain that distinction.
            ExternalAttempt.objects.filter(operation=operation, transport_outcome="pending").update(
                transport_outcome="acceptance_observed",
                response_at=timezone.now(),
                error_kind="late_acceptance",
            )
        else:
            evidence = _evidence(operation, finding, source)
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
        evidence = _apply(operation, finding, source="reconciliation")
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
            request.decision == "retry"
            and account_was_revoked(reviewer.pk, issued_at=request.created_at)
        )
    ):
        return False
    return _owner_current(operation)


def _retry_safe(operation: ExternalOperation, now: datetime) -> bool:
    request = operation.pending_decision
    if (
        request is None
        or request.decision != "retry"
        or operation.last_reconciled_at is None
        or operation.last_reconciled_at < request.created_at
    ):
        return False
    if not _reviewer_current(operation, request):
        return False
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
        if operation.state in {OperationState.DISPATCHING, OperationState.RECONCILING}:
            return operation
        if _retry_safe(operation, timezone.now()):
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
        decision not in {"retry", "hold", "reconcile"}
        or not isinstance(reason, str)
        or not 1 <= len(reason.strip()) <= 512
        or type(expected_state_version) is not int
        or expected_state_version < 0
    ):
        raise SideEffectError("Review requires a valid decision, reason and state version")
    conflict = False
    with transaction.atomic():
        operation, run, workspace = _locked_operation(operation_id, reviewer_id=reviewer_id)
        if (
            operation.owner_id != reviewer_id
            or run.workflow.owner_id != reviewer_id
            or run.billing_owner_id not in (None, reviewer_id)
        ):
            raise PermissionDenied("Review requires the owned workflow operation")
        access_denial = (
            _dispatch_access_denial(operation, run, workspace, authorization_time=timezone.now())
            if decision == "retry"
            else None
        )
        if operation.state_version != expected_state_version:
            result = "stale"
            conflict = True
        elif (
            access_denial
            or operation.state == OperationState.ACCEPTED
            or operation.state
            in {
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
                if decision == "retry":
                    operation.access_hold_reason = ""
                operation.pending_decision = row
                operation.state = (
                    OperationState.RETRY_AUTHORIZED
                    if decision == "retry"
                    else OperationState.OUTCOME_UNKNOWN
                )
                operation.next_reconcile_at = timezone.now()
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
