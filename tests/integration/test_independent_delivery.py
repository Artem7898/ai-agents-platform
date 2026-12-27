"""Synthetic delivery, conflict isolation and review regressions using local HTTP fixtures."""

import json
from dataclasses import replace
from datetime import datetime, timedelta

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.db import connection

from src.side_effects import api, services, worker
from src.side_effects.monitoring import monitor_snapshot
from tests.integration import test_side_effect_services as ledger
from tests.integration import test_side_effect_worker as fx

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]
operation_factory = fx.operation_factory


@pytest.fixture(autouse=True)
def isolated(settings):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL delivery transaction semantics")
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = False
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 5
    settings.SIDE_EFFECTS_MAX_ATTEMPTS = 3


def enabled(op):
    op.refresh_from_db()
    return {row["value"] for row in api.review_options(op) if row["enabled"]}


def rendered_choices(client, op):
    client.force_login(op.owner)
    response = client.get("/console/side-effects/", {"operation_id": str(op.pk)})
    assert response.status_code == 200
    actions = response.context["operation"]["review_options"]
    html = response.content.decode()
    for action in actions:
        assert (f'<option value="{action["value"]}" disabled' in html) == (not action["enabled"])
    choices = {row["value"] for row in actions if row["enabled"]}
    assert choices == enabled(op)
    return choices


def run_batch(monkeypatch, handler, *ops):
    monkeypatch.setattr(worker, "configured_provider", lambda: fx.adapter(handler))
    return async_to_sync(worker.process_batch)(operation_ids=[op.pk for op in ops])


def decline(op):
    claim = services.claim_dispatch(op.pk)
    assert services.is_dispatch_current(op.pk, claim.token)
    result = services.complete_attempt(op.pk, claim.token, ledger.rejected())
    assert result.state == "not_accepted_proven"


@pytest.mark.parametrize("offset", ["+00:00", "+09:00"])
def test_redelivery_same_instant(operation_factory, offset):
    op = operation_factory()
    event = replace(
        ledger.accepted(), provider_occurred_at=datetime.fromisoformat("2026-12-15T00:00:00Z")
    )
    first = services.record_evidence(op.pk, event, source="webhook")
    repeated = replace(
        event,
        provider_occurred_at=datetime.fromisoformat(f"2026-12-15T{offset[1:3]}:00:00{offset}"),
    )
    assert event == repeated
    result = services.record_evidence(op.pk, repeated, source="webhook")
    assert result.state == "accepted" and result.state_version == first.state_version
    assert op.evidence.count() == 1


@pytest.mark.parametrize("mode", ["unchanged", "time_offset", "conflicting_event"])
def test_one_problem_receipt_cannot_stop_unrelated_work(operation_factory, monkeypatch, mode):
    first = operation_factory()
    second = operation_factory()
    calls = []

    def handle(request):
        body = json.loads(request.content)
        calls.append((request.url.path, body["intent_key"]))
        if body["intent_key"] == second.intent_key:
            return fx.response(request, "accepted")
        data = fx.response(request, "not_accepted_proven").json()
        data.update(event_id="observation-1", provider_occurred_at="2026-12-15T00:00:00Z")
        if request.url.path == "/reconcile":
            if mode == "time_offset":
                data.update(provider_occurred_at="2026-12-15T09:00:00+09:00")
            if mode == "conflicting_event":
                data.update(provider_occurred_at="2026-12-16T00:00:00Z")
        return httpx.Response(200, json=data)

    assert run_batch(monkeypatch, handle, first) == 1
    first.refresh_from_db()
    assert first.state == "not_accepted_proven"
    request = ledger.decision(first, first.owner, "reconcile")
    assert request.result == "queued"
    assert run_batch(monkeypatch, handle, first, second) == 2
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.evidence.count() == first.attempt_count == 1
    assert (second.state, second.attempt_count) == ("accepted", 1)
    assert [p for p, _ in calls] == ["/send", "/reconcile", "/send"]
    if mode == "unchanged":
        assert request.outcome.result == "applied" and first.state == "not_accepted_proven"
    else:
        # This HTTP adapter commits the exact received bytes. Different bytes
        # remain a conflict, including a timestamp with a changed offset.
        assert request.outcome.result == "denied"
        assert first.transitions.last().decision_id == request.pk
        assert_needs_review(first, monkeypatch, handle)


@pytest.mark.parametrize("before_dispatch", [False, True])
def test_hold_and_lookup_recovery_ui(operation_factory, before_dispatch, monkeypatch, client):
    op = operation_factory()
    if not before_dispatch:
        decline(op)
    assert "hold" in enabled(op)
    assert ledger.decision(op, op.owner, "hold").result == "held"
    assert "reconcile" in enabled(op)
    if before_dispatch:
        assert "retry" not in enabled(op)
    assert ledger.decision(op, op.owner, "reconcile").result == "queued"
    ledger.reconciled(op, ledger.rejected())
    choices = rendered_choices(client, op)
    assert op.state == "not_accepted_proven"
    assert api.provider_outcome(op) == "not_accepted_proven"
    cmd = api.DecisionCommand(
        decision="retry", reason="Synthetic human review", expected_state_version=op.state_version
    )
    request, _ = api.queue_review(op.owner, op.pk, cmd)
    assert request.result == "queued"
    paths = []

    def provider(req):
        paths.append(req.url.path)
        return fx.response(req, "accepted" if req.url.path == "/send" else "not_accepted_proven")

    assert run_batch(monkeypatch, provider, op) == 1
    op.refresh_from_db()
    assert paths == ["/reconcile", "/send"]
    assert op.state == "accepted" and op.attempt_count == (1 if before_dispatch else 2)
    assert "retry" in choices


@pytest.mark.parametrize("budget", [2, 1])
def test_review_respects_known_dispatch_budget(
    operation_factory, budget, settings, monkeypatch, client
):
    settings.SIDE_EFFECTS_MAX_ATTEMPTS = budget
    op = operation_factory()
    decline(op)
    choices = enabled(op)
    assert ledger.decision(op, op.owner, "retry").result == "queued"
    calls = []

    def provider(req):
        calls.append(req.url.path)
        return fx.response(req, "accepted" if req.url.path == "/send" else "not_accepted_proven")

    assert run_batch(monkeypatch, provider, op) == 1
    op.refresh_from_db()
    if budget == 2:
        assert op.state == "accepted" and calls == ["/reconcile", "/send"]
        assert "retry" in choices
    else:
        assert op.state == "held" and calls == ["/reconcile"]
        assert op.transitions.filter(reason_code="dispatch_budget_exhausted").exists()
        available = rendered_choices(client, op)
        assert "retry" not in available | choices
        assert "reconcile" in available and "reconcile" in choices


@pytest.mark.parametrize(
    "scenario", ["refused", "current_unknown", "historical_unknown", "historical_hold"]
)
def test_monitoring_matches_human_review(operation_factory, scenario):
    op = operation_factory()
    claim = services.claim_dispatch(op.pk)
    assert services.is_dispatch_current(op.pk, claim.token)
    services.complete_attempt(
        op.pk, claim.token, ledger.unknown() if scenario == "current_unknown" else ledger.rejected()
    )
    ledger.reconciled(op, ledger.rejected())
    if scenario == "historical_hold":
        assert ledger.decision(op, op.owner, "hold").result == "held"
    if scenario.startswith("historical"):
        # Recreate a legacy snapshot like test_historical_negative_snapshot_does_not_imply_refusal.
        # The sender crossed its final guard and lost the response. A later negative
        # lookup was treated as definitive by older workers.
        op.attempts.filter(pk=claim.attempt_id).update(transport_outcome="unknown")
    listed = api.review_operations_for(op.owner).get(pk=op.pk)
    row = api.operation_row(listed, can_review=True)
    scope = api.operations_for(op.owner)
    reports = [api.metrics_for(op.owner), monitor_snapshot(scope)["metrics"]]
    assert row["provider_outcome"] == (
        "not_accepted_proven" if scenario == "refused" else "unknown"
    )
    assert row["requires_human_attention"]
    measured = [
        (stats["authoritative_resolution_count"], stats["unknown_outcome_count"])
        for stats in reports
    ]
    expected = (1, 0) if scenario == "refused" else (0, 1)
    assert measured == [expected, expected]
    assert reports[0]["unknown_backlog"] == expected[1]
    if scenario.startswith("historical"):
        observed = listed.last_evidence_at
        assert listed.unknown_since is None
        overdue = observed + timedelta(seconds=reports[0]["review_sla_seconds"])
        assert reports[0]["oldest_unknown_age_seconds"] is not None
        assert row["review_age_seconds"] is not None
        assert monitor_snapshot(scope, now=overdue - timedelta(microseconds=1))["alerts"] == []
        assert monitor_snapshot(scope, now=overdue)["alerts"][0]["operation_id"] == str(op.pk)
        if scenario == "historical_unknown":
            # Claiming another lookup must not reset the age to a new lease expiry.
            assert services.claim_reconciliation(op.pk)
            op.refresh_from_db()
            for now in (observed + timedelta(seconds=1), op.lease_expires_at, overdue):
                age = monitor_snapshot(scope, now=now)["metrics"]["oldest_review_age_seconds"]
                assert age == int((now - observed).total_seconds())


@pytest.mark.parametrize("phase", ["queued", "claimed", "committed"])
def test_late_positive_receipt_and_revocation_do_not_resend(operation_factory, monkeypatch, phase):
    op = operation_factory()
    decline(op)
    retry = ledger.decision(op, op.owner, "retry")
    if phase != "queued":
        ledger.reconciled(op, ledger.rejected())
        assert services.prepare_authorized_retry(op.pk).retry_ready
        claim = services.claim_dispatch(op.pk)
        if phase == "committed":
            assert ledger.begin_reviewed_dispatch(claim)
    withdrawal, created = services.request_revocation(op.pk, retry.pk, op.owner_id, "changed_mind")
    assert created
    if phase == "claimed":
        assert not ledger.begin_reviewed_dispatch(claim)
    event = ledger.accepted()
    observed = services.record_evidence(op.pk, event, source="webhook")
    replay = services.record_evidence(op.pk, event, source="webhook")
    assert replay.state_version == observed.state_version
    services.record_evidence(op.pk, ledger.rejected(), source="webhook")
    calls = []
    assert run_batch(monkeypatch, lambda req: calls.append(req.url.path), op) == 0
    op.refresh_from_db()
    assert not calls
    assert op.state == api.provider_outcome(op) == "accepted"
    assert op.provider_reference == event.provider_reference
    assert op.revocations.filter(pk=withdrawal.pk).exists()
    assert op.evidence.filter(external_event_id=event.external_event_id).count() == 1
    assert not op.attempts.filter(transport_outcome="pending").exists()
    assert not enabled(op)


@pytest.mark.parametrize("duplicate", [False, True])
def test_dispatch_receipt_collision_is_local_to_operation(
    operation_factory, monkeypatch, duplicate
):
    first, second, third = [operation_factory() for _ in range(3)]
    paths = []

    def handle(request):
        key = json.loads(request.content)["intent_key"]
        paths.append(request.url.path)
        data = fx.response(request, "accepted").json()
        if key == first.intent_key or (duplicate and key == second.intent_key):
            data["event_id"] = "reused-receipt"
        return httpx.Response(200, json=data)

    assert run_batch(monkeypatch, handle, first, second, third) == 3
    for op in (first, second, third):
        op.refresh_from_db()
    assert first.state == "accepted" and first.evidence.get().external_event_id == "reused-receipt"
    assert second.attempt_count == 1
    if duplicate:
        assert not second.evidence.exists() and second.provider_reference is None
        assert_needs_review(second, monkeypatch, handle)
        attempt = second.attempts.get()
        assert attempt.response_at and attempt.transport_outcome == "unknown"
        assert attempt.error_kind == "provider_evidence_conflict" and not attempt.provider_reference
        assert second.transitions.last().attempt_id == attempt.id
    else:
        assert second.state == "accepted"
    assert (third.state, third.attempt_count) == ("accepted", 1)
    assert paths == ["/send"] * 3


def test_redelivery_different_instant_must_conflict(operation_factory):
    op = operation_factory()
    event = replace(
        ledger.accepted(), provider_occurred_at=datetime.fromisoformat("2026-12-15T00:00:00Z")
    )
    first = services.record_evidence(op.pk, event, source="webhook")
    changed = replace(
        event, provider_occurred_at=datetime.fromisoformat("2026-12-15T09:00:01+09:00")
    )
    with pytest.raises(services.IntentConflict):
        services.record_evidence(op.pk, changed, source="webhook")
    op.refresh_from_db()
    assert op.state == "accepted" and op.state_version == first.state_version
    assert op.evidence.count() == 1


def assert_needs_review(operation, monkeypatch, handle):
    assert operation.state == "review_required"
    assert operation.last_finding == "unknown" and operation.unknown_since is not None
    assert operation.next_reconcile_at is None and operation.last_reconciled_at is None
    assert operation.lease_token is None and operation.lease_expires_at is None
    assert not operation.retry_ready and operation.pending_decision_id is None
    assert operation.transitions.last().reason_code == "provider_evidence_conflict"
    assert api.operation_row(operation)["requires_human_attention"]
    assert run_batch(monkeypatch, handle, operation) == 0


def test_conflicting_lookup_denies_even_an_idempotent_pending_retry(
    operation_factory, settings, monkeypatch
):
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 120
    op = operation_factory(policy="provider_idempotent")
    calls = []

    def handle(request):
        calls.append(request.url.path)
        kind = "accepted" if request.url.path == "/reconcile" else "not_accepted_proven"
        return httpx.Response(
            200, json={**fx.response(request, kind).json(), "event_id": "duplicate"}
        )

    assert run_batch(monkeypatch, handle, op) == 1
    request = ledger.decision(op, op.owner, "retry")
    assert request.result == "queued"
    assert run_batch(monkeypatch, handle, op) == 1
    op.refresh_from_db()
    assert_needs_review(op, monkeypatch, handle)
    assert request.outcome.result == "denied" and op.current_approval_id is None
    assert op.evidence.get().finding == "not_accepted_proven"
    assert calls == ["/send", "/reconcile"]
    # A genuinely new receipt can still resolve this operation without sending.
    services.record_evidence(op.pk, ledger.accepted(), source="webhook")
    op.refresh_from_db()
    assert op.state == "accepted" and op.attempt_count == 1


@pytest.mark.parametrize("raw", [False, True])
def test_replay_of_non_utc_event_preserves_supplied_hash(operation_factory, raw):
    op = operation_factory()
    event = replace(
        ledger.accepted(),
        provider_occurred_at=datetime.fromisoformat("2026-12-14T19:00:00-05:00"),
        evidence_hash="a" * 64 if raw else "",
    )
    first = services.record_evidence(op.pk, event)
    equivalent = replace(
        event, provider_occurred_at=datetime.fromisoformat("2026-12-15T05:45:00+05:45")
    )
    replay = services.record_evidence(op.pk, equivalent, source="webhook")
    assert replay.state_version == first.state_version
    with pytest.raises(services.IntentConflict):
        services.record_evidence(op.pk, replace(equivalent, evidence_hash="b" * 64))
    assert op.evidence.count() == 1
    if raw:
        assert op.evidence.get().evidence_hash == event.evidence_hash


def test_accepted_webhook_fences_conflicting_worker_result(operation_factory):
    op = operation_factory()
    claim = services.claim_dispatch(op.pk)
    assert services.is_dispatch_current(op.pk, claim.token)
    event = ledger.accepted()
    accepted = services.record_evidence(op.pk, event, source="webhook")
    with pytest.raises(services.StaleLease):
        services.complete_attempt(op.pk, claim.token, replace(event, provider_reference="other"))
    op.refresh_from_db()
    assert op.state == "accepted" and op.state_version == accepted.state_version
    assert not op.transitions.filter(reason_code="provider_evidence_conflict").exists()
