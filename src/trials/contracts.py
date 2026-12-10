from dataclasses import dataclass
from typing import Any


class TrialPolicyHold(Exception):
    """An access decision that pauses work without losing the durable run."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class AccessGrant:
    workspace: Any = None
    trial: Any = None
    period: Any = None
