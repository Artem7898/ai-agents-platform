"""Workflow input keys and identifiers survive the API and PostgreSQL unchanged."""

import pytest
from rest_framework.test import APIClient

from src.runs.executor import evaluate_condition
from src.workflows.models import Workflow
from src.workflows.schemas import ConditionPredicate


@pytest.mark.django_db
@pytest.mark.parametrize("operand", [9007199254740991, "9007199254740993", 9007199254740993])
def test_workflow_reference_keeps_its_original_type_and_unicode_key(django_user_model, operand):
    client = APIClient()
    client.force_authenticate(user=django_user_model.objects.create_user(username="reviewer"))
    key = "краи\u0306"
    predicate = {"path": f"input.{key}", "op": "eq", "value": operand}
    payload = {
        "name": "📋" * 256,
        "nodes": [{"id": "route", "kind": "condition", "config": {"condition": predicate}}],
        "edges": [],
        "output_node_id": "route",
    }
    response = client.post("/api/v1/workflows/", payload, format="json")
    assert response.status_code == 201, response.data
    saved = Workflow.objects.get(pk=response.data["id"]).to_spec()
    assert saved.name == payload["name"]
    condition = ConditionPredicate.model_validate(saved.nodes[0].config["condition"])
    assert evaluate_condition(condition, {"input": {key: operand}})
    assert not evaluate_condition(condition, {"input": {key: 9007199254740992}})
