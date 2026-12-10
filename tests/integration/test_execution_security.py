"""Admission, owner isolation and safe ORM values on actual PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.test import Client

from src.api.limits import ExecutionLimitExceeded
from src.core.checks import platform_deployment_checks
from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.services import create_run, create_run_sync, enqueue_resume
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def owner():
    return get_user_model().objects.create_user(username="execution-owner")


def workflow(owner, name="Entry"):
    return Workflow.objects.create(
        owner=owner, name=name, nodes=[{"id": "approve", "kind": "hitl_approval"}], edges=[],
    )


def test_idempotent_replay_does_not_consume_another_rate_slot(owner, settings):
    settings.EXECUTION_RATE_LIMIT = 1
    flow = workflow(owner)
    first = async_to_sync(create_run)(flow.pk, {}, owner, idempotency_key="request-1")
    replay = async_to_sync(create_run)(flow.pk, {}, owner, idempotency_key="request-1")
    assert first.pk == replay.pk
    with pytest.raises(ExecutionLimitExceeded, match="execution_rate_exceeded"):
        async_to_sync(create_run)(flow.pk, {}, owner)
    assert WorkflowRun.objects.count() == OutboxMessage.objects.count() == 1


@pytest.mark.parametrize("held_status", ["pending", "waiting_human", "waiting_access"])
def test_pending_budget_is_owner_scoped_and_terminal_run_releases_it(owner, settings, held_status):
    settings.EXECUTION_MAX_PENDING_RUNS = 1
    flow = workflow(owner)
    run = create_run_sync(flow.pk, {}, owner)
    WorkflowRun.objects.filter(pk=run.pk).update(status=held_status)
    with pytest.raises(ExecutionLimitExceeded, match="execution_backlog_exceeded"):
        create_run_sync(flow.pk, {}, owner)
    other = get_user_model().objects.create_user(username="execution-other")
    create_run_sync(workflow(other).pk, {}, other)
    WorkflowRun.objects.filter(pk=run.pk).update(status="completed")
    create_run_sync(flow.pk, {}, owner)
    assert WorkflowRun.objects.count() == 3


@pytest.mark.postgresql
def test_different_workflows_share_atomic_owner_admission(owner, settings):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    settings.EXECUTION_RATE_LIMIT = 1
    ids = [workflow(owner, "first").pk, workflow(owner, "second").pk]

    def create(flow_id):
        close_old_connections()
        try:
            return str(create_run_sync(flow_id, {}, owner).pk)
        except ExecutionLimitExceeded:
            return "limited"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ids))
    assert results.count("limited") == 1
    assert WorkflowRun.objects.count() == OutboxMessage.objects.count() == 1


def test_service_body_limit_applies_to_cli_and_resume(owner, settings):
    settings.EXECUTION_MAX_BODY_BYTES = 50
    flow = workflow(owner)
    with pytest.raises(ExecutionLimitExceeded) as error:
        create_run_sync(flow.pk, {"text": "x" * 100}, owner)
    assert error.value.status == 413
    run = WorkflowRun.objects.create(
        workflow=flow, billing_owner=owner, status="waiting_human", checkpoint={"waiting": ["approve"]},
    )
    with pytest.raises(ExecutionLimitExceeded):
        async_to_sync(enqueue_resume)(run.pk, {"input": {"text": "x" * 100}}, owner)
    assert not OutboxMessage.objects.exists()


def test_session_command_body_is_bounded_before_django_parse(owner, settings):
    settings.EXECUTION_MAX_BODY_BYTES = 32
    client = Client()
    client.force_login(owner)
    response = client.post(
        "/console/api/execute/", data=json.dumps({"text": "x" * 100}), content_type="application/json",
    )
    assert response.status_code == 413
    assert not WorkflowRun.objects.exists() and not OutboxMessage.objects.exists()


def test_apostrophes_unicode_and_sql_like_text_remain_data_and_owner_scoped(owner):
    name = "O'Connor — Привет — Español '); DROP TABLE runs_workflowrun; --"
    own = workflow(owner, name)
    other = get_user_model().objects.create_user(username="other-search")
    foreign = workflow(other, name)
    first = create_run_sync(own.pk, {"text": name}, owner)
    create_run_sync(foreign.pk, {"text": name}, other)
    client = Client()
    client.force_login(owner)
    response = client.get("/console/api/runs/", {"search": "O'Connor — Привет"})
    assert response.status_code == 200
    assert [row["id"] for row in response.json()["results"]] == [str(first.pk)]
    assert WorkflowRun.objects.count() == 2
    assert client.get("/console/api/runs/", {"status": "unknown-field"}).status_code == 400


def test_model_validation_rejects_owner_transfer(owner):
    item = workflow(owner)
    other = get_user_model().objects.create_user(username="new-owner")
    item.owner = other
    with pytest.raises(ValidationError):
        item.clean()
    # Constructing a fresh Python object with an existing PK must not bypass it.
    replacement = Workflow(
        pk=item.pk, owner=other, name=item.name, nodes=item.nodes, edges=item.edges,
    )
    with pytest.raises(ValidationError):
        replacement.clean()


def test_legacy_owner_drift_cannot_expose_frozen_run_to_new_owner(owner):
    flow = workflow(owner)
    run = create_run_sync(flow.pk, {"secret": "original-owner-only"}, owner)
    other = get_user_model().objects.create_user(username="manual-new-owner")
    # This bypass simulates an old database/import, not a supported transfer API.
    Workflow.objects.filter(pk=flow.pk).update(owner=other)
    client = Client()
    client.force_login(other)
    for suffix in ("/", "/events/"):
        assert client.get(f"/console/api/runs/{run.pk}{suffix}").status_code == 404
    assert client.get("/console/api/runs/").json()["count"] == 0


def test_deploy_checks_require_shared_redis_and_explicit_https_origins(settings):
    settings.DEBUG = False
    settings.NOVA_TRACING_ENABLED = False
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    assert "platform.E001" in {finding.id for finding in platform_deployment_checks(None)}
    settings.CACHES = {"default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": "redis://private:6379/0",
    }}
    settings.CORS_ALLOWED_ORIGINS = ["http://*.example.test"]
    assert "platform.E002" in {finding.id for finding in platform_deployment_checks(None)}
    settings.CORS_ALLOWED_ORIGINS = ["https://console.example.test"]
    settings.CSRF_TRUSTED_ORIGINS = ["https://console.example.test"]
    assert platform_deployment_checks(None) == []
