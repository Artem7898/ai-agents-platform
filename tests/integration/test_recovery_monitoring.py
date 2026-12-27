"""Independent read-only SLA signals cannot change or authorize an operation."""

import json
import uuid
from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.utils import timezone

from src.runs.models import WorkflowRun
from src.side_effects import services
from src.side_effects.models import (
    ExternalOperation,
    HumanDecision,
    OperationTransition,
    ProviderEvidence,
)
from src.side_effects.monitoring import (
    monitor_snapshot,
    operation_review_status,
    prometheus_text,
    review_scope_metrics,
)
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)
TOOL_ID = str(
    uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")
)


@pytest.fixture
def operation_factory(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:19652"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_REVIEW_SLA_SECONDS = 60
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0

    def create(*, unresolved=True):
        owner = get_user_model().objects.create_user(username="monitor-" + uuid.uuid4().hex)
        workflow = Workflow.objects.create(
            owner=owner,
            name="Synthetic monitoring",
            nodes=[{"id": "notify", "kind": "tool_exec", "tool_id": TOOL_ID}],
            edges=[],
        )
        run = WorkflowRun.objects.create(
            workflow=workflow,
            billing_owner=owner,
            workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
        )
        operation = services.create_operation(
            owner_id=owner.pk,
            run_id=run.pk,
            node_id="notify",
            intent_key=f"{run.pk}:notify:tool",
            provider="fake_email",
            payload={"recipient_ref": "demo-recipient-not-for-alerts", "correlation_id": "monitor"},
        )
        if unresolved:
            claim = services.claim_dispatch(operation.pk)
            assert claim is not None
            services.complete_attempt(
                operation.pk,
                claim.token,
                ReconciliationFinding(Finding.UNKNOWN, event_type="unknown"),
            )
            operation.refresh_from_db()
        return operation

    return create


def age(operation, seconds, now):
    # Deliberately aged unit fixtures; crash evidence never edits database clocks.
    ExternalOperation.objects.filter(pk=operation.pk).update(
        unknown_since=now - timedelta(seconds=seconds)
    )
    operation.refresh_from_db()


def test_sla_boundary_is_advisory_and_preserves_operation(operation_factory):
    operation = operation_factory()
    now = timezone.now()
    age(operation, 60, now)
    version = operation.state_version
    status = operation_review_status(operation, now)
    assert status["review_overdue"] is True
    assert status["review_age_seconds"] == 60
    assert (
        operation_review_status(operation, now - timedelta(microseconds=1))["review_overdue"]
        is False
    )
    result = monitor_snapshot(ExternalOperation.objects.filter(pk=operation.pk), now=now)
    assert result["metrics"]["review_overdue_count"] == 1
    assert result["alerts"][0]["operation_id"] == str(operation.pk)
    assert result["automatic_dispatch"] is False
    operation.refresh_from_db()
    assert operation.state_version == version and operation.attempt_count == 1
    assert HumanDecision.objects.count() == 0


def test_scope_does_not_expand_to_another_owner(operation_factory):
    first, other = operation_factory(), operation_factory()
    now = timezone.now()
    age(first, 65, now)
    age(other, 200, now)
    result = monitor_snapshot(ExternalOperation.objects.filter(owner_id=first.owner_id), now=now)
    assert result["metrics"]["review_overdue_count"] == 1
    assert result["metrics"]["total"] == 1
    assert str(other.pk) not in json.dumps(result)
    assert result["metrics"]["authoritative_evidence_count"] == 0


def test_expired_lease_is_visible_without_rewriting_state(operation_factory):
    operation = operation_factory(unresolved=False)
    claim = services.claim_dispatch(operation.pk)
    assert claim is not None
    operation.refresh_from_db()
    assert operation.lease_expires_at is not None
    now = operation.lease_expires_at + timedelta(seconds=60)
    status = operation_review_status(operation, now)
    assert status["expired_lease"] and status["review_overdue"]
    result = monitor_snapshot(ExternalOperation.objects.all(), now=now)
    assert result["metrics"]["expired_lease_count"] == 1
    operation.refresh_from_db()
    assert operation.state == "dispatching" and operation.state_version == claim.state_version


def test_accepted_result_does_not_remain_an_overdue_alert(operation_factory):
    operation = operation_factory()
    services.record_evidence(
        operation.pk,
        ReconciliationFinding(
            Finding.ACCEPTED,
            provider_reference="synthetic-receipt",
            authoritative=True,
            event_type="accepted",
        ),
    )
    result = monitor_snapshot()
    assert result["metrics"]["review_overdue_count"] == 0
    assert result["metrics"]["authoritative_evidence_count"] == 1
    assert result["alerts"] == []


def test_alert_output_omits_message_content_and_credentials(operation_factory):
    operation = operation_factory()
    now = timezone.now()
    age(operation, 120, now)
    snapshot = monitor_snapshot(now=now)
    rendered = json.dumps(snapshot) + prometheus_text(snapshot)
    for private in (operation.recipient_ref, operation.payload_hash, operation.intent_key):
        assert private not in rendered
    assert "Idempotency-Key" not in rendered and "Authorization" not in rendered
    metrics = prometheus_text(snapshot)
    assert str(operation.pk) not in metrics
    assert 'state="review_required"' in metrics and 'policy="strict"' in metrics


def test_alert_limit_is_explicit_and_oldest_first(operation_factory):
    first, other = operation_factory(), operation_factory()
    now = timezone.now()
    age(first, 70, now)
    age(other, 120, now)
    result = monitor_snapshot(now=now, limit=1)
    assert result["alerts_truncated"] is True
    assert result["metrics"]["review_overdue_count"] == 2
    assert result["alerts"][0]["operation_id"] == str(other.pk)


def test_disabled_command_has_no_database_access(settings, django_assert_num_queries):
    settings.SIDE_EFFECTS_ENABLED = False
    output = StringIO()
    with django_assert_num_queries(0):
        call_command("monitor_effects", stdout=output)
    result = json.loads(output.getvalue())
    assert result["enabled"] is False and result["alerts"] == []
    assert prometheus_text(result).endswith("ai_agents_side_effects_enabled 0\n")


def test_command_can_fail_health_gate_without_dispatching(operation_factory):
    operation = operation_factory()
    age(operation, 120, timezone.now())
    version, attempts = operation.state_version, operation.attempt_count
    output = StringIO()
    with pytest.raises(CommandError, match="review SLA"):
        call_command("monitor_effects", fail_on_overdue=True, stdout=output)
    assert json.loads(output.getvalue())["metrics"]["review_overdue_count"] == 1
    operation.refresh_from_db()
    assert (operation.state_version, operation.attempt_count) == (version, attempts)


def test_command_exclusive_output_cannot_overwrite_a_file_or_link(operation_factory, tmp_path):
    operation_factory()
    output = tmp_path / "monitor.json"
    call_command("monitor_effects", output=output)
    first = output.read_bytes()
    assert json.loads(first)["advisory_only"] is True
    with pytest.raises(CommandError, match="fresh output"):
        call_command("monitor_effects", output=output)
    assert output.read_bytes() == first
    link = tmp_path / "report-link"
    link.symlink_to(output)
    with pytest.raises(CommandError, match="fresh output"):
        call_command("monitor_effects", output=link)
    assert output.read_bytes() == first


@pytest.mark.parametrize("value", [0, -1, 1001])
def test_command_rejects_unbounded_alert_limits(value):
    with pytest.raises(CommandError, match="Alert limit"):
        call_command("monitor_effects", limit=value)


def test_invalid_sla_is_not_an_automatic_safety_override(operation_factory, settings):
    operation_factory()
    settings.SIDE_EFFECTS_REVIEW_SLA_SECONDS = 0
    with pytest.raises(ValueError, match="Review SLA"):
        review_scope_metrics(ExternalOperation.objects.all())
    assert ProviderEvidence.objects.filter(is_authoritative=True).count() == 0


def test_resolution_percentages_and_evidence_scopes_are_explicit(operation_factory):
    accepted, rejected, unknown = operation_factory(), operation_factory(), operation_factory()
    services.record_evidence(
        accepted.pk,
        ReconciliationFinding(
            Finding.ACCEPTED,
            provider_reference="observed-acceptance",
            authoritative=True,
            event_type="accepted",
        ),
    )
    rejection_claim = services.claim_reconciliation(rejected.pk)
    assert rejection_claim is not None
    services.apply_reconciliation(
        rejected.pk,
        rejection_claim.token,
        ReconciliationFinding(
            Finding.NOT_ACCEPTED_PROVEN,
            authoritative=True,
            completeness_scope="intent",
            event_type="not_accepted",
        ),
    )
    result = review_scope_metrics(ExternalOperation.objects.all())
    assert result["authoritative_resolution_count"] == 2
    assert result["authoritative_resolution_percent"] == pytest.approx(200 / 3)
    assert result["unknown_outcome_count"] == 1
    assert result["unknown_outcome_percent"] == pytest.approx(100 / 3)
    assert result["evidence_counts_by_completeness"] == {"none": 4, "intent": 1}
    durations = result["resolution_duration_seconds"]
    assert durations["count"] == 1 and durations["min"] >= 0
    assert durations["buckets"][-1] == {"le": "+Inf", "count": 1}
    assert durations["sum"] == durations["mean"]
    assert unknown.state == "review_required"


def test_migrated_baseline_cannot_invent_a_resolution_duration(operation_factory):
    source = operation_factory(unresolved=False)
    legacy = ExternalOperation.objects.create(
        owner_id=source.owner_id,
        run_id=source.run_id,
        node_id="legacy",
        intent_key=f"{source.run_id}:legacy:tool",
        provider="fake_email",
        recipient_ref=source.recipient_ref,
        payload=source.payload,
        payload_hash=source.payload_hash,
        provider_binding_hash=source.provider_binding_hash,
        state="accepted",
        provider_reference="legacy-observation",
    )
    OperationTransition.objects.create(
        operation=legacy,
        state_version=0,
        from_state=None,
        to_state="accepted",
        reason_code="baseline_imported",
        payload_hash=legacy.payload_hash,
        provider_binding_hash=legacy.provider_binding_hash,
    )
    result = review_scope_metrics(ExternalOperation.objects.all())
    durations = result["resolution_duration_seconds"]
    assert durations["count"] == 0
    assert durations["min"] is None and durations["mean"] is None
    assert durations["accepted_without_measured_history"] == 1
    assert result["authoritative_resolution_count"] == 0


def test_empty_scope_has_unknown_percentages_not_fabricated_success(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    result = review_scope_metrics(ExternalOperation.objects.none())
    assert result["authoritative_resolution_percent"] is None
    assert result["unknown_outcome_percent"] is None
    assert result["resolution_duration_seconds"]["count"] == 0
    rendered = prometheus_text(monitor_snapshot())
    assert "ai_agents_side_effects_total 0\n" in rendered
    assert "ai_agents_side_effects_authoritative_resolution_percent NaN\n" in rendered


def test_out_of_band_journal_hole_does_not_invent_a_measured_duration(operation_factory):
    operation = operation_factory()
    services.record_evidence(
        operation.pk,
        ReconciliationFinding(
            Finding.ACCEPTED,
            provider_reference="observed-before-corruption",
            authoritative=True,
            event_type="accepted",
        ),
    )
    assert (
        review_scope_metrics(ExternalOperation.objects.all())["resolution_duration_seconds"][
            "count"
        ]
        == 1
    )
    # Simulate corruption by a privileged database actor, outside append-only ORM.
    table = connection.ops.quote_name(OperationTransition._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"DELETE FROM {table} WHERE operation_id=%s AND state_version=1", [operation.pk]
        )
    result = review_scope_metrics(ExternalOperation.objects.all())
    assert result["resolution_duration_seconds"]["count"] == 0
    assert result["resolution_duration_seconds"]["accepted_without_measured_history"] == 1
    assert result["authoritative_resolution_count"] == 1


def test_review_age_begins_at_zero(operation_factory):
    op = operation_factory()
    assert op.unknown_since
    assert operation_review_status(op, op.unknown_since)["review_age_seconds"] == 0
