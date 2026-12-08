"""Collector boundaries without recursively running pytest inside this suite."""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.side_effects import evidence


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text("Synthetic collector boundary fixture\n")
    (root / ".gitignore").write_text("ignored-evidence/\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Evidence fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "Synthetic source fixture",
        ],
        cwd=root,
        check=True,
    )
    return root


def fake_artifacts(command, project, environment, work, timeout):
    assert command[1:5] == ["-m", "pytest", "-q", "tests/integration/test_side_effects_crash.py"]
    assert environment["DJANGO_SETTINGS_MODULE"] == "config.settings.test"
    assert environment["BILLING_ENABLED"] == "false"
    assert 30 <= timeout <= 600
    (work / "pytest-results.xml").write_text(
        '<testsuite tests="5" failures="0" errors="0" skipped="0"/>'
    )
    names = [
        ("side-effects-crash-evidence.json", "accepted_then_sigkill_then_reconciliation"),
        ("delayed-provider-evidence.json", "delayed_lookup_then_late_acceptance"),
        ("delayed-provider-evidence.json", "delayed_lookup_then_late_acceptance"),
        ("non-acceptance-retry-evidence.json", "authoritative_non_acceptance_then_reviewed_retry"),
        ("negative-control-evidence.json", "unsafe_direct_replay_counter_control"),
    ]
    for index, (filename, scenario) in enumerate(names):
        directory = work / "cases" / f"test-{index}"
        directory.mkdir(parents=True)
        value = {"scenario": scenario}
        if index == 0:
            raw = b"synthetic worker started\n"
            (directory / "killed-worker.log").write_bytes(raw)
            value["worker_log"] = {
                "file": "killed-worker.log",
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        (directory / filename).write_text(json.dumps(value))
    # Pytest's current aliases must not duplicate evidence cases.
    (work / "cases/test-current").symlink_to(work / "cases/test-0", target_is_directory=True)


def fake_verify(directory, **kwargs):
    report = json.loads((directory / "run.json").read_text())
    provenance = json.loads((directory / "provenance.json").read_text())
    manifest = json.loads((directory / "manifest.json").read_text())
    assert report["pytest"] == {"tests": 5, "failures": 0, "errors": 0, "skipped": 0}
    assert len(report["cases"]) == 5 and report["real_email_delivery"] is False
    assert report["external_attestation"] is False
    assert provenance["fingerprint_sha256"] == provenance["after_fingerprint_sha256"]
    assert report["source_fingerprint_sha256"] == provenance["fingerprint_sha256"]
    assert manifest["evidence_kind"] == evidence.KIND
    assert set(manifest["files"]) == {
        "run.json",
        "provenance.json",
        "pytest-results.xml",
        "logs/killed-worker.log",
        *[f"cases/scenario-{index}.json" for index in range(1, 6)],
    }
    assert not any(path.is_symlink() for path in directory.rglob("*"))
    assert directory.stat().st_mode & 0o777 == 0o700
    return {"verified": True, "scope": "integrity_and_consistency_only"}


@pytest.fixture
def fake_runner(monkeypatch):
    monkeypatch.setattr(evidence, "_execute_tests", fake_artifacts)
    monkeypatch.setattr(evidence, "verify_bundle", fake_verify)


def test_collector_records_stable_source_and_copies_only_public_artifacts(
    project, tmp_path, fake_runner
):
    output = tmp_path / "bundle"
    result = evidence.collect_recovery_proof(project, output)
    assert result["verified"] is True
    provenance = json.loads((output / "provenance.json").read_text())
    assert provenance["source_dirty"] is False
    assert not any(path.name.startswith("pytest-private") for path in output.rglob("*"))


def test_collector_accepts_explicitly_ignored_output_inside_project(project, fake_runner):
    output = project / "ignored-evidence/bundle"
    assert evidence.collect_recovery_proof(project, output)["verified"] is True


def test_collector_never_overwrites_existing_output(project, tmp_path, fake_runner):
    output = tmp_path / "bundle"
    output.mkdir()
    (output / "keep.txt").write_text("existing evidence")
    with pytest.raises(evidence.EvidenceError, match="fresh"):
        evidence.collect_recovery_proof(project, output)
    assert (output / "keep.txt").read_text() == "existing evidence"


def test_collector_rejects_unignored_output_inside_source(project, fake_runner):
    with pytest.raises(evidence.EvidenceError, match="ignored"):
        evidence.collect_recovery_proof(project, project / "published")
    assert not (project / "published").exists()


def test_collector_rejects_symlink_parent(project, tmp_path, fake_runner):
    alias = tmp_path / "alias"
    alias.symlink_to(project, target_is_directory=True)
    with pytest.raises(evidence.EvidenceError, match="symlink"):
        evidence.collect_recovery_proof(project, alias / "bundle")


@pytest.mark.parametrize("timeout", [0, 29, 601, True, float("nan")])
def test_collector_rejects_unbounded_timeout(project, tmp_path, fake_runner, timeout):
    with pytest.raises(evidence.EvidenceError, match="timeout"):
        evidence.collect_recovery_proof(project, tmp_path / "bundle", timeout=timeout)


def test_collector_rejects_and_removes_failed_partial_output(project, tmp_path, monkeypatch):
    output = tmp_path / "bundle"

    def fail(*args):
        raise evidence.EvidenceError("Synthetic proof failed")

    monkeypatch.setattr(evidence, "_execute_tests", fail)
    with pytest.raises(evidence.EvidenceError):
        evidence.collect_recovery_proof(project, output)
    assert not output.exists()


def test_collector_rejects_source_changes_during_proof(project, tmp_path, monkeypatch, fake_runner):
    def change(*args):
        fake_artifacts(*args)
        (project / "README.md").write_text("Changed while proof ran")

    monkeypatch.setattr(evidence, "_execute_tests", change)
    output = tmp_path / "bundle"
    with pytest.raises(evidence.EvidenceError, match="Source changed"):
        evidence.collect_recovery_proof(project, output)
    assert not output.exists()


def test_collector_rejects_changed_worker_log(project, tmp_path, monkeypatch, fake_runner):
    def change(*args):
        fake_artifacts(*args)
        (args[3] / "cases/test-0/killed-worker.log").write_text("Changed log")

    monkeypatch.setattr(evidence, "_execute_tests", change)
    with pytest.raises(evidence.EvidenceError, match="log was changed"):
        evidence.collect_recovery_proof(project, tmp_path / "bundle")


def test_collector_does_not_hide_missing_scenarios(project, tmp_path, monkeypatch, fake_runner):
    def omit(*args):
        fake_artifacts(*args)
        (args[3] / "cases/test-4/negative-control-evidence.json").unlink()

    monkeypatch.setattr(evidence, "_execute_tests", omit)
    with pytest.raises(evidence.EvidenceError, match="five case"):
        evidence.collect_recovery_proof(project, tmp_path / "bundle")


def test_source_identity_rejects_credential_like_untracked_paths(project):
    (project / "src").mkdir()
    (project / "src/private-key.pem").write_text("synthetic-secret-do-not-echo")
    with pytest.raises(evidence.EvidenceError) as failure:
        evidence.source_identity(project)
    assert "synthetic-secret-do-not-echo" not in str(failure.value)


def test_source_identity_records_dirty_bytes_without_exporting_their_contents(project):
    (project / "README.md").write_text("Synthetic source edit")
    (project / "src").mkdir()
    (project / "src/demo.py").write_text("print('Synthetic source')\n")
    result = evidence.source_identity(project)
    assert result["source_dirty"] is True
    assert list(result["untracked_files"]) == ["src/demo.py"]
    assert "Synthetic source" not in json.dumps(result)


def test_timeout_kills_only_the_proof_process_group(tmp_path):
    child_pid = tmp_path / "child.pid"
    code = (
        "import subprocess,sys,time;from pathlib import Path;"
        "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        f"Path({str(child_pid)!r}).write_text(str(child.pid));time.sleep(60)"
    )
    started = time.monotonic()
    with pytest.raises(evidence.EvidenceError, match="time bound"):
        evidence._execute_tests(
            [sys.executable, "-c", code], tmp_path, os.environ.copy(), tmp_path, 1
        )
    assert time.monotonic() - started < 5
    assert child_pid.exists()
    pid = int(child_pid.read_text())
    status = Path(f"/proc/{pid}/stat")
    # A reaped or zombie child cannot continue an external dispatch.
    assert not status.exists() or status.read_text().split()[2] == "Z"


def test_successful_child_cannot_publish_unbounded_output(tmp_path):
    code = f"import sys;sys.stdout.buffer.write(b'x'*{evidence.MAX_FILE_BYTES + 1})"
    with pytest.raises(evidence.EvidenceError, match="output bound"):
        evidence._execute_tests(
            [sys.executable, "-c", code], tmp_path, os.environ.copy(), tmp_path, 5
        )
