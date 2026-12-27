"""Independent synthetic provider observations across a real worker SIGKILL.

The provider accepts HTTP requests and persists its own simulated deliveries in
SQLite, outside the application's PostgreSQL transaction/checkpoint. No email
is sent and these tests make no claim about a real email service's guarantees.
"""

import hashlib
import hmac
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.utils import timezone as django_timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from src.runs.models import WorkflowRun
from src.side_effects import services
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.side_effects.services import canonical_payload_bytes, create_operation, queue_decision
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)

DEMO_TOKEN = "synthetic-provider-crash-proof-only"
TOOL_ID = uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")


class IndependentProvider:
    """An actual local HTTP server whose ledger survives a worker's death."""

    def __init__(self, directory, *, idempotent=False, block_send=False):
        self.database = directory / "independent-provider.sqlite3"
        self.idempotent = idempotent
        self.block_send = block_send
        self.lookup = "accepted"
        self.reject_next_send = False
        self.incomplete_response = False
        self.block_before_acceptance = False
        self.received = threading.Event()
        self.accepted = threading.Event()
        self.release = threading.Event()
        with sqlite3.connect(self.database) as database:
            database.executescript(
                """
                CREATE TABLE requests (
                    id INTEGER PRIMARY KEY,
                    endpoint TEXT NOT NULL,
                    intent_key TEXT NOT NULL,
                    payload_hash TEXT NOT NULL
                );
                CREATE TABLE deliveries (
                    id TEXT PRIMARY KEY,
                    intent_key TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    accepted_at TEXT NOT NULL
                );
                """
            )
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, body, status=200):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    # The killed worker must not be needed to commit acceptance.
                    pass

            def do_POST(self):
                if not hmac.compare_digest(
                    self.headers.get("X-Side-Effects-Demo-Token", ""), DEMO_TOKEN
                ):
                    self.respond({}, 403)
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16_384:
                    self.respond({}, 400)
                    return
                request = json.loads(self.rfile.read(size))
                key, digest = request["intent_key"], request["payload_hash"]
                if self.path not in {"/send", "/reconcile"}:
                    self.respond({}, 404)
                    return
                with sqlite3.connect(provider.database) as database:
                    database.execute("BEGIN IMMEDIATE")
                    database.execute(
                        "INSERT INTO requests(endpoint,intent_key,payload_hash) VALUES(?,?,?)",
                        (self.path, key, digest),
                    )
                    # Persist the request before the optional gate, with no
                    # provider DB transaction open while the reviewer acts.
                    database.commit()
                    if self.path == "/send":
                        provider.received.set()
                        if provider.block_before_acceptance and not provider.release.wait(20):
                            self.respond({}, 504)
                            return
                    database.execute("BEGIN IMMEDIATE")
                    receipt = database.execute(
                        "SELECT id,payload_hash,accepted_at FROM deliveries "
                        "WHERE intent_key=? ORDER BY rowid LIMIT 1",
                        (key,),
                    ).fetchone()
                    if self.path == "/send":
                        calculated = hashlib.sha256(
                            canonical_payload_bytes(request["payload"])
                        ).hexdigest()
                        if calculated != digest or (
                            provider.idempotent and receipt and receipt[1] != digest
                        ):
                            database.commit()
                            self.respond({}, 409)
                            return
                        if provider.reject_next_send:
                            provider.reject_next_send = False
                            database.commit()
                            self.respond(provider.finding(key, digest, "not_accepted_proven"))
                            return
                        if not provider.idempotent or receipt is None:
                            receipt = (
                                str(uuid.uuid4()),
                                digest,
                                datetime.now(timezone.utc).isoformat(),
                            )
                            database.execute(
                                "INSERT INTO deliveries(id,intent_key,payload_hash,accepted_at) "
                                "VALUES(?,?,?,?)",
                                (receipt[0], key, receipt[1], receipt[2]),
                            )
                    # Acceptance is durably visible BEFORE the response/barrier.
                    database.commit()
                if self.path == "/send":
                    provider.accepted.set()
                    if provider.block_send:
                        provider.release.wait(timeout=45)
                    if provider.incomplete_response:
                        self.respond({})
                        return
                elif provider.lookup == "empty":
                    self.respond({})
                    return
                elif provider.lookup == "unknown":
                    self.respond(provider.finding(key, digest, "unknown"))
                    return
                elif provider.lookup in {"not_accepted", "partial", "unconfirmed"}:
                    finding = provider.finding(key, digest, "not_accepted_proven")
                    if provider.lookup == "partial":
                        finding["completeness_scope"] = "none"
                    if provider.lookup == "unconfirmed":
                        finding["authoritative"] = False
                    self.respond(finding)
                    return
                self.respond(
                    provider.finding(key, digest, "accepted" if receipt else "unknown", receipt)
                )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    @staticmethod
    def finding(key, digest, kind, receipt=None):
        return {
            "finding": kind,
            "intent_key": key,
            "payload_hash": digest,
            "provider_reference": receipt[0] if receipt else None,
            "event_id": "accepted-" + receipt[0] if receipt else str(uuid.uuid4()),
            "authoritative": kind != "unknown",
            "completeness_scope": "intent" if kind != "unknown" else "none",
            "event_type": {
                "accepted": "accepted",
                "not_accepted_proven": "not_accepted",
                "unknown": "unknown",
            }[kind],
            "provider_occurred_at": receipt[2] if receipt else None,
        }

    def observations(self):
        with sqlite3.connect(self.database) as database:
            requests = [
                {"endpoint": path, "intent_key": key, "payload_hash": digest}
                for path, key, digest in database.execute(
                    "SELECT endpoint,intent_key,payload_hash FROM requests ORDER BY id"
                )
            ]
            deliveries = [
                {
                    "provider_reference": identity,
                    "intent_key": key,
                    "payload_hash": digest,
                    "accepted_at": accepted_at,
                }
                for identity, key, digest, accepted_at in database.execute(
                    "SELECT id,intent_key,payload_hash,accepted_at FROM deliveries ORDER BY rowid"
                )
            ]
        return {
            "provider": "independent_synthetic_email_http_fixture",
            "real_email_delivery": False,
            "storage": "SQLite outside application PostgreSQL",
            "provider_idempotency_enabled": self.idempotent,
            "requests": requests,
            "send_requests": sum(r["endpoint"] == "/send" for r in requests),
            "reconcile_requests": sum(r["endpoint"] == "/reconcile" for r in requests),
            "simulated_delivery_count": len(deliveries),
            "receipts": deliveries,
        }

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


@contextmanager
def provider_fixture(directory, **kwargs):
    provider = IndependentProvider(directory, **kwargs)
    try:
        yield provider
    finally:
        provider.close()


def child_environment(provider):
    config = connection.settings_dict
    database_url = "postgresql://{}:{}@{}:{}/{}".format(
        quote(str(config.get("USER", "")), safe=""),
        quote(str(config.get("PASSWORD", "")), safe=""),
        config.get("HOST") or "127.0.0.1",
        config.get("PORT") or 5432,
        quote(str(config["NAME"]), safe=""),
    )
    return dict(
        os.environ,
        DJANGO_SETTINGS_MODULE="config.settings.test",
        DATABASE_URL=database_url,
        BILLING_ENABLED="false",
        SIDE_EFFECTS_ENABLED="true",
        SIDE_EFFECTS_POLICY="strict",
        SIDE_EFFECTS_LEASE_SECONDS="3",
        SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS="0.1",
        SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS="0",
        SIDE_EFFECTS_DEMO_PROVIDER_URL=provider.url,
        SIDE_EFFECTS_DEMO_PROVIDER_TOKEN=DEMO_TOKEN,
    )


def make_operation(settings, provider, *, name="proof", payload=None):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_POLICY = "provider_idempotent" if provider.idempotent else "strict"
    settings.SIDE_EFFECTS_LEASE_SECONDS = 3
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = provider.url
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = DEMO_TOKEN
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0.1
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 120 if provider.idempotent else 0
    owner = get_user_model().objects.create_user(username="effects-" + uuid.uuid4().hex)
    owner.user_permissions.add(Permission.objects.get(codename="review_externaloperation"))
    node = {"id": "notify", "kind": "tool_exec", "tool_id": str(TOOL_ID), "config": {}}
    workflow = Workflow.objects.create(owner=owner, name=name, nodes=[node], edges=[])
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        workflow_snapshot={"nodes": [node], "edges": []},
    )
    payload = payload or {
        "recipient_ref": "demo-recipient-proof",
        "template_id": "demo_notification_v1",
        "correlation_id": uuid.uuid4().hex,
    }
    operation = create_operation(
        owner_id=owner.pk,
        run_id=run.pk,
        node_id="notify",
        intent_key=f"{run.pk}:notify:tool",
        provider="fake_email",
        payload=payload,
        policy=settings.SIDE_EFFECTS_POLICY,
        supports_idempotent_dispatch=provider.idempotent,
        idempotency_window_seconds=settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS,
    )
    return owner, run, operation


def worker_command(operation):
    return [
        sys.executable,
        str(Path(django_settings.BASE_DIR) / "manage.py"),
        "reconcile_effects",
        "--once",
        "--batch-size",
        "1",
        "--operation-id",
        str(operation.pk),
    ]


def run_worker(provider, operation, *, timing=None):
    if timing is not None:
        timing["replacement_started_at"] = django_timezone.now().isoformat()
    result = subprocess.run(
        worker_command(operation),
        env=child_environment(provider),
        cwd=django_settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=35,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    operation.refresh_from_db()
    return result


def crash_after_independent_acceptance(
    provider, operation, directory, *, before_kill=None, after_kill=None
):
    with (directory / "killed-worker.log").open("wb") as output:
        process = subprocess.Popen(
            worker_command(operation),
            env=child_environment(provider),
            cwd=django_settings.BASE_DIR,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            assert provider.accepted.wait(timeout=20), (
                "Provider acceptance barrier not reached; worker log: "
                + (directory / "killed-worker.log").read_text()
            )
            operation.refresh_from_db()
            assert operation.state == "dispatching"
            assert operation.provider_reference is None
            attempt = operation.attempts.get(attempt_no=1)
            assert attempt.transport_outcome == "pending" and attempt.response_at is None
            assert operation.lease_expires_at > django_timezone.now()
            assert provider.observations()["simulated_delivery_count"] == 1
            if before_kill:
                before_kill()
                operation.refresh_from_db()
            lease_expiry = operation.lease_expires_at
            before_crash = {
                "operation_id": str(operation.pk),
                "run_id": str(operation.run_id),
                "node_id": operation.node_id,
                "intent_key": operation.intent_key,
                "payload_hash": operation.payload_hash,
                "provider_binding_hash": operation.provider_binding_hash,
                "state": operation.state,
                "state_version": operation.state_version,
                "provider_reference": operation.provider_reference,
                "attempt_count": operation.attempt_count,
                "lease_expires_at": lease_expiry.isoformat(),
            }
            killed_at = django_timezone.now()
            assert killed_at < lease_expiry
            process.send_signal(signal.SIGKILL)
            assert process.wait(timeout=5) == -signal.SIGKILL
            if after_kill:
                after_kill()
            # A final heartbeat may have renewed the lease before SIGKILL.
            operation.refresh_from_db()
            lease_expiry = operation.lease_expires_at
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            provider.release.set()
    # Observe the persisted lease, never rewrite clock/lease/state in the DB.
    deadline = time.monotonic() + 8
    while django_timezone.now() <= lease_expiry:
        assert time.monotonic() < deadline
        time.sleep(0.04)
    return {
        "lease_expires_at": lease_expiry.isoformat(),
        "killed_at": killed_at.isoformat(),
        "before_crash": before_crash,
        "worker_log": {
            "file": "killed-worker.log",
            "sha256": hashlib.sha256((directory / "killed-worker.log").read_bytes()).hexdigest(),
        },
    }


def operation_trace(operation):
    """Export the complete fresh-operation journal, never a 200-row API excerpt."""
    operation.refresh_from_db()
    entries = list(
        operation.transitions.order_by("state_version").values(
            "state_version",
            "from_state",
            "to_state",
            "reason_code",
            "decision_id",
            "attempt_id",
            "payload_hash",
            "provider_binding_hash",
            "provider_reference",
            "created_at",
        )
    )
    assert 0 < len(entries) <= 10_000
    assert [entry["state_version"] for entry in entries] == list(range(operation.state_version + 1))
    for entry in entries:
        entry["created_at"] = entry["created_at"].isoformat()
        for key in ("decision_id", "attempt_id"):
            if entry[key]:
                entry[key] = str(entry[key])
    return {
        "operation_id": str(operation.pk),
        "run_id": str(operation.run_id),
        "node_id": operation.node_id,
        "intent_key": operation.intent_key,
        "payload_hash": operation.payload_hash,
        "provider_binding_hash": operation.provider_binding_hash,
        "provider_reference": operation.provider_reference,
        "state": operation.state,
        "state_version": operation.state_version,
        "transitions_complete": True,
        "history_origin": "created",
        "transitions": entries,
    }


def require_postgresql():
    if connection.vendor != "postgresql":
        pytest.skip("Real subprocess recovery requires a shared PostgreSQL test database")


@pytest.mark.postgresql
def test_provider_accepted_then_sigkill_reconciles_without_resending(settings, tmp_path):
    require_postgresql()
    with provider_fixture(tmp_path, block_send=True) as provider:
        _, run, operation = make_operation(settings, provider)
        original_id, original_key = operation.pk, operation.intent_key
        crash = crash_after_independent_acceptance(provider, operation, tmp_path)
        before = provider.observations()
        assert before["send_requests"] == before["simulated_delivery_count"] == 1
        original_receipt = before["receipts"][0]["provider_reference"]
        run_worker(provider, operation, timing=crash)
        after = provider.observations()
        assert operation.pk == original_id and operation.run_id == run.pk
        assert operation.intent_key == original_key and operation.state == "accepted"
        assert operation.provider_reference == original_receipt
        assert operation.attempt_count == 1
        assert after["send_requests"] == after["simulated_delivery_count"] == 1
        assert after["reconcile_requests"] >= 1
        assert {request["intent_key"] for request in after["requests"]} == {original_key}
        assert {request["payload_hash"] for request in after["requests"]} == {
            operation.payload_hash
        }
        assert operation.attempts.get(attempt_no=1).transport_outcome == "unknown"
        evidence = {
            "scenario": "accepted_then_sigkill_then_reconciliation",
            "real_email_delivery": False,
            "worker_signal": "SIGKILL",
            "worker_returncode": -signal.SIGKILL,
            **crash,
            "database_state_or_clock_rewritten": False,
            "operation_id": str(operation.pk),
            "run_id": str(run.pk),
            "intent_key": original_key,
            "state": operation.state,
            "attempts": list(
                operation.attempts.values(
                    "attempt_no", "transport_outcome", "provider_reference", "error_kind"
                )
            ),
            "provider_evidence": list(
                operation.evidence.values(
                    "finding",
                    "event_type",
                    "source",
                    "provider_reference",
                    "is_authoritative",
                    "completeness_scope",
                    "evidence_hash",
                )
            ),
            "provider_observations": after,
            "operation_trace": operation_trace(operation),
        }
        (tmp_path / "side-effects-crash-evidence.json").write_text(
            json.dumps(evidence, indent=2) + "\n"
        )


@pytest.mark.postgresql
@pytest.mark.parametrize("lookup,decision", [("empty", "retry"), ("unknown", "reconcile")])
def test_delayed_provider_lookup_never_becomes_permission_to_resend(
    settings, tmp_path, lookup, decision
):
    require_postgresql()
    with provider_fixture(tmp_path, block_send=True) as provider:
        provider.lookup = lookup
        reviewer, _, operation = make_operation(settings, provider)
        crash_after_independent_acceptance(provider, operation, tmp_path)
        run_worker(provider, operation)
        assert operation.state in {"outcome_unknown", "review_required"}
        assert operation.provider_reference is None
        assert operation.last_finding == "unknown"
        assert operation.attempt_count == 1
        assert provider.observations()["send_requests"] == 1
        # A second automatic pass must only query, even when an accepted record
        # is hidden or the lookup body is temporarily empty.
        run_worker(provider, operation)
        assert operation.state in {"outcome_unknown", "review_required"}
        assert operation.last_finding == "unknown" and operation.attempt_count == 1
        assert provider.observations()["send_requests"] == 1
        assert not operation.evidence.filter(finding="not_accepted_proven").exists()
        # Even a queued retry must re-check the provider before any new send.
        review = queue_decision(
            operation_id=operation.pk,
            reviewer_id=reviewer.pk,
            decision=decision,
            reason="Inspect delayed synthetic provider record",
            expected_state_version=operation.state_version,
        )
        provider.lookup = "accepted"
        run_worker(provider, operation)
        assert operation.state == "accepted"
        observed = provider.observations()
        assert observed["send_requests"] == observed["simulated_delivery_count"] == 1
        assert observed["reconcile_requests"] >= 3
        assert review.outcome.result == "superseded"
        (tmp_path / "delayed-provider-evidence.json").write_text(
            json.dumps(
                {
                    "scenario": "delayed_lookup_then_late_acceptance",
                    "lookup_response": lookup,
                    "queued_decision": decision,
                    "decision_result": review.outcome.result,
                    "operation_id": str(operation.pk),
                    "state": operation.state,
                    "provider_observations": observed,
                    "operation_trace": operation_trace(operation),
                },
                indent=2,
            )
            + "\n"
        )


@pytest.mark.postgresql
def test_authoritative_non_acceptance_allows_only_the_reviewed_retry(settings, tmp_path):
    require_postgresql()
    with provider_fixture(tmp_path) as provider:
        provider.reject_next_send = True
        provider.lookup = "not_accepted"
        reviewer, _, operation = make_operation(settings, provider)
        run_worker(provider, operation)
        assert operation.state == "not_accepted_proven"
        assert provider.observations()["simulated_delivery_count"] == 0
        queue_decision(
            operation_id=operation.pk,
            reviewer_id=reviewer.pk,
            decision="retry",
            reason="Provider proved non-acceptance of this exact synthetic intent",
            expected_state_version=operation.state_version,
        )
        run_worker(provider, operation)
        assert operation.state == "accepted"
        assert operation.attempt_count == 2
        observed = provider.observations()
        assert observed["send_requests"] == 2
        assert observed["reconcile_requests"] >= 1
        assert observed["simulated_delivery_count"] == 1
        assert {request["intent_key"] for request in observed["requests"]} == {operation.intent_key}
        (tmp_path / "non-acceptance-retry-evidence.json").write_text(
            json.dumps(
                {
                    "scenario": "authoritative_non_acceptance_then_reviewed_retry",
                    "operation_id": str(operation.pk),
                    "state": operation.state,
                    "attempt_count": operation.attempt_count,
                    "provider_observations": observed,
                    "operation_trace": operation_trace(operation),
                },
                indent=2,
            )
            + "\n"
        )


def test_independent_provider_negative_control_observes_two_simulated_deliveries(tmp_path):
    """Prove that our destination counter would actually detect unsafe replay."""
    with provider_fixture(tmp_path, idempotent=False) as provider:
        payload = {
            "recipient_ref": "demo-recipient-control",
            "template_id": "demo_notification_v1",
            "correlation_id": "same-logical-message",
        }
        request = {
            "intent_key": "negative-control-intent",
            "payload": payload,
            "payload_hash": hashlib.sha256(canonical_payload_bytes(payload)).hexdigest(),
        }
        with httpx.Client(trust_env=False, timeout=3) as client:
            first = client.post(
                provider.url + "/send",
                json=request,
                headers={"X-Side-Effects-Demo-Token": DEMO_TOKEN},
            )
            second = client.post(
                provider.url + "/send",
                json=request,
                headers={"X-Side-Effects-Demo-Token": DEMO_TOKEN},
            )
        assert first.status_code == second.status_code == 200
        assert first.json()["provider_reference"] != second.json()["provider_reference"]
        observed = provider.observations()
        assert observed["send_requests"] == observed["simulated_delivery_count"] == 2
        (tmp_path / "negative-control-evidence.json").write_text(
            json.dumps({"scenario": "unsafe_direct_replay_counter_control", **observed}, indent=2)
            + "\n"
        )


def review(operation, action):
    operation.refresh_from_db()
    return queue_decision(
        operation_id=operation.pk,
        reviewer_id=operation.owner_id,
        decision=action,
        reason="Review the synthetic test intent",
        expected_state_version=operation.state_version,
    )


def review_client(operation):
    client = APIClient()
    token, _ = Token.objects.get_or_create(user_id=operation.owner_id)
    client.credentials(HTTP_AUTHORIZATION="Token " + token.key)
    return client


def revoke(operation, approval, *, repeat=False):
    version = operation.state_version
    response = review_client(operation).post(
        f"/api/v1/external-operations/{operation.pk}/revocations/",
        {"approval_id": str(approval.pk), "reason_code": "changed_mind"},
        format="json",
    )
    assert response.status_code == (200 if repeat else 201)
    body = response.json()
    assert body["approval_id"] == str(approval.pk)
    assert body["boundary"] == "local_dispatch_commit"
    assert body["can_dispatch_with_this_approval"] is False
    operation.refresh_from_db()
    if repeat:
        assert operation.state_version == version
    return body["revocation_id"]


def card(operation):
    response = review_client(operation).get(f"/api/v1/external-operations/{operation.pk}/")
    assert response.status_code == 200
    detail = response.json()
    assert detail["transition_history_complete"]
    return detail


def identity(operation):
    return (
        operation.pk,
        operation.intent_key,
        operation.payload_hash,
        operation.provider_binding_hash,
    )


def counts(provider, adapter_entries):
    observed = provider.observations()
    return (
        adapter_entries,
        observed["send_requests"],
        observed["simulated_delivery_count"],
        observed["reconcile_requests"],
    )


def assert_proof(
    request,
    scenario,
    operation,
    approval,
    event,
    original,
    provider,
    measured,
    *,
    stale=None,
    **extra,
):
    """Check API, DB and independent provider. Retain only short IDs and counts in JUnit."""
    operation.refresh_from_db()
    assert identity(operation) == original
    assert operation.owner.is_active
    assert operation.owner.has_perm("side_effects.review_externaloperation")
    assert operation.lease_token is None and operation.lease_expires_at is None
    detail = card(operation)
    assert detail["state"] == operation.state
    assert detail["state_version"] == operation.state_version
    assert len(detail["revocations"]) == 1
    revocation = detail["revocations"][0]
    assert revocation["id"] == event
    assert revocation["approval_id"] == str(approval.pk)
    assert revocation["reason_code"] == "changed_mind"
    trace = operation_trace(operation)
    transition = operation.transitions.get(reason_code="revocation_requested")
    assert transition.decision_id == approval.pk
    assert transition.state_version == revocation["state_version"]
    assert all(
        item["payload_hash"] == operation.payload_hash
        and item["provider_binding_hash"] == operation.provider_binding_hash
        for item in trace["transitions"]
    )
    observed = provider.observations()
    assert all(
        item["intent_key"] == operation.intent_key
        and item["payload_hash"] == operation.payload_hash
        for item in observed["requests"] + observed["receipts"]
    )
    adapter, send, accepted, reconcile = measured
    assert adapter == send
    attempt = operation.attempts.filter(authorization=approval).first()
    assert revocation["attempt_id"] == (str(attempt.pk) if attempt else None)
    proof = {
        "approval": str(approval.pk)[:8],
        "attempt": str(attempt.pk)[:8] if attempt else None,
        "revocation": event[:8],
        "state": operation.state,
        "phase": revocation["phase_at_request"],
        "transport": attempt.transport_outcome if attempt else None,
        "authorized": bool(attempt and attempt.dispatch_authorized_at),
        "provider_outcome": detail["provider_outcome"],
        "local_effect": revocation["local_effect"],
        "stale": stale,
        "adapter": adapter,
        "send": send,
        "accepted": accepted,
        "reconcile": reconcile,
        **extra,
    }
    request.node.user_properties.append((scenario, json.dumps(proof)))
    return detail


def check_stale(operation, attempt):
    allowed = services.begin_dispatch(
        operation.pk,
        attempt.pk,
        attempt.worker_token,
        payload=canonical_payload_bytes(operation.payload),
        intent_key=operation.intent_key,
        provider_binding_hash=operation.provider_binding_hash,
    )
    assert not allowed
    assert not services.heartbeat(operation.pk, attempt.worker_token)
    with pytest.raises(services.StaleLease):
        services.complete_attempt(
            operation.pk, attempt.worker_token, ReconciliationFinding(Finding.UNKNOWN)
        )


@pytest.mark.postgresql
@pytest.mark.parametrize("order", ["revoke-first", "kill-first"])
@pytest.mark.parametrize("lookup", ["accepted", "unknown"])
def test_sigkill_with_revocation_survives_restart_without_redispatch(
    settings, tmp_path, monkeypatch, request, order, lookup
):
    require_postgresql()
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    # Instrument the adapter entry in each real manage.py subprocess. The
    # marker is closed before delegating and survives an uncatchable SIGKILL.
    marker = tmp_path / "adapter.entries"
    (tmp_path / "sitecustomize.py").write_text(
        """from pathlib import Path
from src.side_effects.providers.fake_email import FakeEmailProvider

send = FakeEmailProvider.send
async def counted_send(self, **kwargs):
    with Path(__file__).with_name("adapter.entries").open("a") as entries:
        entries.write("send\\n")
    return await send(self, **kwargs)
FakeEmailProvider.send = counted_send
"""
    )
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(
            [str(tmp_path), str(django_settings.BASE_DIR), os.getenv("PYTHONPATH", "")]
        ),
    )
    with provider_fixture(tmp_path, block_send=True) as provider:
        provider.lookup = lookup
        _, _, operation = make_operation(settings, provider)
        original = identity(operation)
        approval = review(operation, "approve")
        events = []

        def stop():
            # The pytest process is the separate live reviewer. Its transaction
            # commits independently of both worker processes.
            operation.refresh_from_db()
            assert operation.state == "dispatching"
            assert not operation.evidence.exists()
            assert operation.attempts.get().dispatch_authorized_at is not None
            events.append(revoke(operation, approval))
            assert not connection.in_atomic_block and operation.state == "dispatching"

        crash = crash_after_independent_acceptance(
            provider,
            operation,
            tmp_path,
            before_kill=stop if order == "revoke-first" else None,
            after_kill=stop if order == "kill-first" else None,
        )
        assert len(events) == 1
        assert django_timezone.now() >= operation.lease_expires_at
        assert marker.read_text().splitlines() == ["send"]
        reference = provider.observations()["receipts"][0]["provider_reference"]
        run_worker(provider, operation, timing=crash)
        states = list(operation.transitions.values_list("to_state", flat=True))
        assert states.index("outcome_unknown") < states.index("reconciling")
        attempt = operation.attempts.get()
        assert attempt.authorization_id == approval.pk
        assert attempt.transport_outcome == "unknown"
        check_stale(operation, attempt)
        run_worker(provider, operation)
        assert operation.attempt_count == 1
        assert operation.attempts.get().transport_outcome == "unknown"
        measured = counts(provider, len(marker.read_text().splitlines()))
        assert measured[:3] == (1, 1, 1) and measured[3] >= 1
        assert revoke(operation, approval, repeat=True) == events[0]
        detail = assert_proof(
            request,
            "R6",
            operation,
            approval,
            events[0],
            original,
            provider,
            measured,
            stale="rejected",
            returncode=-signal.SIGKILL,
            order=order,
            lookup=lookup,
        )
        assert detail["revocations"][0]["local_effect"] == "revoked_after_dispatch"
        if lookup == "accepted":
            assert operation.state == "accepted" and operation.provider_reference == reference
            assert detail["provider_outcome"] == "accepted"
        else:
            assert operation.state in {"outcome_unknown", "review_required"}
            assert operation.provider_reference is None
            assert detail["provider_outcome"] == "unknown"
            assert detail["requires_human_attention"]
