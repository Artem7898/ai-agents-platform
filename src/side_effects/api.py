"""Bounded, owner-scoped projections and queued review commands.

These endpoints never call a provider. Session adapters use DRF's CSRF-enforcing
SessionAuthentication; token adapters do not accept browser sessions.
"""

import json
import re
from typing import Literal
from uuid import UUID, uuid5

from django.conf import settings
from django.db.models import Count, Min, Sum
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
from .providers.fake_email import configured_provider_profile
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


def _iso(value):
    return value.isoformat() if value else None


def _age(value, now=None):
    return max(0, int(((now or timezone.now()) - value).total_seconds())) if value else None


def masked_recipient(value):
    return "demo-recipient-…" + value[-4:]


def operation_row(operation):
    return {
        "id": str(operation.pk),
        "run_id": str(operation.run_id),
        "node_id": operation.node_id,
        "intent_key": operation.intent_key,
        "provider": operation.provider,
        "recipient_hint": masked_recipient(operation.recipient_ref),
        "payload_hash": operation.payload_hash,
        "state": operation.state,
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
        "evidence_age_seconds": _age(operation.last_evidence_at),
        "created_at": _iso(operation.created_at),
        "updated_at": _iso(operation.updated_at),
    }


def operation_detail(operation):
    result = operation_row(operation)
    attempts = list(operation.attempts.order_by("-attempt_no")[: TIMELINE_LIMIT + 1])
    evidence = list(operation.evidence.order_by("-observed_at", "-pk")[: TIMELINE_LIMIT + 1])
    decisions = list(operation.decisions.order_by("-created_at", "-pk")[: TIMELINE_LIMIT + 1])
    result["attempts"] = [
        {
            "id": str(row.pk),
            "attempt_no": row.attempt_no,
            "sent_at": _iso(row.sent_at),
            "response_at": _iso(row.response_at),
            "transport_outcome": row.transport_outcome,
            "provider_reference": row.provider_reference,
            "error_kind": row.error_kind,
            "authorization_id": str(row.authorization_id) if row.authorization_id else None,
        }
        for row in attempts[:TIMELINE_LIMIT]
    ]
    result["evidence"] = [
        {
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
        for row in evidence[:TIMELINE_LIMIT]
    ]
    result["decisions"] = [decision_row(row) for row in decisions[:TIMELINE_LIMIT]]
    result["timeline_has_more"] = {
        "attempts": len(attempts) > TIMELINE_LIMIT,
        "evidence": len(evidence) > TIMELINE_LIMIT,
        "decisions": len(decisions) > TIMELINE_LIMIT,
    }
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
        return super().initial(request, *args, **kwargs)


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


class SessionOperationDecisionView(OperationDecisionView):
    authentication_classes = (ConsoleSessionAuthentication,)
