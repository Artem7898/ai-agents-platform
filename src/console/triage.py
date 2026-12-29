"""Small, owner-scoped browser projections and commands for ticket triage."""

import uuid

from django.conf import settings
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import transaction
from django.db.models import Case, DateTimeField, Exists, F, OuterRef, Q, Subquery, When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware
from pydantic import ValidationError
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from src.api.drf.viewsets import scope_run_queryset
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.schemas import EventType
from src.runs.services import enqueue_resume
from src.saas.access import (
    authorize_run_actor,
    require_workspace_role,
    resolve_workspace,
    workspace_for_run,
)
from src.triage import handoffs
from src.triage.access import (
    MANUAL_HANDOFF_EVENT,
    _input_hash,
    record_manual_handoff,
    visible_run_ids,
)
from src.triage.models import TriageReceipt, TriageReviewDecision
from src.triage.qualification import persisted_pilot_commands, pilot_creation_commands
from src.triage.schemas import CATEGORIES, ConfirmedCategoryV1, TicketClassificationV1

from .api import ConsoleAPIView, ConsoleCommandError, _command, _idempotency


def _triage_enabled():
    return settings.DEMO_TRIAGE_ENABLED or settings.TRIAGE_COMMERCIAL_PILOT_ENABLED


def _runs(request):
    # Workspace membership and per-run reviewer delegation are independent.
    # Neither grants the other, and staff never bypasses the reviewer grant.
    workspace = resolve_workspace(request)
    queryset = WorkflowRun.objects.filter(
        pk__in=visible_run_ids(request.user),
        output_schema_snapshots__classify__id="ticket_classification",
        output_schema_snapshots__classify__version__in=[1, 2],
    )
    if settings.TRIAGE_COMMERCIAL_PILOT_ENABLED and not settings.DEMO_TRIAGE_ENABLED:
        queryset = queryset.filter(
            pk__in=pilot_creation_commands().values("run_id"),
            output_schema_snapshots__classify__version=2,
        )
    if workspace is not None:
        return scope_run_queryset(queryset, request)
    # Preserve existing unenrolled reviewer inboxes. Shared enrolled runs require
    # explicit workspace selection so omitting a header cannot bypass revocation.
    return queryset.filter(workflow__owner__saas_workspace__isnull=True)


def _incoming_runs(request, available):
    workspace = resolve_workspace(request)
    query = WorkflowRun.objects.filter(
        pk__in=available.filter(recipient=request.user).values("run_id")
    )
    if workspace is None:
        return query.filter(workflow__owner__saas_workspace__isnull=True)
    try:
        require_workspace_role(workspace, request.user, "review")
    except PermissionDenied:
        return query.none()
    return query.filter(
        saas_scope__workspace_id=workspace.pk,
        saas_scope__owner_id=workspace.owner_id,
        workflow__owner_id=workspace.owner_id,
    )


def _handoff(task, user, *, available):
    accepted = task.accepted_at is not None
    return {
        "status": "accepted" if accepted else "pending" if available else "unavailable",
        "recipient_id": str(task.recipient_id),
        "created_at": task.created_at.isoformat(),
        "accepted_at": task.accepted_at.isoformat() if accepted else None,
        "can_accept": not accepted and available and user.pk == task.recipient_id,
    }


def _schema_version(run):
    return run.output_schema_snapshots["classify"]["version"]


def _classification_model(run):
    if _schema_version(run) == 2:
        from src.triage.schemas import TicketClassificationV2

        return TicketClassificationV2
    return TicketClassificationV1


def _decision_model(run):
    if _schema_version(run) == 2:
        from src.triage.schemas import TriageDecisionV2

        return TriageDecisionV2
    return ConfirmedCategoryV1


_CURSOR_SALT = "triage-inbox-v1"


def _manual_review_state(query):
    events = RunEvent.objects.filter(run_id=OuterRef("pk")).order_by("-sequence")
    failure = events.filter(
        event_type=EventType.OUTPUT_VALIDATION_FAILED,
        payload__node_id="classify",
        payload__will_retry=False,
    ).values("created_at")[:1]
    handoff = events.filter(event_type=MANUAL_HANDOFF_EVENT).values("created_at")[:1]
    return query.annotate(
        classification_failure_at=Case(
            When(
                status="failed",
                output_schema_snapshots__classify__version=2,
                then=Subquery(failure),
            ),
            output_field=DateTimeField(),
        ),
        manual_handoff_at=Subquery(handoff),
    )


def _page(request, query):
    workspace = resolve_workspace(request)
    workspace_id = str(workspace.pk) if workspace is not None else None
    scope = request.query_params.get("scope", "queue")
    if scope not in {"queue", "history", "manual", "handoffs", "accepted", "outgoing"}:
        raise ConsoleCommandError("invalid_scope")
    raw_limit = request.query_params.get("limit", "50")
    if (
        not 1 <= len(raw_limit) <= 3
        or not raw_limit.isascii()
        or not raw_limit.isdecimal()
        or not 1 <= int(raw_limit) <= 100
    ):
        raise ConsoleCommandError("invalid_limit")
    limit = int(raw_limit)
    event_time = (
        RunEvent.objects.filter(
            run_id=OuterRef("pk"), event_type="status_changed", payload__status="waiting_human"
        )
        .order_by("-sequence")
        .values("created_at")[:1]
    )
    if scope == "queue":
        query = query.filter(status="waiting_human").annotate(
            inbox_time=Coalesce(Subquery(event_time, output_field=DateTimeField()), "created_at")
        )
        order = ("inbox_time", "pk")
        comparison = "gt"
    elif scope in {"handoffs", "outgoing"}:
        query = query.filter(pilot_handoff__accepted_at__isnull=True).annotate(
            inbox_time=F("pilot_handoff__created_at")
        )
        order = ("inbox_time", "pk")
        comparison = "gt"
    elif scope == "accepted":
        query = query.filter(pilot_handoff__accepted_at__isnull=False).annotate(
            inbox_time=F("pilot_handoff__accepted_at")
        )
        order = ("-inbox_time", "-pk")
        comparison = "lt"
    elif scope == "manual":
        query = query.filter(
            classification_failure_at__isnull=False, manual_handoff_at__isnull=True
        ).exclude(Exists(TriageReceipt.objects.filter(run_id=OuterRef("pk"))))
        query = query.annotate(inbox_time=F("classification_failure_at"))
        order = ("inbox_time", "pk")
        comparison = "gt"
    else:
        query = query.filter(status__in=["completed", "failed", "cancelled"]).annotate(
            inbox_time=F("created_at")
        )
        order = ("-inbox_time", "-pk")
        comparison = "lt"
    cursor = request.query_params.get("cursor")
    if cursor is not None:
        try:
            if len(cursor) > 2048:
                raise ValueError
            value = signing.loads(cursor, salt=_CURSOR_SALT, max_age=86400)
            legacy_fields = {"user", "scope", "time", "id"}
            if not isinstance(value, dict) or set(value) not in (
                legacy_fields,
                legacy_fields | {"workspace"},
            ):
                raise ValueError
            if (
                value["user"] != str(request.user.pk)
                or value["scope"] != scope
                or value.get("workspace") != workspace_id
            ):
                raise ValueError
            if not isinstance(value["time"], str) or not isinstance(value["id"], str):
                raise ValueError
            timestamp = parse_datetime(value["time"])
            identifier = uuid.UUID(value["id"])
            if timestamp is None or not is_aware(timestamp):
                raise ValueError
        except (signing.BadSignature, ValueError, TypeError, KeyError):
            raise ConsoleCommandError("invalid_cursor") from None
        query = query.filter(
            Q(**{f"inbox_time__{comparison}": timestamp})
            | Q(inbox_time=timestamp, **{f"pk__{comparison}": identifier})
        )
    rows = list(query.order_by(*order)[: limit + 1])
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more:
        last = rows[-1]
        next_cursor = signing.dumps(
            {
                "user": str(request.user.pk),
                "scope": scope,
                "workspace": workspace_id,
                "time": last.inbox_time.isoformat(),
                "id": str(last.pk),
            },
            salt=_CURSOR_SALT,
        )
    return rows, scope, next_cursor


def _checkpoint(run):
    return run.checkpoint if isinstance(run.checkpoint, dict) else {}


def _node_result(run, node_id):
    context = _checkpoint(run).get("context")
    nodes = context.get("nodes") if isinstance(context, dict) else None
    node = nodes.get(node_id) if isinstance(nodes, dict) else None
    return node.get("result") if isinstance(node, dict) else None


def _validated(model, value):
    try:
        return model.model_validate(value).model_dump(mode="json")
    except ValidationError:
        return None


def _classification(run):
    completed = _checkpoint(run).get("completed", [])
    if not isinstance(completed, list) or "classify" not in completed:
        return None
    return _validated(_classification_model(run), _node_result(run, "classify"))


def _pending_approvals(runs):
    pending = {}
    commands = OutboxMessage.objects.filter(
        run_id__in=[run.pk for run in runs],
        topic="resume_workflow",
        status__in=["pending", "processing"],
    ).order_by("-created_at")
    for command in commands:
        payload = command.payload if isinstance(command.payload, dict) else {}
        human_input = payload.get("human_input")
        if isinstance(human_input, dict) and human_input.get("node_id") == "approval":
            pending.setdefault(command.run_id, human_input.get("input"))
    return pending


def _decision_applied(run, decision):
    checkpoint = _checkpoint(run)
    completed = checkpoint.get("completed")
    inputs = checkpoint.get("human_inputs")
    if (
        not isinstance(completed, list)
        or decision.node_id not in completed
        or not isinstance(inputs, dict)
        or decision.node_id not in inputs
    ):
        return False
    envelope = {"node_id": decision.node_id, "input": inputs[decision.node_id]}
    return decision.input_hash == _input_hash(envelope)


def _decision_actors(runs):
    by_id = {run.pk: run for run in runs}
    ids = list(by_id)
    last_revocation = (
        RunEvent.objects.filter(run_id=OuterRef("run_id"), event_type="triage_review_revoked")
        .order_by("-sequence")
        .values("pk")[:1]
    )
    revoked_ids = set()
    for event in RunEvent.objects.filter(run_id__in=ids, pk=Subquery(last_revocation)):
        if isinstance(event.payload, dict) and isinstance(event.payload.get("decision_id"), str):
            revoked_ids.add(event.payload["decision_id"])
    latest = (
        TriageReviewDecision.objects.filter(run_id=OuterRef("run_id"))
        .order_by("-created_at", "-pk")
        .values("pk")[:1]
    )
    decisions = TriageReviewDecision.objects.filter(
        run_id__in=ids, pk=Subquery(latest)
    ).select_related("actor")
    return {
        decision.run_id: {
            "id": str(decision.actor_id),
            "username": decision.actor.get_username(),
            "submitted_at": decision.created_at.isoformat(),
            "decision_id": str(decision.pk),
            # Losing access during a continuation pauses the run. The console
            # should only ask for a new decision if the original was never applied.
            "revoked": str(decision.pk) in revoked_ids
            and not _decision_applied(by_id[decision.run_id], decision),
        }
        for decision in decisions
    }


def _row(run, pending, receipt, actor=None):
    checkpoint = _checkpoint(run)
    inputs = run.input_data if isinstance(run.input_data, dict) else {}
    classification = _classification(run)
    confirmation = _validated(_decision_model(run), _node_result(run, "approval"))
    if confirmation is None and run.pk in pending:
        confirmation = _validated(_decision_model(run), pending[run.pk])
    waiting = checkpoint.get("waiting", [])
    row = {
        "id": str(run.pk),
        "status": run.status,
        "schema_version": _schema_version(run),
        "waiting_since": getattr(run, "inbox_time", run.created_at).isoformat()
        if run.status == "waiting_human"
        else None,
        "ticket_id": inputs.get("ticket_id") if isinstance(inputs.get("ticket_id"), str) else "",
        "text": inputs.get("text") if isinstance(inputs.get("text"), str) else "",
        "classification": classification,
        "confirmation": confirmation,
        "review_actor": actor,
        "waiting_for_approval": (
            run.status == "waiting_human"
            and not run.cancel_requested
            and isinstance(waiting, list)
            and "approval" in waiting
            and classification is not None
            and confirmation is None
            and run.pk not in pending
        ),
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "receipt": receipt.as_receipt() if receipt is not None else None,
    }
    if run.classification_failure_at is not None and classification is None and receipt is None:
        # The console never receives malformed provider output or issue details.
        row["classification_failure"] = "invalid_structured_output"
        row["manual_review"] = (
            {"action": "handoff", "submitted_at": run.manual_handoff_at.isoformat()}
            if run.manual_handoff_at is not None
            else None
        )
    return row


class TriageRunsView(ConsoleAPIView):
    def get(self, request):
        query = _runs(request)
        enabled = bool(_triage_enabled())
        body = {"enabled": enabled, "categories": list(CATEGORIES), "results": []}
        if not enabled:
            return Response(body)
        requested_scope = request.query_params.get("scope", "queue")
        incoming_view = requested_scope in {"handoffs", "accepted"}
        if settings.TRIAGE_COMMERCIAL_PILOT_ENABLED:
            available = handoffs.available_handoffs()
            incoming = _incoming_runs(request, available)
            outgoing = query.filter(workflow__owner=request.user, pilot_handoff__isnull=False)
            if incoming.exists():
                body["handoffs_enabled"] = True
            if outgoing.filter(pilot_handoff__accepted_at__isnull=True).exists():
                body["outgoing_enabled"] = True
            if incoming_view:
                query = incoming
            elif requested_scope == "outgoing":
                query = outgoing
            else:
                query = query.annotate(
                    handoff_to_self=Exists(
                        persisted_pilot_commands().filter(
                            run_id=OuterRef("pk"),
                            payload__pilot_handoff__recipient_id=request.user.pk,
                        )
                    )
                )
            query = query.select_related("pilot_handoff").annotate(
                handoff_available=Exists(available.filter(pk=OuterRef("pk")))
            )
        elif incoming_view or requested_scope == "outgoing":
            query = query.none()
        query = _manual_review_state(query)
        runs, scope, next_cursor = _page(request, query)
        selected = None
        selected_id = request.query_params.get("selected")
        if selected_id is not None:
            try:
                if len(selected_id) > 36:
                    raise ValueError
                selected = query.filter(pk=uuid.UUID(selected_id)).first()
            except (ValueError, TypeError, AttributeError):
                raise ConsoleCommandError("invalid_selected") from None
        # Recipient access is restricted to the handoff projection. Never
        # expose unprocessed commands, raw errors, actor data or model advice.
        projected_runs = (
            [] if incoming_view else runs + ([selected] if selected is not None else [])
        )
        pending = _pending_approvals(projected_runs)
        actors = _decision_actors(projected_runs)
        receipts = {}
        first_receipt = (
            TriageReceipt.objects.filter(run_id=OuterRef("run_id"))
            .order_by("created_at", "pk")
            .values("pk")[:1]
        )
        for receipt in TriageReceipt.objects.filter(
            run_id__in=[run.pk for run in projected_runs], pk=Subquery(first_receipt)
        ):
            receipts.setdefault(receipt.run_id, receipt)

        def project(run):
            row = _row(run, pending, receipts.get(run.pk), actors.get(run.pk))
            if incoming_view:
                row["classification"] = None
            if hasattr(run, "handoff_available") and hasattr(run, "pilot_handoff"):
                row["handoff"] = _handoff(
                    run.pilot_handoff, request.user, available=run.handoff_available
                )
            elif getattr(run, "handoff_to_self", False):
                row["handoff_to_self"] = True
            return row

        body["results"] = [project(run) for run in runs]
        body["scope"] = scope
        body["next_cursor"] = next_cursor
        body["selected"] = project(selected) if selected is not None else None
        return Response(body)


class TriageConfirmView(ConsoleAPIView):
    def post(self, request, run_id):
        query = _runs(request)
        if not _triage_enabled():
            raise NotFound()
        run = get_object_or_404(query, pk=run_id)
        try:
            confirmation = _decision_model(run).model_validate(request.data)
        except ValidationError:
            raise ConsoleCommandError("invalid_command", 422) from None
        if _classification(run) is None:
            raise ConsoleCommandError("command_rejected", 409)
        # enqueue_resume owns state checks and deduplication, including retries
        # with the same key after the worker has completed the run.
        _command(
            enqueue_resume,
            run.pk,
            {"node_id": "approval", "input": confirmation.model_dump(mode="json")},
            request.user,
            idempotency_key=_idempotency(request),
        )
        return Response({"run_id": str(run.pk), "status": "queued"}, status=202)


class TriageManualReviewView(ConsoleAPIView):
    @transaction.atomic
    def post(self, request, run_id):
        if not _triage_enabled():
            raise NotFound()
        run = get_object_or_404(
            _manual_review_state(_runs(request)).select_for_update(of=("self",)), pk=run_id
        )
        workspace_for_run(run, for_update=True)
        try:
            authorize_run_actor(run, request.user, action="review")
            if request.data != {}:
                raise ConsoleCommandError("invalid_command", 422)
            if (
                getattr(run, "classification_failure_at", None) is None
                or _classification(run) is not None
                or TriageReceipt.objects.filter(run_id=run.pk).exists()
            ):
                raise ConsoleCommandError("command_rejected", 409)
            review = record_manual_handoff(run, request.user)
        except ValueError:
            raise ConsoleCommandError("command_rejected", 409) from None
        except ObjectDoesNotExist:
            raise NotFound() from None
        return Response(
            {
                "run_id": str(run.pk),
                "status": run.status,
                "manual_review": {
                    "action": "handoff",
                    "submitted_at": review.created_at.isoformat(),
                },
            }
        )


class TriageAcceptHandoffView(ConsoleAPIView):
    @transaction.atomic
    def post(self, request, run_id):
        if request.data != {}:
            raise ConsoleCommandError("invalid_command", 422)
        _idempotency(request)  # The run itself is the durable deduplication key.
        available = handoffs.available_handoffs()
        run = get_object_or_404(
            _incoming_runs(request, available).select_for_update(of=("self",)), pk=run_id
        )
        workspace = workspace_for_run(run, for_update=True)
        if workspace is not None:
            require_workspace_role(workspace, request.user, "review")
        try:
            task = handoffs.accept_locked(run, request.user)
        except ObjectDoesNotExist:
            raise NotFound() from None
        return Response(
            {"run_id": str(run.pk), "handoff": _handoff(task, request.user, available=True)}
        )
