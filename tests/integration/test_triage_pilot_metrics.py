"""Verify the measured report against persisted review and per-attempt metering."""

import json
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from src.runs.models import RunEvent, WorkflowRun
from src.triage.access import MANUAL_HANDOFF_EVENT
from src.triage.scenario import create_demo_workflow
from src.usage.models import LLMInvocation

pytestmark = pytest.mark.django_db


def decision(action, category=None):
    return {"action": action, "category": category}


def attempt(run, number, *, cost=None, currency="USD", dispatched=True):
    LLMInvocation.objects.create(
        owner=run.billing_owner,
        run=run,
        node_id="classify",
        logical_call=0,
        attempt=number,
        model_name="test-model",
        provider="ollama",
        operation="chat",
        reserved_tokens=100,
        max_output_tokens=20,
        currency=currency,
        cost=cost,
        dispatched_at=timezone.now() if dispatched else None,
    )


@pytest.fixture
def cohort(settings, django_user_model):
    settings.DEMO_TRIAGE_ENABLED = True
    owner = django_user_model.objects.create_user(username="pilot-owner")
    staff = django_user_model.objects.create_user(username="pilot-staff", is_staff=True)
    workflow = create_demo_workflow(owner, None, "pilot", schema_version=2)
    runs = []
    for suggested, final in (
        ("Acceso", decision("confirm", "Facturación")),
        (None, decision("handoff")),
    ):
        runs.append(
            WorkflowRun.objects.create(
                workflow=workflow,
                billing_owner=owner,
                status="completed",
                input_data={"text": "private ticket content"},
                output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 2}},
                checkpoint={
                    "completed": ["classify", "approval"],
                    "node_states": {
                        "classify": {
                            "result": {
                                "outcome": "classify" if suggested else "handoff",
                                "category": suggested,
                                "reason": "private model explanation",
                            }
                        }
                    },
                    "human_inputs": {
                        "approval": {
                            **final,
                            "approved": final["action"] == "confirm",
                            "note": "private reviewer note",
                        }
                    },
                },
            )
        )
    return owner, staff, runs


def measurements(runs):
    return {
        "tickets": [
            {
                "run_id": str(run.pk),
                "baseline_active_seconds": 300,
                "assisted_active_seconds": adjusted,
                "expected_decision": expected,
                "baseline_decision": baseline,
            }
            for run, adjusted, expected, baseline in zip(
                runs,
                [100, 200],
                [decision("confirm", "Facturación"), decision("handoff")],
                [decision("confirm", "Acceso"), decision("handoff")],
                strict=True,
            )
        ],
        "economics": {
            "currency": "USD",
            "hourly_staff_cost": "36",
            "baseline_nonlabor_cost_per_ticket": "0.50",
            "assisted_nonlabor_cost_per_ticket": "0.75",
            "monthly_fixed_cost": "250",
            "setup_cost": "2000",
            "monthly_ticket_volume": 1000,
        },
    }


def report(path, owner, operator, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    output = StringIO()
    call_command(
        "triage_pilot_metrics",
        measurements=str(path),
        owner=owner.username,
        operator=operator.username,
        stdout=output,
    )
    assert "private" not in output.getvalue()
    assert all(row["run_id"] not in output.getvalue() for row in data["tickets"])
    return json.loads(output.getvalue())


def test_paired_outcomes_costs_and_economics(cohort, tmp_path):
    owner, staff, runs = cohort
    attempt(runs[0], 1, cost=Decimal("0.03"))
    attempt(runs[1], 1, cost=Decimal("0.05"))
    attempt(runs[1], 2, dispatched=False)
    result = report(tmp_path / "pilot.json", owner, staff, measurements(runs))
    assert result["measured_tickets"] == 2
    assert result["active_handling_time"] == {
        "baseline_mean_seconds": "300.00",
        "assisted_mean_seconds": "150.00",
        "saved_mean_seconds": "150.00",
        "saved_total_seconds": 300,
    }
    assert result["routing_errors"] == {
        "baseline": 1,
        "assisted": 0,
        "reduction": 1,
        "reduction_percent": "100.00",
    }
    assert result["recommendations"] == {
        "validated": 2,
        "accepted_unchanged": 1,
        "accepted_unchanged_percent": "50.00",
    }
    assert result["model_cost_estimates"]["complete_estimate_per_ticket"] == {
        "currency": "USD",
        "estimate": "0.04000000",
    }
    assert result["financial_projection"] == {
        "currency": "USD",
        "monthly_ticket_volume": 1000,
        "baseline_cost_per_ticket": "3.50",
        "assisted_cost_per_ticket": "2.25",
        "projected_monthly_net_savings": "1000.00",
        "projected_payback_months": "2.00",
    }


def test_missing_costs_and_manual_handoff_are_reported_separately(cohort, tmp_path):
    owner, staff, runs = cohort
    runs[1].status = "failed"
    runs[1].checkpoint = {}
    runs[1].save(update_fields=["checkpoint", "status"])
    RunEvent.objects.create(
        run=runs[1], sequence=1, event_type=MANUAL_HANDOFF_EVENT, payload={"action": "handoff"}
    )
    attempt(runs[0], 1, cost=Decimal("0.03"))
    attempt(runs[0], 2, cost=Decimal("0.08"), currency="EUR")
    attempt(runs[1], 1)
    data = measurements(runs)
    del data["economics"]
    result = report(tmp_path / "pilot.json", owner, staff, data)
    assert result["routing_errors"]["assisted"] == 0
    assert result["recommendations"]["validated"] == 1
    assert result["model_cost_estimates"]["unpriced_attempts"] == 1
    assert result["model_cost_estimates"]["complete_estimate_per_ticket"] is None
    assert set(result["model_cost_estimates"]["recorded_estimate_by_currency"]) == {"USD", "EUR"}
    assert result["financial_projection"] is None


def test_report_rejects_other_owners_duplicates_and_unreviewed_runs(cohort, tmp_path):
    owner, staff, runs = cohort
    path = tmp_path / "pilot.json"
    data = measurements(runs)
    with pytest.raises(CommandError, match="active staff"):
        report(path, owner, owner, data)
    with pytest.raises(CommandError, match="unavailable for this owner"):
        report(path, staff, staff, data)
    with pytest.raises(CommandError, match="documented contract"):
        report(path, owner, staff, {"tickets": [data["tickets"][0]] * 2})
    runs[1].status = "waiting_human"
    runs[1].save(update_fields=["status"])
    with pytest.raises(CommandError, match="completed or manually handed-off"):
        report(path, owner, staff, data)


@pytest.mark.parametrize("case", ["partial", "absent", "two-attempts", "manual"])
def test_missing_costs_and_denominators(cohort, tmp_path, case):
    owner, staff, runs = cohort
    data = measurements(runs)
    data["economics"]["monthly_fixed_cost"] = "5000"
    for row in data["tickets"]:
        row["baseline_decision"] = row["expected_decision"]
    attempt(runs[1], 1, cost=Decimal("0.25"))
    if case == "partial":
        attempt(runs[0], 1, cost=None)
    if case == "two-attempts":
        attempt(runs[0], 1, cost=Decimal("0.10"))
        attempt(runs[0], 2, cost=Decimal("0.20"))
    if case == "manual":
        runs[0].status = "failed"
        runs[0].checkpoint = {}
        runs[0].save(update_fields=["checkpoint", "status"])
        RunEvent.objects.create(
            run=runs[0],
            sequence=1,
            event_type=MANUAL_HANDOFF_EVENT,
            payload={"action": "handoff"},
        )
    result = report(tmp_path / "sample.json", owner, staff, data)
    assert result["routing_errors"]["baseline"] == 0
    assert result["financial_projection"]["projected_payback_months"] is None
    costs = result["model_cost_estimates"]
    if case == "two-attempts":
        assert costs["dispatched_attempts"] == 3
    else:
        assert costs["complete_estimate_per_ticket"] is None
    if case == "manual":
        assert result["recommendations"]["accepted_unchanged_percent"] == "100.00"
    else:
        assert result["recommendations"]["accepted_unchanged_percent"] == "50.00"
