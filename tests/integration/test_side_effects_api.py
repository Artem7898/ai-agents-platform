"""Authorization, immutable intent inputs and stale review at HTTP boundaries."""

import hashlib
import importlib
import json
import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from src.agents.tool_registry import ToolRegistry
from src.runs.models import WorkflowRun
from src.side_effects.models import ExternalOperation, HumanDecision
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)
API = "/api/v1/external-operations/"
SESSION = "/console/api/external-operations/"
UI = "/console/side-effects/"


@pytest.fixture
def russian_review_client():
    client = Client(enforce_csrf_checks=True)
    client.cookies["agentops_locale"] = "ru"
    return client


@pytest.fixture
def enabled(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_POLICY = "strict"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:19991"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = "test-credential-is-synthetic"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0


@pytest.fixture
def owner():
    return get_user_model().objects.create_user(username="effects-owner")


@pytest.fixture
def other():
    return get_user_model().objects.create_user(username="effects-other")


@pytest.fixture
def reviewer(owner):
    owner.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="side_effects", codename="review_externaloperation"
        )
    )
    return get_user_model().objects.get(pk=owner.pk)


@pytest.fixture
def api(owner):
    token = Token.objects.create(user=owner)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION="Token " + token.key)
    return client


@pytest.fixture
def payload():
    return {
        "recipient_ref": "demo-recipient-api-check",
        "template_id": "demo_notification_v1",
        "correlation_id": "api-test",
    }


@pytest.fixture
def run(owner, enabled, monkeypatch, payload):
    # Isolate registration even when the optional app was disabled at startup.
    for name in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, name, getattr(ToolRegistry, name).copy())
    tools = importlib.import_module("src.side_effects.tools")
    name = "record_demo_email_intent"
    if name not in ToolRegistry._executors:
        ToolRegistry.register(description="Record a synthetic email intent.")(
            tools.record_demo_email_intent
        )
    tool = next(spec for spec in ToolRegistry.get_specs() if spec.name == name)
    nodes = [
        {
            "id": "demo_email",
            "kind": "tool_exec",
            "tool_id": str(tool.id),
            "config": {"arguments": dict(payload)},
        }
    ]
    workflow = Workflow.objects.create(
        name="Explicit synthetic external operation",
        owner=owner,
        version=1,
        nodes=nodes,
        edges=[],
    )
    return WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        status="running",
        workflow_snapshot={
            "id": str(workflow.pk),
            "name": workflow.name,
            "version": 1,
            "nodes": nodes,
            "edges": [],
        },
        checkpoint={},
    )


@pytest.fixture
def operation(run, owner, payload):
    return ExternalOperation.objects.create(
        owner=owner,
        run=run,
        node_id="demo_email",
        intent_key=f"{run.pk}:demo_email:tool",
        provider="fake_email",
        payload=payload,
        recipient_ref=payload["recipient_ref"],
        payload_hash=hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        state="outcome_unknown",
        state_version=2,
        unknown_since=timezone.now() - timedelta(seconds=45),
    )


def review_body(operation, decision="reconcile"):
    return {
        "decision": decision,
        "reason": "Check independent provider evidence.",
        "expected_state_version": operation.state_version,
    }


@pytest.mark.parametrize("path", [API, API + "metrics/", SESSION, UI])
def test_feature_disabled_is_404(settings, path):
    settings.SIDE_EFFECTS_ENABLED = False
    assert Client().get(path).status_code == 404


def test_token_api_requires_authentication(enabled):
    assert APIClient().get(API).status_code == 401


def test_token_api_does_not_accept_browser_session(enabled, owner):
    client = Client()
    client.force_login(owner)
    assert client.get(API).status_code == 401


def test_create_derives_provider_key_and_never_dispatches(api, run, payload):
    body = {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload}
    first = api.post(API, body, format="json")
    second = api.post(API, body, format="json")
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    assert ExternalOperation.objects.count() == 1
    operation = ExternalOperation.objects.get()
    assert operation.intent_key == f"{run.pk}:demo_email:tool"
    assert operation.provider == "fake_email" and operation.policy == "strict"
    assert operation.attempt_count == 0
    assert operation.state == "intent_recorded"
    assert "payload" not in first.json()


@pytest.mark.parametrize(
    "field,value",
    [
        ("provider", "untrusted-mail"),
        ("intent_key", "forged-key"),
        ("policy", "provider_idempotent"),
        ("supports_idempotent_dispatch", True),
    ],
)
def test_create_does_not_accept_caller_safety_controls(api, run, payload, field, value):
    body = {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload, field: value}
    assert api.post(API, body, format="json").status_code == 422
    assert not ExternalOperation.objects.exists()


def test_create_rejects_real_email_and_arbitrary_message_body(api, run, payload):
    body = {
        "run_id": str(run.pk),
        "node_id": "demo_email",
        "payload": {
            **payload,
            "recipient_ref": "synthetic-person@example.invalid",
            "body": "private text",
        },
    }
    response = api.post(API, body, format="json")
    assert response.status_code == 422
    assert b"private text" not in response.content
    assert b"synthetic-person" not in response.content
    assert not ExternalOperation.objects.exists()


def test_create_cannot_bind_unrelated_frozen_node(api, run, payload):
    response = api.post(
        API, {"run_id": str(run.pk), "node_id": "missing", "payload": payload}, format="json"
    )
    assert response.status_code == 422
    assert not ExternalOperation.objects.exists()


def test_create_cannot_poison_the_frozen_intent_payload(api, run, payload):
    response = api.post(
        API,
        {
            "run_id": str(run.pk),
            "node_id": "demo_email",
            "payload": {**payload, "correlation_id": "different-intent"},
        },
        format="json",
    )
    assert response.status_code == 409
    assert not ExternalOperation.objects.exists()


def test_create_resolves_exact_input_substitution(api, run, payload):
    snapshot = run.workflow_snapshot
    snapshot["nodes"][0]["config"]["arguments"]["recipient_ref"] = "{input.recipient_ref}"
    WorkflowRun.objects.filter(pk=run.pk).update(
        workflow_snapshot=snapshot, input_data={"recipient_ref": payload["recipient_ref"]}
    )
    response = api.post(
        API, {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload}, format="json"
    )
    assert response.status_code == 202
    assert ExternalOperation.objects.get().payload == payload


def test_create_rejects_unsupported_checkpoint_template(api, run, payload):
    snapshot = run.workflow_snapshot
    snapshot["nodes"][0]["config"]["arguments"]["recipient_ref"] = "{nodes.other.result}"
    WorkflowRun.objects.filter(pk=run.pk).update(workflow_snapshot=snapshot)
    response = api.post(
        API, {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload}, format="json"
    )
    assert response.status_code == 422
    assert not ExternalOperation.objects.exists()


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed"])
def test_create_rejects_terminal_runs(api, run, payload, status):
    WorkflowRun.objects.filter(pk=run.pk).update(status=status)
    response = api.post(
        API, {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload}, format="json"
    )
    assert response.status_code == 409
    assert not ExternalOperation.objects.exists()


def test_create_rejects_other_owners_run(api, run, payload, other):
    # Simulate an old/imported binding; normal saves reject owner transfer.
    Workflow.objects.filter(pk=run.workflow_id).update(owner=other)
    response = api.post(
        API, {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload}, format="json"
    )
    assert response.status_code == 404
    assert not ExternalOperation.objects.exists()


def test_read_redacts_payload_recipient_and_worker_fence(api, operation):
    operation.lease_token = uuid.uuid4()
    operation.save(update_fields=["lease_token"])
    response = api.get(f"{API}{operation.pk}/")
    assert response.status_code == 200
    body = response.json()
    assert "payload" not in body and "lease_token" not in body
    assert "recipient_ref" not in body
    assert body["recipient_hint"].endswith("heck")
    assert operation.recipient_ref.encode() not in response.content
    assert str(operation.lease_token).encode() not in response.content
    assert "no-store" in response["Cache-Control"]


def test_list_detail_metrics_are_personal_even_for_staff(enabled, other, operation):
    other.is_staff = True
    other.save(update_fields=["is_staff"])
    client = APIClient()
    token = Token.objects.create(user=other)
    client.credentials(HTTP_AUTHORIZATION="Token " + token.key)
    assert client.get(API).json()["count"] == 0
    assert client.get(API + "metrics/").json()["total"] == 0
    assert client.get(f"{API}{operation.pk}/").status_code == 404
    assert (
        client.post(
            f"{API}{operation.pk}/decisions/", review_body(operation), format="json"
        ).status_code
        == 404
    )


def test_review_requires_explicit_permission(api, operation):
    response = api.post(f"{API}{operation.pk}/decisions/", review_body(operation), format="json")
    assert response.status_code == 403
    assert not HumanDecision.objects.exists()


def test_stale_review_returns_conflict_and_append_only_audit(api, operation, reviewer):
    body = {**review_body(operation), "expected_state_version": operation.state_version - 1}
    response = api.post(f"{API}{operation.pk}/decisions/", body, format="json")
    assert response.status_code == 409
    operation.refresh_from_db()
    assert operation.state == "outcome_unknown" and operation.attempt_count == 0
    assert HumanDecision.objects.get().result == "stale"


def test_review_queues_once_and_double_click_conflicts(api, operation, reviewer):
    body = review_body(operation)
    first = api.post(f"{API}{operation.pk}/decisions/", body, format="json")
    assert first.status_code == 202
    assert first.json()["decision"]["result"] == "queued"
    second = api.post(f"{API}{operation.pk}/decisions/", body, format="json")
    assert second.status_code == 409
    operation.refresh_from_db()
    assert operation.attempt_count == 0
    assert HumanDecision.objects.filter(result="queued").count() == 1
    assert HumanDecision.objects.filter(result="stale").count() == 1


@pytest.mark.parametrize("version", [True, "2", -1])
def test_review_version_is_a_strict_integer(api, operation, reviewer, version):
    body = {**review_body(operation), "expected_state_version": version}
    assert api.post(f"{API}{operation.pk}/decisions/", body, format="json").status_code == 422
    assert not HumanDecision.objects.exists()


def test_session_review_requires_csrf(operation, reviewer):
    client = Client(enforce_csrf_checks=True)
    client.force_login(reviewer)
    path = f"{SESSION}{operation.pk}/decisions/"
    assert (
        client.post(path, review_body(operation), content_type="application/json").status_code
        == 403
    )
    page = client.get(UI, {"operation_id": operation.pk})
    assert page.status_code == 200
    csrf = page.cookies["csrftoken"].value
    response = client.post(
        path, review_body(operation), content_type="application/json", HTTP_X_CSRFTOKEN=csrf
    )
    assert response.status_code == 202
    operation.refresh_from_db()
    assert operation.attempt_count == 0


def test_review_page_uses_same_owner_permission_and_stale_rules(
    operation, reviewer, russian_review_client
):
    client = russian_review_client
    client.force_login(reviewer)
    page = client.get(UI, {"operation_id": operation.pk})
    assert page.status_code == 200
    assert "Тестовый провайдер" in page.content.decode()
    assert operation.recipient_ref not in page.content.decode()
    assert "frame-ancestors 'none'" in page["Content-Security-Policy"]
    csrf = page.cookies["csrftoken"].value
    form = {
        **review_body(operation),
        "operation_id": str(operation.pk),
        "csrfmiddlewaretoken": csrf,
    }
    assert client.post(UI, form).status_code == 302
    stale = client.post(UI, form)
    assert stale.status_code == 409
    assert "Состояние изменилось" in stale.content.decode()
    assert operation.attempt_count == 0


def test_browser_page_requires_sign_in(enabled, russian_review_client):
    response = russian_review_client.get(UI)
    assert response.status_code == 401
    assert "Требуется вход" in response.content.decode()


def test_review_language_switch_preserves_verified_decision_and_shared_cookie(operation, reviewer):
    client = Client(enforce_csrf_checks=True)
    client.force_login(reviewer)
    client.cookies["agentops_locale"] = "unsupported"
    url = f"https://testserver{UI}"
    page = client.get(UI, {"operation_id": operation.pk}, secure=True)
    csrf = page.cookies["csrftoken"].value
    assert page["Content-Language"] == "en"
    assert b"Request reconciliation" in page.content
    assert b"Outcome unknown" in page.content

    hold = client.post(
        UI,
        {
            **review_body(operation),
            "decision": "hold",
            "operation_id": str(operation.pk),
            "csrfmiddlewaretoken": csrf,
        },
        secure=True,
        HTTP_REFERER=url,
    )
    assert hold.status_code == 302
    decision = HumanDecision.objects.get(operation=operation)
    form = {
        "ui_action": "locale",
        "locale": "es",
        "operation_id": str(operation.pk),
        "decision_id": str(decision.pk),
        "extra": "discarded",
    }
    assert client.post(UI, form, secure=True, HTTP_REFERER=url).status_code == 403
    form["csrfmiddlewaretoken"] = csrf
    bad = client.post(UI, {**form, "locale": "de"}, secure=True, HTTP_REFERER=url)
    assert bad.status_code == 400
    assert "agentops_locale" not in bad.cookies

    change = client.post(UI, form, secure=True, HTTP_REFERER=url)
    assert change.status_code == 302
    assert change["Location"] == hold["Location"]
    cookie = change.cookies["agentops_locale"]
    assert cookie.value == "es"
    assert cookie["path"] == "/console"
    assert cookie["samesite"] == "Lax"
    assert cookie["secure"]
    assert not cookie["httponly"]

    translated = client.get(change["Location"], secure=True)
    assert translated["Content-Language"] == "es"
    assert b'<html lang="es">' in translated.content
    assert b'<option value="es" lang="es" selected>' in translated.content
    assert b"Pausa registrada." in translated.content
    assert b"El operador puso la operaci" in translated.content
    assert client.get(UI, secure=True)["Content-Language"] == "es"
    operation.refresh_from_db()
    assert operation.state == "held"
    assert operation.attempt_count == 0
    assert HumanDecision.objects.filter(operation=operation).count() == 1


def test_metrics_describe_evidence_age_without_payload(api, operation):
    response = api.get(API + "metrics/")
    assert response.status_code == 200
    data = response.json()
    assert data["unknown_backlog"] == 1 and data["total"] == 1
    assert data["oldest_unknown_age_seconds"] >= 45
    assert data["reconciliation_count"] == 0
    assert operation.recipient_ref.encode() not in response.content


@pytest.mark.parametrize("suffix", ["?limit=0", "?limit=101", "?offset=-1", "?state=invalid"])
def test_list_rejects_invalid_filters(api, enabled, suffix):
    assert api.get(API + suffix).status_code == 400


def test_bounded_json_parser_does_not_echo_large_content(api, enabled):
    response = api.post(API, '{"content":"' + "x" * 9000 + '"}', content_type="application/json")
    assert response.status_code == 413
    assert len(response.content) < 200


def test_unverified_url_flag_cannot_claim_a_recorded_decision(operation, reviewer):
    client = Client()
    client.force_login(reviewer)
    response = client.get(
        UI, {"operation_id": operation.pk, "queued": "1", "decision_id": uuid.uuid4()}
    )
    assert response.status_code == 200
    assert 'role="status"' not in response.content.decode()
    assert not HumanDecision.objects.exists()


def test_hold_redirect_identifies_the_real_decision_and_explains_holding(
    operation, reviewer, russian_review_client
):
    client = russian_review_client
    client.force_login(reviewer)
    csrf = client.get(UI).cookies["csrftoken"].value
    response = client.post(
        UI,
        {
            **review_body(operation),
            "decision": "hold",
            "operation_id": str(operation.pk),
            "csrfmiddlewaretoken": csrf,
        },
    )
    assert response.status_code == 302
    decision = HumanDecision.objects.get(operation=operation)
    assert f"decision_id={decision.pk}" in response["Location"]
    assert "queued=1" not in response["Location"]
    page = client.get(response["Location"])
    text = page.content.decode()
    assert "Удержание сохранено" in text
    assert "ожидает проверки worker" not in text
    assert ExternalOperation.objects.get(pk=operation.pk).state == "held"


def test_flash_decision_must_belong_to_the_selected_owned_operation(operation, reviewer, other):
    decision = HumanDecision.objects.create(
        operation=operation,
        reviewer=other,
        decision="reconcile",
        reason="Other reviewer fixture",
        expected_state_version=operation.state_version,
        result="queued",
    )
    client = Client()
    client.force_login(reviewer)
    response = client.get(UI, {"operation_id": operation.pk, "decision_id": decision.pk})
    assert response.status_code == 200
    assert 'role="status"' not in response.content.decode()


def test_stale_form_preserves_text_but_requires_a_fresh_explicit_choice(
    operation, reviewer, russian_review_client
):
    client = russian_review_client
    client.force_login(reviewer)
    csrf = client.get(UI).cookies["csrftoken"].value
    form = {
        **review_body(operation),
        "operation_id": str(operation.pk),
        "csrfmiddlewaretoken": csrf,
    }
    assert client.post(UI, form).status_code == 302
    reason = "Keep this <script>synthetic review</script> note"
    response = client.post(UI, {**form, "reason": reason})
    text = response.content.decode()
    assert response.status_code == 409
    assert "Состояние изменилось" in text
    assert "Keep this &lt;script&gt;synthetic review&lt;/script&gt; note" in text
    assert "Ваш предыдущий выбор" in text
    assert '<option value="" disabled selected>' in text
    operation.refresh_from_db()
    assert f'name="expected_state_version" value="{operation.state_version}"' in text
    assert operation.attempt_count == 0


def test_invalid_form_preserves_bounded_reason(operation, reviewer):
    client = Client()
    client.force_login(reviewer)
    response = client.post(
        UI,
        {
            **review_body(operation),
            "operation_id": str(operation.pk),
            "expected_state_version": "invalid",
            "reason": "Preserve my explanation",
        },
    )
    assert response.status_code == 422
    assert "Preserve my explanation" in response.content.decode()
    assert not HumanDecision.objects.exists()


def test_review_snapshot_exposes_refresh_and_unknown_retry_explanation(
    operation, reviewer, russian_review_client
):
    client = russian_review_client
    client.force_login(reviewer)
    response = client.get(UI, {"operation_id": operation.pk})
    text = response.content.decode()
    assert "Снимок состояния" in text and "Обновить состояние" in text
    assert "Результат неизвестен" in text
    assert '<option value="retry" disabled' in text
    assert "Последнее наблюдение" in text and "Последнее авторитетное подтверждение" in text
    assert "введённый" not in text


def test_new_observation_is_not_mislabeled_authoritative(api, operation):
    from src.side_effects.providers.base import Finding, ReconciliationFinding
    from src.side_effects.services import record_evidence

    record_evidence(operation.pk, ReconciliationFinding(Finding.UNKNOWN, event_type="unknown"))
    data = api.get(f"{API}{operation.pk}/").json()
    assert data["last_observation_at"] is not None
    assert data["last_authoritative_evidence_at"] is None
    assert data["authoritative_evidence_age_seconds"] is None
    assert data["transition_provenance"]["history_complete"] is False
    assert data["transition_provenance"]["origin"] != "intent_recorded"


def test_detail_and_metrics_show_overdue_without_authorizing_dispatch(api, operation, settings):
    settings.SIDE_EFFECTS_REVIEW_SLA_SECONDS = 1
    detail = api.get(f"{API}{operation.pk}/").json()
    metrics = api.get(API + "metrics/").json()
    assert detail["review_overdue"] is True and metrics["review_overdue_count"] == 1
    assert metrics["review_sla_seconds"] == 1
    operation.refresh_from_db()
    assert operation.attempt_count == 0 and operation.state == "outcome_unknown"


def test_transition_pages_include_zero_and_do_not_claim_capped_history_is_complete(
    api, run, payload
):
    from src.side_effects.models import OperationTransition

    created = api.post(
        API, {"run_id": str(run.pk), "node_id": "demo_email", "payload": payload}, format="json"
    )
    assert created.status_code == 202
    operation = ExternalOperation.objects.get(pk=created.json()["id"])
    OperationTransition.objects.bulk_create(
        [
            OperationTransition(
                operation=operation,
                state_version=version,
                from_state="intent_recorded" if version == 1 else "review_required",
                to_state="review_required",
                reason_code="provider_evidence_observed",
                payload_hash=operation.payload_hash,
                provider_binding_hash=operation.provider_binding_hash,
            )
            for version in range(1, 206)
        ]
    )
    ExternalOperation.objects.filter(pk=operation.pk).update(
        state="review_required", state_version=205
    )
    detail = api.get(f"{API}{operation.pk}/").json()
    assert len(detail["transitions"]) == 200
    assert detail["timeline_has_more"]["transitions"] is True
    assert detail["transition_provenance"]["history_complete"] is True
    assert detail["transition_history_complete"] is False
    after = -1
    versions = []
    while True:
        data = api.get(f"{API}{operation.pk}/transitions/", {"after": after, "limit": 100}).json()
        assert data["returned_history_complete"] is False
        versions.extend(row["state_version"] for row in data["results"])
        after = data["next_after"]
        if not data["has_more"]:
            break
    assert versions == list(range(206))


@pytest.mark.parametrize("kind", ["attempts", "evidence", "decisions"])
def test_full_timeline_page_preserves_owner_scope(api, operation, other, kind):
    assert api.get(f"{API}{operation.pk}/timeline/{kind}/", {"limit": 1}).status_code == 200
    other.is_staff = True
    other.save(update_fields=["is_staff"])
    outsider = APIClient()
    outsider.credentials(HTTP_AUTHORIZATION="Token " + Token.objects.create(user=other).key)
    assert outsider.get(f"{API}{operation.pk}/timeline/{kind}/").status_code == 404


@pytest.mark.parametrize("query", [{"limit": 0}, {"limit": 201}, {"after": -2}, {"offset": 1}])
def test_transition_pagination_is_bounded(api, operation, query):
    assert api.get(f"{API}{operation.pk}/transitions/", query).status_code == 400


def test_browser_session_capability_exposes_the_optional_entry_only_when_enabled(owner, settings):
    settings.SIDE_EFFECTS_ENABLED = True
    anonymous = Client().get("/console/api/session/").json()
    assert anonymous["capabilities"]["side_effects_enabled"] is False
    client = Client()
    client.force_login(owner)
    assert (
        client.get("/console/api/session/").json()["capabilities"]["side_effects_enabled"] is True
    )
    settings.SIDE_EFFECTS_ENABLED = False
    assert (
        client.get("/console/api/session/").json()["capabilities"]["side_effects_enabled"] is False
    )
