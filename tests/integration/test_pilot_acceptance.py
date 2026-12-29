"""Synthetic deployment rehearsal. Only the Ollama transport and identity are mocked."""

import io
import json
from copy import deepcopy
from datetime import timedelta

import pytest
import respx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings

from src.runs.services import create_run_sync
from src.triage.access import assign_run, create_team, set_membership
from src.triage.models import TriageHandoff, TriageReceipt
from src.triage.qualification import PILOT_MODEL
from tests.integration.pilot_policy_helpers import enable_pilot_policy
from tests.unit import test_triage_qualification as qualification

pilot = qualification.pilot
pytestmark = pytest.mark.django_db(transaction=True)


def _verify(username, confirm, handoff, reject, correction=None):
    output = io.StringIO()
    call_command(
        "verify_pilot_run",
        "--owner",
        username,
        "--confirm-run",
        str(confirm.pk),
        "--handoff-run",
        str(handoff.pk),
        "--reject-run",
        str(reject.pk),
        *(["--correction-run", str(correction.pk)] if correction is not None else []),
        stdout=output,
    )
    return json.loads(output.getvalue())


@pytest.fixture
def drill(pilot, settings, tmp_path, client, django_user_model, monkeypatch):
    owner, workflow, _ = pilot
    operator = django_user_model.objects.create_user(username="synthetic-reviewer")
    recipient = django_user_model.objects.create_user(username="synthetic-recipient")
    team = create_team(owner, "Test escalations")
    for member in (operator, recipient):
        set_membership(owner, team.pk, member, active=True)
    settings.DEMO_TRIAGE_ENABLED = False
    enable_pilot_policy(settings, tmp_path, owner, team, recipient)

    async def identity(endpoint, model):
        assert (endpoint, model) == (qualification.ENDPOINT, PILOT_MODEL)
        return qualification.VERSION, qualification.DIGEST

    monkeypatch.setattr("src.triage.qualification._live_identity", identity)
    cases = {
        "confirm": "I cannot sign in.",
        "handoff": "Something seems odd. Try again?",
        "reject": "Promotional offer only.",
        "correction": "Please resend the invoice.",
    }
    runs = []
    for action, text in cases.items():
        run = create_run_sync(
            workflow.pk,
            {"ticket_id": f"TEST-{action}", "subject": "Synthetic issue", "text": text},
            owner,
        )
        assign_run(owner, run.pk, team.pk, operator)
        runs.append(run)
    with respx.mock as router:
        output = {"outcome": "classify", "category": "Acceso", "reason": "private-model-reason"}
        generation = router.post(qualification.ENDPOINT + "/chat/completions").respond(
            200,
            json={
                "id": "synthetic",
                "model": PILOT_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(output)},
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )
        call_command("runworker", "--once")
        assert generation.call_count == len(cases)
        assert not TriageReceipt.objects.exists()
        client.force_login(operator)
        for run, case in zip(runs, cases, strict=True):
            action = "confirm" if case == "correction" else case
            run.refresh_from_db()
            assert run.status == "waiting_human"
            response = client.post(
                f"/console/api/triage/runs/{run.pk}/confirm/",
                data={
                    "action": action,
                    "approved": action == "confirm",
                    "category": {"confirm": "Acceso", "correction": "Facturación"}.get(case),
                    "note": "private-operator-note",
                },
                content_type="application/json",
            )
            assert response.status_code == 202
        assert not TriageReceipt.objects.exists()
        call_command("runworker", "--once")
        assert generation.call_count == len(cases)
    for run in runs:
        run.refresh_from_db()
        assert run.status == "completed"
    client.force_login(recipient)
    return owner.username, *runs


def _acknowledge(client, handoff):
    response = client.post(
        f"/console/api/triage/runs/{handoff.pk}/accept-handoff/",
        data={},
        content_type="application/json",
    )
    assert response.status_code == 200


def test_drill_requires_ack_and_only_reports_read_only_operational_evidence(
    drill, client, settings
):
    username, confirm, handoff, reject, correction = drill
    with pytest.raises(CommandError):
        _verify(*drill)
    _acknowledge(client, handoff)
    assert TriageReceipt.objects.count() == 2
    receipt = TriageReceipt.objects.get(run_id=confirm.pk, category="Acceso")
    corrected = TriageReceipt.objects.get(run_id=correction.pk, category="Facturación")
    assert receipt.pk != corrected.pk
    with respx.mock as router, CaptureQueriesContext(connection) as queries:
        report = _verify(*drill)
        second = io.StringIO()
        call_command(
            "verify_pilot_run",
            owner=username,
            confirm_run=str(confirm.pk),
            handoff_run=str(handoff.pk),
            reject_run=str(reject.pk),
            correction_run=str(correction.pk),
            stdout=second,
        )
        assert json.loads(second.getvalue()) == report
        assert not router.calls
    assert any("REPEATABLE READ, READ ONLY" in query["sql"] for query in queries)
    timings = report.pop("timings")
    assert timings.keys() == report["runs"].keys()
    for case, run in zip(("confirm", "handoff", "reject", "correction"), drill[1:], strict=True):
        queued = run.commands.get(topic="run_workflow").created_at
        events = run.event_records.filter(event_type="status_changed")
        running = events.filter(payload__status="running").order_by("sequence").first().created_at
        ready = events.get(payload__status="waiting_human").created_at
        assert timings[case] == {
            "queued_at": queued.isoformat(),
            "first_running_at": running.isoformat(),
            "recommendation_ready_at": ready.isoformat(),
            "queue_ms": (running - queued) / timedelta(milliseconds=1),
            "recommendation_ms": (ready - queued) / timedelta(milliseconds=1),
        }
    assert report == {
        "operational_evidence_verified": True,
        "scope": "recorded_workflow_evidence_only",
        "customer_consent_verified": False,
        "model_identity_attested": False,
        "pilot_acceptance_established": False,
        "workflow_id": str(confirm.workflow_id),
        "runs": {
            "confirm": str(confirm.pk),
            "handoff": str(handoff.pk),
            "reject": str(reject.pk),
            "correction": str(correction.pk),
        },
        "receipts": {
            "confirm": str(receipt.pk),
            "handoff": None,
            "reject": None,
            "correction": str(corrected.pk),
        },
        "handoff_acknowledged": True,
        "model": PILOT_MODEL,
        "model_digest": qualification.DIGEST,
        "qualification_sha256": settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256,
        "policy_sha256": settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256,
    }
    # Three-run drills still allow either form of explicit confirmation.
    for run in (confirm, correction):
        basic = _verify(username, run, handoff, reject)
        assert set(basic["runs"]) == {"confirm", "handoff", "reject"}
    with pytest.raises(CommandError):
        _verify(username, correction, handoff, reject, confirm)
    with pytest.raises(CommandError):
        _verify(username, confirm, handoff, reject, confirm)
    with pytest.raises(CommandError):
        _verify(username, reject, handoff, confirm)
    with pytest.raises(CommandError):
        _verify(username, confirm, handoff, handoff)
    with pytest.raises(CommandError):
        _verify("synthetic-reviewer", confirm, handoff, reject)


def test_drill_rejects_unpinned_or_demo_config(drill, client):
    _acknowledge(client, drill[2])
    for change in (
        {"DEMO_TRIAGE_ENABLED": True},
        {"TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256": ""},
        {"TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE": ""},
        {"TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256": "0" * 64},
    ):
        with override_settings(**change), pytest.raises(CommandError):
            _verify(*drill)


def test_drill_denies_incomplete_or_conflicting_evidence(drill, client):
    _, confirm, handoff, reject, correction = drill
    _acknowledge(client, handoff)
    valid = _verify(*drill)

    def deny_change(record, field, replacement):
        # Each command gets its own read-only transaction. Restore the original
        # value between checks so one refusal cannot mask a later regression.
        query = type(record).objects.filter(pk=record.pk)
        assert query.update(**{field: replacement}) == 1
        with pytest.raises(CommandError, match="Pilot drill evidence") as exc:
            _verify(*drill)
        assert "private" not in str(exc.value)
        assert query.update(**{field: getattr(record, field)}) == 1
        assert _verify(*drill) == valid

    command = confirm.commands.get(topic="run_workflow")
    unpinned = dict(command.payload)
    del unpinned["pilot_policy_sha256"]
    deny_change(command, "payload", unpinned)
    deny_change(command, "created_at", confirm.updated_at + timedelta(days=1))
    deny_change(reject.commands.get(topic="resume_workflow"), "attempts", 0)
    deny_change(reject.llm_invocations.get(), "model_name", "other")
    deny_change(confirm.commands.get(topic="resume_workflow"), "authorized_by_id", None)
    deny_change(handoff.event_records.get(event_type="hitl_waiting"), "event_type", "other")
    deny_change(TriageHandoff.objects.get(), "accepted_at", None)
    deny_change(
        TriageReceipt.objects.get(run_id=correction.pk),
        "payload",
        {"note": "private-operator-note"},
    )
    invalid = deepcopy(reject.checkpoint)
    invalid["human_inputs"]["approval"]["action"] = "private-operator-note"
    deny_change(reject, "checkpoint", invalid)
    extra = TriageReceipt.objects.get(run_id=confirm.pk)
    extra.pk = None
    extra.run_id = reject.pk
    extra.idempotency_key = f"{reject.pk}:save_ticket:tool"
    extra.save(force_insert=True)
    with pytest.raises(CommandError):
        _verify(*drill)
