"""Run a live-demo meeting with a local model protocol fixture and the real sink."""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import Client

from src.runs.models import OutboxMessage, WorkflowRun
from src.triage.models import TriageReceipt, TriageSinkAttempt

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]
FIXTURE_MODEL = "meeting-protocol-fixture:1"
EXPECTED = {
    "ES-B02": ("confirm", "Facturación"),
    "ES-B08": ("confirm", "Soporte técnico"),
    "ES-B19": ("handoff", None),
    "ES-B11": ("reject", None),
}


@pytest.fixture
def meeting_ollama(settings, advertising_recommendation):
    requests = []
    fixture_path = Path(settings.BASE_DIR) / "src/triage/data/live_demo_cases.json"
    fixtures = json.loads(fixture_path.read_text(encoding="utf-8"))

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, value):
            payload = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if self.path == "/api/version":
                self.respond({"version": "meeting-protocol-fixture"})
            elif self.path == "/api/tags":
                self.respond({"models": [{"model": FIXTURE_MODEL, "digest": "sha256:" + "a" * 64}]})
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            prompt = request["messages"][-1]["content"]
            ticket_id = next(
                (
                    case["ticket_id"]
                    for case in fixtures
                    if prompt.startswith(f"Asunto: {case['subject']}\n")
                ),
                None,
            )
            if ticket_id == "ES-B11":
                outcome, category = advertising_recommendation
            else:
                action = EXPECTED[ticket_id][0] if ticket_id else "confirm"
                outcome, category = (
                    ("classify", "Facturación") if action == "confirm" else (action, None)
                )
            self.respond(
                {
                    "id": "chatcmpl-fixture-" + uuid.uuid4().hex,
                    "object": "chat.completion",
                    "created": 1,
                    "model": FIXTURE_MODEL,
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    {
                                        "outcome": outcome,
                                        "category": category,
                                        "reason": "Recomendación simulada para la prueba.",
                                    }
                                ),
                            },
                        },
                    ],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 25, "total_tokens": 105},
                }
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def command_json(command, *arguments):
    output = StringIO()
    call_command(command, *arguments, stdout=output)
    return json.loads(output.getvalue())


@pytest.mark.parametrize(
    "advertising_recommendation",
    [("reject", None), ("classify", "Otros")],
    ids=["model-rejects-advertising", "model-misclassifies-advertising"],
)
def test_meeting_load_review_and_report_are_repeatable(
    settings, live_server, tmp_path, meeting_ollama, advertising_recommendation
):
    if connection.vendor != "postgresql":
        pytest.skip("The live meeting uses PostgreSQL")

    endpoint, requests = meeting_ollama
    settings.DEMO_TRIAGE_ENABLED = True
    settings.DEMO_TRIAGE_SINK_URL = (
        f"{live_server.url.replace('localhost', '127.0.0.1')}/api/demo/triage/sink/"
    )
    settings.DEMO_TRIAGE_SINK_TOKEN = "meeting-protocol-fixture-only"
    settings.BILLING_ENABLED = False
    settings.LLM_ALLOWED_BASE_URLS = [endpoint]
    operator = get_user_model().objects.create_user(username="meeting-fixture-operator")
    evidence = tmp_path / "seed"
    call_command(
        "triage_demo",
        "seed",
        "--operator",
        operator.username,
        "--base-url",
        endpoint,
        "--model",
        FIXTURE_MODEL,
        "--schema-version",
        "2",
        "--mock-provider",
        "--output",
        str(evidence),
        stdout=StringIO(),
    )
    meeting_id = str(uuid.uuid4())
    load = (
        "--operator",
        operator.username,
        "--scenario",
        str(evidence / "scenario.json"),
        "--meeting-id",
        meeting_id,
    )
    meeting = command_json("load_triage_demo", *load)
    assert meeting["meeting_id"] == meeting_id
    cases = {case["ticket_id"]: case for case in meeting["runs"]}
    assert {
        ticket_id: (case["expected_action"], case["expected_category"])
        for ticket_id, case in cases.items()
    } == EXPECTED
    repeated = command_json("load_triage_demo", *load)
    assert {case["run_id"] for case in repeated["runs"]} == {
        case["run_id"] for case in cases.values()
    }
    assert WorkflowRun.objects.count() == 4
    assert OutboxMessage.objects.count() == 4

    call_command("runworker", "--once", "--batch-size", "4", stdout=StringIO())
    client = Client(enforce_csrf_checks=True)
    client.force_login(operator)
    csrf = client.get("/console/api/session/").json()["csrf_token"]
    queue = client.get("/console/api/triage/runs/").json()["results"]
    assert {row["id"] for row in queue} == {case["run_id"] for case in cases.values()}
    assert all(row["waiting_for_approval"] and row["receipt"] is None for row in queue)
    recommendations = {
        "ES-B02": ("classify", "Facturación"),
        "ES-B08": ("classify", "Facturación"),
        "ES-B19": ("handoff", None),
        "ES-B11": advertising_recommendation,
    }
    assert {
        row["ticket_id"]: (row["classification"]["outcome"], row["classification"]["category"])
        for row in queue
    } == recommendations
    assert not TriageSinkAttempt.objects.exists()

    def confirm(case):
        action = case["expected_action"]
        return client.post(
            f"/console/api/triage/runs/{case['run_id']}/confirm/",
            data=json.dumps(
                {
                    "action": action,
                    "approved": action == "confirm",
                    "category": case["expected_category"],
                    "note": "Revisión del operador de prueba.",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf,
            HTTP_IDEMPOTENCY_KEY=f"test-meeting-{case['ticket_id']}",
        )

    for case in cases.values():
        assert confirm(case).status_code == 202
    call_command("runworker", "--once", "--batch-size", "4", stdout=StringIO())
    for case in cases.values():
        assert confirm(case).status_code == 202
    call_command("runworker", "--once", "--batch-size", "4", stdout=StringIO())
    assert len(requests) == 5  # One capability probe and four workflow calls.
    assert all(request["model"] == FIXTURE_MODEL for request in requests)

    report = command_json("triage_demo_results", meeting_id, "--format", "json")
    assert report["meeting_id"] == meeting_id
    rows = {row["ticket_id"]: row for row in report["results"]}
    assert set(rows) == set(cases)
    for ticket_id, case in cases.items():
        row = rows[ticket_id]
        assert row["status"] == "completed"
        assert (row["model_outcome"], row["model_category"]) == recommendations[ticket_id]
        assert row["operator_action"] == case["expected_action"]
        assert row["final_category"] == case["expected_category"]
        receipts = TriageReceipt.objects.filter(run_id=case["run_id"])
        if case["expected_action"] == "confirm":
            assert row["receipt_id"] == str(receipts.get().pk)
            assert TriageSinkAttempt.objects.filter(receipt_id=row["receipt_id"]).count() == 1
        else:
            assert row["receipt_id"] is None
            assert not receipts.exists()
    assert rows["ES-B08"]["final_category"] == "Soporte técnico"
    rejected = WorkflowRun.objects.get(pk=cases["ES-B11"]["run_id"])
    assert rejected.checkpoint["skipped"] == ["save_ticket"]
    assert TriageReceipt.objects.count() == 2
    assert TriageSinkAttempt.objects.count() == 2
    reloaded = command_json("load_triage_demo", *load)
    assert [(case["run_id"], case["status"]) for case in reloaded["runs"]] == [
        (case["run_id"], "completed") for case in meeting["runs"]
    ]
    assert command_json("triage_demo_results", meeting_id, "--format", "json") == report
