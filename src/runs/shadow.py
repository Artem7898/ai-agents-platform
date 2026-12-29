"""Read-only comparison over the same observed event prefix for both policies."""

from dataclasses import dataclass, field
from typing import Any, Literal, get_args
from uuid import UUID

from django.db.models import F, Q
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from src.runs.executor import evaluate_condition
from src.runs.models import RunEvent, WorkflowRun
from src.runs.schemas import EventType, RunStatus
from src.usage.models import LLMInvocation
from src.workflows.schemas import ConditionPredicate, ExecutionLimits, NodeKind

Decision = Literal["allow", "review", "deny"]
Limit = Literal[
    "max_steps", "max_tool_calls", "max_tokens", "max_tool_repairs", "max_output_repairs"
]
_LLM_EVENTS = {
    "llm.reserved",
    "llm.dispatched",
    "llm.finalized",
    "llm.quota_denied",
    "llm.recovery_unknown",
    "llm.reconciled",
}
_ENUMS = {
    "type": {v.value for v in EventType}
    | _LLM_EVENTS
    | {"triage_review_queued", "triage_review_revoked", "triage_manual_review_handed_off", "other"},
    "kind": {v.value for v in NodeKind},
    "status": {v.value for v in RunStatus} | set(LLMInvocation.Status.values),
}
_COUNTERS = {"steps", "tool_calls", "budget_tokens", "dispatched_calls"}
_NUMBERS = {"attempt", "duration_ms", "reserved_tokens", "total_tokens"}
# The journal can include prompts, tool arguments and complete context snapshots.
# Project just these individual JSON keys. Never fetch or emit a payload object.
_KEYS = _NUMBERS | {"invocation_id", "will_retry", "repair_count", "kind", "status", "usage_status"}
_MAX_EVENTS = 100_000


def _number(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _confirmed_non_send(row: dict[str, Any], *, dispatched: bool) -> bool:
    # Automatic recovery can release a pre-dispatch hold without a total key.
    # Legacy rows may also omit status. Reversing a recorded dispatch requires
    # the manual review's explicit JSON null, distinguishable from a missing key.
    if not dispatched:
        return row.get("status") in (None, "cancelled")
    return (
        row.get("status") == "cancelled"
        and row.get("usage_status") == "reconciled"
        and row.get("has_total", "total_tokens" in row) is True
    )


class ShadowRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    when: list[ConditionPredicate] = Field(min_length=1, max_length=8)
    decision: Decision

    @model_validator(mode="after")
    def check_conditions(self):
        for term in self.when:
            choices = _ENUMS.get(term.path)
            if not choices and term.path not in _COUNTERS | _NUMBERS:
                raise ValueError("Unsupported shadow field")
            if term.op in {"exists", "truthy", "falsy"}:
                if term.value is not None:
                    raise ValueError("Unexpected operand")
                continue
            values = term.value if term.op in {"in", "not_in"} else [term.value]
            if not 1 <= len(values) <= 64:
                raise ValueError("Invalid operand count")
            if choices:
                if term.op not in {"eq", "ne", "in", "not_in"} or any(
                    not isinstance(value, str) or value not in choices for value in values
                ):
                    raise ValueError("Expected a supported event label")
            elif not all(_number(value) for value in values):
                raise ValueError("Expected nonnegative integer operands")
        return self


class ShadowPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    limits: dict[Limit, StrictInt] = Field(default_factory=dict)
    rules: list[ShadowRule] = Field(default_factory=list, max_length=32)
    default: Decision = "allow"

    @model_validator(mode="after")
    def validate_limits(self):
        ExecutionLimits.model_validate(self.limits, strict=True)
        return self

    def decide(
        self, facts: dict[str, Any], checks: dict[Limit, int], frozen: ExecutionLimits
    ) -> tuple[Decision, str]:
        for key, amount in checks.items():
            maximum = self.limits[key] if key in self.limits else getattr(frozen, key)
            if amount > maximum:
                return "deny", key
        for index, rule in enumerate(self.rules, 1):
            if all(evaluate_condition(term, facts) for term in rule.when):
                return rule.decision, f"rule_{index}"
        return self.default, "default"


@dataclass
class Observations:
    """Cumulative counts belong to the observed stream, never to simulated decisions."""

    sequence: int = 0
    steps: int = 0
    tool_calls: int = 0
    dispatched_calls: int = 0
    budget_tokens: int = 0
    # Each invocation contributes one estimate or one actual total, including late evidence.
    amounts: dict[UUID, int] = field(default_factory=dict)
    dispatched: set[UUID] = field(default_factory=set)
    # A released reservation (None) and an actual zero-token result are distinct evidence.
    settlements: dict[UUID, int | None] = field(default_factory=dict)

    def counters(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in _COUNTERS}

    def _observe_llm(self, event: str, row: dict[str, Any]) -> int:
        if event == "llm.quota_denied":
            # Compare a requested reservation, but it never became an actual hold.
            if not _number(row.get("reserved_tokens")):
                raise ValueError("Missing reservation")
            return self.budget_tokens + row["reserved_tokens"]
        key = UUID(str(row.get("invocation_id")))
        if event == "llm.reserved":
            if key in self.amounts or not _number(row.get("reserved_tokens")):
                raise ValueError("Invalid reservation")
            self.amounts[key] = row["reserved_tokens"]
            self.budget_tokens += self.amounts[key]
        elif key not in self.amounts:
            raise ValueError("Incomplete reservation history")
        elif event == "llm.dispatched":
            if key in self.dispatched:
                raise ValueError("Duplicate dispatch")
            if key in self.settlements:
                raise ValueError("Dispatch after settlement")
            self.dispatched.add(key)
            self.dispatched_calls += 1
        elif event in {"llm.finalized", "llm.reconciled"}:
            total = row.get("total_tokens")
            if key in self.settlements and self.settlements[key] != total:
                raise ValueError("Conflicting settlement totals")
            if total is None:
                # A dispatched failure may be settled later. Keep the estimate
                # until the journal actually confirms a total or a non-send.
                if key in self.dispatched and event == "llm.finalized":
                    if row.get("usage_status") in ("reported", "reconciled"):
                        raise ValueError("Missing settlement total")
                    return self.budget_tokens
                if event == "llm.reconciled" and not _confirmed_non_send(
                    row, dispatched=key in self.dispatched
                ):
                    raise ValueError("Missing reconciliation evidence")
                total = 0
            if not _number(total):
                raise ValueError("Invalid total")
            self.settlements[key] = row.get("total_tokens")
            self.budget_tokens += total - self.amounts[key]
            self.amounts[key] = total
        return self.budget_tokens

    def advance(self, row: dict[str, Any]) -> tuple[dict[str, Any], dict[Limit, int]]:
        if row["sequence"] != self.sequence + 1 or self.sequence >= _MAX_EVENTS:
            raise ValueError("Incomplete or overlong event history")
        event = row["event_type"] if row["event_type"] in _ENUMS["type"] else "other"
        facts: dict[str, Any] = {"type": event}
        if event == "node_enter":
            kind = row.get("kind")
            if not isinstance(kind, str) or kind not in _ENUMS["kind"]:
                raise ValueError("Missing node kind")
            facts["kind"] = kind
        if event == "status_changed" or event in _LLM_EVENTS:
            status = row.get("status")
            if isinstance(status, str) and status in _ENUMS["status"]:
                facts["status"] = status
        if event == "node_failed" and _number(row.get("duration_ms")):
            facts["duration_ms"] = row["duration_ms"]
        if event in _LLM_EVENTS:
            for key in ("attempt", "reserved_tokens", "total_tokens"):
                if _number(row.get(key)):
                    facts[key] = row[key]

        checks: dict[Limit, int] = {}
        if event == "node_enter":
            self.steps += 1
            checks["max_steps"] = self.steps
        if event == "tool_call" or (event == "node_enter" and facts["kind"] == "tool_exec"):
            self.tool_calls += 1
            checks["max_tool_calls"] = self.tool_calls
        if event in {"tool_validation_failed", "output_validation_failed"}:
            if not _number(row.get("repair_count")) or type(row.get("will_retry")) is not bool:
                raise ValueError("Missing repair evidence")
            # A denied repair did not increment the persisted counter.
            limit = (
                "max_tool_repairs" if event == "tool_validation_failed" else "max_output_repairs"
            )
            checks[limit] = row["repair_count"] + int(not row["will_retry"])
        if event in _LLM_EVENTS:
            projected = self._observe_llm(event, row)
            if event in {"llm.reserved", "llm.quota_denied", "llm.finalized", "llm.reconciled"}:
                checks["max_tokens"] = projected
        self.sequence += 1
        facts.update(self.counters())
        return facts, checks


class ShadowStream:
    """One run per stream. Rebuild counters on resume without reporting the prefix twice."""

    def __init__(self, run_id: UUID, after: int = 0):
        if not 0 <= after <= _MAX_EVENTS:
            raise ValueError("Invalid cursor")
        self.run_id = run_id
        limits = (
            WorkflowRun.objects.filter(pk=run_id, content_erasure__isnull=True)
            .values_list("workflow_snapshot__limits", flat=True)
            .get()
        )
        if limits is None:
            limits = {}
        if not isinstance(limits, dict):
            raise ValueError("Invalid frozen limits")
        # Match WorkflowExecutor._restore, including runs frozen before repairs existed.
        limits.setdefault("max_tool_repairs", 0)
        limits.setdefault("max_output_repairs", 0)
        self.frozen = ExecutionLimits.model_validate(limits, strict=True)
        self.observed = Observations()
        self._incomplete_page = False
        if after:
            for row in self._events().filter(sequence__lte=after).iterator(chunk_size=500):
                self.observed.advance(row)
            if self.observed.sequence != after:
                raise ValueError("Cursor beyond the current stream")

    def _events(self):
        return (
            RunEvent.objects.filter(
                run_id=self.run_id,
                run__content_erasure__isnull=True,
                sequence__gt=self.observed.sequence,
            )
            .order_by("sequence")
            .values(
                "sequence",
                "event_type",
                has_total=Q(payload__has_key="total_tokens"),
                **{k: F(f"payload__{k}") for k in sorted(_KEYS)},
            )
        )

    def compare(
        self, baseline: ShadowPolicy, candidate: ShadowPolicy, *, limit: int, examples: int
    ) -> dict[str, Any]:
        if not 1 <= limit <= 1000 or not 0 <= examples <= 20:
            raise ValueError("Invalid page size")
        if self._incomplete_page:
            raise ValueError("Restart from the last returned cursor after an incomplete page")
        after = self.observed.sequence
        rows = list(self._events()[: limit + 1])
        if (
            not rows
            and not WorkflowRun.objects.filter(
                pk=self.run_id, content_erasure__isnull=True
            ).exists()
        ):
            raise ValueError("The run is no longer available")
        before = dict.fromkeys(get_args(Decision), 0)
        after_counts = before.copy()
        changed = reason_only = 0
        differences = []
        # A failed page may have updated counters for an unreported prefix.
        # Require a restart instead of copying the full ledger on every page.
        self._incomplete_page = True
        for row in rows[:limit]:
            facts, checks = self.observed.advance(row)
            left = baseline.decide(facts, checks, self.frozen)
            right = candidate.decide(facts, checks, self.frozen)
            before[left[0]] += 1
            after_counts[right[0]] += 1
            if left != right:
                if left[0] != right[0]:
                    changed += 1
                else:
                    reason_only += 1
                if len(differences) < examples:
                    differences.append(
                        {
                            "sequence": self.observed.sequence,
                            "type": facts["type"],
                            "baseline": {"decision": left[0], "reason": left[1]},
                            "candidate": {"decision": right[0], "reason": right[1]},
                        }
                    )
        self._incomplete_page = False
        return {
            "run_id": str(self.run_id),
            "after": after,
            "cursor": f"{self.run_id}:{self.observed.sequence}",
            "has_more": len(rows) > limit,
            "processed": self.observed.sequence - after,
            "baseline": before,
            "candidate": after_counts,
            "changed": changed,
            "reason_only": reason_only,
            "differences": differences,
            "counters": self.observed.counters(),
        }
