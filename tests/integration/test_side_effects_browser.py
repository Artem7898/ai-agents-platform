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
from src.side_effects.api import DEMO_TOOL_ID
from src.side_effects.models import ExternalOperation, HumanDecision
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


def test_review_console_native_browser_post_stale_tab_and_mobile(
    review_workspace, settings, live_server
):
    operation, reviewer = review_workspace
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
            }
        ),
        env=environment,
        cwd=project,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-6000:]
    operation.refresh_from_db()
    assert operation.attempt_count == 0
    assert HumanDecision.objects.filter(operation=operation, result="queued").count() == 1
    assert HumanDecision.objects.filter(operation=operation, result="stale").count() == 1
    assert HumanDecision.objects.filter(operation=operation, result="held").count() == 1
    assert operation.state == "held"
