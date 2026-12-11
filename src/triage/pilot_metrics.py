"""Aggregate measured ticket handling and label agreement for one owner."""

from collections import Counter
from decimal import Decimal, localcontext
from typing import Annotated, Literal
from uuid import UUID

from django.db.models import Count, Sum
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.runs.models import RunEvent, WorkflowRun
from src.runs.schemas import RunCheckpoint
from src.triage.access import MANUAL_HANDOFF_EVENT
from src.triage.schemas import TicketCategory, TicketClassificationV2, TriageDecisionV2
from src.usage.models import LLMInvocation

Seconds = Annotated[int, Field(ge=0, le=86_400)]
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6, allow_inf_nan=False)]


class MeasuredDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["confirm", "handoff", "reject"]
    category: TicketCategory | None

    @model_validator(mode="after")
    def category_matches_action(self):
        if (self.action == "confirm") != (self.category is not None):
            raise ValueError("Only a confirmation has a category")
        return self


class MeasuredTicket(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    run_id: UUID
    baseline_active_seconds: Seconds
    assisted_active_seconds: Seconds
    expected_decision: MeasuredDecision
    baseline_decision: MeasuredDecision


class PilotEconomics(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    hourly_staff_cost: Money
    baseline_nonlabor_cost_per_ticket: Money
    assisted_nonlabor_cost_per_ticket: Money
    monthly_fixed_cost: Money
    setup_cost: Money
    monthly_ticket_volume: Annotated[int, Field(ge=1, le=1_000_000)]


class PilotMeasurements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tickets: Annotated[list[MeasuredTicket], Field(min_length=1, max_length=1000)]
    economics: PilotEconomics | None = None

    @model_validator(mode="after")
    def distinct_runs(self):
        if len({ticket.run_id for ticket in self.tickets}) != len(self.tickets):
            raise ValueError("A run may only be measured once")
        return self


def _decisions(run, *, manual_handoff):
    snapshots = run.output_schema_snapshots
    schema = snapshots.get("classify") if isinstance(snapshots, dict) else None
    if not isinstance(schema, dict) or (schema.get("id"), schema.get("version")) != (
        "ticket_classification",
        2,
    ):
        raise ValueError("Every measured run must use the frozen V2 ticket schema")
    checkpoint = RunCheckpoint.model_validate(run.checkpoint)
    if run.status == "failed" and manual_handoff and "classify" not in checkpoint.completed:
        return MeasuredDecision(action="handoff", category=None), None
    if run.status != "completed" or not {"classify", "approval"} <= set(checkpoint.completed):
        raise ValueError("Every measured run must have a completed or manually handed-off review")
    recommendation = TicketClassificationV2.model_validate(
        checkpoint.node_states.get("classify", {}).get("result")
    )
    decision = TriageDecisionV2.model_validate(checkpoint.human_inputs.get("approval"))
    actual = MeasuredDecision(action=decision.action, category=decision.category)
    suggested = MeasuredDecision(
        action="confirm" if recommendation.outcome == "classify" else recommendation.outcome,
        category=recommendation.category,
    )
    return actual, suggested


def _money(value):
    return str(value.quantize(Decimal("0.01")))


def _financial_projection(economics, baseline_seconds, assisted_seconds):
    if economics is None:
        return None
    baseline = (
        baseline_seconds / 3600 * economics.hourly_staff_cost
        + economics.baseline_nonlabor_cost_per_ticket
    )
    assisted = (
        assisted_seconds / 3600 * economics.hourly_staff_cost
        + economics.assisted_nonlabor_cost_per_ticket
    )
    monthly_savings = (
        baseline - assisted
    ) * economics.monthly_ticket_volume - economics.monthly_fixed_cost
    return {
        "currency": economics.currency,
        "monthly_ticket_volume": economics.monthly_ticket_volume,
        "baseline_cost_per_ticket": _money(baseline),
        "assisted_cost_per_ticket": _money(assisted),
        "projected_monthly_net_savings": _money(monthly_savings),
        "projected_payback_months": (
            _money(economics.setup_cost / monthly_savings) if monthly_savings > 0 else None
        ),
    }


def _model_costs(owner, run_ids):
    groups = (
        LLMInvocation.objects.filter(owner=owner, run_id__in=run_ids, dispatched_at__isnull=False)
        .values("run_id", "currency")
        .annotate(total=Sum("cost"), attempts=Count("pk"), rated=Count("cost"))
        .order_by()
    )
    totals: dict[str, Decimal] = {}
    rated_attempts: Counter[str] = Counter()
    with_dispatch = set()
    dispatches = 0
    for row in groups:
        with_dispatch.add(row["run_id"])
        dispatches += row["attempts"]
        currency, total = row["currency"], row["total"]
        if currency and total is not None:
            totals[currency] = totals.get(currency, Decimal(0)) + total
            rated_attempts[currency] += row["rated"]
    unpriced = dispatches - sum(rated_attempts.values())
    average = None
    if len(totals) == 1 and not unpriced and len(with_dispatch) == len(run_ids):
        currency, total = next(iter(totals.items()))
        average = {
            "currency": currency,
            "estimate": str((total / len(run_ids)).quantize(Decimal("0.00000001"))),
        }
    return {
        "dispatched_attempts": dispatches,
        "unpriced_attempts": unpriced,
        "complete_estimate_per_ticket": average,
        "recorded_estimate_by_currency": {
            currency: {
                "estimated_total": str(total),
                "priced_attempts": rated_attempts[currency],
            }
            for currency, total in sorted(totals.items())
        },
    }


def summarize_pilot(owner, measurements: PilotMeasurements):
    run_ids = [ticket.run_id for ticket in measurements.tickets]
    runs = WorkflowRun.objects.filter(
        pk__in=run_ids, billing_owner=owner, workflow__owner=owner
    ).in_bulk()
    if len(runs) != len(run_ids):
        raise ValueError("One or more measured runs are unavailable for this owner")
    manual_handoffs = set(
        RunEvent.objects.filter(
            run_id__in=run_ids, event_type=MANUAL_HANDOFF_EVENT, payload__action="handoff"
        ).values_list("run_id", flat=True)
    )
    baseline_errors = assisted_errors = proposals = unchanged = 0
    for ticket in measurements.tickets:
        actual, suggested = _decisions(
            runs[ticket.run_id], manual_handoff=ticket.run_id in manual_handoffs
        )
        baseline_errors += ticket.baseline_decision != ticket.expected_decision
        assisted_errors += actual != ticket.expected_decision
        if suggested is not None:
            proposals += 1
            unchanged += suggested == actual
    count = len(run_ids)
    with localcontext() as context:
        context.prec = 80
        baseline = Decimal(sum(ticket.baseline_active_seconds for ticket in measurements.tickets))
        assisted = Decimal(sum(ticket.assisted_active_seconds for ticket in measurements.tickets))
        return {
            "measured_tickets": count,
            "active_handling_time": {
                "baseline_mean_seconds": _money(baseline / count),
                "assisted_mean_seconds": _money(assisted / count),
                "saved_mean_seconds": _money((baseline - assisted) / count),
                "saved_total_seconds": int(baseline - assisted),
            },
            "routing_errors": {
                "baseline": baseline_errors,
                "assisted": assisted_errors,
                "reduction": baseline_errors - assisted_errors,
                "reduction_percent": (
                    _money(Decimal(baseline_errors - assisted_errors) * 100 / baseline_errors)
                    if baseline_errors
                    else None
                ),
            },
            "recommendations": {
                "validated": proposals,
                "accepted_unchanged": unchanged,
                "accepted_unchanged_percent": (
                    _money(Decimal(unchanged) * 100 / proposals) if proposals else None
                ),
            },
            "model_cost_estimates": _model_costs(owner, run_ids),
            "financial_projection": _financial_projection(
                measurements.economics, baseline / count, assisted / count
            ),
        }
