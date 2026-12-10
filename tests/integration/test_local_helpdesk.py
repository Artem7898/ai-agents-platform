"""The local webhook contract has real database and transaction boundaries."""

import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import Client
from pydantic import SecretStr

from src.agents.tool_context import ToolExecutionContext
from src.helpdesk.access import authorize_local_tool
from src.helpdesk.models import HelpdeskEvent, HelpdeskSource
from src.helpdesk.schemas import LocalTicketEventV1
from src.helpdesk.services import EventConflict, accept_event
from src.runs.models import OutboxMessage, WorkflowRun
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)
KEY = "local-test-key-with-at-least-thirty-two-characters"
EVENT = {
    "event_id": "delivery-1", "ticket_id": "ES-001", "ticket_version": 1,
    "subject": "Factura", "text": "Me han cobrado dos veces. correo@example.test +34 612 345 678",
}


@pytest.fixture
def source(settings):
    settings.HELPDESK_LOCAL_ENABLED = True
    settings.LLM_RUNTIME_SECRETS = {"helpdesk-test": SecretStr(KEY)}
    user = get_user_model().objects.create_user(username="helpdesk-owner")
    workflow = Workflow.objects.create(
        owner=user, name="Observed tickets", nodes=[{"id": "approval", "kind": "hitl_approval"}],
        edges=[],
    )
    record = HelpdeskSource.objects.create(
        owner=user, workflow=workflow, name="local", secret_name="helpdesk-test", enabled=True,
    )
    return SimpleNamespace(record=record, user=user, workflow=workflow)


def post(source, payload=None, *, raw=None, timestamp=None, key=KEY, signature=None):
    raw = json.dumps(EVENT if payload is None else payload).encode() if raw is None else raw
    stamp = str(int(time.time())) if timestamp is None else str(timestamp)
    value = "sha256=" + hmac.new(key.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return Client().post(
        f"/api/integrations/local-helpdesk/{source.record.pk}/events/", data=raw,
        content_type="application/json", HTTP_X_LOCAL_HELPDESK_TIMESTAMP=stamp,
        HTTP_X_LOCAL_HELPDESK_SIGNATURE=value if signature is None else signature,
    )


def test_authenticated_duplicate_commits_one_event_run_and_command(source):
    first, second = post(source), post(source)
    assert first.status_code == 201 and second.status_code == 200
    assert first.json()["run_id"] == second.json()["run_id"]
    assert second.json()["replayed"] is True
    assert HelpdeskEvent.objects.count() == WorkflowRun.objects.count() == OutboxMessage.objects.count() == 1
    run = WorkflowRun.objects.get()
    assert run.input_data["ticket_id"] == "ES-001"
    assert "correo@example.test" not in json.dumps(run.input_data)
    assert "612 345 678" not in json.dumps(run.input_data)
    assert set(run.input_data) == {"ticket_id", "subject", "text"}
    assert len(HelpdeskEvent.objects.get().payload_hash) == 64


def test_same_identity_changed_content_conflicts_but_new_revision_is_separate(source):
    first = post(source)
    assert post(source, {**EVENT, "text": "Cambio"}).status_code == 409
    assert post(source, {**EVENT, "event_id": "different-id"}).status_code == 409
    assert first.json()["replayed"] is False
    assert post(source, {**EVENT, "event_id": "delivery-2", "ticket_version": 2}).status_code == 201
    assert HelpdeskEvent.objects.count() == WorkflowRun.objects.count() == OutboxMessage.objects.count() == 2


@pytest.mark.parametrize("change", [
    {"key": "wrong-secret"}, {"timestamp": 0}, {"timestamp": int(time.time()) + 7200},
    {"signature": "sha256=" + "f" * 64}, {"signature": "invalid"},
])
def test_bad_or_stale_signature_never_creates_work(source, change):
    assert post(source, **change).status_code == 401
    assert not WorkflowRun.objects.exists() and not OutboxMessage.objects.exists()


@pytest.mark.parametrize("raw", [
    b'{"event_id":"a","event_id":"b"}', b'{"event_id":',
    json.dumps({**EVENT, "workflow_id": "caller-selected"}).encode(),
    json.dumps({**EVENT, "ticket_version": True}).encode(),
    json.dumps({**EVENT, "text": "\u0000"}).encode(),
])
def test_invalid_signed_envelope_rejected_without_run(source, raw):
    assert post(source, raw=raw).status_code == 422
    assert not WorkflowRun.objects.exists()


def test_feature_and_source_and_owner_revocation_are_enforced(source, settings):
    settings.HELPDESK_LOCAL_ENABLED = False
    assert post(source).status_code == 404
    settings.HELPDESK_LOCAL_ENABLED = True
    get_user_model().objects.filter(pk=source.user.pk).update(is_active=False)
    assert post(source).status_code == 404
    assert not WorkflowRun.objects.exists()


def test_secret_rotation_rejects_old_key_and_changed_binding_under_lock(source, settings):
    settings.LLM_RUNTIME_SECRETS = {"helpdesk-test": SecretStr("replacement-key-with-thirty-two-characters")}
    assert post(source).status_code == 401
    HelpdeskSource.objects.filter(pk=source.record.pk).update(secret_name="new-alias")
    with pytest.raises(ObjectDoesNotExist):
        accept_event(source.record.pk, LocalTicketEventV1(**EVENT), authenticated_secret_name="helpdesk-test")
    assert not WorkflowRun.objects.exists()


def test_event_receipt_failure_rolls_back_run_and_outbox(source):
    with patch.object(HelpdeskEvent.objects, "create", side_effect=RuntimeError("write interrupted")):
        with pytest.raises(RuntimeError):
            accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
    assert not WorkflowRun.objects.exists() and not OutboxMessage.objects.exists()


def test_foreign_workflow_and_source_transfer_are_rejected(source):
    other = get_user_model().objects.create_user(username="helpdesk-other")
    source.record.workflow = Workflow.objects.create(
        owner=other, name="Foreign workflow", nodes=[{"id": "wait", "kind": "hitl_approval"}], edges=[],
    )
    with pytest.raises(ValidationError):
        source.record.save()
    source.record.refresh_from_db()
    source.record.owner = other
    with pytest.raises(ValidationError):
        source.record.save()


def test_two_sources_do_not_share_event_identity(source):
    other = HelpdeskSource.objects.create(
        owner=source.user, workflow=source.workflow, name="second", secret_name="helpdesk-test", enabled=True,
    )
    first, _ = accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
    second, _ = accept_event(other.pk, LocalTicketEventV1(**EVENT))
    assert first.run_id != second.run_id


def test_source_observation_cannot_be_upgraded_retroactively_to_writes(source):
    receipt, _ = accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
    context = ToolExecutionContext(
        run_id=receipt.run_id, workflow_id=source.workflow.pk, node_id="save_ticket",
        tool_call_id="tool", owner_id=source.user.pk,
        idempotency_key=f"{receipt.run_id}:save_ticket:tool",
    )
    with pytest.raises(ValueError):
        authorize_local_tool(context, "save_ticket_classification_v2")
    HelpdeskSource.objects.filter(pk=source.record.pk).update(mode="confirmed", writes_enabled=True)
    with pytest.raises(ValueError):
        authorize_local_tool(context, "save_ticket_classification_v2")
    authorize_local_tool(context, "search_knowledge_base")
    HelpdeskSource.objects.filter(pk=source.record.pk).update(enabled=False)
    with pytest.raises(ValueError):
        authorize_local_tool(context, "search_knowledge_base")


def test_confirmed_write_kill_switch_is_live(source):
    source.record.mode = "confirmed"
    source.record.writes_enabled = True
    source.record.save()
    receipt, _ = accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
    context = ToolExecutionContext(
        run_id=receipt.run_id, workflow_id=source.workflow.pk, node_id="save_ticket",
        tool_call_id="tool", owner_id=source.user.pk,
        idempotency_key=f"{receipt.run_id}:save_ticket:tool",
    )
    authorize_local_tool(context, "save_ticket_classification_v2")
    HelpdeskSource.objects.filter(pk=source.record.pk).update(writes_enabled=False)
    with pytest.raises(ValueError):
        authorize_local_tool(context, "save_ticket_classification_v2")


@pytest.mark.postgresql
def test_concurrent_duplicate_has_one_run_on_postgresql(source):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")

    def accept():
        close_old_connections()
        try:
            receipt, created = accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
            return str(receipt.run_id), created
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: accept(), range(2)))
    assert results[0][0] == results[1][0]
    assert sorted(row[1] for row in results) == [False, True]
    assert WorkflowRun.objects.count() == OutboxMessage.objects.count() == HelpdeskEvent.objects.count() == 1


def test_domain_conflict_keeps_existing_hash_and_command(source):
    receipt, _ = accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
    with pytest.raises(EventConflict):
        accept_event(source.record.pk, LocalTicketEventV1(**{**EVENT, "text": "Changed input"}))
    receipt.refresh_from_db()
    assert HelpdeskEvent.objects.get().payload_hash == receipt.payload_hash
    assert OutboxMessage.objects.count() == 1


def test_alternative_event_identity_is_never_silently_accepted(source):
    first = post(source)
    assert post(source, {**EVENT, "event_id": "alternative"}).status_code == 409
    # Only the rejected alternative can be used for a genuinely new revision.
    second = post(source, {**EVENT, "event_id": "alternative", "ticket_version": 2})
    assert second.status_code == 201 and second.json()["run_id"] != first.json()["run_id"]
    assert post(source, {**EVENT, "event_id": "alternative", "ticket_version": 3}).status_code == 409
    assert WorkflowRun.objects.count() == 2


def test_receipt_cannot_be_rewritten_deleted_or_upserted(source):
    receipt, _ = accept_event(source.record.pk, LocalTicketEventV1(**EVENT))
    with pytest.raises(ValidationError):
        HelpdeskEvent.objects.filter(pk=receipt.pk).update(payload_hash="0" * 64)
    with pytest.raises(ValidationError):
        receipt.delete()
    with pytest.raises(ValidationError):
        receipt.save()
    replacement = HelpdeskEvent(
        pk=receipt.pk, source=source.record, run_id=receipt.run_id, event_id="replacement",
        ticket_id="OTHER", ticket_version=1, payload_hash="0" * 64, mode="confirmed",
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        replacement.save()
    receipt.refresh_from_db()
    assert receipt.event_id == EVENT["event_id"]


def test_provisioning_command_defaults_and_live_write_revocation(source):
    from io import StringIO

    from django.core.management import call_command

    output = StringIO()
    call_command(
        "local_helpdesk_source", "create", owner=source.user.username, name="command-source",
        workflow=source.workflow.pk, secret_name="helpdesk-test", stdout=output,
    )
    result = json.loads(output.getvalue())
    assert result["mode"] == "observe"
    assert result["enabled"] is False and result["writes_enabled"] is False
    call_command(
        "local_helpdesk_source", "disable-source", owner=source.user.username,
        name="local", stdout=StringIO(),
    )
    assert post(source).status_code == 404


@pytest.mark.parametrize("state", ["not_started", "expired"])
def test_managed_trial_refusal_is_a_bounded_conflict_without_partial_event(source, settings, state):
    from contextlib import nullcontext

    from django.utils import timezone

    from src.accounts.models import Identity
    from src.saas.services import create_workspace
    from src.trials.services import start_trial

    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    workspace = create_workspace(source.user, "Synthetic helpdesk workspace")
    clock = nullcontext()
    if state == "expired":
        Identity.objects.create(
            user=source.user, normalized_email="helpdesk-trial@example.test",
            verified_at=timezone.now(),
        )
        trial = start_trial(workspace, source.user)
        clock = patch("src.trials.services.timezone.now", return_value=trial.ends_at)
    with clock:
        response = post(source)
    assert response.status_code == 409
    assert response.json() == {"code": "trial_not_started" if state == "not_started" else "trial_expired"}
    assert not HelpdeskEvent.objects.exists()
    assert not WorkflowRun.objects.exists()
    assert not OutboxMessage.objects.exists()


def test_expired_trial_keeps_existing_event_replay_and_does_not_consume_new_event(source, settings):
    from django.utils import timezone

    from src.accounts.models import Identity
    from src.saas.services import create_workspace
    from src.trials.services import start_trial

    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    workspace = create_workspace(source.user, "Synthetic helpdesk workspace")
    Identity.objects.create(
        user=source.user, normalized_email="helpdesk-trial@example.test",
        verified_at=timezone.now(),
    )
    trial = start_trial(workspace, source.user)
    first = post(source)
    assert first.status_code == 201
    changed = {**EVENT, "event_id": "trial-delivery-2", "ticket_version": 2}
    with patch("src.trials.services.timezone.now", return_value=trial.ends_at):
        replay = post(source)
        denied = post(source, changed)
    assert replay.status_code == 200 and replay.json()["run_id"] == first.json()["run_id"]
    assert denied.status_code == 409 and denied.json() == {"code": "trial_expired"}
    assert HelpdeskEvent.objects.count() == WorkflowRun.objects.count() == OutboxMessage.objects.count() == 1
    assert post(source, changed).status_code == 201
    assert HelpdeskEvent.objects.count() == WorkflowRun.objects.count() == OutboxMessage.objects.count() == 2
