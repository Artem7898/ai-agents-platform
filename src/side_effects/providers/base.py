"""Typed observations about an external effect, separate from local completion.

An empty provider search is UNKNOWN. Neither a lease timeout nor a human click
can turn absence of evidence into proof that a provider did not accept a request.
"""

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class Finding(StrEnum):
    ACCEPTED = "accepted"
    NOT_ACCEPTED_PROVEN = "not_accepted_proven"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    supports_idempotent_dispatch: bool = False
    idempotency_window_seconds: float = 0

    def __post_init__(self):
        if type(self.supports_idempotent_dispatch) is not bool:
            raise ValueError("Provider capabilities require an explicit boolean")
        if not 0 <= self.idempotency_window_seconds <= 86400:
            raise ValueError("Provider idempotency window is outside the supported bounds")
        if self.supports_idempotent_dispatch != (self.idempotency_window_seconds > 0):
            raise ValueError("Idempotent dispatch requires a positive documented window")


@dataclass(frozen=True, slots=True)
class ReconciliationFinding:
    finding: Finding
    provider_reference: str | None = None
    evidence_hash: str = ""
    authoritative: bool = False
    completeness_scope: str = "none"
    external_event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    event_type: str = "observation"
    provider_occurred_at: datetime | None = None
    error_kind: str = ""

    def __post_init__(self):
        if not isinstance(self.finding, Finding):
            raise ValueError("Provider finding must use the typed finding enum")
        if type(self.authoritative) is not bool:
            raise ValueError("Authoritative evidence requires an explicit boolean")
        if self.completeness_scope not in {"none", "intent"}:
            raise ValueError("Evidence completeness must refer to the exact intent")
        if not isinstance(self.external_event_id, str):
            raise ValueError("Provider event identifiers must be bounded opaque identifiers")
        for value in (self.provider_reference, self.external_event_id):
            if value is not None and (
                not isinstance(value, str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value) is None
            ):
                raise ValueError("Provider references must be bounded opaque identifiers")
        if self.evidence_hash and re.fullmatch(r"[a-f0-9]{64}", self.evidence_hash) is None:
            raise ValueError("Evidence hashes must be SHA-256 digests")
        if self.event_type not in {
            "observation",
            "accepted",
            "not_accepted",
            "unknown",
            "delivered_to_next_hop",
            "read",
        }:
            raise ValueError("Provider event type is not recognized")
        if self.error_kind and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.error_kind) is None:
            raise ValueError("Provider errors must use safe diagnostic codes")
        if self.provider_occurred_at is not None and (
            not isinstance(self.provider_occurred_at, datetime)
            or self.provider_occurred_at.tzinfo is None
            or self.provider_occurred_at.utcoffset() is None
        ):
            raise ValueError("Provider timestamps must include a timezone")

    @property
    def complete(self) -> bool:
        return self.authoritative and self.completeness_scope == "intent"


class ProviderAdapter(Protocol):
    capabilities: ProviderCapabilities
    binding_hash: str

    async def send(self, *, intent_key: str, payload: bytes) -> ReconciliationFinding: ...

    async def reconcile(
        self,
        *,
        intent_key: str,
        provider_reference: str | None,
        payload_hash: str | None = None,
    ) -> ReconciliationFinding: ...
