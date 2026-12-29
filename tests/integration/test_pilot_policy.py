"""Synthetic records only. A passing test does not establish customer approval."""

import io
import json
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.services import create_run_sync
from src.triage.management.commands import collect_triage_predictions as collector
from src.triage.management.commands.qualify_pilot import OLLAMA_VERSION, QWEN_DIGEST
from src.triage.models import TriageMembership, TriageTeam
from src.triage.qualification import PilotQualificationError, require_qualified_pilot_run
from tests.integration.pilot_policy_helpers import enable_pilot_policy, pin_policy
from tests.unit import test_triage_qualification as fixtures

pilot = fixtures.pilot
pytestmark = pytest.mark.django_db
TICKET = {"ticket_id": "TEST-9", "text": "Invoice for synthetic@example.test"}


@pytest.fixture
def approved(pilot, settings, tmp_path, django_user_model):
    owner, workflow, _ = pilot
    recipient = django_user_model.objects.create_user(username="synthetic-recipient")
    team = TriageTeam.objects.create(name="Support", owner=owner)
    TriageMembership.objects.create(team=team, user=recipient)
    policy = enable_pilot_policy(settings, tmp_path, owner, team, recipient)
    return policy


def test_required_production_scope_cannot_fall_back_to_legacy(pilot, settings):
    owner, workflow, _ = pilot
    settings.TRIAGE_COMMERCIAL_PILOT_POLICY_REQUIRED = True
    with pytest.raises(PilotQualificationError):
        create_run_sync(workflow.pk, TICKET, owner)
    assert not WorkflowRun.objects.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"approved": False},
        {"approved": 1},
        {"version": True},
        {"expires_at": "2020-01-01T00:00:00Z"},
        {"valid_from": "2030-01-01"},
        {"model_version": "0.6.6"},
        {"model_digest": "f" * 64},
        {"inputs_sha256": "f" * 64},
        {"labels_sha256": "e" * 64},
        {"development_inputs_sha256": "f" * 64},
        {"ollama_base_url": "http://127.0.0.1:11434/v1"},
        {"customer_approval_ref": ""},
        {"processing_terms_ref": ""},
        {"retention_plan_ref": ""},
        {"data_fields": ["text"]},
        {"customer_name": "extra"},
        {"owner_id": 999999},
    ],
)
def test_mismatched_approval_refused_before_write(pilot, approved, settings, tmp_path, change):
    owner, workflow, _ = pilot
    pin_policy(settings, tmp_path, {**approved, **change})
    with pytest.raises(PilotQualificationError):
        create_run_sync(workflow.pk, TICKET, owner)
    assert not WorkflowRun.objects.exists()
    assert not OutboxMessage.objects.exists()


def test_new_run_minimizes_before_storage_and_rechecks_policy(pilot, approved, settings, tmp_path):
    owner, workflow, _ = pilot
    with pytest.raises(PilotQualificationError):
        create_run_sync(workflow.pk, {**TICKET, "recipient_id": owner.pk}, owner)
    run = create_run_sync(workflow.pk, TICKET, owner, idempotency_key="one")
    run.refresh_from_db()
    assert "synthetic@example.test" not in json.dumps(run.input_data)
    assert create_run_sync(workflow.pk, TICKET, owner, idempotency_key="one").pk == run.pk
    command = OutboxMessage.objects.get()
    assert command.payload["pilot_handoff"] == {k: approved[k] for k in ("team_id", "recipient_id")}
    assert command.payload["pilot_policy_sha256"] == settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256
    require_qualified_pilot_run(run)
    TriageMembership.objects.update(active=False)
    with pytest.raises(PilotQualificationError):
        require_qualified_pilot_run(run)
    TriageMembership.objects.update(active=True)
    Path(settings.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE).write_bytes(b"{}")
    with pytest.raises(PilotQualificationError):
        require_qualified_pilot_run(run)
    pin_policy(
        settings,
        tmp_path,
        {**approved, "expires_at": (timezone.now() + timedelta(days=2)).isoformat()},
    )
    with pytest.raises(PilotQualificationError):
        require_qualified_pilot_run(run)


def _paired(tmp_path, kind="customer_approved"):
    stdout = io.StringIO()
    call_command(
        "qualify_pilot",
        base_url=fixtures.ENDPOINT,
        inputs=str(tmp_path / "inputs.json"),
        labels=str(tmp_path / "labels.json"),
        development_inputs=str(tmp_path / "development-inputs.json"),
        output_dir=str(tmp_path / "pair"),
        dataset_kind=kind,
        stdout=stdout,
    )
    return json.loads(stdout.getvalue())


@pytest.mark.parametrize("kind", ["synthetic", "public_engineering", "customer_approved"])
def test_only_pinned_customer_cohort_can_qualify(approved, settings, tmp_path, monkeypatch, kind):
    pin_policy(settings, tmp_path, {**approved, "model_digest": QWEN_DIGEST})
    calls = []
    inputs, labels, _ = fixtures._corpus()

    async def simulated(rows, endpoint, metadata, prompt, *, timeout):
        assert [r.model_dump() for r in rows] == inputs
        assert metadata.model_digest == QWEN_DIGEST and metadata.model_version == OLLAMA_VERSION
        assert metadata.temperature == 0 and metadata.max_output_tokens == 512
        assert metadata.prompt_sha256 == prompt.sha256
        calls.append(prompt.revision)
        return fixtures._test_predictions(inputs, labels)

    monkeypatch.setattr(collector, "_collect", simulated)
    result = _paired(tmp_path, kind)
    assert result["ticket_count"] == 360
    assert set(result["metrics"]) == fixtures.DEFAULT_THRESHOLDS.keys()
    assert result["ready_for_new_admission"] is (kind == "customer_approved")
    assert calls == ["legacy", "revised"]
    with pytest.raises(CommandError):
        _paired(tmp_path, kind)
    assert calls == ["legacy", "revised"]


def test_regression_even_above_floors_is_a_failure(approved, settings, tmp_path, monkeypatch):
    pin_policy(settings, tmp_path, {**approved, "model_digest": QWEN_DIGEST})
    inputs, labels, _ = fixtures._corpus()

    async def simulate(rows, endpoint, metadata, prompt, *, timeout):
        predictions = fixtures._test_predictions(inputs, labels)
        if prompt.revision == "revised":
            row = next(r for r in predictions if r["output"]["category"] == "Facturación")
            row["output"]["category"] = "Otros"
        return predictions

    monkeypatch.setattr(collector, "_collect", simulate)
    with pytest.raises(CommandError, match="Qualification failed"):
        _paired(tmp_path)
    report = json.loads((tmp_path / "pair/qualification.json").read_bytes())
    assert all(report["commercial_pilot"]["metric_targets_met"].values())
    assert not report["baseline_comparison"]["metrics"]["critical_recall"]["no_regression"]
    assert report["ready_for_new_admission"] is False


def test_no_partial_output_when_second_collection_fails(approved, tmp_path, monkeypatch):
    async def fail_second(rows, endpoint, metadata, prompt, *, timeout):
        if prompt.revision == "revised":
            raise TimeoutError
        return fixtures._test_predictions(*fixtures._corpus()[:2])

    monkeypatch.setattr(collector, "_collect", fail_second)
    with pytest.raises(CommandError, match="Prediction collection failed"):
        _paired(tmp_path, "synthetic")
    assert not (tmp_path / "pair").exists()


def test_no_collection_before_validating_split_and_scope(approved, tmp_path, monkeypatch, settings):
    async def forbidden(*args, **kwargs):
        pytest.fail("No generation should be attempted")

    monkeypatch.setattr(collector, "_collect", forbidden)
    pin_policy(
        settings, tmp_path, {**approved, "model_digest": QWEN_DIGEST, "labels_sha256": "b" * 64}
    )
    with pytest.raises(CommandError):
        _paired(tmp_path)
    development = tmp_path / "development-inputs.json"
    rows = json.loads(development.read_bytes())
    rows[0]["text"] = " " + fixtures._corpus()[0][0]["text"].upper()
    development.write_text(json.dumps(rows))
    with pytest.raises(CommandError):
        _paired(tmp_path, "synthetic")
    assert not (tmp_path / "pair").exists()


def test_collector_checks_withdrawal_before_sending_a_ticket(
    approved, tmp_path, settings, monkeypatch
):
    async def withdraw(*args):
        Path(settings.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE).write_text("{}")

    async def forbidden(*args, **kwargs):
        pytest.fail("Withdrawal must stop physical requests")

    monkeypatch.setattr(collector, "require_live_ollama_identity", withdraw)
    monkeypatch.setattr(collector, "ollama_json", forbidden)
    with pytest.raises(CommandError):
        call_command(
            "collect_triage_predictions",
            base_url=fixtures.ENDPOINT,
            model_version=fixtures.VERSION,
            model_digest=fixtures.DIGEST,
            inputs=str(tmp_path / "inputs.json"),
            output=str(tmp_path / "raw.json"),
            dataset_kind="customer_approved",
        )
    assert not (tmp_path / "raw.json").exists()
