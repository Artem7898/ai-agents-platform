"""Read-only checks for a supervised deployment drill on the deployment database."""

import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction

from src.runs.models import WorkflowRun
from src.runs.schemas import RunCheckpoint

from .access import _input_hash, require_review_access
from .models import TriageHandoff, TriageReceipt, TriageReviewDecision, TriageSinkAttempt
from .pilot_policy import load_policy, pilot_input
from .qualification import (
    PILOT_MODEL,
    PILOT_REPORT_PAYLOAD_FIELD,
    load_pinned_qualification,
    require_qualified_pilot_run,
)
from .schemas import SinkSubmissionV2, TicketClassificationV2, TriageDecisionV2


def _require(condition):
    if not condition:
        raise ValueError("Incomplete pilot drill evidence")


def _worker_review(run, checkpoint, target):
    start = run.commands.get(topic="run_workflow")
    resume = run.commands.get(topic="resume_workflow")
    for command in (start, resume):
        _require(command.status == "completed" and command.attempts > 0)
        _require(command.payload["run_id"] == str(run.pk))
    _require(start.authorized_by_id is not None)
    _require(start.payload["pilot_policy_sha256"] == settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256)
    _require(start.payload["pilot_handoff"] == target)
    _require(
        start.payload[PILOT_REPORT_PAYLOAD_FIELD]
        == settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256
    )
    envelope = {"node_id": "approval", "input": checkpoint.human_inputs["approval"]}
    _require(resume.payload["human_input"] == envelope)
    review = TriageReviewDecision.objects.select_related("actor").get(
        run_id=run.pk,
        command_id=resume.pk,
        owner_id=run.billing_owner_id,
        actor_id=resume.authorized_by_id,
        input_hash=_input_hash(envelope),
        node_id="approval",
    )
    _require(resume.payload["triage_decision_id"] == str(review.pk))
    assignment = require_review_access(run, review.actor)
    _require(review.assignment_id == (assignment.pk if assignment else None))
    return review, start.created_at


def _model_call(run, state, qualification, runtime):
    _require(state["done"] is True)
    _require(not run.llm_invocations.filter(reservation_active=True).exists())
    return run.llm_invocations.get(
        owner_id=run.billing_owner_id,
        operation="structured",
        node_id="classify",
        logical_call=state["output_rounds"] - 1,
        status="succeeded",
        model_name=qualification.model,
        provider=runtime.provider_id or runtime.profile,
        max_output_tokens=qualification.max_output_tokens,
        runtime_id=runtime.id,
        runtime_revision=runtime.revision,
        execution_token__isnull=False,
        dispatched_at__isnull=False,
        finished_at__isnull=False,
    )


def _timeline(run, call, review, action, target, queued_at):
    events = list(run.event_records.only("sequence", "event_type", "payload", "created_at"))
    _require([event.sequence for event in events] == list(range(1, len(events) + 1)))

    def matches(kind, **details):
        return [
            event
            for event in events
            if event.event_type == kind and details.items() <= event.payload.items()
        ]

    def one(kind, **details):
        (event,) = matches(kind, **details)
        return event

    # Recovery or human resume may create additional running transitions.
    started = matches("status_changed", status="running")[0]
    ready = one("status_changed", status="waiting_human")
    finished = one("status_changed", status="completed")
    invocation = {"invocation_id": str(call.pk), "node_id": "classify"}
    ordered = [
        started,
        one("llm.dispatched", **invocation),
        one("llm.finalized", **invocation, status="succeeded"),
        one("node_exit", node_id="classify"),
        one("hitl_waiting", node_id="approval"),
        ready,
        one("triage_review_queued", decision_id=str(review.pk), actor_id=review.actor_id),
        one("hitl_resumed", node_id="approval"),
        one("node_exit", node_id="approval"),
        one("node_exit", node_id="approved"),
        one("node_exit" if action == "confirm" else "node_skipped", node_id="save_ticket"),
        finished,
    ]
    _require(
        not matches("node_skipped" if action == "confirm" else "node_exit", node_id="save_ticket")
    )
    handoffs = TriageHandoff.objects.filter(run_id=run.pk)
    if action == "handoff":
        handoff = handoffs.get(**target)
        _require(review.actor_id != handoff.recipient_id)
        _require(handoff.accepted_at and handoff.accepted_at >= handoff.created_at)
        ordered.extend(
            [
                one("triage_handoff_pending", **target),
                one("triage_handoff_accepted", **target),
            ]
        )
    else:
        _require(not handoffs.exists())
        _require(not any(event.event_type.startswith("triage_handoff_") for event in events))
    _require(ordered == sorted(ordered, key=lambda event: event.sequence))
    _require(queued_at <= started.created_at <= ready.created_at)
    return {
        "queued_at": queued_at.isoformat(),
        "first_running_at": started.created_at.isoformat(),
        "recommendation_ready_at": ready.created_at.isoformat(),
        "queue_ms": (started.created_at - queued_at) / timedelta(milliseconds=1),
        "recommendation_ms": (ready.created_at - queued_at) / timedelta(milliseconds=1),
    }


def _receipt(run, checkpoint, recommendation, decision):
    receipts = TriageReceipt.objects.filter(run_id=run.pk)
    if not decision.approved:
        _require(not receipts.exists() and "save_ticket" not in checkpoint.node_states)
        return None
    receipt = receipts.get()
    expected = SinkSubmissionV2(
        run_id=run.pk,
        workflow_id=run.workflow_id,
        idempotency_key=f"{run.pk}:save_ticket:tool",
        node_id="save_ticket",
        ticket_id=str(run.pk),
        classification=recommendation.model_copy(update={"reason": "Recommendation recorded"}),
        confirmation=decision.model_copy(update={"note": ""}),
    )
    _require(receipt.payload == expected.model_dump(mode="json"))
    body = json.dumps(receipt.payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    _require(receipt.payload_hash == hashlib.sha256(body.encode()).hexdigest())
    _require(
        receipt.idempotency_key == expected.idempotency_key and receipt.node_id == expected.node_id
    )
    _require(receipt.workflow_id == run.workflow_id and receipt.ticket_id == expected.ticket_id)
    _require(receipt.category == decision.category)
    _require(checkpoint.node_states["save_ticket"]["done"] is True)
    _require(checkpoint.node_states["save_ticket"]["result"] == receipt.as_receipt())
    _require(checkpoint.context["nodes"]["save_ticket"]["result"] == receipt.as_receipt())
    attempts = TriageSinkAttempt.objects.filter(receipt=receipt)
    _require(attempts.filter(outcome="created").count() == 1)
    _require(
        not attempts.exclude(
            outcome__in=["created", "replayed"],
            idempotency_key=receipt.idempotency_key,
            payload_hash=receipt.payload_hash,
        ).exists()
    )
    return str(receipt.pk)


def _verify_case(run, case, qualification, target, *, separate_correction):
    frozen, runtime = require_qualified_pilot_run(run)
    _require(frozen == qualification)
    checkpoint = RunCheckpoint.model_validate(run.checkpoint)
    state = checkpoint.node_states["classify"]
    recommendation = TicketClassificationV2.model_validate(state["result"])
    decision = TriageDecisionV2.model_validate(checkpoint.human_inputs["approval"])
    action = "confirm" if case == "correction" else case
    if separate_correction and action == "confirm":
        _require(recommendation.outcome == "classify")
        _require((decision.category != recommendation.category) == (case == "correction"))
    _require(decision.action == action and not checkpoint.waiting and not checkpoint.error)
    nodes = checkpoint.context["nodes"]
    _require(checkpoint.context["input"] == run.input_data == pilot_input(run.input_data))
    _require(nodes["classify"]["result"] == state["result"])
    _require(nodes["approval"]["result"] == checkpoint.human_inputs["approval"])
    _require(nodes["approved"]["result"] is decision.approved)
    _require(run.output_data == {"result": checkpoint.human_inputs["approval"]})
    _require(checkpoint.tool_calls == int(decision.approved))
    saved = ["save_ticket"] if decision.approved else []
    _require(checkpoint.completed == ["classify", "approval", "approved", *saved])
    _require(checkpoint.skipped == ([] if saved else ["save_ticket"]))
    review, queued_at = _worker_review(run, checkpoint, target)
    call = _model_call(run, state, qualification, runtime)
    timings = _timeline(run, call, review, action, target, queued_at)
    return _receipt(run, checkpoint, recommendation, decision), timings


def verify_pilot_drill(username, run_ids):
    """Verify one consistent snapshot without calling Ollama or replaying any work."""
    _require(connection.vendor == "postgresql" and connection.get_autocommit())
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _require(settings.TRIAGE_COMMERCIAL_PILOT_ENABLED and not settings.DEMO_TRIAGE_ENABLED)
        _require(settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256)
        required = {"confirm", "handoff", "reject"}
        _require(required <= set(run_ids) <= required | {"correction"})
        _require(len(set(run_ids.values())) == len(run_ids))
        policy = load_policy()
        qualification = load_pinned_qualification()
        _require(qualification.model == PILOT_MODEL)
        owner = get_user_model().objects.get(pk=policy.owner_id, username=username, is_active=True)
        policy.check_route(owner.pk)
        target = policy.route()
        runs = (
            WorkflowRun.objects.select_related("workflow__owner")
            .filter(
                workflow__owner=owner,
                billing_owner=owner,
                status="completed",
                cancel_requested=False,
                content_erasure__isnull=True,
            )
            .in_bulk(run_ids.values())
        )
        first = runs[run_ids["confirm"]]
        _require(len({r.input_data["ticket_id"] for r in runs.values()}) == len(run_ids))
        receipts, timings = {}, {}
        for case, run_id in run_ids.items():
            run = runs[run_id]
            _require(
                run.workflow_id == first.workflow_id
                and run.workflow_snapshot == first.workflow_snapshot
            )
            _require(
                run.runtime_snapshots == first.runtime_snapshots
                and run.agent_snapshots == first.agent_snapshots
            )
            receipts[case], timings[case] = _verify_case(
                run, case, qualification, target, separate_correction="correction" in run_ids
            )
        return {
            "operational_evidence_verified": True,
            "scope": "recorded_workflow_evidence_only",
            "customer_consent_verified": False,
            "model_identity_attested": False,
            "pilot_acceptance_established": False,
            "workflow_id": str(first.workflow_id),
            "runs": {action: str(key) for action, key in run_ids.items()},
            "receipts": receipts,
            "timings": timings,
            "handoff_acknowledged": True,
            "model": qualification.model,
            "model_digest": qualification.model_digest,
            "qualification_sha256": settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256,
            "policy_sha256": settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256,
        }
