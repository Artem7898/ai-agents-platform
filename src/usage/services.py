"""Atomic quota admission and settlement, without transactions over provider I/O."""

import copy
import re
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import BigIntegerField, Case, F, Max, Q, QuerySet, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from src.billing.entitlements import (
    lock_current_period,
    lock_invocation_period,
    period_denial,
    reserve_period,
)
from src.runs.exceptions import CancellationRequested, ExecutionLeaseLost, RunStateConflict
from src.runs.models import WorkflowRun
from src.runs.persistence import _append_locked, _assert_lease

from .contracts import InvocationContext, QuotaExceeded, Reservation, retryable_provider_code
from .models import LLMInvocation, LLMRate, OwnerQuota, QuotaWindow

_FINAL_STATUSES = {"succeeded", "failed", "cancelled", "unknown"}
_METRICS = ("prompt_tokens", "completion_tokens", "total_tokens")


def _assert_live_llm_authority(run: WorkflowRun, node_id: str) -> None:
    """Frozen configuration is not a permanent authorization to send data.

    Check fresh records at admission and again immediately before recording a
    physical dispatch. Metadata-only legacy accounting records cannot execute a
    public graph and retain their original frozen billing semantics.
    """
    from django.contrib.auth import get_user_model

    from src.agents.models import Agent
    from src.workflows.models import Workflow

    current_owner = Workflow.objects.values_list("owner_id", flat=True).get(pk=run.workflow_id)
    authority_owner = run.billing_owner_id if run.billing_owner_id is not None else current_owner
    if (
        authority_owner is not None
        and not get_user_model().objects.filter(pk=authority_owner, is_active=True).exists()
    ):
        raise ValueError("Workflow LLM authority is no longer active")
    snapshot = run.workflow_snapshot
    nodes = snapshot.get("nodes") if isinstance(snapshot, dict) else None
    if nodes is None:
        return
    if not isinstance(nodes, list) or (
        run.billing_owner_id is not None and run.billing_owner_id != current_owner
    ):
        raise ValueError("Workflow LLM authority is no longer active")
    matches = [node for node in nodes if isinstance(node, dict) and node.get("id") == node_id]
    if len(matches) != 1 or matches[0].get("kind") != "llm_call":
        raise ValueError("Workflow LLM authority is no longer active")
    try:
        agent_id = UUID(str(matches[0].get("agent_id")))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("Workflow LLM authority is no longer active") from None
    frozen = (
        run.agent_snapshots.get(str(agent_id)) if isinstance(run.agent_snapshots, dict) else None
    )
    if (
        not isinstance(frozen, dict)
        or str(frozen.get("owner_id")) != str(authority_owner)
        or not Agent.objects.filter(pk=agent_id, owner_id=authority_owner, status="active").exists()
    ):
        raise ValueError("Workflow LLM authority is no longer active")


def _usage(values: dict[str, Any] | None) -> dict[str, int | None]:
    values = values if isinstance(values, dict) else {}
    result = {
        field: value if type(value := values.get(field)) is int and 0 <= value < 2**63 else None
        for field in _METRICS
    }
    known_parts = (result["prompt_tokens"] or 0) + (result["completion_tokens"] or 0)
    if result["total_tokens"] is not None and result["total_tokens"] < known_parts:
        result["total_tokens"] = None
    return result


def _safe_identifier(value: str | None, maximum: int, *, fallback=None):
    if value is None:
        return None
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1," + str(maximum) + "}", value):
        return value
    return fallback


def _event(run, invocation, event_type):
    _append_locked(
        run,
        event_type,
        {
            "invocation_id": str(invocation.pk),
            "node_id": invocation.node_id,
            "logical_call": invocation.logical_call,
            "attempt": invocation.attempt,
            "runtime_id": str(invocation.runtime_id) if invocation.runtime_id else None,
            "model_name": invocation.model_name,
            "status": invocation.status,
            "usage_status": invocation.usage_status,
            "reserved_tokens": invocation.reserved_tokens,
            **{field: getattr(invocation, field) for field in _METRICS},
        },
        None,
    )


def _window(quota, now):
    offset = max(0, int((now - quota.created_at).total_seconds()) // quota.period_seconds)
    starts_at = quota.created_at + timedelta(seconds=offset * quota.period_seconds)
    window, _ = QuotaWindow.objects.get_or_create(
        quota=quota,
        starts_at=starts_at,
        defaults={"ends_at": starts_at + timedelta(seconds=quota.period_seconds)},
    )
    return QuotaWindow.objects.select_for_update().get(pk=window.pk)


def _locked(invocation_id):
    # Discover the immutable relationships before locking in the common order.
    reference = LLMInvocation.objects.only(
        "run_id", "quota_window_id", "billing_period_id", "trial_grant_id"
    ).get(pk=invocation_id)
    run = WorkflowRun.objects.select_for_update().get(pk=reference.run_id)
    from src.saas.access import workspace_for_owner

    # Paid attempts also serialize on the workspace before billing locks.
    # Otherwise a paid dispatch can hold the account while a concurrent reserve
    # holds the workspace, each waiting for the other's lock. This is a lock,
    # not an access decision: late settlement must work after account closure.
    workspace_for_owner(run.billing_owner_id, for_update=True)
    trial = _lock_original_trial(reference.trial_grant_id)
    period = lock_invocation_period(reference.billing_period_id)
    window = None
    if reference.quota_window_id:
        quota_id = QuotaWindow.objects.values_list("quota_id", flat=True).get(
            pk=reference.quota_window_id
        )
        OwnerQuota.objects.select_for_update().get(pk=quota_id)
        window = QuotaWindow.objects.select_for_update().get(pk=reference.quota_window_id)
    invocation = LLMInvocation.objects.select_for_update().get(pk=invocation_id)
    return run, period, window, trial, invocation


def _lock_original_trial(grant_id):
    """Settlement locks the original grant even after expiry or feature disable."""
    if grant_id is None:
        return None
    from src.saas.models import Workspace
    from src.trials.models import TrialGrant

    workspace_id = TrialGrant.objects.values_list("workspace_id", flat=True).get(pk=grant_id)
    Workspace.objects.select_for_update().get(pk=workspace_id)
    return TrialGrant.objects.select_for_update().get(pk=grant_id)


def _trial_funding(run, runtime_id):
    """Classify the actual destination, including a physical fallback attempt."""
    from src.runtimes.models import ProviderConnection

    snapshot = run.runtime_snapshots.get(str(runtime_id), {}) if runtime_id else {}
    if isinstance(snapshot, dict) and snapshot.get("profile") == "ollama":
        return "local"
    if (
        runtime_id
        and ProviderConnection.objects.filter(
            runtime_id=runtime_id, owner_id=run.billing_owner_id
        ).exists()
    ):
        return "byok"
    return "platform"


def _trial_reservation(trial, funding, rate, estimated_tokens):
    """Return the bounded denial and conservative, immutable USD cost hold."""
    if trial is None:
        return None, Decimal(0)
    if trial.used_calls + trial.reserved_calls + 1 > trial.call_limit:
        return "trial_call_limit", Decimal(0)
    if trial.used_tokens + trial.reserved_tokens + estimated_tokens > trial.token_limit:
        return "trial_token_limit", Decimal(0)
    if funding != "platform":
        return None, Decimal(0)
    if rate is None or rate.currency != "USD":
        return "trial_rate_required", Decimal(0)
    with localcontext() as context:
        context.prec = 64
        # The transport's estimate includes input and maximum output tokens.
        # Charging all estimated tokens at the higher price avoids assuming an
        # input/output mix that an uncertain provider response cannot establish.
        cost = (
            Decimal(estimated_tokens)
            * max(rate.input_per_million, rate.output_per_million)
            / Decimal(1_000_000)
        )
        if trial.used_platform_cost + trial.reserved_platform_cost + cost > Decimal(
            trial.platform_cost_limit_minor
        ) / Decimal(100):
            return "trial_cost_limit", cost
    return None, cost


def _settle_trial_cost(invocation, trial, *, not_sent=False):
    if trial is None or not invocation.trial_cost_reservation_active:
        return
    cost = Decimal(0) if not_sent else invocation.cost
    if cost is None:
        # A known zero tariff has zero cost even without token components.
        if invocation.input_per_million == 0 and invocation.output_per_million == 0:
            cost = Decimal(0)
        else:
            return
    trial.reserved_platform_cost -= invocation.trial_reserved_platform_cost
    trial.used_platform_cost += cost
    trial.save(update_fields=["reserved_platform_cost", "used_platform_cost"])
    invocation.trial_cost_reservation_active = False
    invocation.trial_settled_platform_cost = cost


def _assert_invocation_token(invocation, token):
    # A provider response can arrive after lease expiry or worker replacement.
    if invocation.execution_token != token:
        raise ExecutionLeaseLost("The invocation belongs to another execution token")


def _release(invocation, period, window, total=None, *, trial=None, not_sent=False):
    if not invocation.reservation_active:
        return
    buckets = [bucket for bucket in (period, window, trial) if bucket is not None]
    # A valid individual provider total can still overflow an existing bigint ledger.
    if total is not None and any(bucket.used_tokens + total >= 2**63 for bucket in buckets):
        raise ValueError("Usage exceeds the accounting counter range")
    for bucket in buckets:
        bucket.reserved_tokens -= invocation.reserved_tokens
        if invocation.dispatched_at is None:
            bucket.reserved_calls -= 1
            if not not_sent:
                bucket.used_calls += 1
        if total is not None:
            # Never clamp actual usage to the estimate: overdrawn windows block admission.
            bucket.used_tokens += total
        bucket.save(
            update_fields=["reserved_tokens", "reserved_calls", "used_tokens", "used_calls"]
        )
    invocation.reservation_active = False


def _cancel_unsent_locked(invocation, period, window, trial):
    """Caller owns all original ledger locks and has verified a non-send."""
    if invocation.dispatched_at is not None:
        raise ValueError("A dispatch requires explicit reconciliation")
    _release(invocation, period, window, trial=trial, not_sent=True)
    _settle_trial_cost(invocation, trial, not_sent=True)
    invocation.status = "cancelled"
    invocation.error_code = "reconciled_not_sent"


def _price(invocation):
    if (
        invocation.input_per_million is not None
        and invocation.output_per_million is not None
        and invocation.prompt_tokens is not None
        and invocation.completion_tokens is not None
    ):
        with localcontext() as context:
            context.prec = 64
            invocation.cost = (
                Decimal(invocation.prompt_tokens) * invocation.input_per_million
                + Decimal(invocation.completion_tokens) * invocation.output_per_million
            ) / Decimal(1_000_000)


def budget_tokens_for_run(run_id: UUID) -> int:
    """Synchronous aggregate; admission calls this while holding the parent run lock."""
    return (
        LLMInvocation.objects.filter(run_id=run_id)
        .exclude(status="quota_denied")
        .aggregate(
            tokens=Coalesce(
                Sum(
                    Case(
                        When(reservation_active=True, then=F("reserved_tokens")),
                        default=Coalesce(F("total_tokens"), Value(0)),
                        output_field=BigIntegerField(),
                    )
                ),
                Value(0),
                output_field=BigIntegerField(),
            )
        )["tokens"]
    )


def _redelivery_blocker(
    calls: QuerySet[LLMInvocation], execution_token: UUID
) -> tuple[str, str] | None:
    """Check one logical round per node, both at recovery and under the admission lock."""
    previous = calls.filter(dispatched_at__isnull=False).exclude(execution_token=execution_token)
    # Cancellation after dispatch can leave a hold even on a finished HTTP task.
    unresolved = (
        previous.filter(
            Q(finished_at__isnull=True) | Q(status="cancelled", reservation_active=True)
        )
        .values_list("node_id", flat=True)
        .first()
    )
    if unresolved is not None:
        return unresolved, "llm_dispatch_unresolved"

    # The ledger records usage but no provider response to reconstruct a lost result.
    settled = (
        previous.filter(status__in=("failed", "succeeded"))
        .order_by("-attempt", "node_id")
        .values_list("node_id", "status", "error_code")
    )
    checked = set()
    for node_id, status, code in settled:
        if node_id in checked:
            continue
        checked.add(node_id)
        if status == "succeeded":
            return node_id, "llm_response_not_checkpointed"
        if not retryable_provider_code(code or ""):
            return node_id, "llm_permanent_provider_failure"
    return None


@sync_to_async(thread_sensitive=True)
def interrupted_call_failure(
    run_id: UUID, execution_token: UUID, rounds: dict[str, int]
) -> tuple[str, str] | None:
    """Fence the entire interrupted group before any sibling can start fresh I/O."""
    if not rounds:
        return None
    requested = Q()
    for node_id, logical_call in rounds.items():
        requested |= Q(node_id=node_id, logical_call=logical_call)
    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().get(pk=run_id)
        _assert_lease(run, execution_token)
        if run.cancel_requested:
            raise CancellationRequested("The run owner requested cancellation")
        return _redelivery_blocker(
            LLMInvocation.objects.filter(requested, run=run), execution_token
        )


@sync_to_async(thread_sensitive=True)
def reserve(
    context: InvocationContext,
    *,
    model_name: str,
    runtime_id: UUID | None = None,
    provider: str,
    estimated_tokens: int,
    max_output_tokens: int,
    operation: str,
) -> Reservation:
    """Reserve a total token estimate and one transport attempt before dispatch."""
    for value in (estimated_tokens, max_output_tokens, context.logical_call):
        if type(value) is not int or value < 0 or value >= 2**63:
            raise ValueError("Token budgets and logical call numbers must be nonnegative integers")
    if not context.node_id or len(context.node_id) > 255:
        raise ValueError("A bounded node identifier is required")
    if not model_name or len(model_name) > 255 or not provider or len(provider) > 32:
        raise ValueError("A bounded model and provider are required")
    if not operation or len(operation) > 32:
        raise ValueError("A bounded operation is required")
    denied = False
    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().get(pk=context.run_id)
        _assert_lease(run, context.execution_token)
        if run.cancel_requested:
            raise CancellationRequested("The run owner requested cancellation")
        if run.status != "running":
            raise RunStateConflict("Only running workflows can reserve LLM quota")
        _assert_live_llm_authority(run, context.node_id)
        from src.runtimes.access import authorize_invocation_runtime

        authorize_invocation_runtime(run, context.node_id, runtime_id, model_name)
        logical = LLMInvocation.objects.filter(
            run=run, node_id=context.node_id, logical_call=context.logical_call
        )
        if context.execution_token is not None:
            blocker = _redelivery_blocker(logical, context.execution_token)
            if blocker is not None:
                raise ValueError(blocker[1])
        checkpoint_usage = run.checkpoint.get("usage", {})
        existing_calls = (
            LLMInvocation.objects.filter(run=run).exclude(status="quota_denied").exists()
        )
        baseline = checkpoint_usage.get("ledger_base_tokens")
        if baseline is None:
            baseline = (
                0
                if existing_calls
                else checkpoint_usage.get("budget_tokens", checkpoint_usage.get("total_tokens", 0))
            )
        baseline = baseline if type(baseline) is int and baseline >= 0 else 0
        if "ledger_base_tokens" not in checkpoint_usage and run.checkpoint:
            checkpoint = copy.deepcopy(run.checkpoint)
            checkpoint.setdefault("usage", {})["ledger_base_tokens"] = baseline
            run.checkpoint = checkpoint
            run.save(update_fields=["checkpoint", "updated_at"])
        run_limit = run.workflow_snapshot.get("limits", {}).get("max_tokens", 32000)
        if type(run_limit) is not int or run_limit < 1:
            raise ValueError("The run has an invalid token budget")
        run_denied = baseline + budget_tokens_for_run(run.pk) + estimated_tokens > run_limit
        owner_id = run.billing_owner_id
        trial, period, billing_denied, quota, window, now = _lock_admission(run)
        billing_denied = billing_denied or period_denial(period, estimated_tokens)
        denied = run_denied or billing_denied is not None
        if window:
            assert quota is not None
            denied = (
                denied
                or (
                    quota.token_limit is not None
                    and window.used_tokens + window.reserved_tokens + estimated_tokens
                    > quota.token_limit
                )
                or (
                    quota.request_limit is not None
                    and window.used_calls + window.reserved_calls + 1 > quota.request_limit
                )
            )
        attempt = (logical.aggregate(value=Max("attempt"))["value"] or 0) + 1
        rate = (
            LLMRate.objects.filter(
                runtime_id=runtime_id, model_name=model_name, effective_from__lte=now
            )
            .order_by("-effective_from", "-created_at")
            .first()
        )
        funding = _trial_funding(run, runtime_id) if trial is not None else ""
        if trial is not None and funding == "platform" and rate is None and runtime_id:
            rate = (
                LLMRate.objects.filter(
                    runtime__isnull=True, model_name=model_name, effective_from__lte=now
                )
                .order_by("-effective_from", "-created_at")
                .first()
            )
        trial_denied, trial_cost = _trial_reservation(trial, funding, rate, estimated_tokens)
        if trial is not None and not trial.starts_at <= now < trial.ends_at:
            trial_denied = "trial_expired"
        denied = denied or trial_denied is not None
        runtime_revision = None
        if runtime_id:
            # Frozen revision belongs to the run snapshot, not the mutable runtime record.
            snapshot = run.runtime_snapshots.get(str(runtime_id), {})
            if isinstance(snapshot, dict):
                runtime_revision = snapshot.get("revision")
        # The original lease may have expired while waiting for any admission lock.
        _assert_lease(run, context.execution_token)
        invocation = LLMInvocation.objects.create(
            run=run,
            owner_id=owner_id,
            node_id=context.node_id,
            logical_call=context.logical_call,
            attempt=attempt,
            runtime_id=runtime_id,
            runtime_revision=runtime_revision,
            model_name=model_name,
            provider=provider,
            operation=operation,
            execution_token=context.execution_token,
            quota_window=window,
            billing_period=period,
            trial_grant=trial,
            trial_funding=funding,
            trial_reserved_platform_cost=trial_cost,
            trial_cost_reservation_active=(
                trial is not None and funding == "platform" and not denied
            ),
            trial_settled_platform_cost=Decimal(0)
            if trial is not None and funding != "platform"
            else None,
            reserved_tokens=estimated_tokens,
            max_output_tokens=max_output_tokens,
            reservation_active=not denied,
            status="quota_denied" if denied else "reserved",
            finished_at=now if denied else None,
            error_code=(
                "run_token_limit"
                if run_denied
                else trial_denied or billing_denied or "quota_exceeded"
            )
            if denied
            else None,
            rate=rate,
            rate_version=rate.version if rate else None,
            currency=rate.currency if rate else None,
            input_per_million=rate.input_per_million if rate else None,
            output_per_million=rate.output_per_million if rate else None,
            started_at=now,
        )
        if window and not denied:
            window.reserved_tokens += estimated_tokens
            window.reserved_calls += 1
            window.save(update_fields=["reserved_tokens", "reserved_calls"])
        if not denied:
            reserve_period(period, estimated_tokens)
            if trial is not None:
                trial.reserved_tokens += estimated_tokens
                trial.reserved_calls += 1
                trial.reserved_platform_cost += trial_cost
                trial.save(
                    update_fields=["reserved_tokens", "reserved_calls", "reserved_platform_cost"]
                )
        _event(run, invocation, "llm.quota_denied" if denied else "llm.reserved")
    # Outside atomic: rejection evidence must survive the exception.
    if denied:
        if trial_denied:
            from src.trials.contracts import TrialPolicyHold

            raise TrialPolicyHold(trial_denied)
        raise QuotaExceeded(
            invocation.pk, scope="run" if run_denied else "billing" if billing_denied else "owner"
        )
    return Reservation(invocation.pk, estimated_tokens, attempt)


def _lock_admission(run):
    """Return current buckets and a single admission time after the last lock."""
    from src.trials.services import assert_run_entitlement

    owner_id = run.billing_owner_id
    for _ in range(3):
        # Retry only bucket selection. Rolling back this savepoint releases
        # stale locks so the next selection follows the same global lock order.
        with transaction.atomic():
            access = assert_run_entitlement(run)
            if access.workspace is not None:
                period, billing_denied = access.period, None
            else:
                period, billing_denied = lock_current_period(owner_id)
            quota = (
                OwnerQuota.objects.select_for_update().filter(owner_id=owner_id).first()
                if owner_id
                else None
            )
            window = _window(quota, timezone.now()) if quota and quota.enabled else None
            now = timezone.now()
            if all(
                bucket is None or bucket.starts_at <= now < bucket.ends_at
                for bucket in (period, window)
            ):
                return access.trial, period, billing_denied, quota, window, now
            transaction.set_rollback(True)
    raise RunStateConflict("Could not acquire current LLM accounting periods")


@sync_to_async(thread_sensitive=True)
def mark_dispatched(
    invocation_id: UUID,
    execution_token: UUID | None = None,
    *,
    credential_expires_at: datetime | None = None,
) -> None:
    with transaction.atomic():
        run, period, window, trial, invocation = _locked(invocation_id)
        _assert_invocation_token(invocation, execution_token)
        _assert_lease(run, execution_token)
        _assert_live_llm_authority(run, invocation.node_id)
        from src.runtimes.access import authorize_invocation_runtime

        authorize_invocation_runtime(
            run, invocation.node_id, invocation.runtime_id, invocation.model_name
        )
        if trial is not None:
            from src.trials.services import assert_original_trial_dispatch

            assert_original_trial_dispatch(run, trial)
        else:
            # A paid managed invocation still needs live workspace and actor
            # authority, but retains its original immutable billing period.
            from src.trials.services import assert_run_entitlement

            assert_run_entitlement(run)
        if credential_expires_at is not None and (
            not isinstance(credential_expires_at, datetime)
            or timezone.is_naive(credential_expires_at)
            or credential_expires_at <= timezone.now()
        ):
            raise ValueError("Provider account authorization expired before dispatch")
        if invocation.dispatched_at is not None:
            return
        if run.cancel_requested:
            raise CancellationRequested("The run owner requested cancellation")
        if run.status != "running":
            raise RunStateConflict("Only running workflows can dispatch LLM calls")
        if invocation.status != "reserved" or not invocation.reservation_active:
            raise ValueError("Only an admitted reservation can be dispatched")
        # Entitlement and runtime checks may have waited on other locks.
        _assert_lease(run, execution_token)
        invocation.dispatched_at = timezone.now()
        invocation.status = "dispatched"
        for bucket in (period, window, trial):
            if bucket is not None:
                bucket.reserved_calls -= 1
                bucket.used_calls += 1
                bucket.save(update_fields=["reserved_calls", "used_calls"])
        invocation.save(update_fields=["dispatched_at", "status"])
        _event(run, invocation, "llm.dispatched")


def _usage_additions(invocation, supplied):
    """Return only new evidence. Omitting a previously supplied field is a no-op."""
    additions = {}
    for field, value in supplied.items():
        if value is None:
            continue
        existing = getattr(invocation, field)
        if existing is None:
            additions[field] = value
        elif existing != value:
            raise ValueError("Usage evidence conflicts with known values and cannot be overwritten")
    total = additions.get("total_tokens", invocation.total_tokens)
    prompt = additions.get("prompt_tokens", invocation.prompt_tokens) or 0
    completion = additions.get("completion_tokens", invocation.completion_tokens) or 0
    if total is not None and total < prompt + completion:
        raise ValueError("Reported usage conflicts with known token components")
    return additions


@sync_to_async(thread_sensitive=True)
def finalize(
    invocation_id: UUID,
    *,
    status: str,
    usage: dict[str, Any] | None = None,
    provider_request_id: str | None = None,
    error_code: str | None = None,
    execution_token: UUID | None = None,
) -> None:
    if status not in _FINAL_STATUSES:
        raise ValueError("Invalid invocation settlement status")
    metrics = _usage(usage)
    with transaction.atomic():
        run, period, window, trial, invocation = _locked(invocation_id)
        _assert_invocation_token(invocation, execution_token)
        if invocation.status == "quota_denied":
            raise ValueError("A denied invocation cannot be settled")
        reviewed = invocation.usage_status == "reconciled"
        if invocation.finished_at is not None and invocation.status != status:
            # Recovery followed by a manual total can precede the original response.
            # Only accept its matching cost detail, never rewrite the reviewed outcome.
            if not (
                reviewed
                and invocation.status == "unknown"
                and status == "succeeded"
                and invocation.trial_funding == "platform"
                and execution_token is not None
                and invocation.dispatched_at is not None
                and invocation.total_tokens is not None
                and invocation.total_tokens == metrics["total_tokens"]
            ):
                raise ValueError("An invocation settlement cannot change its outcome")
        additions = _usage_additions(invocation, metrics)
        if invocation.finished_at is not None and not additions:
            return
        if invocation.dispatched_at is None and (
            status not in {"failed", "cancelled"}
            or any(value is not None for value in metrics.values())
        ):
            raise ValueError("An undispatched invocation cannot report provider usage")
        for field, value in additions.items():
            setattr(invocation, field, value)
        if not reviewed:
            invocation.status = status
        invocation.finished_at = invocation.finished_at or timezone.now()
        invocation.provider_request_id = (
            _safe_identifier(provider_request_id, 128) or invocation.provider_request_id
        )
        invocation.error_code = (
            _safe_identifier(error_code, 64, fallback="provider_error") or invocation.error_code
        )
        if invocation.dispatched_at is None:
            _release(invocation, period, window, trial=trial, not_sent=True)
        elif invocation.total_tokens is not None:
            _release(invocation, period, window, invocation.total_tokens, trial=trial)
        if not reviewed:
            known = sum(getattr(invocation, field) is not None for field in _METRICS)
            invocation.usage_status = (
                "reported" if known == 3 else "partial" if known else "unknown"
            )
        _price(invocation)
        _settle_trial_cost(invocation, trial, not_sent=invocation.dispatched_at is None)
        invocation.save()
        _event(run, invocation, "llm.finalized")


@sync_to_async(thread_sensitive=True)
def reconcile(
    invocation_id: UUID,
    *,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
    not_sent: bool = False,
) -> LLMInvocation:
    """Settle stale unknown usage from external evidence, never an active worker."""
    supplied: dict[str, Any] = dict(
        zip(_METRICS, (prompt_tokens, completion_tokens, total_tokens), strict=True)
    )
    if type(not_sent) is not bool or (not_sent and any(v is not None for v in supplied.values())):
        raise ValueError("Choose either usage evidence or confirmation that the call was not sent")
    if not not_sent and (total_tokens is None or _usage(supplied) != supplied):
        raise ValueError("Reconciliation requires valid usage including a total")
    with transaction.atomic():
        run, period, window, trial, invocation = _locked(invocation_id)
        additions = _usage_additions(invocation, supplied)
        if invocation.usage_status == "reconciled":
            if not_sent:
                if invocation.error_code == "reconciled_not_sent":
                    return invocation
            elif not additions:
                return invocation
            elif not invocation.trial_cost_reservation_active:
                raise ValueError("Reconciliation evidence conflicts with the existing settlement")
        if invocation.usage_status == "reported" or invocation.status == "quota_denied":
            raise ValueError("Known reported usage cannot be reconciled")
        if (
            run.execution_token is not None
            and run.execution_token == invocation.execution_token
            and run.lease_expires_at is not None
            and run.lease_expires_at > timezone.now()
        ):
            raise ValueError("The invocation still has an active execution lease")
        if not_sent:
            if any(getattr(invocation, field) is not None for field in _METRICS):
                raise ValueError("Reported usage conflicts with a not-sent assertion")
            # A confirmed non-send can reverse the conservative dispatch marker.
            if invocation.dispatched_at and invocation.reservation_active:
                for bucket in (period, window, trial):
                    if bucket is not None:
                        bucket.used_calls -= 1
                        bucket.reserved_calls += 1
                        bucket.save(update_fields=["used_calls", "reserved_calls"])
            invocation.dispatched_at = None
            _cancel_unsent_locked(invocation, period, window, trial)
        else:
            # A local failure or cancellation already returned the unsent
            # hold. Recording usage now would bypass all original counters.
            # Dispatched attempts may still need their cost split completed.
            if invocation.dispatched_at is None and not invocation.reservation_active:
                raise ValueError("A released undispatched invocation cannot report usage")
            for field, value in additions.items():
                setattr(invocation, field, value)
            _release(invocation, period, window, total_tokens, trial=trial)
            if invocation.finished_at is None:
                invocation.status = "unknown"
            _price(invocation)
            _settle_trial_cost(invocation, trial)
        invocation.usage_status = "reconciled"
        invocation.finished_at = invocation.finished_at or timezone.now()
        invocation.save()
        _event(run, invocation, "llm.reconciled")
        return invocation
