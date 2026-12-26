"""Approval checkpoints, review revocation and access recovery across deliveries."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
import respx
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import connection
from django.utils import timezone

from src.agents.llm_service import close_llm_client
from src.agents.models import Agent
from src.runs.exceptions import ExecutionLeaseLost
from src.runs.management.commands.runworker import executor_handler
from src.runs.outbox import OutboxWorker, _claim, _finish
from src.runs.services import create_run_sync, enqueue_resume, request_cancel
from src.saas.models import Membership, Workspace
from src.triage.access import assign_run, create_team, set_membership
from src.trials.contracts import TrialPolicyHold
from src.trials.models import TrialGrant
from src.trials.services import resume_access_sync
from src.usage.models import LLMRate, OwnerQuota
from src.workflows.models import Workflow

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]
MODEL = "https://provider.example/v1/chat/completions"
DECISION = {"node_id": "approval", "input": {"approved": True, "category": "Otros"}}


@pytest.fixture(autouse=True)
def runtime(settings):
    if connection.vendor != "postgresql":
        pytest.skip("These checks target PostgreSQL")
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.BILLING_ENABLED = False
    settings.OUTBOX_MAX_ATTEMPTS = 3
    settings.OUTBOX_LEASE_SECONDS = 600
    settings.OPENAI_API_KEY = "test-only"
    settings.OPENAI_BASE_URL = "https://provider.example/v1"
    settings.LLM_TRANSPORT_MAX_RETRIES = 2
    settings.LLM_RETRY_BASE_SECONDS = 0
    settings.TRIAGE_COMMERCIAL_PILOT_ENABLED = False
    async_to_sync(close_llm_client)()
    try:
        with respx.mock() as router:
            yield router
    finally:
        async_to_sync(close_llm_client)()


def user():
    return get_user_model().objects.create_user(username=uuid4().hex)


def managed(owner):
    now = timezone.now()
    workspace = Workspace.objects.create(
        owner=owner, name="Queue", enrollment_mode="managed", enrolled_at=now
    )
    Membership.objects.create(workspace=workspace, user=owner, role="owner")
    TrialGrant.objects.create(
        workspace=workspace,
        started_by=owner,
        starts_at=now - timedelta(minutes=1),
        ends_at=now + timedelta(days=14, minutes=-1),
        concurrent_command_limit=1,
    )
    return workspace


def approval_run(owner):
    wf = Workflow.objects.create(
        owner=owner, name="Approval", nodes=[{"id": "approval", "kind": "hitl_approval"}], edges=[]
    )
    return create_run_sync(wf.pk, {}, owner)


def worker(run):
    count = async_to_sync(OutboxWorker.process_next_batch)(
        executor_handler, batch_size=1, run_ids=[run.pk]
    )
    run.refresh_from_db()
    return count


def triage(owner):
    OwnerQuota.objects.create(owner=owner, request_limit=100)
    agent = Agent.objects.create(
        owner=owner, model_name="model", name="Test Agent", system_prompt="Test", status="active"
    )
    return Workflow.objects.create(
        owner=owner,
        name="Triage",
        nodes=[
            {
                "id": "classify",
                "kind": "llm_call",
                "agent_id": str(agent.pk),
                "output_schema": {"id": "ticket_classification", "version": 1},
            },
            {"id": "approval", "kind": "hitl_approval"},
            {"id": "next", "kind": "llm_call", "agent_id": str(agent.pk)},
        ],
        edges=[
            {"source": "classify", "target": "approval"},
            {"source": "approval", "target": "next"},
        ],
        limits={"max_output_tokens": 100},
    )


def completion(content='{"category":"Otros","reason":"Test"}'):
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": "model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10},
        },
    )


def reviewed_run(workflow, owner, team, reviewer):
    run = create_run_sync(workflow.pk, {"prompt": "Test"}, owner)
    worker(run)
    assert run.status == "waiting_human", run.checkpoint.get("error")
    assign_run(owner, run.pk, team.pk, reviewer)
    async_to_sync(enqueue_resume)(run.pk, DECISION, reviewer)
    return run


@pytest.fixture
def retry_after_approval(runtime):
    owner, reviewer = user(), user()
    workflow = triage(owner)
    team = create_team(owner, "Reviewers")
    set_membership(owner, team.pk, reviewer, active=True)
    unavailable = [
        httpx.Response(503, json={"error": {"message": "try later", "code": "temporary"}})
        for _ in range(3)
    ]
    route = runtime.post(MODEL).mock(side_effect=[completion(), *unavailable, completion("ok")])
    run = reviewed_run(workflow, owner, team, reviewer)
    worker(run)
    cmd = run.commands.get(topic="resume_workflow")
    assert cmd.status == "pending", (run.status, run.checkpoint.get("error"))
    assert run.status == "running" and "approval" in run.checkpoint["human_inputs"]
    assert route.call_count == 4
    with patch("django.utils.timezone.now", return_value=cmd.available_at + timedelta(seconds=1)):
        yield run, owner, team, reviewer, cmd, route


def test_post_approval_retry_keeps_valid_decision(retry_after_approval):
    run, _, _, _, _, route = retry_after_approval
    worker(run)
    assert run.status == "completed" and route.call_count == 5
    assert run.event_records.filter(event_type="hitl_resumed").count() == 1


def test_cancellation_wins_over_review_hold(retry_after_approval):
    run, owner, team, reviewer, _, route = retry_after_approval
    set_membership(owner, team.pk, reviewer, active=False)
    delivery = _claim(1)[0]
    async_to_sync(request_cancel)(run.pk, owner)
    async_to_sync(executor_handler)(delivery.topic, delivery.payload, delivery.execution_token)
    assert _finish(delivery.pk, delivery.execution_token, None)
    run.refresh_from_db()
    assert run.status == "cancelled" and route.call_count == 4
    assert not run.event_records.filter(payload__status="waiting_access").exists()


@pytest.mark.parametrize("cancel", [False, True])
def test_post_approval_retry_has_a_recoverable_state(retry_after_approval, cancel):
    run, owner, team, reviewer, cmd, route = retry_after_approval
    set_membership(owner, team.pk, reviewer, active=False)
    worker(run)
    assert route.call_count == 4
    assert run.event_records.filter(event_type="triage_review_revoked").count() == 1
    assert run.status == "waiting_access" and run.execution_token is None
    assert run.event_records.last().payload["held_command_id"] == str(cmd.pk)
    assert run.checkpoint["human_inputs"]["approval"] == DECISION["input"]
    cmd.refresh_from_db()
    assert (cmd.status, cmd.attempts) == ("completed", 1)
    if cancel:
        async_to_sync(request_cancel)(run.pk, owner)
        assert worker(run) == 0
        assert run.status == "cancelled"
        return

    # Restoring access must not replace the original reviewer with the owner.
    with pytest.raises(TrialPolicyHold, match="triage_review_revoked"):
        resume_access_sync(run.pk, owner)
    assert run.commands.count() == 2
    set_membership(owner, team.pk, reviewer, active=True)
    resume_access_sync(run.pk, owner)
    set_membership(owner, team.pk, reviewer, active=False)
    worker(run)
    assert run.status == "waiting_access" and route.call_count == 4
    set_membership(owner, team.pk, reviewer, active=True)
    resume_access_sync(run.pk, owner)
    worker(run)
    assert run.status == "completed" and route.call_count == 5
    assert run.event_records.filter(event_type="hitl_resumed").count() == 1


def test_stale_delivery_cannot_record_a_review_revocation(runtime):
    owner, reviewer = user(), user()
    team = create_team(owner, "Reviewers")
    set_membership(owner, team.pk, reviewer, active=True)
    runtime.post(MODEL).mock(return_value=completion())
    run = reviewed_run(triage(owner), owner, team, reviewer)
    first = _claim(1)[0]
    set_membership(owner, team.pk, reviewer, active=False)
    with patch("django.utils.timezone.now", return_value=first.lease_expires_at):
        successor = _claim(1)[0]
        with pytest.raises(ExecutionLeaseLost):
            async_to_sync(executor_handler)(first.topic, first.payload, first.execution_token)
        run.refresh_from_db()
        assert run.execution_token == successor.execution_token
        assert run.status == "waiting_human"
        assert not run.event_records.filter(event_type="triage_review_revoked").exists()


@pytest.mark.parametrize("crash", [False, True])
def test_committed_waiting_human_preserves_queued_approval(crash, settings):
    settings.OUTBOX_MAX_ATTEMPTS = 1
    owner = user()
    managed(owner)
    run = approval_run(owner)
    cmd = _claim(1)[0]
    async_to_sync(executor_handler)(cmd.topic, cmd.payload, cmd.execution_token)
    run.refresh_from_db()
    assert run.status == "waiting_human"
    if not crash:
        assert _finish(cmd.pk, cmd.execution_token, None)
    async_to_sync(enqueue_resume)(run.pk, DECISION, owner)
    with patch(
        "django.utils.timezone.now", return_value=cmd.lease_expires_at + timedelta(seconds=1)
    ):
        worker(run)
        worker(run)
    resume = run.commands.get(topic="resume_workflow")
    assert (run.status, resume.attempts) == ("completed", 1)
    assert run.checkpoint["human_inputs"]["approval"] == DECISION["input"]
    assert run.event_records.filter(event_type="hitl_resumed").count() == 1


def held_run():
    owner = user()
    space = managed(owner)
    run = approval_run(owner)
    cmd = _claim(1)[0]
    Workspace.objects.filter(pk=space.pk).update(active=False)
    async_to_sync(executor_handler)(cmd.topic, cmd.payload, cmd.execution_token)
    run.refresh_from_db()
    assert run.status == "waiting_access"
    assert run.event_records.last().payload["held_command_id"] == str(cmd.pk)
    Workspace.objects.filter(pk=space.pk).update(active=True)
    return owner, run, cmd


@pytest.mark.parametrize("crash,limit", [(False, 1), (True, 1), (True, 3)])
def test_restored_access_uses_the_new_command(crash, limit, settings):
    settings.OUTBOX_MAX_ATTEMPTS = limit
    owner, run, cmd = held_run()
    token = cmd.execution_token
    if not crash:
        assert _finish(cmd.pk, token, None)
    with patch(
        "django.utils.timezone.now", return_value=cmd.lease_expires_at + timedelta(seconds=1)
    ):
        assert _claim(1) == []
        for _ in range(2):
            resume_access_sync(run.pk, owner, idempotency_key="restore")
        new_cmd = run.commands.exclude(pk=cmd.pk).get()
        cmd.refresh_from_db()
        assert (cmd.status, cmd.attempts, new_cmd.attempts) == ("completed", 0, 0)
        assert cmd.execution_token is cmd.lease_expires_at is None
        claimed = _claim(1)
        assert not _finish(cmd.pk, token, None)
        run.refresh_from_db()
        assert run.status != "failed", run.checkpoint.get("error")
        assert [item.pk for item in claimed] == [new_cmd.pk]
        delivery = claimed[0]
        assert run.execution_token == delivery.execution_token != token
        async_to_sync(executor_handler)(delivery.topic, delivery.payload, delivery.execution_token)
        assert _finish(delivery.pk, delivery.execution_token, None)
        run.refresh_from_db()
        assert run.status == "waiting_human"


@pytest.mark.parametrize("case", ["active", "active_message", "different_token"])
def test_restored_access_cannot_clear_a_live_or_unrelated_delivery(case):
    owner, run, cmd = held_run()
    now = timezone.now()
    reason = "run_command_still_finishing"
    if case != "active":
        now = cmd.lease_expires_at + timedelta(seconds=1)
        if case == "active_message":
            cmd.lease_expires_at = now + timedelta(seconds=1)
        else:
            cmd.execution_token = uuid4()
            reason = "run_hold_command_mismatch"
        cmd.save(update_fields=["execution_token", "lease_expires_at"])
    with patch("django.utils.timezone.now", return_value=now):
        with pytest.raises(TrialPolicyHold, match=reason):
            resume_access_sync(run.pk, owner)
    run.refresh_from_db()
    assert run.status == "waiting_access"
    saved = run.commands.get()
    assert (saved.status, saved.execution_token, saved.attempts) == (
        "processing",
        cmd.execution_token,
        1,
    )


def test_access_resume_defers_while_the_ack_owns_the_command():
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections, transaction

    owner, run, cmd = held_run()

    def restore():
        try:
            return resume_access_sync(run.pk, owner)
        finally:
            connections.close_all()

    with patch("django.utils.timezone.now", return_value=cmd.lease_expires_at):
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                run.commands.select_for_update().get(pk=cmd.pk)
                with pytest.raises(TrialPolicyHold, match="run_command_still_finishing"):
                    pool.submit(restore).result(timeout=5)
        assert run.commands.get().status == "processing"
        assert resume_access_sync(run.pk, owner).status == "pending"


def test_capacity_does_not_hide_a_revoked_run_assignment(runtime):
    owner, reviewer, replacement = user(), user(), user()
    LLMRate.objects.create(
        model_name="model",
        version="test",
        currency="USD",
        input_per_million=1,
        output_per_million=2,
    )
    space = managed(owner)
    workflow = triage(owner)
    team = create_team(owner, "Reviewers")
    for actor in (reviewer, replacement):
        Membership.objects.create(workspace=space, user=actor, role="operator")
        set_membership(owner, team.pk, actor, active=True)
    runtime.post(MODEL).mock(side_effect=[completion(), completion()])
    first, second = [reviewed_run(workflow, owner, team, reviewer) for _ in range(2)]
    assign_run(owner, second.pk, team.pk, replacement)
    blocker = approval_run(owner)
    assert _claim(1, [blocker.pk])[0].run_id == blocker.pk
    assert not _claim(1)
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == "waiting_human"
    assert first.commands.get(topic="resume_workflow").attempts == 0
    assert second.status == "waiting_access", "The second run has a different reviewer assignment"
    assert second.commands.get(topic="resume_workflow").attempts == 0


def test_restored_retry_rechecks_reviewer_before_a_queued_sibling(runtime):
    owner, reviewer = user(), user()
    team = create_team(owner, "Reviewers")
    set_membership(owner, team.pk, reviewer, active=True)
    workflow = triage(owner)
    workflow.nodes.append({"id": "other", "kind": "hitl_approval"})
    workflow.save()
    unavailable = [httpx.Response(503, json={"error": {"code": "temporary"}}) for _ in range(3)]
    route = runtime.post(MODEL).mock(side_effect=[completion(), *unavailable, completion("ok")])
    run = reviewed_run(workflow, owner, team, reviewer)
    async_to_sync(enqueue_resume)(run.pk, {"node_id": "other", "input": {"approved": True}}, owner)
    worker(run)
    retry = run.commands.get(payload__human_input__node_id="approval")
    assert route.call_count == 4 and retry.status == "pending"
    with patch("django.utils.timezone.now", return_value=retry.available_at + timedelta(seconds=1)):
        set_membership(owner, team.pk, reviewer, active=False)
        worker(run)
        assert run.status == "waiting_access"
        set_membership(owner, team.pk, reviewer, active=True)
        resume_access_sync(run.pk, owner)
        set_membership(owner, team.pk, reviewer, active=False)
        worker(run)
        assert run.status == "waiting_access" and route.call_count == 4
        sibling = run.commands.get(payload__human_input__node_id="other")
        assert (sibling.status, sibling.attempts) == ("pending", 0)
        set_membership(owner, team.pk, reviewer, active=True)
        resume_access_sync(run.pk, owner)
        worker(run)
        assert run.status == "waiting_human" and route.call_count == 5
        worker(run)
        assert run.status == "completed" and route.call_count == 5
        assert run.event_records.filter(event_type="hitl_resumed").count() == 2


def test_console_does_not_request_a_new_decision_for_a_paused_continuation(
    retry_after_approval, settings, client
):
    run, owner, team, reviewer, cmd, route = retry_after_approval
    settings.DEMO_TRIAGE_ENABLED = True
    client.force_login(owner)
    decision_id = cmd.payload["triage_decision_id"]

    def check_projection(status):
        response = client.get("/console/api/triage/runs/", {"selected": str(run.pk)})
        assert response.status_code == 200
        row = response.json()["selected"]
        assert row["status"] == status
        assert row["waiting_for_approval"] is False
        assert row["confirmation"]["category"] == DECISION["input"]["category"]
        assert row["review_actor"]["decision_id"] == decision_id
        assert row["review_actor"]["revoked"] is False

    set_membership(owner, team.pk, reviewer, active=False)
    worker(run)
    check_projection("waiting_access")
    set_membership(owner, team.pk, reviewer, active=True)
    resume_access_sync(run.pk, owner)
    worker(run)
    check_projection("completed")
    assert route.call_count == 5
    revoked = run.event_records.get(event_type="triage_review_revoked")
    assert revoked.payload["decision_id"] == decision_id
    assert run.event_records.filter(event_type="hitl_resumed").count() == 1
