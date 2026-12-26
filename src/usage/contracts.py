"""Transport-facing values; these contain no provider credentials or content."""

import re
from dataclasses import dataclass
from uuid import UUID

_QUOTA_DENIALS = frozenset(
    {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active", "quota_exceeded"}
)


def provider_quota_denied(code: object, error_type: object) -> bool:
    """A hard quota marker in either structured field overrides temporary rate limiting."""
    return any(isinstance(value, str) and value in _QUOTA_DENIALS for value in (code, error_type))


def retryable_provider_code(code: str) -> bool:
    # Use the same closed set for local retries and durable handoff, including
    # when a fallback rewraps the exception with accumulated usage.
    return code in {"connection_error", "timeout", "http_408", "http_409", "http_429"} or (
        re.fullmatch(r"http_5[0-9]{2}", code) is not None
    )


@dataclass(frozen=True)
class InvocationContext:
    run_id: UUID
    node_id: str
    logical_call: int
    execution_token: UUID | None = None
    # The worker derives this from authorized workspace access and the frozen workflow.
    mask_contacts: bool = False


@dataclass(frozen=True)
class Reservation:
    id: UUID
    reserved_tokens: int
    attempt: int


class QuotaExceeded(ValueError):
    def __init__(self, invocation_id: UUID, *, scope: str = "owner"):
        self.invocation_id = invocation_id
        message = (
            "Run token budget exceeded"
            if scope == "run"
            else "The owner's subscription does not authorize this LLM call"
            if scope == "billing"
            else "The owner's LLM quota has been exhausted"
        )
        super().__init__(message)
