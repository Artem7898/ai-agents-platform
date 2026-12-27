"""Bounded synthetic payloads and explicit external-result states."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class OperationState(StrEnum):
    INTENT_RECORDED = "intent_recorded"
    CLAIMED = "claimed"
    DISPATCHING = "dispatching"
    ACCEPTED = "accepted"
    OUTCOME_UNKNOWN = "outcome_unknown"
    RECONCILING = "reconciling"
    NOT_ACCEPTED_PROVEN = "not_accepted_proven"
    RETRY_AUTHORIZED = "retry_authorized"
    REVIEW_REQUIRED = "review_required"
    HELD = "held"


class OperationPolicy(StrEnum):
    STRICT = "strict"
    PROVIDER_IDEMPOTENT = "provider_idempotent"


class SyntheticEmailPayload(BaseModel):
    """The pilot cannot carry real addresses, message bodies or credentials."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    recipient_ref: Annotated[
        str, Field(pattern=r"^demo-recipient-[A-Za-z0-9_-]{1,48}$", max_length=64)
    ]
    template_id: Literal["demo_notification_v1"] = "demo_notification_v1"
    correlation_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", max_length=64)]


# Providers own the wire contract. These are exported here for callers that
# otherwise need only domain schemas; no ORM/network imports are introduced.
from .providers.base import Finding, ReconciliationFinding  # noqa: E402

ProviderFinding = ReconciliationFinding

__all__ = [
    "Finding",
    "ReconciliationFinding",
    "ProviderFinding",
    "OperationState",
    "OperationPolicy",
    "SyntheticEmailPayload",
]
