"""Optional native Chromium check for the isolated external-operation review UI.

No provider, worker or real email is started. Unknown state is synthetic fixture
state; crash/reconciliation proof lives in the independent recovery harness.
"""

import hashlib
import json
import os
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils import timezone

from src.runs.models import WorkflowRun
from src.side_effects import services
from src.side_effects.api import DEMO_TOOL_ID
from src.side_effects.models import ExternalOperation, HumanDecision
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.workflows.models import Workflow

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        os.environ.get("CONSOLE_BROWSER_TESTS") != "1",
        reason="Set CONSOLE_BROWSER_TESTS=1 with Playwright and Chromium installed",
    ),
]


@pytest.fixture
def review_workspace(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SECURE_SSL_REDIRECT = False
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    owner = get_user_model().objects.create_user(username="external-review-browser-owner")
    owner.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="side_effects", codename="review_externaloperation"
        )
    )
    payload = {
        "recipient_ref": "demo-recipient-browser-check",
        "template_id": "demo_notification_v1",
        "correlation_id": "browser-check",
    }
    nodes = [
        {
            "id": "demo_email",
            "kind": "tool_exec",
            "tool_id": str(DEMO_TOOL_ID),
            "config": {"arguments": payload},
        }
    ]
    workflow = Workflow.objects.create(
        owner=owner, name="Synthetic review browser", nodes=nodes, edges=[]
    )
    run = WorkflowRun.objects.create(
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
    operation = ExternalOperation.objects.create(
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
        unknown_since=timezone.now() - timedelta(seconds=30),
    )
    return operation, owner


def _run_browser(live_server, settings, operation, reviewer, **options):
    settings.SECURE_SSL_REDIRECT = False
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    client = Client()
    client.force_login(reviewer)
    project = Path(__file__).resolve().parents[2]
    output = project / "frontend/test-results"
    environment = os.environ.copy()
    if not environment.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        executable = shutil.which("chromium") or shutil.which("chromium-browser")
        if executable:
            environment["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"] = executable
    result = subprocess.run(
        ["node", str(project / "tests/browser/side_effects.mjs")],
        input=json.dumps(
            {
                "base_url": live_server.url,
                "operation_id": str(operation.pk),
                "session_name": settings.SESSION_COOKIE_NAME,
                "session_value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "full_recipient": operation.recipient_ref,
                "output": str(output),
                **options,
            }
        ),
        env=environment,
        cwd=project,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-6000:]


def test_review_console_native_browser_post_stale_tab_and_mobile(
    review_workspace, settings, live_server
):
    operation, reviewer = review_workspace
    _run_browser(live_server, settings, operation, reviewer)
    operation.refresh_from_db()
    assert operation.attempt_count == 0
    assert HumanDecision.objects.filter(operation=operation, result="queued").count() == 1
    assert HumanDecision.objects.filter(operation=operation, result="stale").count() == 1
    assert HumanDecision.objects.filter(operation=operation, result="held").count() == 1
    assert operation.state == "held"


def test_review_console_revocation_before_and_after_permission_and_late_receipt(
    review_workspace, settings, live_server
):
    sample, reviewer = review_workspace
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:19991"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = "local-synthetic"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_LEASE_SECONDS = 120

    def prepare():
        run = WorkflowRun.objects.create(
            workflow=sample.run.workflow,
            billing_owner=reviewer,
            status="running",
            workflow_snapshot=sample.run.workflow_snapshot,
        )
        operation = services.create_operation(
            owner_id=reviewer.pk,
            run_id=run.pk,
            node_id=sample.node_id,
            intent_key=f"{run.pk}:{sample.node_id}:tool",
            provider="fake_email",
            payload=sample.payload,
        )
        approval = services.queue_decision(
            operation_id=operation.pk,
            reviewer_id=reviewer.pk,
            decision="approve",
            reason="Review the synthetic operation",
            expected_state_version=operation.state_version,
        )
        claim = services.claim_dispatch(operation.pk)
        assert claim is not None and approval.result == "queued"
        return operation, approval, claim

    early, first, prepared = prepare()
    late, second, authorized = prepare()
    assert services.begin_dispatch(
        late.pk,
        authorized.attempt_id,
        authorized.token,
        payload=services.canonical_payload_bytes(authorized.payload),
        intent_key=authorized.intent_key,
        provider_binding_hash=authorized.provider_binding_hash,
    )
    _run_browser(
        live_server,
        settings,
        early,
        reviewer,
        revocation="withdraw",
        early_approval=str(first.pk),
        late_approval=str(second.pk),
        late_operation=str(late.pk),
    )
    early.refresh_from_db()
    late.refresh_from_db()
    assert early.revocations.get().attempt_id == prepared.attempt_id
    assert early.attempts.get().transport_outcome == "not_sent"
    assert early.pending_decision_id not in {None, first.pk}
    assert late.state == "dispatching" and late.lease_token == authorized.token
    assert late.revocations.get().approval_id == second.pk
    services.complete_attempt(late.pk, authorized.token, ReconciliationFinding(Finding.UNKNOWN))
    services.record_evidence(
        late.pk,
        ReconciliationFinding(
            Finding.ACCEPTED,
            authoritative=True,
            provider_reference="local-receipt-42",
            event_type="accepted",
        ),
    )
    _run_browser(
        live_server,
        settings,
        late,
        reviewer,
        revocation="accepted",
        late_approval=str(second.pk),
    )
    late.refresh_from_db()
    assert late.state == "accepted" and late.attempt_count == 1
    assert late.revocations.count() == 1
    assert not late.decisions.filter(decision="retry").exists()
