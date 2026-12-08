"""Adversarial checks for an offline evidence verifier, not provider guarantees."""

import copy
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from src.side_effects.evidence import EvidenceError, verify_bundle


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (json.dumps(value, indent=2) + "\n").encode()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def stamp(seconds):
    return (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)).isoformat()


def identity(number):
    return str(UUID(int=number))


def trace(number, chain, key, payload_hash):
    transitions = []
    previous = None
    for version, state in enumerate(chain):
        reason = {
            "intent_recorded": "intent_recorded",
            "dispatching": "dispatch_claimed",
            "outcome_unknown": "lease_expired",
            "reconciling": "reconciliation_claimed",
            "retry_authorized": "review_queued",
            "review_required": "reconciliation_observed",
            "not_accepted_proven": "dispatch_observed"
            if previous == "dispatching"
            else "reconciliation_observed",
            "accepted": "dispatch_observed"
            if previous == "dispatching"
            else "reconciliation_observed",
        }[state]
        transitions.append(
            {
                "state_version": version,
                "from_state": previous,
                "to_state": state,
                "reason_code": reason,
                "payload_hash": payload_hash,
                "provider_binding_hash": "b" * 64,
                "created_at": stamp(version / 10 if version < 2 else 4 + version / 10),
            }
        )
        previous = state
    return {
        "operation_id": identity(2000 + number),
        "run_id": identity(1000 + number),
        "node_id": "notify",
        "intent_key": key,
        "payload_hash": payload_hash,
        "provider_binding_hash": "b" * 64,
        "state": chain[-1],
        "state_version": len(chain) - 1,
        "transitions_complete": True,
        "history_origin": "created",
        "transitions": transitions,
    }


def observations(number, endpoints, deliveries):
    key = f"{identity(1000 + number)}:notify:tool"
    payload_hash = digest(f"synthetic-payload-{number}".encode())
    return {
        "provider": "independent_synthetic_email_http_fixture",
        "real_email_delivery": False,
        "storage": "SQLite outside application PostgreSQL",
        "provider_idempotency_enabled": False,
        "requests": [
            {"endpoint": endpoint, "intent_key": key, "payload_hash": payload_hash}
            for endpoint in endpoints
        ],
        "send_requests": endpoints.count("/send"),
        "reconcile_requests": endpoints.count("/reconcile"),
        "simulated_delivery_count": deliveries,
        "receipts": [
            {
                "provider_reference": identity(3000 + number * 10 + index),
                "intent_key": key,
                "payload_hash": payload_hash,
                "accepted_at": stamp(0.5 + index / 100),
            }
            for index in range(deliveries)
        ],
    }


def operation_case(number, scenario, endpoints, chain, **extra):
    observed = observations(number, endpoints, 1)
    key = observed["requests"][0]["intent_key"]
    payload_hash = observed["requests"][0]["payload_hash"]
    history = trace(number, chain, key, payload_hash)
    history["provider_reference"] = observed["receipts"][0]["provider_reference"]
    return {
        "scenario": scenario,
        "operation_id": history["operation_id"],
        "run_id": history["run_id"],
        "intent_key": key,
        "state": "accepted",
        "provider_observations": observed,
        "operation_trace": history,
        **extra,
    }


def refresh_manifest(directory):
    files = {
        str(p.relative_to(directory)): digest(p.read_bytes())
        for p in sorted(directory.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    }
    manifest = {
        "schema_version": 1,
        "evidence_kind": "synthetic_side_effect_recovery",
        "files": files,
    }
    (directory / "manifest.json").write_bytes(encoded(manifest))
    return digest((directory / "manifest.json").read_bytes())


def change(directory, name, mutation):
    path = directory / name
    value = json.loads(path.read_bytes())
    mutation(value)
    path.write_bytes(encoded(value))
    refresh_manifest(directory)


@pytest.fixture
def bundle(tmp_path):
    directory = tmp_path / "bundle"
    (directory / "cases").mkdir(parents=True)
    (directory / "logs").mkdir()
    worker_log = b"synthetic worker started\n"
    (directory / "logs/killed-worker.log").write_bytes(worker_log)
    crash = operation_case(
        1,
        "accepted_then_sigkill_then_reconciliation",
        ["/send", "/reconcile"],
        ["intent_recorded", "dispatching", "outcome_unknown", "reconciling", "accepted"],
        real_email_delivery=False,
        worker_signal="SIGKILL",
        worker_returncode=-9,
        killed_at=stamp(1),
        lease_expires_at=stamp(3),
        replacement_started_at=stamp(4),
        database_state_or_clock_rewritten=False,
    )
    crash["before_crash"] = {
        key: crash["operation_trace"][key]
        for key in (
            "operation_id",
            "run_id",
            "node_id",
            "intent_key",
            "payload_hash",
            "provider_binding_hash",
        )
    }
    crash["before_crash"].update(
        state="dispatching",
        state_version=1,
        provider_reference=None,
        attempt_count=1,
        lease_expires_at=stamp(3),
    )
    receipt = crash["provider_observations"]["receipts"][0]["provider_reference"]
    crash["attempts"] = [
        {
            "attempt_no": 1,
            "transport_outcome": "unknown",
            "provider_reference": None,
            "error_kind": "lease_expired",
        }
    ]
    crash["provider_evidence"] = [
        {
            "finding": "accepted",
            "event_type": "accepted",
            "source": "reconciliation",
            "provider_reference": receipt,
            "is_authoritative": True,
            "completeness_scope": "intent",
            "evidence_hash": "c" * 64,
        }
    ]
    crash["worker_log"] = {"file": "logs/killed-worker.log", "sha256": digest(worker_log)}
    cases = {"crash.json": crash}
    for number, lookup, decision in [(2, "empty", "retry"), (3, "unknown", "reconcile")]:
        cases[f"delayed-{lookup}.json"] = operation_case(
            number,
            "delayed_lookup_then_late_acceptance",
            ["/send"] + ["/reconcile"] * 3,
            [
                "intent_recorded",
                "dispatching",
                "outcome_unknown",
                "reconciling",
                "review_required",
                "reconciling",
                "review_required",
                "retry_authorized",
                "reconciling",
                "accepted",
            ],
            lookup_response=lookup,
            queued_decision=decision,
            decision_result="superseded",
        )
    cases["non-acceptance.json"] = operation_case(
        4,
        "authoritative_non_acceptance_then_reviewed_retry",
        ["/send", "/reconcile", "/send"],
        [
            "intent_recorded",
            "dispatching",
            "not_accepted_proven",
            "retry_authorized",
            "reconciling",
            "not_accepted_proven",
            "retry_authorized",
            "dispatching",
            "accepted",
        ],
        attempt_count=2,
    )
    cases["negative-control.json"] = {
        "scenario": "unsafe_direct_replay_counter_control",
        **observations(5, ["/send", "/send"], 2),
    }
    for name, value in cases.items():
        (directory / "cases" / name).write_bytes(encoded(value))
    source = {
        "git_sha": "a" * 40,
        "git_tree_sha": "b" * 40,
        "tracked_diff_sha256": digest(b""),
        "untracked_files": {},
    }
    fingerprint = digest(canonical(source))
    provenance = {
        **source,
        "fingerprint_sha256": fingerprint,
        "after_fingerprint_sha256": fingerprint,
        "source_dirty": False,
    }
    (directory / "provenance.json").write_bytes(encoded(provenance))
    run = {
        "schema_version": 1,
        "provider": "independent_synthetic_email_http_fixture",
        "real_email_delivery": False,
        "external_attestation": False,
        "application_git_sha": "a" * 40,
        "source_fingerprint_sha256": fingerprint,
        "pytest": {"tests": 5, "failures": 0, "errors": 0, "skipped": 0},
        "command": ["python", "-m", "pytest", "-q", "tests/integration/test_side_effects_crash.py"],
        "cases": [{"file": "cases/" + name} for name in cases],
    }
    (directory / "run.json").write_bytes(encoded(run))
    testcases = "".join(
        f'<testcase classname="tests.integration.test_side_effects_crash" name="case-{i}"/>'
        for i in range(5)
    )
    (directory / "pytest-results.xml").write_text(
        '<testsuites><testsuite tests="5" failures="0" errors="0" skipped="0">'
        + testcases
        + "</testsuite></testsuites>"
    )
    refresh_manifest(directory)
    return directory


def test_valid_bundle_verifies_consistency_without_claiming_external_attestation(bundle):
    result = verify_bundle(bundle)
    assert result["verified"] is True
    assert result["cases"] == 5
    assert result["external_attestation"] is False
    assert result["real_email_delivery"] is False
    assert result["scope"] == "integrity_and_consistency_only"


def test_manifest_pin_can_anchor_a_known_bundle(bundle):
    pin = digest((bundle / "manifest.json").read_bytes())
    assert verify_bundle(bundle, expected_manifest_sha256=pin)["manifest_sha256"] == pin
    with pytest.raises(EvidenceError):
        verify_bundle(bundle, expected_manifest_sha256="f" * 64)


@pytest.mark.parametrize(
    "name",
    [
        "../outside.log",
        "/absolute.log",
        "cases/../../outside.log",
        "cases\\outside.log",
        "cases/./crash.json",
        "cases//crash.json",
        "cases/\x00outside.json",
    ],
)
def test_manifest_rejects_unsafe_paths(bundle, name):
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    manifest["files"][name] = digest(b"outside")
    (bundle / "manifest.json").write_bytes(encoded(manifest))
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


@pytest.mark.parametrize("mode", ["file", "directory", "root"])
def test_symlinks_cannot_redirect_bundle_reads(bundle, tmp_path, mode):
    if mode == "file":
        source = bundle / "cases/crash.json"
        outside = tmp_path / "outside.json"
        outside.write_bytes(source.read_bytes())
        source.unlink()
        source.symlink_to(outside)
        candidate = bundle
    elif mode == "directory":
        outside = tmp_path / "outside-cases"
        (bundle / "cases").rename(outside)
        (bundle / "cases").symlink_to(outside, target_is_directory=True)
        candidate = bundle
    else:
        candidate = tmp_path / "bundle-link"
        candidate.symlink_to(bundle, target_is_directory=True)
    with pytest.raises(EvidenceError):
        verify_bundle(candidate)


def test_modified_bytes_fail_even_if_the_json_still_parses(bundle):
    with (bundle / "cases/crash.json").open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_unlisted_file_is_not_silently_ignored(bundle):
    (bundle / "extra.json").write_text("{}")
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_oversized_file_is_rejected_before_loading(bundle):
    content = b"x" * (4 * 1024 * 1024 + 1)
    (bundle / "logs/killed-worker.log").write_bytes(content)
    change(
        bundle, "cases/crash.json", lambda value: value["worker_log"].update(sha256=digest(content))
    )
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_total_bundle_budget_rejects_many_individually_bounded_files(bundle):
    content = b"x" * (3 * 1024 * 1024)
    for index in range(6):
        (bundle / "logs" / f"bounded-{index}.log").write_bytes(content)
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_manifest_file_count_is_bounded(bundle):
    for index in range(65):
        (bundle / "logs" / f"small-{index}.log").write_bytes(b"small synthetic log\n")
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_duplicate_json_keys_are_rejected_even_with_matching_hash(bundle):
    path = bundle / "run.json"
    raw = path.read_text().replace(
        '"schema_version": 1,', '"schema_version": 1, "schema_version": 1,', 1
    )
    path.write_text(raw)
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_nonfinite_json_number_is_rejected(bundle):
    path = bundle / "run.json"
    path.write_text(path.read_text().replace('"tests": 5', '"tests": NaN'))
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


@pytest.mark.parametrize("raw", [b"[]", b"null", b"{", b"[" * 2000 + b"]" * 2000])
def test_malformed_manifest_has_a_controlled_error(bundle, raw):
    (bundle / "manifest.json").write_bytes(raw)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_missing_manifest_has_a_controlled_error(bundle):
    (bundle / "manifest.json").unlink()
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_missing_declared_file_is_rejected(bundle):
    (bundle / "cases/crash.json").unlink()
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_crash_trace_cannot_skip_uncertainty_and_reconciliation_after_rehashing(bundle):
    def omit_recovery(value):
        history = value["operation_trace"]
        history["transitions"] = [
            row
            for row in history["transitions"]
            if row["to_state"] not in {"outcome_unknown", "reconciling"}
        ]
        previous = None
        for version, row in enumerate(history["transitions"]):
            row.update(state_version=version, from_state=previous)
            previous = row["to_state"]
        history["state_version"] = len(history["transitions"]) - 1

    change(bundle, "cases/crash.json", omit_recovery)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


@pytest.mark.parametrize(
    ("path", "mutation"),
    [
        ("run.json", lambda x: x.update(real_email_delivery=True)),
        ("run.json", lambda x: x.update(external_attestation=True)),
        ("run.json", lambda x: x.update(application_git_sha="c" * 40)),
        ("run.json", lambda x: x.update(source_fingerprint_sha256="c" * 64)),
        ("run.json", lambda x: x["pytest"].update(tests=True)),
        ("run.json", lambda x: x["pytest"].update(skipped=1)),
        ("run.json", lambda x: x.pop("pytest")),
        ("run.json", lambda x: x["cases"].pop()),
        ("run.json", lambda x: x["cases"].append(copy.deepcopy(x["cases"][0]))),
        ("provenance.json", lambda x: x.update(after_fingerprint_sha256="c" * 64)),
        ("provenance.json", lambda x: x.update(fingerprint_sha256="c" * 64)),
        ("cases/crash.json", lambda x: x.update(worker_returncode=0)),
        ("cases/crash.json", lambda x: x.update(database_state_or_clock_rewritten=True)),
        ("cases/crash.json", lambda x: x.update(replacement_started_at=stamp(2))),
        ("cases/crash.json", lambda x: x.update(killed_at=stamp(4))),
        ("cases/crash.json", lambda x: x.update(killed_at="2026-01-01T00:00:01")),
        ("cases/crash.json", lambda x: x["before_crash"].update(state="accepted")),
        ("cases/crash.json", lambda x: x["before_crash"].update(provider_reference=identity(999))),
        ("cases/crash.json", lambda x: x["before_crash"].update(intent_key="another-intent")),
        ("cases/crash.json", lambda x: x["worker_log"].update(sha256="c" * 64)),
        ("cases/crash.json", lambda x: x["worker_log"].update(file="../outside.log")),
        ("cases/crash.json", lambda x: x["provider_observations"].update(send_requests=2)),
        (
            "cases/crash.json",
            lambda x: x["provider_observations"].update(simulated_delivery_count=2),
        ),
        (
            "cases/crash.json",
            lambda x: x["provider_observations"]["requests"][1].update(intent_key="another-intent"),
        ),
        (
            "cases/crash.json",
            lambda x: x["provider_observations"]["receipts"][0].update(payload_hash="f" * 64),
        ),
        (
            "cases/crash.json",
            lambda x: x["provider_observations"]["receipts"][0].update(accepted_at=stamp(2)),
        ),
        ("cases/crash.json", lambda x: x["operation_trace"].update(transitions_complete=False)),
        (
            "cases/crash.json",
            lambda x: x["operation_trace"].update(history_origin="legacy_unknown"),
        ),
        ("cases/crash.json", lambda x: x["operation_trace"].update(operation_id=identity(999))),
        (
            "cases/crash.json",
            lambda x: x["operation_trace"]["transitions"][2].update(state_version=3),
        ),
        (
            "cases/crash.json",
            lambda x: x["operation_trace"]["transitions"][2].update(from_state="accepted"),
        ),
        (
            "cases/crash.json",
            lambda x: x["operation_trace"]["transitions"][2].update(payload_hash="f" * 64),
        ),
        ("cases/delayed-empty.json", lambda x: x.update(decision_result="applied")),
        ("cases/delayed-empty.json", lambda x: x.update(run_id=identity(999))),
        ("cases/delayed-empty.json", lambda x: x.update(intent_key="a-different-intent")),
        ("cases/negative-control.json", lambda x: x.update(simulated_delivery_count=1)),
        ("cases/negative-control.json", lambda x: x.update(provider_idempotency_enabled=True)),
    ],
)
def test_self_consistent_hashes_cannot_hide_false_semantic_claims(bundle, path, mutation):
    change(bundle, path, mutation)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


@pytest.mark.parametrize(
    "replacement",
    [
        '<failure message="failed"/>',
        '<error message="errored"/>',
        "<skipped/>",
    ],
)
def test_junit_child_results_cannot_contradict_passing_summary(bundle, replacement):
    path = bundle / "pytest-results.xml"
    path.write_text(path.read_text().replace("/>", ">" + replacement + "</testcase>", 1))
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_junit_document_type_is_rejected(bundle):
    path = bundle / "pytest-results.xml"
    path.write_text('<!DOCTYPE testsuites [<!ENTITY test "value">]>' + path.read_text())
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_junit_invalid_numeric_total_has_a_controlled_error(bundle):
    path = bundle / "pytest-results.xml"
    path.write_text(path.read_text().replace('tests="5"', 'tests="not-a-number"'))
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_junit_utf16_document_type_cannot_bypass_the_dtd_guard(bundle):
    path = bundle / "pytest-results.xml"
    body = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE testsuites [<!ENTITY test "value">]>'
    path.write_bytes((body + path.read_text()).encode("utf-16"))
    refresh_manifest(bundle)
    with pytest.raises(EvidenceError):
        verify_bundle(bundle)


def test_manifest_pin_rejects_a_semantically_valid_rewritten_bundle(bundle):
    pin = digest((bundle / "manifest.json").read_bytes())
    change(bundle, "run.json", lambda x: x.update(command=["python", "-m", "pytest", "-q"]))
    # This remains a self-consistent bundle but is no longer the pinned artifact.
    with pytest.raises(EvidenceError):
        verify_bundle(bundle, expected_manifest_sha256=pin)


def test_offline_script_runs_outside_checkout_without_django_configuration(bundle, tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts/verify_effects_evidence.py"
    result = subprocess.run(
        [sys.executable, "-I", str(script), str(bundle)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["scope"] == "integrity_and_consistency_only"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX named-pipe safety check")
def test_named_pipe_is_rejected_without_blocking_the_offline_cli(bundle, tmp_path):
    path = bundle / "logs/killed-worker.log"
    path.unlink()
    os.mkfifo(path)
    script = Path(__file__).resolve().parents[2] / "scripts/verify_effects_evidence.py"
    result = subprocess.run(
        [sys.executable, "-I", str(script), str(bundle)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=3,
    )
    assert result.returncode != 0
