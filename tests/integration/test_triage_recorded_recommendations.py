"""Replay failure shapes from TR-07 with synthetic tickets and the real review flow."""

import json
from io import StringIO

import pytest
import respx
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import Client

from src.runs.services import create_run_sync
from src.runtimes.models import LLMRuntime
from src.triage.models import TriageReceipt, TriageSinkAttempt
from src.triage.scenario import create_demo_workflow
from src.triage.schemas import TicketClassificationV2, TriageDecisionV2

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]
ENDPOINT = "http://127.0.0.1:11435/v1"
MODEL = "recorded-recommendation-fixture:1"


@pytest.mark.parametrize(
    "subject,body,model_outcome,model_category,operator_action,operator_category,note",
    [
        pytest.param(
            "Вход в личный кабинет",
            "После ввода пароля система просит код подтверждения со старого телефона. "
            "Помогите восстановить вход.",
            "handoff",
            None,
            "confirm",
            "Acceso",
            "Запрос относится к восстановлению доступа.",
            id="account-recovery-corrected",
        ),
        pytest.param(
            "Справка об использовании сервиса",
            "Помогите получить справку о том, как давно наша организация использует сервис. "
            "Платежи подтверждать не требуется.",
            "classify",
            "Acceso",
            "confirm",
            "Otros",
            "Нужна справка об использовании сервиса.",
            id="defined-service-request-corrected",
        ),
        pytest.param(
            "Нужна помощь",
            "После этого всё выглядит странно. Помогите, пожалуйста.",
            "classify",
            "Soporte técnico",
            "handoff",
            None,
            "Нужно уточнить, какая функция затронута и что именно происходит.",
            id="vague-request-handed-off",
        ),
    ],
)
def test_operator_decision_controls_write_after_recorded_model_error(
    settings,
    live_server,
    subject,
    body,
    model_outcome,
    model_category,
    operator_action,
    operator_category,
    note,
):
    if connection.vendor != "postgresql":
        pytest.skip("The worker and live sink use PostgreSQL")

    settings.DEMO_TRIAGE_ENABLED = True
    settings.TRIAGE_COMMERCIAL_PILOT_ENABLED = False
    settings.DEMO_TRIAGE_SINK_URL = (
        f"{live_server.url.replace('localhost', '127.0.0.1')}/api/demo/triage/sink/"
    )
    settings.DEMO_TRIAGE_SINK_TOKEN = "recommendation-protocol-fixture-only"
    settings.BILLING_ENABLED = False
    settings.LLM_ALLOWED_BASE_URLS = [ENDPOINT]
    owner = get_user_model().objects.create_user(username="recorded-recommendation-operator")
    runtime = LLMRuntime.objects.create(
        owner=owner,
        name="Recorded recommendation fixture",
        profile=LLMRuntime.Profile.OLLAMA,
        base_url=ENDPOINT,
        allowed_models=[MODEL],
        capabilities={"structured_outputs": True, "temperature": True},
    )
    workflow = create_demo_workflow(owner, runtime, MODEL, schema_version=2)
    ticket = {"ticket_id": "RU-REPLAY-001", "subject": subject, "text": body}
    run = create_run_sync(workflow.pk, ticket, owner)
    recommendation = TicketClassificationV2(
        outcome=model_outcome,
        category=model_category,
        reason="Recomendación reproducida por la prueba.",
    )
    decision = TriageDecisionV2(
        action=operator_action,
        approved=operator_action == "confirm",
        category=operator_category,
        note=note,
    )

    with respx.mock(assert_all_called=False) as router:
        model = router.post(f"{ENDPOINT}/chat/completions").respond(
            json={
                "id": "recorded-recommendation-fixture",
                "object": "chat.completion",
                "created": 1,
                "model": MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": recommendation.model_dump_json(),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 80, "completion_tokens": 25, "total_tokens": 105},
            }
        )
        sink = router.post(settings.DEMO_TRIAGE_SINK_URL).pass_through()
        call_command("runworker", "--once", stdout=StringIO())
        assert model.call_count == 1
        assert not sink.called
        assert not TriageReceipt.objects.exists()
        messages = json.loads(model.calls.last.request.content)["messages"]
        assert subject in messages[-1]["content"] and body in messages[-1]["content"]

        client = Client(enforce_csrf_checks=True)
        client.force_login(owner)
        csrf = client.get("/console/api/session/").json()["csrf_token"]
        row = client.get("/console/api/triage/runs/").json()["results"][0]
        assert row["id"] == str(run.pk)
        assert row["ticket_id"] == ticket["ticket_id"]
        assert row["waiting_for_approval"] and row["receipt"] is None
        assert row["classification"] == recommendation.model_dump(mode="json")
        response = client.post(
            f"/console/api/triage/runs/{run.pk}/confirm/",
            data=decision.model_dump_json(),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf,
            HTTP_IDEMPOTENCY_KEY=f"review-{run.pk}",
        )
        assert response.status_code == 202
        assert not sink.called
        call_command("runworker", "--once", stdout=StringIO())
        assert model.call_count == 1

    run.refresh_from_db()
    assert run.status == "completed"
    assert run.output_data == {"result": decision.model_dump(mode="json")}
    assert run.checkpoint["node_states"]["classify"]["result"] == recommendation.model_dump(
        mode="json"
    )
    if decision.approved:
        receipt = TriageReceipt.objects.get(run_id=run.pk)
        assert receipt.category == operator_category
        assert receipt.payload["classification"] == recommendation.model_dump(mode="json")
        assert receipt.payload["confirmation"] == decision.model_dump(mode="json")
        assert sink.called
        assert TriageSinkAttempt.objects.get(receipt=receipt).outcome == "created"
    else:
        assert run.checkpoint["skipped"] == ["save_ticket"]
        assert not sink.called
        assert not TriageReceipt.objects.exists()
        assert not TriageSinkAttempt.objects.exists()
