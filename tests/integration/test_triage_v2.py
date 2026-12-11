"""V2 adds independent non-write outcomes without changing frozen V1 runs."""

import copy
import json
from uuid import uuid4

import pytest
import respx
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from pydantic import ValidationError

from src.agents.models import Agent
from src.agents.tool_context import ToolExecutionContext
from src.agents.tool_registry import ToolRegistry
from src.runs.executor import WorkflowExecutor
from src.runs.services import create_run
from src.triage.models import TriageReceipt
from src.triage.prompts import get_pilot_prompt
from src.triage.scenario import create_demo_workflow, load_demo_scenario
from src.triage.schemas import (
    ConfirmedCategoryV1,
    SinkSubmissionV2,
    TicketClassificationV2,
    TriageDecisionV2,
)
from src.workflows.output_schemas import OutputSchemaRegistry

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "outcome,category", [("classify", None), ("handoff", "Acceso"), ("reject", "Otros")]
)
def test_recommendation_outcome_is_distinct_from_category(outcome, category):
    with pytest.raises(ValidationError):
        TicketClassificationV2(outcome=outcome, category=category, reason="No es una categoría.")


@pytest.mark.parametrize("action", ["handoff", "reject"])
@pytest.mark.parametrize(
    "approved,category,note",
    [(True, None, "Razón"), (False, "Acceso", "Razón"), (False, None, " ")],
)
def test_nonwrite_decisions_cannot_smuggle_approval(action, approved, category, note):
    with pytest.raises(ValidationError):
        TriageDecisionV2(action=action, approved=approved, category=category, note=note)


def test_v1_contract_and_registered_fingerprint_remain_separate():
    old = OutputSchemaRegistry.get({"id": "ticket_classification", "version": 1})
    new = OutputSchemaRegistry.get({"id": "ticket_classification", "version": 2})
    assert old.fingerprint != new.fingerprint
    assert set(old.json_schema["properties"]) == {"category", "reason"}
    assert set(new.json_schema["properties"]) == {"outcome", "category", "reason"}
    with pytest.raises(ValidationError):
        ConfirmedCategoryV1(approved=False, category="Acceso")


def paused_run(version):
    owner = get_user_model().objects.create_user(username="v2-" + uuid4().hex)
    workflow = create_demo_workflow(owner, None, "fixture", schema_version=version)
    ticket = {"ticket_id": "ES-001", "subject": "Factura", "text": "Se ha cobrado dos veces."}
    run = async_to_sync(create_run)(workflow.pk, ticket, owner)
    classification = {"category": "Facturación", "reason": "Una factura duplicada."}
    if version == 2:
        classification = {"outcome": "handoff", "category": None, "reason": "Necesita revisión."}
    run.status = "waiting_human"
    run.checkpoint = {
        "completed": ["classify"],
        "waiting": ["approval"],
        "node_states": {"classify": {"done": True, "result": classification}},
        "context": {"input": ticket, "nodes": {"classify": {"result": classification}}},
    }
    run.save()
    return owner, workflow, run, classification


@pytest.mark.parametrize("action", ["handoff", "reject"])
def test_nonwrite_outcome_completes_same_run_and_never_calls_sink(settings, action):
    settings.DEMO_TRIAGE_ENABLED = True
    _, _, run, _ = paused_run(2)
    decision = {
        "action": action,
        "approved": False,
        "category": None,
        "note": "Revisión de una persona.",
    }
    with respx.mock as router:
        async_to_sync(WorkflowExecutor(run.pk).resume)({"node_id": "approval", "input": decision})
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.output_data == {"result": decision}
    assert run.checkpoint["human_inputs"]["approval"] == decision
    assert run.checkpoint["skipped"] == ["save_ticket"]
    assert not router.calls
    assert TriageReceipt.objects.count() == 0


def test_old_paused_run_resumes_with_frozen_v1_after_v2_is_created(settings):
    settings.DEMO_TRIAGE_ENABLED = True
    settings.DEMO_TRIAGE_SINK_URL = "http://127.0.0.1:8021/api/demo/triage/sink/"
    settings.DEMO_TRIAGE_SINK_TOKEN = "v1-test-only"
    owner, old_workflow, run, _ = paused_run(1)
    frozen = copy.deepcopy(run.output_schema_snapshots)
    new_workflow = create_demo_workflow(owner, None, "fixture", schema_version=2)
    assert new_workflow.version == old_workflow.version + 1
    decision = {"approved": True, "category": "Facturación", "note": "Confirmado."}
    receipt = {
        "receipt_id": str(uuid4()),
        "idempotency_key": f"{run.pk}:save_ticket:tool",
        "run_id": str(run.pk),
        "ticket_id": "ES-001",
        "category": "Facturación",
    }
    with respx.mock as router:
        route = router.post(settings.DEMO_TRIAGE_SINK_URL).respond(201, json=receipt)
        async_to_sync(WorkflowExecutor(run.pk).resume)({"node_id": "approval", "input": decision})
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.output_schema_snapshots == frozen
    assert frozen["classify"]["version"] == 1
    assert run.output_data == {"result": receipt}
    forwarded = json.loads(route.calls.last.request.content)
    assert "schema_version" not in forwarded
    assert set(forwarded["classification"]) == {"category", "reason"}
    assert route.call_count == 1


def test_v2_explicit_confirmation_retains_original_handoff_recommendation(settings):
    settings.DEMO_TRIAGE_ENABLED = True
    settings.DEMO_TRIAGE_SINK_URL = "http://127.0.0.1:8021/api/demo/triage/sink/"
    settings.DEMO_TRIAGE_SINK_TOKEN = "v2-test-only"
    _, _, run, recommendation = paused_run(2)
    decision = {
        "action": "confirm",
        "approved": True,
        "category": "Acceso",
        "note": "He comprobado la cuenta.",
    }
    receipt = {
        "receipt_id": str(uuid4()),
        "idempotency_key": f"{run.pk}:save_ticket:tool",
        "run_id": str(run.pk),
        "ticket_id": "ES-001",
        "category": "Acceso",
    }
    with respx.mock as router:
        route = router.post(settings.DEMO_TRIAGE_SINK_URL).respond(201, json=receipt)
        async_to_sync(WorkflowExecutor(run.pk).resume)({"node_id": "approval", "input": decision})
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.output_data == {"result": decision}
    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["schema_version"] == 2
    assert forwarded["classification"] == recommendation
    assert forwarded["confirmation"] == decision


def test_revised_prompt_preserves_waiting_legacy_v2_run(settings):
    settings.DEMO_TRIAGE_ENABLED = True
    owner, old_workflow, run, _ = paused_run(2)
    frozen_agent = copy.deepcopy(run.agent_snapshots)
    frozen_graph = copy.deepcopy(run.workflow_snapshot)
    legacy = get_pilot_prompt()
    old_agent_id = str(old_workflow.nodes[0]["agent_id"])
    assert frozen_agent[old_agent_id]["spec"]["system_prompt"] == legacy.system

    revised = get_pilot_prompt("revised")
    updated = create_demo_workflow(owner, None, "fixture", schema_version=2, prompt=revised)
    new_run = async_to_sync(create_run)(updated.pk, run.input_data, owner)
    new_agent_id = str(updated.nodes[0]["agent_id"])
    assert updated.version == old_workflow.version + 1
    assert new_run.output_schema_snapshots == run.output_schema_snapshots
    assert new_run.agent_snapshots[new_agent_id]["spec"]["system_prompt"] == revised.system
    assert (
        new_run.workflow_snapshot["nodes"][0]["config"]["prompt_template"] == revised.user_template
    )

    decision = {
        "action": "handoff",
        "approved": False,
        "category": None,
        "note": "Necesita revisión.",
    }
    with respx.mock as router:
        async_to_sync(WorkflowExecutor(run.pk).resume)({"node_id": "approval", "input": decision})
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.agent_snapshots == frozen_agent
    assert run.workflow_snapshot == frozen_graph
    assert not router.calls and not TriageReceipt.objects.exists()


@pytest.mark.parametrize("action", ["handoff", "reject"])
def test_v2_sink_and_tool_reject_nonwrite_decision_before_network(settings, client, action):
    settings.DEMO_TRIAGE_ENABLED = True
    settings.DEMO_TRIAGE_SINK_TOKEN = "v2-test-only"
    _, workflow, run, classification = paused_run(2)
    decision = {"action": action, "approved": False, "category": None, "note": "No guardar."}
    data = {
        "schema_version": 2,
        "run_id": str(run.pk),
        "workflow_id": str(workflow.pk),
        "node_id": "save_ticket",
        "idempotency_key": f"{run.pk}:save_ticket:tool",
        "ticket_id": "ES-001",
        "classification": classification,
        "confirmation": decision,
    }
    with pytest.raises(ValidationError):
        SinkSubmissionV2.model_validate_json(json.dumps(data))
    response = client.post(
        "/api/demo/triage/sink/",
        data=json.dumps(data),
        content_type="application/json",
        headers={
            "X-Demo-Triage-Token": settings.DEMO_TRIAGE_SINK_TOKEN,
            "Idempotency-Key": data["idempotency_key"],
        },
    )
    assert response.status_code == 400
    tool = next(
        item for item in ToolRegistry.get_specs() if item.name == "save_ticket_classification_v2"
    )
    context = ToolExecutionContext(
        run_id=run.pk,
        workflow_id=workflow.pk,
        node_id="save_ticket",
        owner_id=workflow.owner_id,
        tool_call_id="tool",
        idempotency_key=data["idempotency_key"],
    )
    with respx.mock as router, pytest.raises(ValidationError):
        async_to_sync(ToolRegistry.execute)(
            tool.name,
            {"ticket_id": "ES-001", "classification": classification, "confirmation": decision},
            allowed_tool_ids=[tool.id],
            execution_context=context,
        )
    assert not router.calls
    assert TriageReceipt.objects.count() == 0


@pytest.mark.parametrize("prompt_revision", [None, "revised"])
def test_seed_probes_the_exact_v2_contract_before_enabling_runtime(
    settings, tmp_path, prompt_revision
):
    from django.core.management import call_command

    from src.runtimes.models import LLMRuntime

    owner = get_user_model().objects.create_user(username="v2-seed-" + uuid4().hex)
    settings.DEMO_TRIAGE_ENABLED = True
    endpoint = "http://127.0.0.1:11435/v1"
    settings.LLM_ALLOWED_BASE_URLS = [endpoint]
    prompt = get_pilot_prompt(prompt_revision or "legacy")
    prompt_args = ["--prompt-revision", prompt_revision] if prompt_revision is not None else []
    with respx.mock as router:
        router.get("http://127.0.0.1:11435/api/version").respond(
            200, json={"version": "protocol-fixture"}
        )
        router.get("http://127.0.0.1:11435/api/tags").respond(
            200,
            json={
                "models": [
                    {"name": "fixture:2", "model": "fixture:2", "digest": "sha256:" + "a" * 64}
                ]
            },
        )
        response = {
            "model": "fixture:2",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(
                            {
                                "outcome": "handoff",
                                "category": None,
                                "reason": "Datos insuficientes.",
                            }
                        )
                    },
                }
            ],
        }
        probe = router.post(endpoint + "/chat/completions").respond(200, json=response)
        call_command(
            "triage_demo",
            "seed",
            "--operator",
            owner.username,
            "--base-url",
            endpoint,
            "--model",
            "fixture:2",
            "--schema-version",
            "2",
            *prompt_args,
            "--mock-provider",
            "--output",
            str(tmp_path / "seed-v2"),
        )
        sent = json.loads(probe.calls.last.request.content)
    schema = sent["response_format"]["json_schema"]
    assert schema["name"] == "TicketClassificationV2"
    assert set(schema["schema"]["properties"]) == {"outcome", "category", "reason"}
    assert sent["messages"][0] == {"role": "system", "content": prompt.system}
    scenario_path = tmp_path / "seed-v2/scenario.json"
    scenario, workflow = load_demo_scenario(scenario_path, owner)
    assert scenario["schema_version"] == 2
    assert scenario["prompt_revision"] == prompt.revision
    assert scenario["prompt_sha256"] == prompt.sha256
    assert scenario["probe"]["provider"] == "mock_ollama_protocol"
    assert scenario["probe"]["validated_output"]["outcome"] == "handoff"
    assert Agent.objects.get(pk=workflow.nodes[0]["agent_id"]).system_prompt == prompt.system
    assert LLMRuntime.objects.get(pk=scenario["runtime_id"]).enabled is True
    if prompt_revision is None:
        del scenario["prompt_revision"], scenario["prompt_sha256"]
        scenario_path.write_text(json.dumps(scenario))
        assert load_demo_scenario(scenario_path, owner)[1] == workflow
