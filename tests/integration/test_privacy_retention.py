"""Scoped content removal preserves recovery and external deduplication."""

import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import close_old_connections, connection
from django.db.models import QuerySet
from django.utils import timezone

from src.core.models import ContentErasure
from src.core.privacy import erase_run_content, run_diagnostics
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.side_effects.models import ExternalOperation
from src.workflows.models import Workflow

MARKER = "PRIVATE_TICKET_MARKER_72e095"
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def stored():
    owner = get_user_model().objects.create_user(username="privacy-owner", is_staff=True)
    workflow = Workflow.objects.create(
        owner=owner,
        name="Privacy workflow",
        nodes=[
            {
                "id": "start",
                "kind": "condition",
                "config": {"condition": {"path": "enabled", "op": "exists"}},
            }
        ],
        edges=[],
    )
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        status="completed",
        input_data={"text": MARKER},
        output_data={"answer": MARKER},
        events=[{"legacy": MARKER}],
        checkpoint={"context": {"text": MARKER}},
        workflow_snapshot={"prompt": MARKER},
        agent_snapshots={"prompt": MARKER},
        runtime_snapshots={"endpoint": MARKER},
        output_schema_snapshots={"description": MARKER},
    )
    WorkflowRun.objects.filter(pk=run.pk).update(updated_at=timezone.now() - timedelta(days=90))
    run.refresh_from_db()
    event = RunEvent.objects.create(
        run=run,
        sequence=1,
        event_type="node_exit",
        payload={"result": MARKER},
        context_snapshot={"text": MARKER},
    )
    command = OutboxMessage.objects.create(
        run=run,
        topic="run_workflow",
        payload={"input": MARKER},
        status="completed",
        dedupe_key="run-create-dedup-" + str(run.pk),
        last_error=MARKER,
    )
    return owner, workflow, run, event, command


def test_default_retention_is_a_readonly_content_free_dry_run(stored):
    _, _, run, _, _ = stored
    result = erase_run_content(retention_days=30)
    assert result["mode"] == "dry_run" and result["eligible"] == [str(run.pk)]
    assert result["erased"] == [] and MARKER not in json.dumps(result)
    run.refresh_from_db()
    assert run.input_data["text"] == MARKER
    assert not ContentErasure.objects.exists()


def test_explicit_retention_erases_content_but_preserves_identifiers_and_dedup(stored):
    owner, _, run, event, command = stored
    previous = (run.id, run.created_at, run.updated_at, command.dedupe_key)
    result = erase_run_content(retention_days=30, apply=True, operator=owner)
    assert result["erased"] == [str(run.pk)]
    run.refresh_from_db()
    event.refresh_from_db()
    command.refresh_from_db()
    assert (run.id, run.created_at, run.updated_at, command.dedupe_key) == previous
    assert run.input_data == run.checkpoint == run.workflow_snapshot == {}
    assert run.agent_snapshots == run.runtime_snapshots == run.output_schema_snapshots == {}
    assert run.events == [] and run.output_data is None
    assert event.payload == {} and event.context_snapshot is None
    assert event.event_type == "node_exit" and event.sequence == 1
    assert command.payload == {} and command.last_error == ""
    assert command.status == "completed"
    tombstone = ContentErasure.objects.get(run=run)
    assert tombstone.operator_id == owner.pk and tombstone.scope == "run_content_only"
    again = erase_run_content(retention_days=30, apply=True, operator=owner)
    assert again["erased"] == [] and ContentErasure.objects.count() == 1


@pytest.mark.parametrize("status", ["pending", "running", "waiting_human"])
def test_active_run_keeps_original_input_and_checkpoint(stored, status):
    owner, _, run, _, _ = stored
    WorkflowRun.objects.filter(pk=run.pk).update(status=status)
    result = erase_run_content(retention_days=30, apply=True, operator=owner)
    assert result["erased"] == []
    run.refresh_from_db()
    assert run.input_data == {"text": MARKER}
    assert run.checkpoint == {"context": {"text": MARKER}}
    assert not ContentErasure.objects.exists()


@pytest.mark.parametrize("condition", ["pending", "processing", "lease", "unknown_effect", "hold"])
def test_terminal_run_with_unresolved_work_is_protected(stored, condition):
    owner, _, run, _, command = stored
    if condition in {"pending", "processing"}:
        command.status = condition
        command.save(update_fields=["status"])
    elif condition == "lease":
        WorkflowRun.objects.filter(pk=run.pk).update(
            execution_token=uuid.uuid4(), lease_expires_at=timezone.now() - timedelta(days=1)
        )
    else:
        ExternalOperation.objects.create(
            owner=owner,
            run=run,
            node_id="save",
            intent_key="intent-" + str(run.pk),
            recipient_ref="demo-recipient-test",
            provider_binding_hash="a" * 64,
            payload={"template_id": "demo_notification_v1"},
            payload_hash="b" * 64,
            state="held" if condition == "hold" else "outcome_unknown",
        )
    result = erase_run_content(retention_days=30, apply=True, operator=owner)
    assert result["erased"] == []
    run.refresh_from_db()
    assert run.input_data["text"] == MARKER
    assert not ContentErasure.objects.exists()


def test_accepted_external_receipt_and_immutable_payload_identity_survive(stored):
    owner, _, run, _, _ = stored
    operation = ExternalOperation.objects.create(
        owner=owner,
        run=run,
        node_id="save",
        intent_key="intent-" + str(run.pk),
        recipient_ref="demo-recipient-test",
        provider_binding_hash="a" * 64,
        payload={"template_id": "demo_notification_v1"},
        payload_hash="b" * 64,
        state="accepted",
        provider_reference="receipt-123",
    )
    original = (
        operation.intent_key,
        operation.payload,
        operation.payload_hash,
        operation.provider_reference,
    )
    assert erase_run_content(retention_days=30, apply=True, operator=owner)["erased"] == [
        str(run.pk)
    ]
    operation.refresh_from_db()
    assert (
        operation.intent_key,
        operation.payload,
        operation.payload_hash,
        operation.provider_reference,
    ) == original


def test_owner_scope_and_batch_limit_do_not_select_other_owner(stored):
    owner, workflow, run, _, _ = stored
    other = get_user_model().objects.create_user(username="another-owner")
    result = erase_run_content(retention_days=30, owner_id=other.pk)
    assert result["eligible"] == []
    second = WorkflowRun.objects.create(workflow=workflow, billing_owner=owner, status="completed")
    WorkflowRun.objects.filter(pk=second.pk).update(updated_at=timezone.now() - timedelta(days=89))
    result = erase_run_content(retention_days=30, owner_id=owner.pk, limit=1)
    assert result["eligible"] == [str(run.pk)] and result["examined"] == 1


def test_owner_scope_rechecks_frozen_billing_owner_under_lock(stored, monkeypatch):
    owner, workflow, run, _, _ = stored
    other = get_user_model().objects.create_user(username="frozen-owner")
    WorkflowRun.objects.filter(pk=run.pk).update(billing_owner=other)
    legacy = WorkflowRun.objects.create(workflow=workflow, status="completed")
    WorkflowRun.objects.filter(pk=legacy.pk).update(updated_at=timezone.now() - timedelta(days=89))

    preview = erase_run_content(retention_days=30, owner_id=owner.pk, limit=1)
    assert preview["eligible"] == [str(legacy.pk)]

    select_for_update = QuerySet.select_for_update

    def change_attribution_before_lock(query, *args, **kwargs):
        if query.model is WorkflowRun:
            WorkflowRun.objects.filter(pk=legacy.pk).update(billing_owner=other)
        return select_for_update(query, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(QuerySet, "select_for_update", change_attribution_before_lock)
        scoped = erase_run_content(retention_days=30, owner_id=owner.pk, apply=True, operator=owner)
    assert scoped["examined"] == scoped["protected"] == 1
    assert scoped["erased"] == []
    assert not ContentErasure.objects.exists()

    WorkflowRun.objects.filter(pk=legacy.pk).update(billing_owner=None)
    scoped = erase_run_content(retention_days=30, owner_id=owner.pk, apply=True, operator=owner)
    assert scoped["erased"] == [str(legacy.pk)]

    all_owners = erase_run_content(retention_days=30, apply=True, operator=owner)
    assert all_owners["erased"] == [str(run.pk)]


def test_erasure_failure_rolls_back_tombstone_run_and_events(stored, monkeypatch):
    owner, _, run, event, _ = stored
    original = QuerySet.update

    def fail_events(query, **kwargs):
        if query.model is RunEvent:
            raise RuntimeError("simulated event cleanup failure")
        return original(query, **kwargs)

    monkeypatch.setattr(QuerySet, "update", fail_events)
    with pytest.raises(RuntimeError):
        erase_run_content(retention_days=30, apply=True, operator=owner)
    run.refresh_from_db()
    event.refresh_from_db()
    assert run.input_data == {"text": MARKER} and event.payload == {"result": MARKER}
    assert not ContentErasure.objects.exists()


def test_retention_command_requires_staff_only_for_apply_and_prints_no_content(stored):
    _, _, run, _, _ = stored
    output = io.StringIO()
    call_command("retain_run_content", retention_days=30, stdout=output)
    assert json.loads(output.getvalue())["eligible"] == [str(run.pk)]
    assert MARKER not in output.getvalue()
    with pytest.raises(CommandError):
        call_command("retain_run_content", retention_days=30, apply=True, operator="missing")
    output = io.StringIO()
    call_command(
        "retain_run_content", retention_days=30, apply=True, operator="privacy-owner", stdout=output
    )
    assert json.loads(output.getvalue())["erased"] == [str(run.pk)]


def test_diagnostics_are_bounded_and_do_not_copy_any_content(stored):
    _, _, run, _, _ = stored
    RunEvent.objects.create(run=run, sequence=2, event_type=MARKER, payload={"text": MARKER})
    value = run_diagnostics(run.pk, event_limit=1)
    assert MARKER not in json.dumps(value)
    assert value["events_truncated"] is True
    assert len(value["events"]) == 1 and value["events"][0]["event_type"] == "node_exit"
    value = run_diagnostics(run.pk, event_limit=2)
    assert value["events"][1]["event_type"] == "unknown"


def test_diagnostic_output_is_new_private_file_and_cannot_overwrite_or_follow_link(
    stored, tmp_path
):
    _, _, run, _, _ = stored
    path = tmp_path / "diagnostic.json"
    call_command("export_run_diagnostics", run_id=run.pk, event_limit=10, output=path)
    assert MARKER not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    before = path.read_bytes()
    with pytest.raises(CommandError):
        call_command("export_run_diagnostics", run_id=run.pk, event_limit=10, output=path)
    symlink = tmp_path / "link.json"
    symlink.symlink_to(path)
    with pytest.raises(CommandError):
        call_command("export_run_diagnostics", run_id=run.pk, event_limit=10, output=symlink)
    assert path.read_bytes() == before


def test_concurrent_retention_has_one_tombstone_and_no_partial_update(stored):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock semantics required")
    owner, _, run, _, _ = stored
    barrier = Barrier(2)

    def erase():
        close_old_connections()
        try:
            operator = get_user_model().objects.get(pk=owner.pk)
            barrier.wait(timeout=10)
            return erase_run_content(retention_days=30, apply=True, operator=operator)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: erase(), range(2)))
    assert sum(len(value["erased"]) for value in outcomes) == 1
    assert ContentErasure.objects.filter(run=run).count() == 1
    run.refresh_from_db()
    assert run.input_data == {}


@pytest.mark.parametrize(
    "arguments",
    [
        {"retention_days": 0},
        {"retention_days": 36501},
        {"retention_days": True},
        {"retention_days": 30, "limit": 0},
        {"retention_days": 30, "limit": 1001},
        {"retention_days": 30, "owner_id": -1},
        {"retention_days": 30, "apply": True},
    ],
)
def test_retention_policy_bounds_are_explicit(arguments):
    with pytest.raises(ValueError):
        erase_run_content(**arguments)


def test_unknown_llm_reservation_keeps_content_needed_for_recovery(stored):
    from src.usage.models import LLMInvocation

    owner, _, run, _, _ = stored
    LLMInvocation.objects.create(
        owner=owner,
        run=run,
        node_id="classify",
        logical_call=1,
        attempt=1,
        model_name="qwen2.5:3b",
        provider="local_ollama",
        operation="structured",
        status="unknown",
        reserved_tokens=100,
        max_output_tokens=50,
        reservation_active=True,
    )
    assert erase_run_content(retention_days=30, apply=True, operator=owner)["erased"] == []
    run.refresh_from_db()
    assert run.input_data == {"text": MARKER}
    assert not ContentErasure.objects.exists()


def test_protected_oldest_run_does_not_starve_next_eligible_batch(stored):
    owner, workflow, run, _, command = stored
    command.status = "pending"
    command.save(update_fields=["status"])
    second = WorkflowRun.objects.create(
        workflow=workflow, billing_owner=owner, status="completed", input_data={"text": MARKER}
    )
    WorkflowRun.objects.filter(pk=second.pk).update(updated_at=timezone.now() - timedelta(days=89))
    result = erase_run_content(retention_days=30, apply=True, operator=owner, limit=1)
    assert result["erased"] == [str(second.pk)]
    run.refresh_from_db()
    assert run.input_data == {"text": MARKER}


def test_content_erasure_audit_cannot_be_rewritten_by_save_or_upsert(stored):
    from django.db import IntegrityError

    owner, _, run, _, _ = stored
    erase_run_content(retention_days=30, apply=True, operator=owner)
    record = ContentErasure.objects.get(run=run)
    with pytest.raises(ValueError):
        record.save()
    with pytest.raises(ValueError):
        ContentErasure.objects.filter(pk=record.pk).update(scope="other")
    with pytest.raises(ValueError):
        ContentErasure.objects.bulk_create(
            [record], update_conflicts=True, update_fields=["scope"], unique_fields=["id"]
        )
    with pytest.raises(IntegrityError):
        ContentErasure(id=record.pk, run=run, operator=owner, cutoff=record.cutoff).save()
    assert ContentErasure.objects.get(pk=record.pk).scope == "run_content_only"


def test_erased_create_idempotency_key_cannot_be_reused_to_create_duplicate(stored):
    from asgiref.sync import async_to_sync

    from src.runs.services import create_run

    owner, workflow, _, _, _ = stored
    run = async_to_sync(create_run)(
        workflow.pk, {"text": MARKER}, owner, idempotency_key="privacy-create-key"
    )
    WorkflowRun.objects.filter(pk=run.pk).update(
        status="completed", updated_at=timezone.now() - timedelta(days=90)
    )
    OutboxMessage.objects.filter(run=run).update(status="completed")
    erase_run_content(retention_days=30, apply=True, operator=owner)
    count = WorkflowRun.objects.count()
    with pytest.raises(ValueError):
        async_to_sync(create_run)(
            workflow.pk, {"text": MARKER}, owner, idempotency_key="privacy-create-key"
        )
    assert WorkflowRun.objects.count() == count
    assert OutboxMessage.objects.filter(run=run).count() == 1


@pytest.mark.postgresql
@pytest.mark.parametrize("dispatched", [False, True], ids=["not-sent", "unknown"])
def test_u07_retention_requires_separate_erasure_after_recovery(stored, dispatched):
    from asgiref.sync import async_to_sync

    from src.usage import services
    from src.usage.models import LLMInvocation
    from src.usage.recovery import reconcile_batch

    owner, _, run, _, _ = stored
    attempt = LLMInvocation.objects.create(
        owner=owner,
        run=run,
        node_id="answer",
        logical_call=1,
        attempt=1,
        model_name="test-model",
        provider="openai",
        operation="chat",
        reserved_tokens=20,
        max_output_tokens=10,
        execution_token=uuid.uuid4(),
        status="dispatched" if dispatched else "reserved",
        dispatched_at=timezone.now() if dispatched else None,
    )

    def erase():
        return erase_run_content(retention_days=30, apply=True, operator=owner)["erased"]

    assert erase() == []
    result = reconcile_batch(apply=True, min_age_seconds=0)
    assert result["marked_unknown" if dispatched else "released"] == 1
    run.refresh_from_db()
    assert run.input_data == {"text": MARKER} and not ContentErasure.objects.exists()
    if dispatched:
        assert erase() == []
        async_to_sync(services.reconcile)(attempt.pk, total_tokens=7)
    assert erase() == [str(run.pk)]
    run.refresh_from_db()
    assert run.input_data == {} and ContentErasure.objects.count() == 1
