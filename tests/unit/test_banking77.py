"""Offline contract checks with locally generated surrogates. No public corpus in Git."""

import csv
import hashlib
import json
import re
from collections import Counter

import pytest

from scripts import prepare_banking77 as bank
from src.triage.evaluation import CATEGORIES, evaluation_inputs


@pytest.fixture
def source(tmp_path, monkeypatch):
    directory = tmp_path / "source"
    directory.mkdir()
    (directory / "LICENSE").write_bytes(b"test license\n")
    for split, quota in (("test", 20), ("train", 5)):
        with (directory / f"{split}.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("text", "category"))
            for index, intent in enumerate(bank.CATEGORY):
                for item in range(quota):
                    code = chr(97 + index) + chr(97 + item)
                    writer.writerow((f"Question, {split} {code}?", intent))
            writer.writerow(("Unknown intent", "other_unrelated_intent"))
            writer.writerow(("Same text" if split == "test" else "SAME   TEXT!", "change_pin"))
            for text in ("phone 5551234567", "email@example.invalid", "I live somewhere"):
                writer.writerow((f"{split} {text}", "change_pin"))
    for path in directory.iterdir():
        monkeypatch.setitem(
            bank.SOURCE_SHA256, path.name, hashlib.sha256(path.read_bytes()).hexdigest()
        )
    return directory


def test_offline_split_has_stable_ids_separate_labels_and_explicit_limitations(tmp_path, source):
    first, second = tmp_path / "first", tmp_path / "second"
    for output in (first, second):
        bank.prepare(source, output)
    files = {path.name: path.read_bytes() for path in first.iterdir()}
    assert files == {path.name: path.read_bytes() for path in second.iterdir()}
    assert set(files) == {
        "inputs.json",
        "development_inputs.json",
        "labels.json",
        "manifest.json",
        "LICENSE",
    }
    assert files["LICENSE"] == (source / "LICENSE").read_bytes()
    evaluation = evaluation_inputs(json.loads(files["inputs.json"]))
    training = evaluation_inputs(json.loads(files["development_inputs.json"]))
    assert len(evaluation) == 320 and len(training) == 80
    rows = evaluation + training
    assert len({row.thread_id for row in rows}) == len({row.ticket_id for row in rows}) == 400
    assert len({bank.normalized(row.text) for row in rows}) == 400
    for row in rows:
        assert row.language == "en" and row.subject == ""
        assert re.fullmatch(r"[a-f0-9]{32}", row.ticket_id)
        assert re.fullmatch(r"[a-f0-9]{32}", row.thread_id)
    assert all(row.text.startswith("Question, test ") for row in evaluation)
    assert all(row.text.startswith("Question, train ") for row in training)
    labels = json.loads(files["labels.json"])
    assert set(labels) == {row.ticket_id for row in evaluation}
    assert Counter(labels.values()) == dict.fromkeys(CATEGORIES, 80)
    with (source / "test.csv").open() as stream:
        originals = {row["text"]: row["category"] for row in csv.DictReader(stream)}
    assert all(labels[row.ticket_id] == bank.CATEGORY[originals[row.text]] for row in evaluation)
    manifest = json.loads(files["manifest.json"])
    assert manifest["dataset_kind"] == "public_engineering"
    assert manifest["commercial_admission"] is manifest["customer_approved"] is False
    assert manifest["source_sha256"] == bank.SOURCE_SHA256
    assert manifest["license"].startswith("CC BY 4.0")
    assert manifest["decision_support"] == dict.fromkeys(CATEGORIES, 80)
    assert manifest["output_sha256"] == {
        name: hashlib.sha256(data).hexdigest()
        for name, data in files.items()
        if name != "manifest.json"
    }
    with pytest.raises(FileExistsError):
        bank.prepare(source, first)
    assert files == {path.name: path.read_bytes() for path in first.iterdir()}


@pytest.mark.parametrize("name", ["train.csv", "test.csv", "LICENSE"])
def test_changed_source_or_license_aborts_before_output(tmp_path, source, name):
    output = tmp_path / "result"
    path = source / name
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        bank.prepare(source, output)
    assert not output.exists()


def test_duplicate_across_splits_cannot_be_counted_to_fill_quota(tmp_path, source, monkeypatch):
    output = tmp_path / "result"
    path = source / "train.csv"
    changed = path.read_bytes().replace(b"Question, train aa?", b"QUESTION, test aa.")
    path.write_bytes(changed)
    monkeypatch.setitem(bank.SOURCE_SHA256, path.name, bank.digest(changed))
    with pytest.raises(ValueError, match="Too few distinct"):
        bank.prepare(source, output)
    assert not output.exists()
