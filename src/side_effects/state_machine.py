"""Pure safety decisions; unknown results never masquerade as rejection."""

from datetime import datetime

from .providers.base import Finding, ReconciliationFinding
from .schemas import OperationPolicy, OperationState


def proven_finding(finding: ReconciliationFinding) -> Finding:
    if finding.finding == Finding.ACCEPTED and finding.authoritative and finding.provider_reference:
        return Finding.ACCEPTED
    if (
        finding.finding == Finding.NOT_ACCEPTED_PROVEN
        and finding.authoritative
        and finding.completeness_scope == "intent"
    ):
        return Finding.NOT_ACCEPTED_PROVEN
    return Finding.UNKNOWN


def safe_retry(
    *,
    finding: Finding,
    policy: str,
    supports_idempotent_dispatch: bool,
    idempotency_expires_at: datetime | None,
    now: datetime,
) -> bool:
    if finding == Finding.ACCEPTED:
        return False
    if finding == Finding.NOT_ACCEPTED_PROVEN:
        return True
    return bool(
        policy == OperationPolicy.PROVIDER_IDEMPOTENT
        and supports_idempotent_dispatch
        and idempotency_expires_at is not None
        and now < idempotency_expires_at
    )


def state_for_finding(finding: Finding) -> OperationState:
    return {
        Finding.ACCEPTED: OperationState.ACCEPTED,
        Finding.NOT_ACCEPTED_PROVEN: OperationState.NOT_ACCEPTED_PROVEN,
        Finding.UNKNOWN: OperationState.REVIEW_REQUIRED,
    }[finding]
