"""Load only the four meeting tickets, using the ordinary V2 run and outbox contracts."""

import json
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections

from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.services import create_run_sync, request_cancel
from src.runtimes.models import LLMRuntime
from src.triage.models import TriageDemoCase, TriageDemoMeeting, TriageReceipt
from src.triage.scenario import create_demo_workflow
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def operator(settings):
    settings.DEMO_TRIAGE_ENABLED = True
    settings.LLM_ALLOWED_BASE_URLS = ["http://127.0.0.1:11435/v1"]
    return get_user_model().objects.create_user(username="meeting-operator")


def seed_scenario(operator, tmp_path, *, version=2):
    runtime = LLMRuntime.objects.create(
        owner=operator,
        name="Synthetic runtime fixture",
        profile="ollama",
        base_url="http://127.0.0.1:11435/v1",
        allowed_models=["fixture:2"],
        capabilities={"structured_outputs": True, "temperature": True},
        enabled=True,
    )
    workflow = create_demo_workflow(operator, runtime, "fixture:2", schema_version=version)
    scenario = tmp_path / f"scenario-{workflow.pk}.json"
    scenario.write_text(
        json.dumps(
            {
                "schema_version": version,
                "runtime_id": str(runtime.pk),
                "workflow_id": str(workflow.pk),
                "base_url": runtime.base_url,
                "model": "fixture:2",
            }
        ),
        encoding="utf-8",
    )
    return workflow, scenario


def load(operator, scenario, meeting_id):
    result = StringIO()
    call_command(
        "load_triage_demo",
        "--operator",
        operator.username,
        "--scenario",
        str(scenario),
        "--meeting-id",
        str(meeting_id),
        stdout=result,
    )
    return json.loads(result.getvalue())


def test_reload_retains_original_runs_and_does_not_touch_other_runs(operator, tmp_path):
    workflow, scenario = seed_scenario(operator, tmp_path)
    unrelated = create_run_sync(
        workflow.pk, {"ticket_id": "ES-001", "subject": "Factura", "text": "Un cobro."}, operator
    )
    meeting_id = uuid4()
    source = scenario.read_bytes()

    report = load(operator, scenario, meeting_id)
    assert report["meeting_id"] == str(meeting_id)
    assert report["workflow_id"] == str(workflow.pk)
    assert [
        (row["ticket_id"], row["expected_action"], row["expected_category"])
        for row in report["runs"]
    ] == [
        ("ES-B02", "confirm", "Facturación"),
        ("ES-B08", "confirm", "Soporte técnico"),
        ("ES-B19", "handoff", None),
        ("ES-B11", "reject", None),
    ]
    assert all(row["status"] == "pending" for row in report["runs"])
    cases = list(TriageDemoCase.objects.filter(meeting_id=meeting_id).select_related("run"))
    for case in cases:
        assert case.run.workflow_id == workflow.pk
        assert case.run.output_schema_snapshots["classify"]["version"] == 2
        assert set(case.run.input_data) == {"ticket_id", "subject", "text"}
        assert case.run.input_data["ticket_id"] == case.ticket_id
        command = OutboxMessage.objects.get(run=case.run)
        assert command.topic == "run_workflow" and command.status == "pending"

    async_to_sync(request_cancel)(cases[0].run_id, operator)
    report["runs"][0]["status"] = "cancelled"
    assert load(operator, scenario, meeting_id) == report
    assert WorkflowRun.objects.count() == 5
    assert OutboxMessage.objects.count() == 5
    assert Workflow.objects.count() == LLMRuntime.objects.count() == 1
    assert TriageDemoMeeting.objects.count() == 1
    assert TriageReceipt.objects.count() == 0
    assert scenario.read_bytes() == source
    unrelated.refresh_from_db()
    assert unrelated.status == "pending"


def test_partial_batch_rolls_back_and_same_meeting_can_be_retried(operator, settings, tmp_path):
    _, scenario = seed_scenario(operator, tmp_path)
    meeting_id = uuid4()
    settings.EXECUTION_MAX_PENDING_RUNS = 2
    with pytest.raises(CommandError, match="execution_backlog_exceeded"):
        load(operator, scenario, meeting_id)
    assert not TriageDemoMeeting.objects.exists()
    assert not WorkflowRun.objects.exists()
    assert not OutboxMessage.objects.exists()
    assert not TriageDemoCase.objects.exists()

    settings.EXECUTION_MAX_PENDING_RUNS = 100
    assert len(load(operator, scenario, meeting_id)["runs"]) == 4


def test_meeting_uuid_cannot_be_rebound_to_another_scenario(operator, tmp_path):
    _, scenario = seed_scenario(operator, tmp_path)
    _, other = seed_scenario(operator, tmp_path)
    meeting_id = uuid4()
    original = load(operator, scenario, meeting_id)
    with pytest.raises(CommandError, match="another operator or scenario"):
        load(operator, other, meeting_id)
    assert load(operator, scenario, meeting_id) == original

    separate = load(operator, other, uuid4())
    assert [row["ticket_id"] for row in separate["runs"]] == [
        row["ticket_id"] for row in original["runs"]
    ]
    assert {row["run_id"] for row in separate["runs"]}.isdisjoint(
        row["run_id"] for row in original["runs"]
    )


def test_requires_explicit_local_demo_and_v2_seed(operator, settings, tmp_path):
    _, v1 = seed_scenario(operator, tmp_path, version=1)
    with pytest.raises(CommandError, match="--schema-version 2"):
        load(operator, v1, uuid4())
    settings.DEMO_TRIAGE_ENABLED = False
    with pytest.raises(CommandError, match="DEMO_TRIAGE_ENABLED"):
        load(operator, v1, uuid4())
    assert not TriageDemoMeeting.objects.exists()
    assert not WorkflowRun.objects.exists()


@pytest.mark.postgresql
def test_concurrent_loads_share_one_committed_batch(operator, tmp_path):
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent meeting loading uses PostgreSQL row locking")
    _, scenario = seed_scenario(operator, tmp_path)
    meeting_id = uuid4()
    ready = Barrier(2, timeout=10)

    def load_together():
        try:
            ready.wait()
            return load(operator, scenario, meeting_id)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(load_together)
        second = pool.submit(load_together)
        assert first.result(timeout=20) == second.result(timeout=20)
    assert TriageDemoMeeting.objects.count() == 1
    assert TriageDemoCase.objects.count() == WorkflowRun.objects.count() == 4
    assert OutboxMessage.objects.count() == 4
