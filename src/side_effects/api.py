"""Bounded, owner-scoped projections and queued review commands.

These endpoints never call a provider. Session adapters use DRF's CSRF-enforcing
SessionAuthentication; token adapters do not accept browser sessions.
"""

import json
import re
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid5

from django.conf import settings
from django.db.models import Count, Max, Min, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import APIException, NotFound, ParseError, PermissionDenied
from rest_framework.parsers import BaseParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from src.console.api import ConsoleSessionAuthentication
from src.runs.models import WorkflowRun
from src.workflows.schemas import NodeKind, WorkflowSpec

from . import services
from .models import ExternalOperation
from .monitoring import operation_review_status, review_scope_metrics
from .providers.fake_email import REQUEST_TIMEOUT_SECONDS, configured_provider_profile
from .schemas import SyntheticEmailPayload

STATES = frozenset(
    {
        "intent_recorded",
        "dispatching",
        "accepted",
        "outcome_unknown",
        "reconciling",
        "not_accepted_proven",
        "retry_authorized",
        "review_required",
        "held",
    }
)
UNRESOLVED = ("outcome_unknown", "reconciling", "retry_authorized", "review_required", "held")
REVIEW_PERMISSION = "side_effects.review_externaloperation"
DEMO_TOOL_NAME = "record_demo_email_intent"
DEMO_TOOL_ID = uuid5(UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), DEMO_TOOL_NAME)
INPUT_TEMPLATE = re.compile(r"^\{input\.([A-Za-z0-9_-]{1,128})\}$")
TIMELINE_LIMIT = 200


class CommandError(APIException):
    def __init__(self, code, status_code=422, **extra):
        self.status_code = status_code
        super().__init__({"code": code, **extra})


class BoundedJSONParser(BaseParser):
    media_type = "application/json"

    def parse(self, stream, media_type=None, parser_context=None):
        contents = stream.read(8193)
        if len(contents) > 8192:
            raise CommandError("request_too_large", 413)
        try:

            def reject_constant(_):
                raise ValueError

            return json.loads(contents.decode("utf-8"), parse_constant=reject_constant)
        except (UnicodeError, ValueError, RecursionError):
            raise ParseError("Invalid JSON") from None


class CreateCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    node_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    payload: SyntheticEmailPayload


class DecisionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["retry", "hold", "reconcile"]
    reason: str = Field(min_length=1, max_length=512)
    expected_state_version: int = Field(ge=0, strict=True)

    @field_validator("reason")
    @classmethod
    def nonempty_reason(cls, value):
        if not value.strip():
            raise ValueError("Review requires a reason")
        return value.strip()


def operations_for(user):
    # Personal even for staff/superusers; possession of review permission does
    # not grant access to another owner's operation or mutable workflow.
    return ExternalOperation.objects.filter(
        owner_id=user.pk, run__workflow__owner_id=user.pk, run__billing_owner_id=user.pk
    )


def require_personal_workspace(request):
    """The specialized review contract remains owner-only, including staff."""
    from src.saas.access import require_workspace_role, resolve_workspace

    workspace = resolve_workspace(request)
    if workspace is not None:
        if workspace.owner_id != request.user.pk:
            raise PermissionDenied("External-operation review supports only your own workspace")
        require_workspace_role(workspace, request.user, "runs_read")
    return workspace


def _iso(value):
    return value.isoformat() if value else None


def _age(value, now=None):
    return max(0, int(((now or timezone.now()) - value).total_seconds())) if value else None


def masked_recipient(value):
    return "demo-recipient-…" + value[-4:]


STATE_PRESENTATION = {
    "intent_recorded": (
        "Намерение записано",
        "Дождитесь обработки отдельным worker или установите удержание.",
    ),
    "dispatching": (
        "Запрос выполняется",
        "Дождитесь результата. Повторный запрос сейчас не требуется.",
    ),
    "accepted": (
        "Приём подтверждён",
        "Повтор не требуется. Приём не подтверждает доставку или прочтение.",
    ),
    "outcome_unknown": (
        "Результат неизвестен",
        "Запросите сверку. Отсутствие записи не доказывает непринятие.",
    ),
    "reconciling": ("Идёт сверка", "Дождитесь нового наблюдения и обновите состояние."),
    "not_accepted_proven": (
        "Непринятие подтверждено",
        "Можно запросить повтор; worker ещё раз проверит доказательства.",
    ),
    "review_required": (
        "Нужна проверка",
        "Изучите наблюдения и запросите сверку либо установите удержание.",
    ),
    "retry_authorized": (
        "Решение ожидает проверки",
        "Worker сверит результат перед действием. Нажатие кнопки не отправляет запрос.",
    ),
    "held": (
        "Удерживается",
        "Новые попытки остановлены. Внешний результат может оставаться неизвестным.",
    ),
}


def review_options(operation):
    """Advisory choices for this snapshot; the worker remains authoritative.

    The API's existing conditional retry command is deliberately unchanged.
    A conservative UI asks for reconciliation first when current evidence does
    not establish a safe retry, rather than implying that a click sends mail.
    """
    state = operation.state
    busy = state in {"dispatching", "reconciling", "accepted"}
    pending = operation.pending_decision_id is not None
    access_held = bool(operation.access_hold_reason)
    can_reconcile = not busy and state != "intent_recorded" and not pending
    can_hold = not busy and state != "held"
    has_window = bool(
        operation.policy == "provider_idempotent"
        and operation.supports_idempotent_dispatch
        and operation.idempotency_expires_at is not None
        and timezone.now() + timedelta(seconds=REQUEST_TIMEOUT_SECONDS)
        < operation.idempotency_expires_at
    )
    can_retry = bool(
        not busy
        and not pending
        and (operation.attempt_count > 0 or access_held)
        and (operation.last_finding == "not_accepted_proven" or has_window)
    )
    if busy:
        blocked = "Текущее состояние не разрешает новый запрос решения."
    elif pending:
        blocked = "Решение уже ожидает обработки. Обновите состояние или установите удержание."
    elif operation.attempt_count == 0 and not access_held:
        blocked = "Подтверждённой попытки ещё нет. Повтор не требуется."
    elif operation.policy == "strict":
        blocked = "Сначала запросите сверку: непринятие пока не подтверждено."
    else:
        blocked = "Действующее окно идемпотентности не подтверждено. Сначала запросите сверку."
    return [
        {
            "value": "reconcile",
            "label": "Запросить сверку",
            "enabled": can_reconcile,
            "explanation": "Только проверить результат у провайдера; это не повторная отправка."
            if can_reconcile
            else blocked,
        },
        {
            "value": "hold",
            "label": "Удерживать",
            "enabled": can_hold,
            "explanation": "Остановить новые попытки, сохранив наблюдения и историю."
            if can_hold
            else "Удержание уже установлено либо текущий запрос ещё выполняется.",
        },
        {
            "value": "retry",
            "label": "Запросить выполнение после восстановления доступа"
            if access_held and operation.attempt_count == 0
            else "Запросить повтор с новой проверкой",
            "enabled": can_retry,
            "explanation": "Worker заново проверит доказательства, права и окно повтора перед действием."
            if can_retry
            else blocked,
        },
    ]


def operation_row(operation):
    label, next_step = STATE_PRESENTATION.get(
        operation.state, (operation.state, "Обновите состояние.")
    )
    return {
        "id": str(operation.pk),
        "run_id": str(operation.run_id),
        "node_id": operation.node_id,
        "intent_key": operation.intent_key,
        "provider": operation.provider,
        "recipient_hint": masked_recipient(operation.recipient_ref),
        "payload_hash": operation.payload_hash,
        "state": operation.state,
        "state_label": label,
        "next_step": next_step,
        "state_version": operation.state_version,
        "policy": operation.policy,
        "supports_idempotent_dispatch": operation.supports_idempotent_dispatch,
        "idempotency_window_seconds": operation.idempotency_window_seconds,
        "idempotency_expires_at": _iso(operation.idempotency_expires_at),
        "provider_reference": operation.provider_reference,
        "attempt_count": operation.attempt_count,
        "reconciliation_count": operation.reconciliation_count,
        "unknown_since": _iso(operation.unknown_since),
        "unknown_age_seconds": _age(operation.unknown_since),
        "last_evidence_at": _iso(operation.last_evidence_at),
        "last_observation_at": _iso(operation.last_evidence_at),
        "evidence_age_seconds": _age(operation.last_evidence_at),
        "created_at": _iso(operation.created_at),
        "updated_at": _iso(operation.updated_at),
        "pending_decision_id": str(operation.pending_decision_id)
        if operation.pending_decision_id
        else None,
        "access_hold_reason": operation.access_hold_reason or None,
        **operation_review_status(operation),
    }


def attempt_row(row):
    return {
        "id": str(row.pk),
        "attempt_no": row.attempt_no,
        "sent_at": _iso(row.sent_at),
        "response_at": _iso(row.response_at),
        "transport_outcome": row.transport_outcome,
        "provider_reference": row.provider_reference,
        "error_kind": row.error_kind,
        "authorization_id": str(row.authorization_id) if row.authorization_id else None,
    }


def evidence_row(row):
    return {
        "id": str(row.pk),
        "provider": row.provider,
        "external_event_id": row.external_event_id,
        "event_type": row.event_type,
        "finding": row.finding,
        "provider_reference": row.provider_reference,
        "observed_at": _iso(row.observed_at),
        "provider_occurred_at": _iso(row.provider_occurred_at),
        "source": row.source,
        "evidence_hash": row.evidence_hash,
        "is_authoritative": row.is_authoritative,
        "completeness_scope": row.completeness_scope,
    }


TRANSITION_PRESENTATION = {
    "intent_recorded": "Намерение записано",
    "baseline_imported": "Импортирована исходная точка",
    "lease_expired": "Срок владения worker истёк",
    "provider_binding_changed": "Изменилась привязка к провайдеру",
    "retry_denied": "Повтор не разрешён",
    "owner_authorization_changed": "Изменились полномочия владельца",
    "dispatch_budget_exhausted": "Исчерпан предел попыток",
    "dispatch_claimed": "Worker получил попытку",
    "dispatch_guard_denied": "Отправка остановлена последней проверкой",
    "access_policy_held": "Отправка удерживается политикой доступа рабочего пространства",
    "dispatch_observed": "Получен результат попытки",
    "provider_evidence_observed": "Получено наблюдение провайдера",
    "reconciliation_budget_exhausted": "Исчерпан бюджет сверки",
    "reconciliation_claimed": "Начата сверка",
    "reconciliation_observed": "Получен результат сверки",
    "retry_prepared": "Проверено условное разрешение на повтор",
    "review_queued": "Решение оператора записано",
    "review_hold": "Оператор установил удержание",
}


def transition_row(row):
    return {
        "id": str(row.pk),
        "state_version": row.state_version,
        "from_state": row.from_state,
        "to_state": row.to_state,
        "reason_code": row.reason_code,
        "reason_label": TRANSITION_PRESENTATION.get(row.reason_code, row.reason_code),
        "payload_hash": row.payload_hash,
        "provider_binding_hash": row.provider_binding_hash,
        "provider_reference": row.provider_reference,
        "evidence_id": str(row.evidence_id) if row.evidence_id else None,
        "decision_id": str(row.decision_id) if row.decision_id else None,
        "created_at": _iso(row.created_at),
    }


def transition_provenance(operation):
    query = operation.transitions.all()
    first = query.order_by("state_version").first()
    last = query.order_by("-state_version").first()
    summary = query.aggregate(
        count=Count("pk"), first=Min("state_version"), last=Max("state_version")
    )
    complete = bool(
        first
        and first.reason_code == "intent_recorded"
        and summary["first"] == 0
        and summary["last"] == operation.state_version
        and summary["count"] == operation.state_version + 1
        and last
        and last.to_state == operation.state
        and last.payload_hash == operation.payload_hash
        and last.provider_binding_hash == operation.provider_binding_hash
    )
    return {
        "origin": first.reason_code if first else "missing",
        "history_complete": complete,
        "transition_count": summary["count"],
        "independently_verified": False,
    }


def operation_detail(operation):
    result = operation_row(operation)
    collections = {
        "attempts": (operation.attempts.order_by("-attempt_no"), attempt_row),
        "evidence": (operation.evidence.order_by("-observed_at", "-pk"), evidence_row),
        "decisions": (operation.decisions.order_by("-created_at", "-pk"), decision_row),
        "transitions": (operation.transitions.order_by("-state_version"), transition_row),
    }
    result["timeline_has_more"] = {}
    for kind, (query, serialize) in collections.items():
        rows = list(query[: TIMELINE_LIMIT + 1])
        selected = rows[:TIMELINE_LIMIT]
        if kind == "transitions":
            selected.reverse()
        result[kind] = [serialize(row) for row in selected]
        result["timeline_has_more"][kind] = len(rows) > TIMELINE_LIMIT
    result["transition_provenance"] = transition_provenance(operation)
    result["transition_history_complete"] = bool(
        result["transition_provenance"]["history_complete"]
        and not result["timeline_has_more"]["transitions"]
    )
    last_authoritative = (
        operation.evidence.filter(is_authoritative=True)
        .filter(
            Q(finding="accepted", provider_reference__isnull=False)
            | Q(finding="not_accepted_proven", completeness_scope="intent")
        )
        .exclude(provider_reference="")
        .aggregate(last=Max("observed_at"))["last"]
    )
    result["last_authoritative_evidence_at"] = _iso(last_authoritative)
    result["authoritative_evidence_age_seconds"] = _age(last_authoritative)
    result["review_options"] = review_options(operation)
    return result


def decision_row(row):
    return {
        "id": str(row.pk),
        "decision": row.decision,
        "reason": row.reason,
        "expected_state_version": row.expected_state_version,
        "result": row.result,
        "created_at": _iso(row.created_at),
        "applied_at": _iso(row.applied_at),
        "request_id": str(row.request_id) if row.request_id else None,
    }


def metrics_for(user):
    now = timezone.now()
    query = operations_for(user)
    counts = {
        row["state"]: row["count"] for row in query.values("state").annotate(count=Count("pk"))
    }
    unresolved = query.filter(state__in=UNRESOLVED, unknown_since__isnull=False)
    oldest = unresolved.aggregate(oldest=Min("unknown_since"))["oldest"]
    return {
        "total": sum(counts.values()),
        "counts_by_state": counts,
        "unknown_backlog": unresolved.count(),
        "review_backlog": counts.get("review_required", 0),
        "oldest_unknown_age_seconds": _age(oldest, now),
        "reconciliation_count": query.aggregate(count=Sum("reconciliation_count"))["count"] or 0,
        "observed_at": now.isoformat(),
        **review_scope_metrics(query, now=now),
    }


def queue_review(user, operation_id, command):
    operation = get_object_or_404(operations_for(user), pk=operation_id)
    if not user.has_perm(REVIEW_PERMISSION):
        raise PermissionDenied("Review permission required")
    try:
        decision = services.queue_decision(
            operation_id=operation.pk,
            reviewer_id=user.pk,
            decision=command.decision,
            reason=command.reason,
            expected_state_version=command.expected_state_version,
        )
    except services.StateConflict:
        raise CommandError("state_conflict", 409) from None
    except services.PermissionDenied:
        raise PermissionDenied("Review permission required") from None
    except services.FeatureDisabled:
        raise NotFound() from None
    except services.SideEffectError:
        raise CommandError("decision_rejected", 409) from None
    operation.refresh_from_db()
    return decision, operation


def _create(user, command):
    run = get_object_or_404(
        WorkflowRun.objects.filter(workflow__owner_id=user.pk, billing_owner_id=user.pk),
        pk=command.run_id,
    )
    from src.saas.access import workspace_for_owner

    workspace = workspace_for_owner(user.pk)
    if workspace is not None and workspace.enrollment_mode == "managed":
        # A manual API request has no originating workflow command authority.
        # Recording a guessed command here would forge an execution actor.
        raise CommandError("managed_intent_requires_workflow_execution", 403)
    if run.cancel_requested or run.status in {"cancelled", "failed", "completed"}:
        raise CommandError("run_not_active", 409)
    try:
        workflow = WorkflowSpec.model_validate(run.workflow_snapshot)
        node = next(node for node in workflow.nodes if node.id == command.node_id)
    except (ValidationError, StopIteration, ValueError):
        raise CommandError("invalid_intent_node") from None
    if node.kind != NodeKind.TOOL_EXEC or node.tool_id != DEMO_TOOL_ID:
        raise CommandError("invalid_intent_node")
    # This small creation adapter cannot reinterpret the frozen run. The
    # executor supports more templates, but API creation intentionally accepts
    # only literals and exact input-field substitutions for the pilot tool.
    arguments = node.config.get("arguments", {})
    if not isinstance(arguments, dict):
        raise CommandError("invalid_intent_arguments")
    resolved = {}
    for key, value in arguments.items():
        match = INPUT_TEMPLATE.fullmatch(value) if isinstance(value, str) else None
        if match:
            if not isinstance(run.input_data, dict) or match.group(1) not in run.input_data:
                raise CommandError("invalid_intent_arguments")
            value = run.input_data[match.group(1)]
        resolved[key] = value
    try:
        frozen_payload = SyntheticEmailPayload.model_validate(resolved).model_dump(mode="json")
    except ValidationError:
        raise CommandError("invalid_intent_arguments") from None
    if frozen_payload != command.payload.model_dump(mode="json"):
        raise CommandError("intent_payload_mismatch", 409)
    try:
        profile = configured_provider_profile()
        return services.create_operation(
            owner_id=user.pk,
            run_id=run.pk,
            node_id=node.id,
            intent_key=f"{run.pk}:{node.id}:tool",
            provider="fake_email",
            payload=frozen_payload,
            policy=getattr(settings, "SIDE_EFFECTS_POLICY", "strict"),
            supports_idempotent_dispatch=profile.capabilities.supports_idempotent_dispatch,
            idempotency_window_seconds=profile.capabilities.idempotency_window_seconds,
            provider_binding_hash=profile.binding_hash,
        )
    except services.FeatureDisabled:
        raise NotFound() from None
    except services.PermissionDenied:
        raise NotFound() from None
    except services.SideEffectError:
        raise CommandError("intent_conflict", 409) from None
    except ValidationError:
        raise CommandError("invalid_command") from None
    except ValueError:
        raise CommandError("provider_configuration_unavailable", 409) from None


@method_decorator(never_cache, name="dispatch")
class EffectsAPIView(APIView):
    authentication_classes = (TokenAuthentication,)
    permission_classes = (IsAuthenticated,)
    parser_classes = (BoundedJSONParser,)

    def initial(self, request, *args, **kwargs):
        if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
            raise NotFound()
        super().initial(request, *args, **kwargs)
        require_personal_workspace(request)


class OperationListView(EffectsAPIView):
    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", "50"))
            offset = int(request.query_params.get("offset", "0"))
            if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
                raise ValueError
        except ValueError:
            raise CommandError("invalid_pagination", 400) from None
        query = operations_for(request.user)
        state = request.query_params.get("state")
        if state is not None:
            if state not in STATES:
                raise CommandError("invalid_state", 400)
            query = query.filter(state=state)
        return Response(
            {
                "count": query.count(),
                "limit": limit,
                "offset": offset,
                "results": [
                    operation_row(row)
                    for row in query.order_by("-created_at", "-pk")[offset : offset + limit]
                ],
            }
        )

    def post(self, request):
        try:
            command = CreateCommand.model_validate(request.data)
        except ValidationError:
            raise CommandError("invalid_command") from None
        operation = _create(request.user, command)
        return Response(operation_row(operation), status=202)


class OperationDetailView(EffectsAPIView):
    def get(self, request, operation_id):
        return Response(
            operation_detail(get_object_or_404(operations_for(request.user), pk=operation_id))
        )


class OperationMetricsView(EffectsAPIView):
    def get(self, request):
        return Response(metrics_for(request.user))


class OperationTimelineView(EffectsAPIView):
    """Bounded live pagination; completeness never follows from a page limit."""

    def get(self, request, operation_id, kind="transitions"):
        operation = get_object_or_404(operations_for(request.user), pk=operation_id)
        kinds = {
            "attempts": (getattr(operation, "attempts").order_by("attempt_no"), attempt_row),
            "evidence": (
                getattr(operation, "evidence").order_by("observed_at", "pk"),
                evidence_row,
            ),
            "decisions": (
                getattr(operation, "decisions").order_by("created_at", "pk"),
                decision_row,
            ),
            "transitions": (
                getattr(operation, "transitions").order_by("state_version"),
                transition_row,
            ),
        }
        if kind not in kinds:
            raise NotFound()
        try:
            limit = int(request.query_params.get("limit", "100"))
            if not 1 <= limit <= TIMELINE_LIMIT:
                raise ValueError
            after = int(request.query_params.get("after", "-1"))
            offset = int(request.query_params.get("offset", "0"))
            if not -1 <= after <= 2**63 - 1 or not 0 <= offset <= 1_000_000:
                raise ValueError
            if (kind == "transitions" and offset) or (kind != "transitions" and after != -1):
                raise ValueError
        except ValueError:
            raise CommandError("invalid_pagination", 400) from None
        query, serialize = kinds[kind]
        count = query.count()
        if kind == "transitions":
            selected = list(query.filter(state_version__gt=after)[: limit + 1])
        else:
            selected = list(query[offset : offset + limit + 1])
        has_more = len(selected) > limit
        rows = selected[:limit]
        result = {
            "operation_id": str(operation.pk),
            "state_version": operation.state_version,
            "kind": kind,
            "count": count,
            "limit": limit,
            "has_more": has_more,
            "results": [serialize(row) for row in rows],
            "observed_at": timezone.now().isoformat(),
            "snapshot_consistent": False,
        }
        if kind == "transitions":
            provenance = transition_provenance(operation)
            result.update(
                {
                    "after": after,
                    "next_after": rows[-1].state_version if rows else after,
                    "provenance": provenance,
                    "returned_history_complete": bool(
                        provenance["history_complete"] and after == -1 and not has_more
                    ),
                }
            )
        else:
            result.update(
                {"offset": offset, "next_offset": offset + len(rows) if has_more else None}
            )
        return Response(result)


class OperationDecisionView(EffectsAPIView):
    def post(self, request, operation_id):
        try:
            command = DecisionCommand.model_validate(request.data)
        except ValidationError:
            raise CommandError("invalid_command") from None
        decision, operation = queue_review(request.user, operation_id, command)
        return Response(
            {"decision": decision_row(decision), "operation": operation_row(operation)},
            status=409 if decision.result == "denied" else 202,
        )


class SessionOperationListView(OperationListView):
    authentication_classes = (ConsoleSessionAuthentication,)


class SessionOperationDetailView(OperationDetailView):
    authentication_classes = (ConsoleSessionAuthentication,)


class SessionOperationMetricsView(OperationMetricsView):
    authentication_classes = (ConsoleSessionAuthentication,)


class SessionOperationTimelineView(OperationTimelineView):
    authentication_classes = (ConsoleSessionAuthentication,)


class SessionOperationDecisionView(OperationDecisionView):
    authentication_classes = (ConsoleSessionAuthentication,)
