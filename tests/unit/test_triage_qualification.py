"""A scored synthetic fixture cannot authorize a real commercial dispatch."""

import copy
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
import respx
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from openai import AsyncOpenAI

from src.agents.json_schema import strict_json_schema
from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.services import create_run_sync
from src.runtimes.models import LLMRuntime
from src.triage.evaluation import DECISIONS, read_json, score_evaluation
from src.triage.models import TriageReceipt
from src.triage.qualification import (
    PILOT_MODEL,
    PilotQualificationError,
    verify_pilot_dispatch,
)
from src.triage.scenario import TRIAGE_MAX_OUTPUT_TOKENS, create_demo_workflow
from src.triage.schemas import CATEGORIES, TicketClassificationV2
from src.usage.contracts import InvocationContext
from src.workflows.models import Workflow

DATA = Path(__file__).resolve().parents[2] / "src" / "triage" / "data" / "evaluation"
ENDPOINT = "http://127.0.0.1:11435/v1"
DIGEST = "a" * 64
VERSION = "0.6.5"


def _corpus():
    inputs, _ = read_json(DATA / "pilot" / "inputs.json")
    labels, _ = read_json(DATA / "pilot" / "labels.json")
    development, _ = read_json(DATA / "inputs.json")
    assert isinstance(inputs, list) and isinstance(labels, dict) and isinstance(development, list)
    return inputs, labels, development


def _test_predictions(inputs, labels):
    # These deterministic values exercise the scorer only, never the candidate model.
    return [
        {
            "ticket_id": row["ticket_id"],
            "output": {
                "outcome": "classify"
                if labels[row["ticket_id"]] in CATEGORIES
                else labels[row["ticket_id"]],
                "category": labels[row["ticket_id"]]
                if labels[row["ticket_id"]] in CATEGORIES
                else None,
                "reason": "Fixture for boundary checks",
            },
            "attempts": 1,
            "prompt_tokens": None,
            "completion_tokens": None,
        }
        for row in inputs
    ]


def _metadata(*, dataset_kind):
    return {
        "dataset_kind": dataset_kind,
        "prediction_source": "model",
        "model": PILOT_MODEL,
        "model_version": VERSION,
        "model_digest": DIGEST,
        "prompt_sha256": hashlib.sha256((DATA / "prompt.json").read_bytes()).hexdigest(),
        "schema_version": 2,
        "temperature": 0.0,
        "max_output_tokens": TRIAGE_MAX_OUTPUT_TOKENS,
    }


def test_corpus_has_disjoint_threads_and_balanced_independent_decisions():
    inputs, labels, development = _corpus()
    assert len(inputs) == 360 and len(labels) == len(inputs)
    assert len({row["text"] for row in inputs}) == len(inputs)
    assert not {row["thread_id"] for row in inputs} & {row["thread_id"] for row in development}
    assert not {row["text"].casefold() for row in inputs} & {
        row["text"].casefold() for row in development
    }
    case_languages = defaultdict(set)
    coverage = Counter()
    for row in inputs:
        case_languages[row["thread_id"]].add(row["language"])
        coverage[row["language"], labels[row["ticket_id"]]] += 1
    assert len(case_languages) == 120
    assert all(languages == {"en", "es", "ru"} for languages in case_languages.values())
    assert coverage == {
        (language, label): 20 for language in ("en", "es", "ru") for label in DECISIONS
    }


def test_handoff_and_rejection_precision_and_recall_are_distinct():
    inputs, labels, development = _corpus()
    predicted = _test_predictions(inputs, labels)
    handoff = next(row for row in predicted if row["output"]["outcome"] == "handoff")
    reject = next(row for row in predicted if row["output"]["outcome"] == "reject")
    handoff["output"]["outcome"] = "reject"
    reject["output"].update(outcome="classify", category="Facturación")
    result = score_evaluation(
        inputs,
        labels,
        predicted,
        _metadata(dataset_kind="synthetic"),
        development_inputs=development,
    )["model"]["overall"]
    assert result["per_outcome"]["handoff"]["precision"] == 1
    assert result["per_outcome"]["handoff"]["recall"] == pytest.approx(59 / 60)
    assert result["per_outcome"]["reject"]["precision"] == pytest.approx(59 / 60)
    assert result["per_outcome"]["reject"]["recall"] == pytest.approx(59 / 60)
    assert result["per_category"]["Facturación"]["precision"] == pytest.approx(60 / 61)
    assert result["confusion_matrix"]["handoff"]["reject"] == 1
    assert result["confusion_matrix"]["reject"]["Facturación"] == 1


def _write_report(tmp_path, *, dataset_kind, invalid_count=0):
    inputs, labels, development = _corpus()
    metadata = _metadata(dataset_kind=dataset_kind)
    predictions = _test_predictions(inputs, labels)
    noncritical = [row for row in predictions if labels[row["ticket_id"]] == "Otros"]
    for row in noncritical[:invalid_count]:
        row.update(output=None, failure="invalid_model_output")
    metadata["inputs_sha256"] = hashlib.sha256(
        json.dumps(inputs, ensure_ascii=False).encode()
    ).hexdigest()
    arguments = []
    for name, payload in (
        ("inputs", inputs),
        ("labels", labels),
        ("predictions", predictions),
        # A test-only attestation checks the declared contract and makes no claim
        # that the fixture had real inference or came from a customer.
        ("metadata", metadata),
        ("development-inputs", development),
    ):
        filename = tmp_path / f"{name}.json"
        filename.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        arguments.extend(("--" + name, str(filename)))
    report_path = tmp_path / "report.json"
    call_command(
        "evaluate_triage",
        *arguments,
        "--prompt-file",
        str(DATA / "prompt.json"),
        "--output",
        str(report_path),
        "--commercial-pilot",
    )
    return report_path


def test_synthetic_perfect_scores_never_qualify_customer_admission(tmp_path):
    report = json.loads(_write_report(tmp_path, dataset_kind="synthetic").read_bytes())
    qualify = report["commercial_pilot"]
    assert all(qualify["metric_targets_met"].values())
    assert qualify["checks"]["customer_approved_data_declared"] is False
    assert qualify["eligible_for_supervised_admission"] is False
    assert report["model_identity_attested"] is report["customer_consent_verified"] is False
    assert report["pilot_acceptance_established"] is False


@pytest.mark.parametrize(("invalid_count", "eligible"), [(7, True), (8, False)])
def test_invalid_noncritical_output_rate_is_an_independent_ceiling(
    tmp_path, invalid_count, eligible
):
    report = json.loads(
        _write_report(
            tmp_path, dataset_kind="customer_approved", invalid_count=invalid_count
        ).read_bytes()
    )
    result = report["commercial_pilot"]
    assert result["metric_targets_met"]["macro_f1"] is True
    assert result["metric_targets_met"]["critical_recall"] is True
    assert result["metric_targets_met"]["invalid_output_rate"] is eligible
    assert result["eligible_for_supervised_admission"] is eligible


@pytest.mark.parametrize(
    ("valid_digest", "invalid_reply"), [(True, False), (False, False), (True, True)]
)
def test_cli_collects_only_masked_input_from_the_pinned_runtime(
    tmp_path, settings, monkeypatch, valid_digest, invalid_reply
):
    settings.LLM_ALLOWED_BASE_URLS = [ENDPOINT]
    settings.TRIAGE_COMMERCIAL_PILOT_MODEL = PILOT_MODEL
    inputs = tmp_path / "inputs.json"
    inputs.write_text(
        json.dumps(
            [
                {
                    "ticket_id": "COL-001",
                    "thread_id": "COL-001",
                    "language": "en",
                    "subject": "My access",
                    "text": "I cannot sign in as sandbox@example.test",
                }
            ]
        )
    )
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"COL-001": "Acceso"}))
    bundle = tmp_path / "collected.json"
    report = tmp_path / "report.json"
    calls = []

    def receive(request):
        calls.append(request.url.path)
        if request.url.path == "/api/version":
            result = {"version": VERSION}
        elif request.url.path == "/api/tags":
            result = {"models": [{"name": PILOT_MODEL, "digest": DIGEST}]}
        else:
            assert request.url.path == "/v1/chat/completions"
            payload = json.loads(request.content)
            assert payload["model"] == PILOT_MODEL
            assert payload["response_format"] == _parameters()["response_format"]
            assert "sandbox@example.test" not in payload["messages"][1]["content"]
            assert "COL-001" not in payload["messages"][1]["content"]
            result = {
                "model": PILOT_MODEL,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": "private invalid fixture"
                            if invalid_reply
                            else json.dumps(
                                {
                                    "outcome": "classify",
                                    "category": "Acceso",
                                    "reason": "HTTP fixture",
                                }
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 13, "completion_tokens": 3},
            }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(result).encode()))

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(receive), **kwargs),
    )
    arguments = [
        "collect_triage_predictions",
        "--base-url",
        ENDPOINT,
        "--model-version",
        VERSION,
        "--model-digest",
        DIGEST if valid_digest else "b" * 64,
        "--inputs",
        str(inputs),
        "--output",
        str(bundle),
    ]
    if not valid_digest:
        with pytest.raises(CommandError, match="Prediction collection failed"):
            call_command(*arguments)
        assert calls == ["/api/version", "/api/tags"]
        assert not bundle.exists()
        return

    call_command(*arguments)
    assert calls == [
        "/api/version",
        "/api/tags",
        "/v1/chat/completions",
        "/api/version",
        "/api/tags",
    ]
    assert "private invalid fixture" not in bundle.read_text()
    score = [
        "evaluate_triage",
        "--inputs",
        str(inputs),
        "--labels",
        str(labels),
        "--collected",
        str(bundle),
        "--development-inputs",
        str(DATA / "inputs.json"),
        "--prompt-file",
        str(DATA / "prompt.json"),
        "--commercial-pilot",
    ]
    call_command(*score, "--output", str(report))
    result = json.loads(report.read_bytes())
    assert result["usage"]["prompt_tokens"] == 13
    assert result["usage"]["cost_usd"] is None
    assert result["model"]["overall"]["invalid_output_rate"] == int(invalid_reply)
    assert (
        result["commercial_pilot"]["metric_targets_met"]["invalid_output_rate"] is not invalid_reply
    )
    assert result["files_sha256"]["collected"] == hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert result["commercial_pilot"]["eligible_for_supervised_admission"] is False
    inputs.write_text(inputs.read_text().replace("My access", "Changed inputs"))
    with pytest.raises(CommandError, match="Evaluation rejected"):
        call_command(*score, "--output", str(tmp_path / "changed.json"))


@pytest.fixture
def pilot(tmp_path, settings):
    settings.TRIAGE_COMMERCIAL_PILOT_ENABLED = True
    settings.TRIAGE_COMMERCIAL_PILOT_MODEL = PILOT_MODEL
    settings.LLM_ALLOWED_BASE_URLS = [ENDPOINT]
    settings.TRIAGE_COMMERCIAL_PILOT_THRESHOLDS = {}
    report_path = _write_report(tmp_path, dataset_kind="customer_approved")
    settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE = str(report_path)
    settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256 = hashlib.sha256(
        report_path.read_bytes()
    ).hexdigest()
    owner = get_user_model().objects.create_user(username="triage-pilot-owner")
    runtime = LLMRuntime.objects.create(
        owner=owner,
        name="Candidate test runtime",
        profile="ollama",
        base_url=ENDPOINT,
        allowed_models=[PILOT_MODEL],
        capabilities={"temperature": True, "structured_outputs": True},
        enabled=True,
    )
    workflow = create_demo_workflow(owner, runtime, PILOT_MODEL, schema_version=2)
    return owner, workflow, runtime


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["digest", "graph", "thresholds", "credentials"])
def test_run_creation_refuses_invalid_qualification_without_writing(pilot, settings, change):
    owner, workflow, runtime = pilot
    if change == "digest":
        settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256 = "f" * 64
    elif change == "graph":
        workflow.nodes = copy.deepcopy(workflow.nodes)
        workflow.nodes[2]["config"]["condition"]["path"] = "input.approved"
        workflow.save(update_fields=["nodes"])
    elif change == "thresholds":
        settings.TRIAGE_COMMERCIAL_PILOT_THRESHOLDS = {"reject_f1": 0.99}
    else:
        runtime.capabilities = {"temperature": True}
        runtime.save(update_fields=["capabilities"])
    with pytest.raises(PilotQualificationError):
        create_run_sync(workflow.id, {}, owner)
    assert not WorkflowRun.objects.exists()
    assert not OutboxMessage.objects.exists()


def _parameters():
    return {
        "model": PILOT_MODEL,
        "temperature": 0.0,
        "max_tokens": TRIAGE_MAX_OUTPUT_TOKENS,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "TicketClassificationV2",
                "strict": True,
                "schema": strict_json_schema(TicketClassificationV2.model_json_schema()),
            },
        },
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("observed", "accepted"),
    [((VERSION, DIGEST), True), ((VERSION, "b" * 64), False), (("0.6.6", DIGEST), False)],
)
async def test_dispatch_rechecks_exact_live_ollama_identity(pilot, monkeypatch, observed, accepted):
    owner, workflow, runtime = pilot
    create = sync_to_async(create_run_sync, thread_sensitive=True)
    run = await create(workflow.id, {}, owner)
    calls = []

    async def observed_identity(endpoint, model):
        calls.append((endpoint, model))
        return observed

    monkeypatch.setattr("src.triage.qualification._live_identity", observed_identity)
    context = InvocationContext(run.id, "classify", 1)
    client = cast(AsyncOpenAI, SimpleNamespace(base_url=ENDPOINT))
    if accepted:
        await verify_pilot_dispatch(context, _parameters(), client, runtime_id=runtime.id)
    else:
        with pytest.raises(PilotQualificationError):
            await verify_pilot_dispatch(context, _parameters(), client, runtime_id=runtime.id)
    assert calls == [(ENDPOINT, PILOT_MODEL)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("switch_to_demo", [False, True])
def test_commercial_console_review_creates_opaque_local_receipt_with_demo_off(
    pilot, settings, monkeypatch, client, switch_to_demo
):
    owner, workflow, _ = pilot
    settings.DEMO_TRIAGE_ENABLED = False
    ticket = {"ticket_id": "raw-ticket-reference", "subject": "Access", "text": "Can't sign in"}

    async def observed_identity(endpoint, model):
        assert (endpoint, model) == (ENDPOINT, PILOT_MODEL)
        return VERSION, DIGEST

    monkeypatch.setattr("src.triage.qualification._live_identity", observed_identity)
    operator = get_user_model().objects.create_user(username="pilot-operator", is_staff=True)
    provision = io.StringIO()
    call_command(
        "provision_triage_pilot",
        "--owner",
        owner.username,
        "--operator",
        operator.username,
        "--base-url",
        ENDPOINT,
        stdout=provision,
    )
    workflow = Workflow.objects.get(pk=json.loads(provision.getvalue())["workflow_id"], owner=owner)
    with override_settings(TRIAGE_COMMERCIAL_PILOT_ENABLED=False):
        legacy = create_run_sync(workflow.id, ticket, owner)
    OutboxMessage.objects.filter(run=legacy).update(status="completed")
    run = create_run_sync(workflow.id, ticket, owner)
    with respx.mock as router:
        generation = router.post(ENDPOINT + "/chat/completions").respond(
            200,
            json={
                "id": "synthetic-model-response",
                "model": PILOT_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "outcome": "classify",
                                    "category": "Acceso",
                                    "reason": "sensitive-model-reason",
                                }
                            ),
                        },
                    }
                ],
            },
        )
        call_command("runworker", "--once")
        assert generation.call_count == 1
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert not TriageReceipt.objects.exists()

    client.force_login(owner)
    queue = client.get("/console/api/triage/runs/")
    assert queue.status_code == 200 and queue.json()["enabled"] is True
    assert [record["id"] for record in queue.json()["results"]] == [str(run.pk)]
    not_qualified = client.post(
        f"/console/api/triage/runs/{legacy.pk}/confirm/",
        data={},
        content_type="application/json",
    )
    assert not_qualified.status_code == 404
    assert client.post("/api/demo/triage/sink/").status_code == 404
    decision = {
        "action": "confirm",
        "approved": True,
        "category": "Acceso",
        "note": "sensitive-operator-note",
    }
    confirm = client.post(
        f"/console/api/triage/runs/{run.pk}/confirm/",
        data=decision,
        content_type="application/json",
    )
    assert confirm.status_code == 202
    if switch_to_demo:
        settings.TRIAGE_COMMERCIAL_PILOT_ENABLED = False
        settings.DEMO_TRIAGE_ENABLED = True
    with respx.mock as router:
        call_command("runworker", "--once")
        assert not router.calls
    run.refresh_from_db()
    if switch_to_demo:
        assert run.status == "failed"
        assert not TriageReceipt.objects.exists()
        return
    assert run.status == "completed"
    receipt = TriageReceipt.objects.get(run_id=run.pk)
    assert receipt.ticket_id == str(run.pk)
    assert receipt.payload["confirmation"] == {**decision, "note": ""}
    assert receipt.payload["classification"] == {
        "outcome": "classify",
        "category": "Acceso",
        "reason": "Recommendation recorded",
    }
