"""Offline integrity/consistency checks and a bounded synthetic proof collector.

This module intentionally imports no Django, provider SDK or test framework.
Unsigned hashes identify bytes; they do not authenticate a reporter or establish
real email delivery. An externally trusted manifest digest can pin a bundle.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

MAX_FILES = 64
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_ITEMS = 10_000
PROVIDER = "independent_synthetic_email_http_fixture"
KIND = "synthetic_side_effect_recovery"
_HASH = re.compile(r"^[a-f0-9]{64}$")
_GIT = re.compile(r"^[a-f0-9]{40}$")
_OPAQUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_STATES = {
    "intent_recorded",
    "claimed",
    "dispatching",
    "outcome_unknown",
    "reconciling",
    "accepted",
    "not_accepted_proven",
    "retry_authorized",
    "review_required",
    "held",
}
_REASONS = {
    "intent_recorded",
    "lease_expired",
    "provider_binding_changed",
    "retry_denied",
    "owner_authorization_changed",
    "dispatch_budget_exhausted",
    "revocation_requested",
    "dispatch_authorized",
    "access_policy_held",
    "dispatch_claimed",
    "dispatch_guard_denied",
    "dispatch_observed",
    "provider_evidence_observed",
    "provider_evidence_conflict",
    "reconciliation_budget_exhausted",
    "reconciliation_claimed",
    "reconciliation_observed",
    "retry_prepared",
    "review_queued",
    "review_hold",
}
_SCENARIOS = {
    ("accepted_then_sigkill_then_reconciliation", None),
    ("delayed_lookup_then_late_acceptance", "empty"),
    ("delayed_lookup_then_late_acceptance", "unknown"),
    ("authoritative_non_acceptance_then_reviewed_retry", None),
    ("unsafe_direct_replay_counter_control", None),
}


class EvidenceError(ValueError):
    """Safe diagnostics never interpolate arbitrary evidence or credentials."""


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise EvidenceError(message)


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EvidenceError("Evidence object is missing or invalid")
    return value


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _pairs(items):
    result = {}
    for key, value in items:
        _require(key not in result, "JSON contains a duplicate object key")
        result[key] = value
    return result


def _constant(value):
    raise EvidenceError("JSON contains a non-finite number")


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise EvidenceError("Evidence JSON is invalid") from exc
    _require(isinstance(value, dict), "Evidence JSON must contain an object")
    pending = [value]
    count = 0
    while pending:
        current = pending.pop()
        count += 1
        _require(count <= 100_000, "Evidence JSON is too complex")
        if isinstance(current, dict):
            for key, item in current.items():
                if key in {
                    "real_email_delivery",
                    "external_attestation",
                    "real_provider_guarantees_assessed",
                }:
                    _require(
                        item is False,
                        "Evidence overstates real-provider or external-attestation scope",
                    )
                pending.append(item)
        elif isinstance(current, list):
            pending.extend(current)
    return value


def _relative(value: Any) -> str:
    _require(isinstance(value, str) and 0 < len(value) <= 240, "Evidence path is invalid")
    _require(
        re.fullmatch(r"[A-Za-z0-9_./-]+", value) is not None, "Evidence path has unsafe characters"
    )
    path = PurePosixPath(value)
    _require(
        not path.is_absolute() and str(path) == value,
        "Evidence path must be canonical and relative",
    )
    _require(
        all(part not in {"", ".", ".."} for part in path.parts),
        "Evidence path traverses outside its bundle",
    )
    return value


def _directory(directory: Path) -> Path:
    base = Path(os.path.abspath(directory))
    _require(
        all(not path.is_symlink() for path in (base, *base.parents)),
        "Evidence directory cannot traverse symlinks",
    )
    _require(base.is_dir(), "Evidence directory does not exist")
    return base


def _read(base: Path, relative: str, limit: int = MAX_FILE_BYTES) -> bytes:
    """Walk through directory descriptors so a symlink cannot redirect reads."""
    relative = _relative(relative)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    directory_flags = flags | getattr(os, "O_DIRECTORY", 0)
    descriptors = []
    try:
        current = os.open(base, directory_flags)
        descriptors.append(current)
        parts = PurePosixPath(relative).parts
        for part in parts[:-1]:
            current = os.open(part, directory_flags, dir_fd=current)
            descriptors.append(current)
        handle = os.open(parts[-1], flags, dir_fd=current)
        descriptors.append(handle)
        initial = os.fstat(handle)
        _require(
            stat.S_ISREG(initial.st_mode) and initial.st_size <= limit,
            "Evidence file is not a bounded regular file",
        )
        with os.fdopen(os.dup(handle), "rb") as stream:
            raw = stream.read(limit + 1)
        after = os.fstat(handle)
        _require(
            len(raw) <= limit and initial.st_size == len(raw),
            "Evidence file size changed during verification",
        )
        _require(
            (initial.st_ino, initial.st_mtime_ns, initial.st_size)
            == (after.st_ino, after.st_mtime_ns, after.st_size),
            "Evidence file changed during verification",
        )
        return raw
    except OSError as exc:
        raise EvidenceError("Evidence file is unavailable or unsafe") from exc
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _count(value: Any) -> int:
    _require(type(value) is int and 0 <= value <= MAX_ITEMS, "Evidence count is invalid")
    return value


def _digest(value: Any) -> str:
    _require(isinstance(value, str) and _HASH.fullmatch(value), "Evidence digest is invalid")
    return value


def _timestamp(value: Any) -> datetime:
    try:
        _require(isinstance(value, str) and len(value) <= 64, "Evidence timestamp is invalid")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        _require(
            parsed.tzinfo is not None and parsed.utcoffset() is not None,
            "Evidence timestamp must include its timezone",
        )
        return parsed
    except (TypeError, ValueError) as exc:
        raise EvidenceError("Evidence timestamp is invalid") from exc


def _identity(value: Any) -> str:
    try:
        _require(isinstance(value, str), "Evidence identity is invalid")
        _require(str(uuid.UUID(value)) == value, "Evidence identity is not a canonical UUID")
    except (ValueError, AttributeError) as exc:
        raise EvidenceError("Evidence identity is invalid") from exc
    return value


def _list(value: Any) -> list:
    _require(isinstance(value, list) and len(value) <= MAX_ITEMS, "Evidence collection is invalid")
    return value


def _observations(value: Any) -> tuple[str, str, list]:
    value = _object(value)
    _require(
        isinstance(value, dict) and value.get("provider") == PROVIDER,
        "Independent provider observations are missing",
    )
    _require(value.get("real_email_delivery") is False, "Synthetic delivery scope must be explicit")
    _require(
        value.get("provider_idempotency_enabled") is False,
        "Strict-mode observations must not hide replay behind provider deduplication",
    )
    requests, receipts = _list(value.get("requests")), _list(value.get("receipts"))
    _require(requests, "Independent request observations are empty")
    sends = lookups = 0
    keys, hashes, references = set(), set(), set()
    for request in requests:
        _require(isinstance(request, dict), "Independent request observation is invalid")
        endpoint = request.get("endpoint")
        _require(endpoint in {"/send", "/reconcile"}, "Independent request endpoint is invalid")
        sends += endpoint == "/send"
        lookups += endpoint == "/reconcile"
        key = request.get("intent_key")
        _require(isinstance(key, str) and 1 <= len(key) <= 512, "Observed intent key is invalid")
        keys.add(key)
        hashes.add(_digest(request.get("payload_hash")))
    _require(
        len(keys) == len(hashes) == 1, "Independent observations mix different intents or payloads"
    )
    intent_key, payload_hash = next(iter(keys)), next(iter(hashes))
    for receipt in receipts:
        _require(isinstance(receipt, dict), "Independent receipt is invalid")
        reference = receipt.get("provider_reference")
        _require(
            isinstance(reference, str) and _OPAQUE.fullmatch(reference),
            "Independent receipt reference is invalid",
        )
        _require(reference not in references, "Independent receipts repeat an identity")
        references.add(reference)
        _require(
            receipt.get("intent_key") == intent_key and receipt.get("payload_hash") == payload_hash,
            "Independent receipt does not match its logical request",
        )
    _require(
        _count(value.get("send_requests")) == sends,
        "Provider send count contradicts its request list",
    )
    _require(
        _count(value.get("reconcile_requests")) == lookups,
        "Provider lookup count contradicts its request list",
    )
    _require(
        _count(value.get("simulated_delivery_count")) == len(receipts),
        "Provider delivery count contradicts its receipt list",
    )
    return intent_key, payload_hash, receipts


def _trace(value: Any, intent_key: str, payload_hash: str) -> dict:
    _require(isinstance(value, dict), "Complete operation transition trace is required")
    _identity(value.get("operation_id"))
    run_id = _identity(value.get("run_id"))
    node_id = value.get("node_id")
    _require(
        isinstance(node_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", node_id),
        "Operation node identity is invalid",
    )
    _require(
        value.get("intent_key") == intent_key == f"{run_id}:{node_id}:tool",
        "Operation intent does not match its run and node",
    )
    _require(
        value.get("payload_hash") == payload_hash,
        "Operation payload differs from provider observations",
    )
    binding = _digest(value.get("provider_binding_hash"))
    _require(
        value.get("transitions_complete") is True and value.get("history_origin") == "created",
        "A partial or imported transition history is not a complete proof",
    )
    rows = _list(value.get("transitions"))
    _require(
        rows and _count(value.get("state_version")) == len(rows) - 1,
        "Operation trace omits state versions",
    )
    previous_state = None
    previous_time = None
    claimed = None
    revoked: set[str] = set()
    authorized: set[str] = set()
    for version, row in enumerate(rows):
        _require(
            isinstance(row, dict) and _count(row.get("state_version")) == version,
            "Operation transition versions are not contiguous",
        )
        _require(
            row.get("from_state") == previous_state and row.get("to_state") in _STATES,
            "Operation transition chain is inconsistent",
        )
        _require(
            row.get("payload_hash") == payload_hash and row.get("provider_binding_hash") == binding,
            "Operation transition changed immutable identity",
        )
        reason = row.get("reason_code")
        _require(
            isinstance(reason, str) and reason in _REASONS,
            "Operation transition reason is invalid or imported",
        )
        if reason == "revocation_requested":
            grant = _identity(row.get("decision_id"))
            _require(grant not in revoked, "Duplicate revocation in operation history")
            revoked.add(grant)
        if row["to_state"] == "claimed" and previous_state != "claimed":
            _require(reason == "dispatch_claimed", "Missing claim transition")
            claimed = (_identity(row.get("decision_id")), _identity(row.get("attempt_id")))
            _require(claimed[0] not in revoked | authorized, "Reused approval in operation history")
        if reason == "dispatch_authorized" or (
            previous_state == "claimed" and row["to_state"] == "dispatching"
        ):
            grant = _identity(row.get("decision_id"))
            _require(
                reason == "dispatch_authorized"
                and previous_state == "claimed"
                and row["to_state"] == "dispatching"
                and claimed == (grant, _identity(row.get("attempt_id")))
                and grant not in revoked | authorized,
                "Dispatch does not match an unrevoked claim",
            )
            authorized.add(grant)
        observed = _timestamp(row.get("created_at"))
        _require(
            previous_time is None or previous_time <= observed,
            "Operation transition timestamps move backwards",
        )
        previous_time, previous_state = observed, row["to_state"]
    _require(
        (
            rows[0]["to_state"] == "intent_recorded"
            or (rows[0]["to_state"] == "held" and bool(authorized))
        )
        and rows[0]["reason_code"] == "intent_recorded"
        and previous_state == value.get("state") == "accepted",
        "Operation trace does not end with proven acceptance",
    )
    return value


def _case(value: dict, files: dict[str, bytes]) -> tuple[str, str | None]:
    scenario = value.get("scenario")
    lookup = value.get("lookup_response")
    if not isinstance(scenario, str) or not (lookup is None or isinstance(lookup, str)):
        raise EvidenceError("Recovery scenario identity is invalid")
    identity = (scenario, lookup)
    _require(identity in _SCENARIOS, "Evidence contains an unexpected recovery scenario")
    observations = _object(
        value
        if scenario == "unsafe_direct_replay_counter_control"
        else value.get("provider_observations")
    )
    key, digest, receipts = _observations(observations)
    expected = (
        (2, 0, 2)
        if scenario == "unsafe_direct_replay_counter_control"
        else (2, 1, 1)
        if scenario == "authoritative_non_acceptance_then_reviewed_retry"
        else (1, 3, 1)
        if scenario == "delayed_lookup_then_late_acceptance"
        else (1, 1, 1)
    )
    actual = tuple(
        observations[name]
        for name in ("send_requests", "reconcile_requests", "simulated_delivery_count")
    )
    _require(
        actual == expected,
        "Recovery scenario has contradictory independent request or receipt counts",
    )
    if scenario == "unsafe_direct_replay_counter_control":
        return identity
    trace = _trace(value.get("operation_trace"), key, digest)
    for name in (
        "run_id",
        "node_id",
        "intent_key",
        "payload_hash",
        "provider_binding_hash",
        "provider_reference",
    ):
        if name in value:
            _require(
                value[name] == trace.get(name), "Scenario identity contradicts its operation trace"
            )
    _require(
        value.get("operation_id") == trace["operation_id"] and value.get("state") == "accepted",
        "Scenario operation identity or final state is inconsistent",
    )
    _require(
        trace.get("provider_reference") == receipts[0]["provider_reference"],
        "Operation trace did not preserve the provider receipt",
    )
    if scenario == "delayed_lookup_then_late_acceptance":
        expected_decision = "retry" if identity[1] == "empty" else "reconcile"
        _require(
            value.get("queued_decision") == expected_decision
            and value.get("decision_result") == "superseded",
            "Late acceptance did not supersede its queued authorization",
        )
    elif scenario == "authoritative_non_acceptance_then_reviewed_retry":
        _require(
            value.get("attempt_count") == 2, "Reviewed retry does not identify its two attempts"
        )
    else:
        _require(
            value.get("worker_signal") == "SIGKILL"
            and type(value.get("worker_returncode")) is int
            and value["worker_returncode"] == -9,
            "Crash proof does not record an actual worker SIGKILL",
        )
        _require(
            value.get("database_state_or_clock_rewritten") is False,
            "Crash proof must not rewrite leases or statuses",
        )
        _require(
            value.get("run_id") == trace["run_id"] and value.get("intent_key") == key,
            "Recovery changed the original run or intent",
        )
        before = _object(value.get("before_crash"))
        _require(isinstance(before, dict), "Before-crash operation snapshot is missing")
        for name in (
            "operation_id",
            "run_id",
            "node_id",
            "intent_key",
            "payload_hash",
            "provider_binding_hash",
        ):
            _require(
                before.get(name) == trace.get(name),
                "Before-crash and recovered operation identities differ",
            )
        _require(
            before.get("state") == "dispatching"
            and before.get("provider_reference") is None
            and before.get("attempt_count") == 1,
            "Provider acceptance was already locally checkpointed before the crash",
        )
        before_version = _count(before.get("state_version"))
        _require(
            before_version < trace["state_version"]
            and trace["transitions"][before_version]["to_state"] == "dispatching",
            "Before-crash state version contradicts the transition trace",
        )
        lease = _timestamp(value.get("lease_expires_at"))
        _require(
            _timestamp(before.get("lease_expires_at")) == lease,
            "Crash proof changed its persisted lease",
        )
        killed, restarted = (
            _timestamp(value.get("killed_at")),
            _timestamp(value.get("replacement_started_at")),
        )
        accepted = _timestamp(receipts[0].get("accepted_at"))
        _require(
            accepted <= killed < lease <= restarted,
            "Crash/recovery chronology does not observe acceptance and real lease expiry",
        )
        after_crash = trace["transitions"][before_version + 1 :]
        required = [
            ("outcome_unknown", "lease_expired"),
            ("reconciling", "reconciliation_claimed"),
            ("accepted", "reconciliation_observed"),
        ]
        position = 0
        for state, reason in required:
            match = next(
                (
                    index
                    for index in range(position, len(after_crash))
                    if after_crash[index]["to_state"] == state
                    and after_crash[index]["reason_code"] == reason
                ),
                None,
            )
            if match is None:
                raise EvidenceError("Crash trace omits explicit uncertainty or reconciliation")
            _require(
                _timestamp(after_crash[match]["created_at"]) >= restarted,
                "Recovered transition predates the replacement worker",
            )
            position = match + 1
        log = _object(value.get("worker_log"))
        _require(isinstance(log, dict), "Crash worker log identity is missing")
        log_name = _relative(log.get("file"))
        _require(
            log_name.startswith("logs/") and log_name.endswith(".log") and log_name in files,
            "Crash worker log is missing from the bundle",
        )
        _require(
            _sha(files[log_name]) == _digest(log.get("sha256")),
            "Crash worker log hash does not match",
        )
        attempts = _list(value.get("attempts"))
        _require(
            len(attempts) == 1
            and isinstance(attempts[0], dict)
            and attempts[0].get("attempt_no") == 1
            and attempts[0].get("transport_outcome") == "unknown"
            and attempts[0].get("error_kind") == "lease_expired",
            "Crash attempt does not retain its uncertain outcome",
        )
        evidence = _list(value.get("provider_evidence"))
        _require(
            any(
                row.get("finding") == "accepted"
                and row.get("is_authoritative") is True
                and row.get("provider_reference") == receipts[0]["provider_reference"]
                and row.get("source") == "reconciliation"
                for row in evidence
                if isinstance(row, dict)
            ),
            "Recovery is not supported by authoritative reconciliation evidence",
        )
    return identity


def _verify_bundle(directory: Path, *, expected_manifest_sha256: str | None = None) -> dict:
    """Validate bounded bytes and claims; never certify an external provider."""
    base = _directory(directory)
    raw_manifest = _read(base, "manifest.json")
    manifest_digest = _sha(raw_manifest)
    if expected_manifest_sha256 is not None:
        _require(
            manifest_digest == _digest(expected_manifest_sha256),
            "Manifest does not match the externally pinned digest",
        )
    manifest = _json(raw_manifest)
    _require(
        manifest.get("schema_version") == 1
        and type(manifest.get("schema_version")) is int
        and manifest.get("evidence_kind") == KIND,
        "Unsupported evidence manifest schema",
    )
    declared = _object(manifest.get("files"))
    _require(
        isinstance(declared, dict) and 1 <= len(declared) <= MAX_FILES,
        "Evidence manifest file list is invalid",
    )
    files = {}
    total = len(raw_manifest)
    for relative, digest in declared.items():
        relative = _relative(relative)
        _require(relative != "manifest.json", "Evidence manifest cannot hash itself")
        raw = _read(base, relative)
        total += len(raw)
        _require(total <= MAX_TOTAL_BYTES, "Evidence bundle exceeds its total size bound")
        _require(_sha(raw) == _digest(digest), "Evidence file hash does not match its manifest")
        files[relative] = raw
    actual = set()
    entries = 0
    for parent, directories, names in os.walk(base, followlinks=False):
        for name in [*directories, *names]:
            path = Path(parent) / name
            entries += 1
            _require(
                entries <= MAX_FILES * 4 and not path.is_symlink(),
                "Evidence bundle contains symlinks or too many entries",
            )
        for name in names:
            actual.add((Path(parent) / name).relative_to(base).as_posix())
    _require(
        actual == set(files) | {"manifest.json"},
        "Evidence bundle contains unlisted or missing files",
    )
    _require(
        {"run.json", "provenance.json", "pytest-results.xml"} <= set(files),
        "Required evidence metadata is missing",
    )
    run, provenance = _json(files["run.json"]), _json(files["provenance.json"])
    _require(
        run.get("schema_version") == 1 and type(run.get("schema_version")) is int,
        "Unsupported proof run schema",
    )
    _require(
        run.get("provider") == PROVIDER
        and run.get("real_email_delivery") is False
        and run.get("external_attestation") is False,
        "Proof run scope is not explicitly synthetic",
    )
    git_sha = run.get("application_git_sha")
    _require(
        isinstance(git_sha, str)
        and _GIT.fullmatch(git_sha)
        and provenance.get("git_sha") == git_sha,
        "Application source identity is inconsistent",
    )
    _require(
        isinstance(provenance.get("git_tree_sha"), str)
        and _GIT.fullmatch(provenance["git_tree_sha"]),
        "Git tree identity is invalid",
    )
    diff_hash = _digest(provenance.get("tracked_diff_sha256"))
    untracked = _object(provenance.get("untracked_files"))
    _require(
        isinstance(untracked, dict) and len(untracked) <= MAX_ITEMS,
        "Untracked source identity list is invalid",
    )
    for path, digest in untracked.items():
        _relative(path)
        _digest(digest)
    identity = {
        key: provenance[key]
        for key in ("git_sha", "git_tree_sha", "tracked_diff_sha256", "untracked_files")
    }
    fingerprint = _sha(_canonical(identity))
    _require(
        provenance.get("fingerprint_sha256")
        == provenance.get("after_fingerprint_sha256")
        == run.get("source_fingerprint_sha256")
        == fingerprint,
        "Source changed during proof or has inconsistent provenance",
    )
    _require(
        type(provenance.get("source_dirty")) is bool
        and provenance["source_dirty"] == bool(diff_hash != _sha(b"") or untracked),
        "Source cleanliness claim is inconsistent",
    )
    command = _list(run.get("command"))
    _require(
        command and all(isinstance(item, str) and 0 < len(item) <= 512 for item in command),
        "Proof command identity is missing or invalid",
    )
    result = run.get("pytest")
    _require(
        isinstance(result, dict)
        and _count(result.get("tests")) == 5
        and all(_count(result.get(key)) == 0 for key in ("failures", "errors", "skipped")),
        "Proof tests failed, skipped or did not execute all scenarios",
    )
    try:
        xml = files["pytest-results.xml"].decode("utf-8-sig")
    except UnicodeError as exc:
        raise EvidenceError("Evidence JUnit XML must use UTF-8") from exc
    _require(
        "<!DOCTYPE" not in xml.upper() and "<!ENTITY" not in xml.upper() and "\x00" not in xml,
        "Evidence XML cannot declare entities or a document type",
    )
    try:
        document = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise EvidenceError("Evidence JUnit XML is invalid") from exc
    cases_xml = list(document.iter("testcase"))
    _require(
        len(cases_xml) == 5
        and len({(row.get("classname"), row.get("name")) for row in cases_xml}) == 5,
        "JUnit does not contain five distinct executed scenarios",
    )
    _require(
        not any(list(document.iter(tag)) for tag in ("failure", "error", "skipped")),
        "JUnit records a failed or skipped proof",
    )
    suites = [document] if document.tag == "testsuite" else list(document.findall("testsuite"))
    _require(
        suites and sum(_count(int(row.attrib.get("tests", "-1"))) for row in suites) == 5,
        "JUnit test totals are inconsistent",
    )
    _require(
        all(
            all(row.attrib.get(key) == "0" for key in ("errors", "failures", "skipped"))
            for row in suites
        ),
        "JUnit reports unsuccessful proof scenarios",
    )
    case_files = _list(run.get("cases"))
    _require(len(case_files) == 5, "Proof case list is incomplete")
    seen_files, seen_scenarios = set(), set()
    used_files = {"run.json", "provenance.json", "pytest-results.xml"}
    for record in case_files:
        _require(isinstance(record, dict), "Proof case reference is invalid")
        name = _relative(record.get("file"))
        _require(
            name.startswith("cases/")
            and name.endswith(".json")
            and name in files
            and name not in seen_files,
            "Proof case file is missing or repeated",
        )
        seen_files.add(name)
        used_files.add(name)
        case = _json(files[name])
        seen_scenarios.add(_case(case, files))
        if case.get("scenario") == "accepted_then_sigkill_then_reconciliation":
            used_files.add(case["worker_log"]["file"])
    _require(seen_scenarios == _SCENARIOS, "Proof omits or repeats a required recovery scenario")
    _require(set(files) == used_files, "Evidence contains unrelated listed files")
    return {
        "verified": True,
        "cases": 5,
        "manifest_sha256": manifest_digest,
        "application_git_sha": git_sha,
        "real_email_delivery": False,
        "external_attestation": False,
        "scope": "integrity_and_consistency_only",
        "source_dirty": provenance["source_dirty"],
    }


def verify_bundle(directory: Path, *, expected_manifest_sha256: str | None = None) -> dict:
    """Fail closed with safe diagnostics for malformed untrusted structures."""
    try:
        return _verify_bundle(directory, expected_manifest_sha256=expected_manifest_sha256)
    except EvidenceError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise EvidenceError("Evidence schema is invalid") from exc


def _git(project: Path, *arguments: str) -> bytes:
    process = None
    try:
        process = subprocess.Popen(
            ["git", "--no-pager", *arguments],
            cwd=project,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        output = bytearray()
        deadline = time.monotonic() + 15
        eof = False
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while not (eof and process.poll() is not None):
                remaining = deadline - time.monotonic()
                _require(remaining > 0, "Git provenance read exceeded its time bound")
                for key, _ in selector.select(min(0.5, remaining)):
                    chunk = os.read(key.fd, min(65_536, MAX_TOTAL_BYTES + 1 - len(output)))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        eof = True
                    else:
                        output.extend(chunk)
                        _require(
                            len(output) <= MAX_TOTAL_BYTES, "Git provenance output is too large"
                        )
        _require(process.returncode == 0, "Git source provenance could not be read")
        return bytes(output)
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError("Git source provenance could not be read") from exc
    finally:
        if process is not None:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()


def source_identity(project: Path) -> dict:
    """Hash source identity, without publishing diffs, payloads or environment."""
    project = _directory(project)
    untracked = {}
    for relative in (
        _git(project, "ls-files", "--others", "--exclude-standard", "-z").decode().split("\0")
    ):
        if not relative:
            continue
        _relative(relative)
        path = PurePosixPath(relative)
        _require(
            path.parts[0] in {"src", "tests", "config", "frontend", "deploy", "docs", "scripts"}
            or relative
            in {
                "README.md",
                "README_RU.md",
                "pyproject.toml",
                "uv.lock",
                ".env.example",
                ".gitignore",
                "compose.yaml",
                "Dockerfile",
                "Makefile",
                "mkdocs.yml",
                "manage.py",
            },
            "Ignore private or non-source untracked files before collecting evidence",
        )
        _require(
            not any(
                part.lower() in {".ssh", ".aws", "secrets", "credentials", "keys"}
                for part in path.parts
            )
            and (path.name == ".env.example" or not path.name.startswith(".env"))
            and not re.search(
                r"password|credential|private.?key|access.?token|api.?key", path.name, re.I
            ),
            "Ignore credential-like untracked files before collecting evidence",
        )
        untracked[relative] = _sha(_read(project, relative))
        _require(len(untracked) <= MAX_ITEMS, "Too many untracked source files")
    identity = {
        "git_sha": _git(project, "rev-parse", "HEAD").decode().strip(),
        "git_tree_sha": _git(project, "rev-parse", "HEAD^{tree}").decode().strip(),
        "tracked_diff_sha256": _sha(
            _git(project, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD")
        ),
        "untracked_files": untracked,
    }
    return {
        **identity,
        "fingerprint_sha256": _sha(_canonical(identity)),
        "source_dirty": bool(identity["tracked_diff_sha256"] != _sha(b"") or untracked),
    }


def _execute_tests(
    command: list[str], project: Path, environment: dict, work: Path, timeout: int
) -> None:
    """Bound output and kill only this proof's process group on cancellation."""
    process = None
    started = time.monotonic()
    output_path = work / "pytest-private.log"
    try:
        with output_path.open("wb") as output:
            process = subprocess.Popen(
                command,
                cwd=project,
                env=environment,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            while process.poll() is None:
                if time.monotonic() - started >= timeout:
                    raise EvidenceError("Synthetic proof command exceeded its time bound")
                if output_path.stat().st_size > MAX_FILE_BYTES:
                    raise EvidenceError("Synthetic proof command exceeded its output bound")
                try:
                    process.wait(
                        timeout=min(0.5, max(0.01, timeout - (time.monotonic() - started)))
                    )
                except subprocess.TimeoutExpired:
                    pass
        _require(
            output_path.stat().st_size <= MAX_FILE_BYTES,
            "Synthetic proof command exceeded its output bound",
        )
        _require(
            process.returncode == 0, "Synthetic proof tests failed; no verified bundle was produced"
        )
    except OSError as exc:
        raise EvidenceError("Synthetic proof command could not be executed") from exc
    finally:
        if process is not None and process.poll() is None:
            # The proof starts its own session; unrelated workers are never signalled.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=10)


def collect_recovery_proof(project: Path, output: Path, *, timeout: int = 180) -> dict:
    """Run only the five synthetic provider scenarios and collect fresh evidence."""
    _require(
        type(timeout) is int and 30 <= timeout <= 600,
        "Proof timeout must be between 30 and 600 seconds",
    )
    project = _directory(project)
    destination = Path(os.path.abspath(output))
    _require(
        all(not p.is_symlink() for p in (destination, *destination.parents)),
        "Proof output cannot traverse symlinks",
    )
    _require(not destination.exists(), "Proof output must be a fresh directory")
    _require(
        destination != project and destination not in project.parents,
        "Proof output cannot replace the source tree",
    )
    if destination.is_relative_to(project):
        ignored = subprocess.run(
            ["git", "check-ignore", "--quiet", str(destination / "manifest.json")],
            cwd=project,
            timeout=15,
        )
        _require(ignored.returncode == 0, "Proof output inside the repository must be ignored")
    before = source_identity(project)
    destination.mkdir(parents=True, mode=0o700)
    for child in ("cases", "logs"):
        (destination / child).mkdir(mode=0o700)
    try:
        with tempfile.TemporaryDirectory(prefix="effects-proof-") as temp:
            work = Path(temp)
            junit = work / "pytest-results.xml"
            command = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/integration/test_side_effects_crash.py",
                # The v1 format binds exactly these five cases, including both
                # delayed lookup variants. Revocation has a separate proof run.
                "-k",
                "test_provider_accepted_then_sigkill_reconciles_without_resending or "
                "test_delayed_provider_lookup_never_becomes_permission_to_resend or "
                "test_authoritative_non_acceptance_allows_only_the_reviewed_retry or "
                "test_independent_provider_negative_control_observes_two_simulated_deliveries",
                "--basetemp=" + str(work / "cases"),
                "--junitxml=" + str(junit),
            ]
            environment = dict(
                os.environ, DJANGO_SETTINGS_MODULE="config.settings.test", BILLING_ENABLED="false"
            )
            _execute_tests(command, project, environment, work, timeout)
            _require(
                junit.is_file() and junit.stat().st_size <= MAX_FILE_BYTES,
                "Synthetic proof did not produce bounded JUnit results",
            )
            shutil.copyfile(junit, destination / "pytest-results.xml")
            paths = []
            for directory in sorted((work / "cases").iterdir()):
                if directory.is_symlink() or not directory.is_dir():
                    continue
                for name in (
                    "side-effects-crash-evidence.json",
                    "delayed-provider-evidence.json",
                    "non-acceptance-retry-evidence.json",
                    "negative-control-evidence.json",
                ):
                    path = directory / name
                    if path.is_file():
                        paths.append(path)
            _require(len(paths) == 5, "Synthetic proof did not produce all five case artifacts")
            case_files = []
            for index, path in enumerate(paths, 1):
                data = _json(_read(path.parent, path.name))
                if data.get("scenario") == "accepted_then_sigkill_then_reconciliation":
                    log = _object(data.get("worker_log"))
                    _require(isinstance(log, dict), "Synthetic crash proof omitted its worker log")
                    name = _relative(log.get("file"))
                    _require(
                        name == "killed-worker.log",
                        "Synthetic crash proof worker log path is invalid",
                    )
                    raw = _read(path.parent, name)
                    _require(
                        _sha(raw) == log.get("sha256"), "Synthetic crash proof log was changed"
                    )
                    (destination / "logs/killed-worker.log").write_bytes(raw)
                    data["worker_log"] = {"file": "logs/killed-worker.log", "sha256": _sha(raw)}
                name = f"cases/scenario-{index}.json"
                (destination / name).write_text(json.dumps(data, indent=2) + "\n")
                case_files.append({"file": name})
        after = source_identity(project)
        _require(before == after, "Source changed while the recovery proof was running")
        provenance = {**before, "after_fingerprint_sha256": after["fingerprint_sha256"]}
        (destination / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
        run = {
            "schema_version": 1,
            "provider": PROVIDER,
            "real_email_delivery": False,
            "external_attestation": False,
            "application_git_sha": before["git_sha"],
            "source_fingerprint_sha256": before["fingerprint_sha256"],
            "command": command,
            "pytest": {"tests": 5, "failures": 0, "errors": 0, "skipped": 0},
            "cases": case_files,
        }
        (destination / "run.json").write_text(json.dumps(run, indent=2) + "\n")
        files = {
            p.relative_to(destination).as_posix(): _sha(p.read_bytes())
            for p in sorted(destination.rglob("*"))
            if p.is_file()
        }
        manifest = {"schema_version": 1, "evidence_kind": KIND, "files": files}
        (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        return verify_bundle(destination)
    except Exception:
        # Only this newly created, private output belongs to the collector.
        shutil.rmtree(destination)
        raise
