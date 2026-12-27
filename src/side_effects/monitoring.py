"""Advisory operational signals; they never authorize or perform an effect."""

from datetime import datetime, timedelta

from django.conf import settings
from django.db.models import (
    Avg,
    Case,
    Count,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    Max,
    Min,
    OuterRef,
    Q,
    Sum,
    When,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import ExternalOperation, OperationTransition, ProviderEvidence
from .providers.base import Finding
from .schemas import OperationPolicy, OperationState
from .services import late_dispatches

UNRESOLVED = ("outcome_unknown", "reconciling", "retry_authorized", "review_required", "held")
LEASED = ("claimed", "dispatching", "reconciling")


def review_sla_seconds() -> int:
    seconds = getattr(settings, "SIDE_EFFECTS_REVIEW_SLA_SECONDS", 900)
    if type(seconds) is not int or not 1 <= seconds <= 604800:
        raise ValueError("Review SLA must be between one second and seven days")
    return seconds


def has_late_sender(operation: ExternalOperation) -> bool:
    """Advisory only. Operation lists annotate the same predicate in one query."""
    late = getattr(operation, "late_dispatch", None)
    return late if late is not None else late_dispatches(operation.pk).exists()


def unknown_operations(scope, *, expired_by: datetime | None = None):
    # An older worker could clear unknown_since after a negative lookup
    # despite a committed sender. Use the observation time as the SLA anchor
    # for those rows without rewriting their historical state or evidence.
    negative = Q(state=OperationState.NOT_ACCEPTED_PROVEN) | Q(
        state__in=UNRESOLVED, last_finding=Finding.NOT_ACCEPTED_PROVEN
    )
    legacy = negative & Exists(late_dispatches(OuterRef("pk")))
    uncertain = Q(state__in=UNRESOLVED, unknown_since__isnull=False) | legacy
    if expired_by is not None:
        uncertain |= Q(state__in=LEASED, lease_expires_at__lte=expired_by)
    return scope.filter(uncertain).annotate(
        review_started_at=Coalesce(
            "unknown_since",
            Case(When(legacy, then="last_evidence_at"), default="lease_expires_at"),
            "updated_at",
        )
    )


def _age(value, now):
    return max(0, int((now - value).total_seconds())) if value is not None else None


def _seconds(value):
    return value.total_seconds() if value is not None else None


def _resolution_statistics(scope) -> dict:
    initial_history = OperationTransition.objects.filter(
        operation_id=OuterRef("pk"), state_version=0, reason_code="intent_recorded"
    )
    resolved = (
        scope.filter(state="accepted")
        .annotate(recorded_from_start=Exists(initial_history))
        .filter(recorded_from_start=True)
        .annotate(
            recorded_versions=Count("transitions", distinct=True),
            first_recorded_version=Min("transitions__state_version"),
            last_recorded_version=Max("transitions__state_version"),
            acceptance_observed_at=Min(
                "transitions__created_at",
                filter=Q(transitions__to_state="accepted")
                & ~Q(transitions__from_state="accepted")
                & ~Q(transitions__reason_code="baseline_imported"),
            ),
        )
        .filter(
            recorded_versions=F("state_version") + 1,
            first_recorded_version=0,
            last_recorded_version=F("state_version"),
        )
        .annotate(
            resolution_duration=ExpressionWrapper(
                F("acceptance_observed_at") - F("created_at"), output_field=DurationField()
            )
        )
        .filter(resolution_duration__gte=timedelta(0))
    )
    values = resolved.aggregate(
        count=Count("pk"),
        total=Sum("resolution_duration"),
        minimum=Min("resolution_duration"),
        maximum=Max("resolution_duration"),
        mean=Avg("resolution_duration"),
    )
    buckets = [
        {
            "le": bound,
            "count": resolved.filter(resolution_duration__lte=timedelta(seconds=bound)).count(),
        }
        for bound in (30, 300, 3600)
    ]
    buckets.append({"le": "+Inf", "count": values["count"]})
    return {
        "scope": "intent_to_first_acceptance_observation_with_complete_history",
        "count": values["count"],
        "sum": _seconds(values["total"]) or 0,
        "min": _seconds(values["minimum"]),
        "max": _seconds(values["maximum"]),
        "mean": _seconds(values["mean"]),
        "buckets": buckets,
        "accepted_without_measured_history": scope.filter(state="accepted").count()
        - values["count"],
    }


def operation_review_status(operation: ExternalOperation, now: datetime | None = None) -> dict:
    now = now or timezone.now()
    start = operation.unknown_since if operation.state in UNRESOLVED else None
    expired = bool(
        operation.state in LEASED
        and operation.lease_expires_at is not None
        and operation.lease_expires_at <= now
    )
    if (
        start is None
        and (
            operation.state == OperationState.NOT_ACCEPTED_PROVEN
            or operation.state in UNRESOLVED
            and operation.last_finding == Finding.NOT_ACCEPTED_PROVEN
        )
        and has_late_sender(operation)
    ):
        start = operation.last_evidence_at or operation.updated_at
    elif expired:
        start = operation.unknown_since or operation.lease_expires_at
    age = _age(start, now)
    sla = review_sla_seconds()
    return {
        "review_overdue": start is not None and now - start >= timedelta(seconds=sla),
        "review_sla_seconds": sla,
        "review_age_seconds": age,
        "expired_lease": expired,
        "observed_at": now.isoformat(),
    }


def review_scope_metrics(scope, now: datetime | None = None) -> dict:
    """Preserve the caller's owner scope; expose counts without message content."""
    now = now or timezone.now()
    sla = review_sla_seconds()
    reviewable = unknown_operations(scope, expired_by=now)
    oldest = reviewable.aggregate(oldest=Min("review_started_at"))["oldest"]
    policies: dict[str, int] = {}
    for row in scope.values("policy").annotate(count=Count("pk")):
        label = row["policy"] if row["policy"] in set(OperationPolicy) else "other"
        policies[label] = policies.get(label, 0) + row["count"]
    authoritative = ProviderEvidence.objects.filter(
        operation__in=scope,
        is_authoritative=True,
    ).filter(
        Q(finding=Finding.ACCEPTED, provider_reference__isnull=False) & ~Q(provider_reference="")
        | Q(finding=Finding.NOT_ACCEPTED_PROVEN, completeness_scope="intent")
    )
    total = scope.count()
    accepted = scope.filter(
        state="accepted",
        pk__in=authoritative.filter(finding=Finding.ACCEPTED).values("operation_id"),
    ).count()
    rejected = scope.filter(
        ~Exists(late_dispatches(OuterRef("pk"))),
        state="not_accepted_proven",
        pk__in=authoritative.filter(finding=Finding.NOT_ACCEPTED_PROVEN).values("operation_id"),
    ).count()
    unknown = reviewable.count()
    completeness: dict[str, int] = {}
    for row in (
        ProviderEvidence.objects.filter(operation__in=scope)
        .values("completeness_scope")
        .annotate(count=Count("pk"))
    ):
        label = (
            row["completeness_scope"]
            if row["completeness_scope"] in {"none", "intent"}
            else "other"
        )
        completeness[label] = completeness.get(label, 0) + row["count"]
    return {
        "review_overdue_count": reviewable.filter(
            review_started_at__lte=now - timedelta(seconds=sla)
        ).count(),
        "review_sla_seconds": sla,
        "oldest_review_age_seconds": _age(oldest, now),
        "counts_by_policy": policies,
        "authoritative_evidence_count": authoritative.count(),
        "expired_lease_count": scope.filter(state__in=LEASED, lease_expires_at__lte=now).count(),
        "authoritative_resolution_count": accepted + rejected,
        "authoritative_resolution_percent": 100 * (accepted + rejected) / total if total else None,
        "unknown_outcome_count": unknown,
        "unknown_outcome_percent": 100 * unknown / total if total else None,
        "evidence_counts_by_completeness": completeness,
        "reconciliation_count": scope.aggregate(count=Sum("reconciliation_count"))["count"] or 0,
        "resolution_duration_seconds": _resolution_statistics(scope),
    }


def monitor_snapshot(scope=None, *, now: datetime | None = None, limit: int = 100) -> dict:
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Alert limit must be between one and one thousand")
    now = now or timezone.now()
    enabled = bool(getattr(settings, "SIDE_EFFECTS_ENABLED", False))
    result: dict = {
        "schema_version": 1,
        "enabled": enabled,
        "observed_at": now.isoformat(),
        "advisory_only": True,
        "automatic_dispatch": False,
        "alerts": [],
        "alerts_truncated": False,
    }
    if not enabled:
        return result
    scope = ExternalOperation.objects.all() if scope is None else scope
    metrics = review_scope_metrics(scope, now)
    metrics["total"] = scope.count()
    metrics["counts_by_state"] = {}
    for row in scope.values("state").annotate(count=Count("pk")):
        label = row["state"] if row["state"] in set(OperationState) else "other"
        metrics["counts_by_state"][label] = metrics["counts_by_state"].get(label, 0) + row["count"]
    result["metrics"] = metrics
    overdue = unknown_operations(scope, expired_by=now).filter(
        review_started_at__lte=now - timedelta(seconds=metrics["review_sla_seconds"])
    )
    for operation in overdue.order_by("review_started_at", "pk")[:limit]:
        result["alerts"].append(
            {
                "code": "external_operation_review_overdue",
                "operation_id": str(operation.pk),
                "run_id": str(operation.run_id),
                "state": operation.state,
                "policy": operation.policy,
                "age_seconds": _age(getattr(operation, "review_started_at"), now),
                "threshold_seconds": metrics["review_sla_seconds"],
                "last_observed_at": (
                    operation.last_evidence_at.isoformat() if operation.last_evidence_at else None
                ),
                "next_action": "review_or_reconcile_without_blind_resend",
            }
        )
    result["alerts_truncated"] = metrics["review_overdue_count"] > len(result["alerts"])
    return result


def prometheus_text(snapshot: dict) -> str:
    """Low-cardinality metrics only: never label operations, recipients or owners."""
    enabled = int(snapshot["enabled"])
    lines = [
        "# HELP ai_agents_side_effects_enabled Whether the opt-in pilot is enabled.",
        "# TYPE ai_agents_side_effects_enabled gauge",
        f"ai_agents_side_effects_enabled {enabled}",
    ]
    if not enabled:
        return "\n".join(lines) + "\n"
    metrics = snapshot["metrics"]
    lines.extend(
        [
            "# TYPE ai_agents_side_effects_total gauge",
            f"ai_agents_side_effects_total {metrics['total']}",
        ]
    )
    for key, help_text in (
        ("review_overdue_count", "Operations past the configured review SLA."),
        ("review_sla_seconds", "Configured review SLA in seconds."),
        ("oldest_review_age_seconds", "Age of the oldest unresolved review in seconds."),
        ("expired_lease_count", "Dispatch or reconciliation leases past expiry."),
        ("authoritative_evidence_count", "Recorded authoritative findings in the selected scope."),
        (
            "authoritative_resolution_count",
            "Current accepted or non-accepted outcomes with authoritative evidence.",
        ),
        (
            "authoritative_resolution_percent",
            "Share of selected operations with a currently proven outcome.",
        ),
        ("unknown_outcome_count", "Unresolved external outcomes in the selected scope."),
        ("unknown_outcome_percent", "Share of selected operations with an unresolved outcome."),
        ("reconciliation_count", "Recorded reconciliation claims, including recovered attempts."),
    ):
        metric = "ai_agents_side_effects_" + key
        lines.extend([f"# HELP {metric} {help_text}", f"# TYPE {metric} gauge"])
        value = (
            metrics[key] if metrics[key] is not None else ("NaN" if key.endswith("_percent") else 0)
        )
        lines.append(f"{metric} {value}")
    lines.append("# TYPE ai_agents_side_effects_operations gauge")
    for state, count in sorted(metrics["counts_by_state"].items()):
        lines.append(f'ai_agents_side_effects_operations{{state="{state}"}} {count}')
    lines.append("# TYPE ai_agents_side_effects_policy_operations gauge")
    for policy, count in sorted(metrics["counts_by_policy"].items()):
        lines.append(f'ai_agents_side_effects_policy_operations{{policy="{policy}"}} {count}')
    lines.append("# TYPE ai_agents_side_effects_evidence_completeness gauge")
    for completeness, count in sorted(metrics["evidence_counts_by_completeness"].items()):
        lines.append(
            f'ai_agents_side_effects_evidence_completeness{{scope="{completeness}"}} {count}'
        )
    histogram = "ai_agents_side_effects_resolution_duration_seconds"
    lines.append(
        f"# HELP {histogram} Intent to first acceptance observation; complete recorded histories only."
    )
    lines.append(f"# TYPE {histogram} histogram")
    durations = metrics["resolution_duration_seconds"]
    for bucket in durations["buckets"]:
        lines.append(f'{histogram}_bucket{{le="{bucket["le"]}"}} {bucket["count"]}')
    lines.extend([f"{histogram}_count {durations['count']}", f"{histogram}_sum {durations['sum']}"])
    return "\n".join(lines) + "\n"
