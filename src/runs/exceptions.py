"""Run coordination errors that must not be turned into node failures."""

from typing import Literal

from src.usage.contracts import retryable_provider_code


class RetryableExecutionError(RuntimeError):
    """Durable handoff after settlement, never a completed node failure."""

    def __init__(
        self,
        category: Literal["llm", "knowledge"],
        code: str,
        *,
        accounted_tokens: int = 0,
        unknown_calls: int = 0,
        response_started: bool = False,
    ):
        # The worker may persist str(error). Never accept vendor text, unknown
        # categories, permanent failures or a partially delivered response.
        allowed = (category == "llm" and retryable_provider_code(code)) or (
            category == "knowledge"
            and code
            in {"connection_error", "timeout", "http_429", "http_502", "http_503", "http_504"}
        )
        if not allowed or response_started:
            raise ValueError("Invalid transport retry signal")
        super().__init__(f"{category}_{code}")
        self.category = category
        self.code = code
        self.accounted_tokens = accounted_tokens
        self.unknown_calls = unknown_calls
        self.response_started = response_started


class ExecutionLeaseLost(RuntimeError):
    """A stale worker attempted to write after its lease was replaced/expired."""


class RunStateConflict(RuntimeError):
    """The requested state transition is not legal."""


class CancellationRequested(RuntimeError):
    """An owner requested cancellation while execution was in progress."""
