"""Native installation rejects a changed lock, source tree or interpreter."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "windows_runtime_manifest", ROOT / "scripts/windows/runtime_manifest.py"
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_manifest_rejects_dependency_and_interpreter_drift():
    actual = MODULE.runtime_manifest()
    MODULE.check_manifest(actual, dict(actual))
    for field in actual:
        changed = {**actual, field: "different"}
        with pytest.raises(ValueError, match="Runtime differs"):
            MODULE.check_manifest(changed, actual)


def test_runtime_source_fingerprint_detects_edits_without_new_commit(tmp_path):
    for directory in ("src", "config", "scripts/windows"):
        (tmp_path / directory).mkdir(parents=True)
    for filename in (
        "manage.py",
        "pyproject.toml",
        "uv.lock",
        "scripts/windows/runtime_manifest.py",
    ):
        (tmp_path / filename).write_text("original\n", encoding="utf-8")
    application = tmp_path / "src/example.py"
    application.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "initial",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    original = MODULE.runtime_manifest(tmp_path)
    application.write_text("changed\n", encoding="utf-8")
    changed = MODULE.runtime_manifest(tmp_path)
    assert original["git_sha"] == changed["git_sha"]
    assert original["source_sha256"] != changed["source_sha256"]
    with pytest.raises(ValueError):
        MODULE.check_manifest(changed, original)


def test_runtime_manifest_cli_rejects_tampered_setup_manifest(tmp_path):
    expected = MODULE.runtime_manifest()
    expected["uv_lock_sha256"] = "0" * 64
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(expected), encoding="utf-8")
    import sys

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/windows/runtime_manifest.py"),
            "--check",
            str(manifest),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "Runtime verification failed" in result.stderr
    assert result.stdout == ""
