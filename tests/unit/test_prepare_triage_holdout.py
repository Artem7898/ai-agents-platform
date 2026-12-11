"""Keep audit-exposed threads out of the reproducible synthetic cohort."""

import hashlib
import json
import shutil

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from src.triage.management.commands import prepare_triage_holdout as assembly


def test_holdout_command_is_repeatable_and_leaves_original_data_intact(tmp_path):
    source_files = {path: path.read_bytes() for path in (assembly.DATA / "pilot").glob("*.json")}
    original = json.loads(source_files[assembly.DATA / "pilot/inputs.json"])
    original_labels = json.loads(source_files[assembly.DATA / "pilot/labels.json"])
    exclusions = json.loads((assembly.DATA / "supplement/excluded_threads.json").read_bytes())
    excluded_threads = set(exclusions["thread_ids"])
    assert len(excluded_threads) == 36

    first = tmp_path / "holdout-one"
    second = tmp_path / "holdout-two"
    for output in (first, second):
        call_command("prepare_triage_holdout", "--output-dir", str(output))
    artifact = {
        name: (first / name).read_bytes()
        for name in ("inputs.json", "labels.json", "manifest.json")
    }
    assert all((second / name).read_bytes() == data for name, data in artifact.items())
    assert all(path.read_bytes() == data for path, data in source_files.items())

    inputs, labels, manifest = [json.loads(data) for data in artifact.values()]
    retained = [row for row in original if row["thread_id"] not in excluded_threads]
    assert inputs[:252] == retained
    assert all(labels[row["ticket_id"]] == original_labels[row["ticket_id"]] for row in retained)
    assert {row["thread_id"] for row in inputs}.isdisjoint(excluded_threads)
    assert {row["ticket_id"] for row in inputs} == labels.keys()
    assert all("category" not in row and "outcome" not in row for row in inputs)
    assert len(inputs) == 336 and manifest["supplemental_rows"] == 84
    assert manifest["dataset_kind"] == "synthetic" and manifest["excluded_rows"] == 108
    assert manifest["language_counts"] == {"en": 102, "es": 102, "ru": 132}
    assert set(manifest["decision_support"].values()) == {56}
    assert manifest["output_sha256"] == {
        name: hashlib.sha256(artifact[name]).hexdigest() for name in ("inputs.json", "labels.json")
    }
    with pytest.raises(CommandError, match="already exists|File exists"):
        call_command("prepare_triage_holdout", "--output-dir", str(first))
    assert all((first / name).read_bytes() == data for name, data in artifact.items())


@pytest.mark.parametrize("problem", ["missing exclusion", "copied thread", "copied text"])
def test_invalid_source_data_creates_no_partial_cohort(tmp_path, monkeypatch, problem):
    source = tmp_path / "fixtures"
    shutil.copytree(assembly.DATA, source)
    monkeypatch.setattr(assembly, "DATA", source)
    if problem == "missing exclusion":
        path = source / "supplement/excluded_threads.json"
        exclusions = json.loads(path.read_bytes())
        exclusions["thread_ids"].pop()
        path.write_text(json.dumps(exclusions))
    else:
        original = json.loads((source / "pilot/inputs.json").read_bytes())
        path = source / "supplement/inputs.json"
        supplement = json.loads(path.read_bytes())
        key = "thread_id" if problem == "copied thread" else "text"
        supplement[0][key] = original[0][key]
        path.write_text(json.dumps(supplement))

    output = tmp_path / "holdout"
    with pytest.raises(CommandError, match="36 distinct|overlaps an original|duplicates the text"):
        call_command("prepare_triage_holdout", "--output-dir", str(output))
    assert not output.exists()
