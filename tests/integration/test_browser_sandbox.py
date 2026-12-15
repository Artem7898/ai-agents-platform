"""Exercise the browser-only lab against real workflow and ledger persistence."""

import importlib
import os
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

from src.agents.tool_registry import ToolRegistry
from src.billing.models import Invoice
from src.runs.models import OutboxMessage, WorkflowRun
from src.side_effects import services
from src.side_effects.models import ExternalOperation, HumanDecision
from src.workflows.models import Workflow

ROOT = Path(__file__).resolve().parents[2]
URL = "/sandbox/"
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def lab(settings, monkeypatch):
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = True
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:1"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = ""
    settings.SIDE_EFFECTS_LEASE_SECONDS = 3
    settings.SIDE_EFFECTS_POLICY = "strict"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.BILLING_ENABLED = False
    settings.SESSION_COOKIE_NAME = "agentops_sandbox"
    settings.CSRF_COOKIE_NAME = "agentops_sandbox_csrf"
    settings.SESSION_COOKIE_PATH = settings.CSRF_COOKIE_PATH = URL
    settings.SESSION_COOKIE_SECURE = settings.CSRF_COOKIE_SECURE = False
    for attr in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attr, getattr(ToolRegistry, attr).copy())
    tools = importlib.import_module("src.side_effects.tools")
    if "record_demo_email_intent" not in ToolRegistry._executors:
        ToolRegistry.register(description="Record a synthetic intent")(
            tools.record_demo_email_intent
        )


def post(client, action, **extra):
    return client.post(
        URL,
        urlencode({"action": action, **extra}),
        content_type="application/x-www-form-urlencoded",
    )


def test_absent_from_normal_application(client):
    assert client.get(URL).status_code == 404
    assert post(client, "register").status_code == 404


def test_sandbox_settings_require_dedicated_db_and_exclude_other_routes():
    # Use fresh processes to exercise real AppConfig registration and ASGI routing.
    env = dict(os.environ, DJANGO_SETTINGS_MODULE="config.settings.sandbox")
    env.pop("SANDBOX_DATABASE_URL", None)
    for value in ("", "postgresql://sandbox@127.0.0.1/application"):
        result = subprocess.run(
            [sys.executable, "-c", "import config.settings.sandbox"],
            env={**env, "SANDBOX_DATABASE_URL": value},
            cwd=ROOT,
            capture_output=True,
            timeout=20,
        )
        assert result.returncode != 0 and b"agentops_sandbox" in result.stderr
    env.update(
        SANDBOX_DATABASE_URL="postgresql://sandbox@sandbox-db/agentops_sandbox",
        LOCAL_SAAS_ENABLED="true",
        BILLING_ENABLED="true",
        SIDE_EFFECTS_POLICY="provider_idempotent",
        SIDE_EFFECTS_DEMO_PROVIDER_URL="http://127.0.0.1:9898",
        LLM_CONNECTIONS_ENABLED="true",
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from config.asgi import fastapi_app
from django.conf import settings
from django.urls import resolve
from src.agents.tool_registry import ToolRegistry
assert fastapi_app is None
assert resolve('/sandbox/').url_name == 'sandbox'
assert settings.DATABASES['default']['NAME'] == 'agentops_sandbox'
assert not settings.LOCAL_SAAS_ENABLED and not settings.BILLING_ENABLED and not settings.DEBUG
assert not settings.LLM_CONNECTIONS_ENABLED and not settings.OPENAI_API_KEY
assert settings.SIDE_EFFECTS_POLICY == 'strict' and not settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN
assert settings.SIDE_EFFECTS_DEMO_PROVIDER_URL == 'http://127.0.0.1:1'
assert any(s.name == 'record_demo_email_intent' for s in ToolRegistry.get_specs())
""",
        ],
        env=env,
        cwd=ROOT,
        check=True,
        timeout=30,
    )


def test_registration_is_synthetic_scoped_and_action_only(lab, client):
    assert Client(enforce_csrf_checks=True).post(URL, {"action": "register"}).status_code == 403
    for path in ["/admin/", "/console/", "/api/v1/", "/api/v2/runs/execute/"]:
        assert client.get(path).status_code == 404
    assert post(client, "run").status_code == 409
    assert post(client, "register", email="unused@example.invalid").status_code == 400
    assert not get_user_model().objects.exists()
    assert post(client, "register").status_code == 302
    tester = get_user_model().objects.get()
    assert tester.username.startswith("tester-") and not tester.email
    assert not tester.has_usable_password() and not tester.is_staff and not tester.is_superuser
    assert tester.get_all_permissions() == {"side_effects.review_externaloperation"}
    assert post(client, "register").status_code == 409
    assert post(client, "run", workflow_id="any").status_code == 400
    assert post(client, "fault").status_code == 409
    assert post(client, "run").status_code == 302
    assert post(client, "run").status_code == 302
    run = WorkflowRun.objects.get()
    operation = ExternalOperation.objects.get()
    assert run.status == "completed" and run.billing_owner == tester
    assert OutboxMessage.objects.get().status == "completed"
    assert operation.state == "intent_recorded" and operation.attempt_count == 0
    assert not Invoice.objects.exists()
    assert post(client, "retry").status_code == 409
    other = Client()
    assert post(other, "register").status_code == 302
    assert post(other, "fault", operation_id=operation.pk).status_code == 400
    assert post(other, "fault").status_code == 409
    assert str(operation.pk) not in other.get(URL, {"operation_id": operation.pk}).content.decode()
    assert post(client, "reset").status_code == 302
    assert post(client, "run").status_code == 409
    assert Workflow.objects.count() == 2 and WorkflowRun.objects.count() == 1


def test_expiry_and_retry_are_real_idempotent_transitions(lab, client, settings, monkeypatch):
    settings.SIDE_EFFECTS_LEASE_SECONDS = 0.1
    monkeypatch.setenv("APP_RELEASE_SHA", "d" * 40)
    monkeypatch.setenv("APP_DEPLOYED_AT", "2026-12-15T09:00:00+09:00")
    assert post(client, "register").status_code == 302
    assert post(client, "run").status_code == 302
    assert post(client, "fault").status_code == 302
    operation = ExternalOperation.objects.get()
    assert operation.state == "outcome_unknown" and operation.attempt_count == 1
    assert operation.attempts.get().error_kind == "lease_expired"
    assert post(client, "fault").status_code == 409
    assert post(client, "retry").status_code == 302
    assert post(client, "retry").status_code == 409
    operation.refresh_from_db()
    assert list(operation.transitions.values_list("reason_code", flat=True)) == [
        "intent_recorded",
        "dispatch_claimed",
        "lease_expired",
        "review_queued",
        "reconciliation_claimed",
        "reconciliation_observed",
        "retry_denied",
    ]
    assert operation.state == "review_required" and not operation.retry_ready
    assert operation.reconciliation_count == 1 and operation.attempt_count == 1
    assert operation.evidence.get().finding == "unknown"
    assert HumanDecision.objects.get(request__isnull=False).result == "denied"
    assert services.claim_dispatch(operation.pk) is None
    assert operation.attempts.count() == 1
    for language, title in [
        ("en", "Retry blocked"),
        ("es", "Reintento bloqueado"),
        ("ru", "Повтор заблокирован"),
    ]:
        page = client.get(URL, {"lang": language})
        assert page.status_code == 200
        html = page.content.decode()
        assert title in html and "retry_denied" in html and "outcome_unknown" in html
        assert "d" * 40 in html and "2026-12-15T00:00:00Z" in html
        assert "demo-recipient" not in html
        assert client.get(URL)["Content-Language"] == language


def test_interrupted_request_can_resume_the_same_attempt(lab, client, monkeypatch):
    assert post(client, "register").status_code == 302
    assert post(client, "run").status_code == 302
    operation = ExternalOperation.objects.get()
    # The browser left after claim and before recovery. The next POST may
    # expire the same lease, never dispatch under a replacement token.
    assert services.claim_dispatch(operation.pk) is not None
    assert post(client, "fault").status_code == 409
    now = timezone.now() + timedelta(seconds=4)
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert post(client, "fault").status_code == 302
    operation.refresh_from_db()
    assert operation.state == "outcome_unknown"
    assert operation.attempt_count == operation.attempts.count() == 1


@pytest.mark.skipif(os.environ.get("CONSOLE_BROWSER_TESTS") != "1", reason="Requires Chromium")
def test_sandbox_chromium(lab, live_server, tmp_path):
    environment = os.environ.copy()
    if chromium := shutil.which("chromium") or shutil.which("chromium-browser"):
        environment.setdefault("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", chromium)
    subprocess.run(
        ["node", "tests/browser/sandbox.mjs", live_server.url, str(tmp_path)],
        cwd=ROOT,
        env=environment,
        check=True,
        timeout=60,
    )
    assert ExternalOperation.objects.get().attempt_count == 1
