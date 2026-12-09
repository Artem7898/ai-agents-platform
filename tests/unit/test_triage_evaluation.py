"""Quality calculations are reproducible and do not invent missing evidence."""

import copy
import hashlib
import json
import os

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from pydantic import ValidationError

from src.triage.evaluation import read_json, score_evaluation
from src.triage.schemas import CATEGORIES


def evaluation():
    rows, labels, predictions = [], {}, []
    for index, category in enumerate(CATEGORIES):
        ticket_id = f"EVAL-{index}"
        rows.append(
            {
                "ticket_id": ticket_id,
                "thread_id": f"THREAD-{index}",
                "language": "es",
                "subject": "Solicitud ficticia",
                "text": "Información sintética.",
            }
        )
        labels[ticket_id] = category
        predictions.append(
            {
                "ticket_id": ticket_id,
                "output": {
                    "outcome": "classify",
                    "category": category,
                    "reason": "Etiqueta de prueba.",
                },
                "attempts": 1,
                "prompt_tokens": 20,
                "completion_tokens": 5,
                "cost_usd": "0.001",
            }
        )
    metadata = {
        "dataset_kind": "synthetic",
        "model": "fixture:1",
        "model_digest": "sha256:" + "a" * 64,
        "prompt_sha256": "b" * 64,
        "schema_version": 2,
        "temperature": 0.0,
        "max_output_tokens": 128,
    }
    return rows, labels, predictions, metadata


def test_perfect_synthetic_predictions_do_not_establish_a_customer_pilot():
    report = score_evaluation(*evaluation())
    assert report["model"]["overall"]["macro_f1"] == 1.0
    assert report["model"]["overall"]["critical_recall"] == 1.0
    assert report["illustrative_targets"]["macro_f1_met"] is True
    assert (
        report["illustrative_targets"]["critical_recall_met"] is False
    )  # one critical example is inadequate
    assert report["pilot_acceptance_established"] is False
    assert report["operator_timing"] is None
    assert report["model_identity_attested"] is False
    assert report["held_out_thread_check"] == "not_supplied"
    assert report["usage"]["cost_usd"] == "0.004"
    assert "Información sintética" not in json.dumps(report, ensure_ascii=False)
    assert "Etiqueta de prueba" not in json.dumps(report, ensure_ascii=False)


def test_handoff_and_rejection_count_as_unresolved_labels_in_recall():
    rows, labels, predictions, metadata = evaluation()
    predictions[0]["output"] = {"outcome": "handoff", "category": None, "reason": "Dudoso."}
    predictions[1]["output"] = {"outcome": "reject", "category": None, "reason": "No válido."}
    report = score_evaluation(rows, labels, predictions, metadata)
    overall = report["model"]["overall"]
    assert overall["macro_f1"] == 0.5
    assert overall["accuracy"] == 0.5
    assert overall["critical_recall"] == 0
    assert overall["handoff_rate"] == overall["rejection_rate"] == 0.25
    assert overall["confusion_matrix"]["Facturación"]["handoff"] == 1


def test_unknown_usage_and_cost_do_not_become_zero_and_retries_are_included():
    rows, labels, predictions, metadata = evaluation()
    predictions[0].update(attempts=3, prompt_tokens=None, cost_usd=None)
    report = score_evaluation(rows, labels, predictions, metadata)
    assert report["usage"]["attempts"] == 6
    assert report["usage"]["retries"] == 2
    assert report["usage"]["prompt_tokens"] is None
    assert report["usage"]["completion_tokens"] == 20
    assert report["usage"]["cost_usd"] is None
    assert report["usage"]["unknown_token_rows"] == 1
    assert report["usage"]["unknown_cost_rows"] == 1


def test_metrics_are_separate_for_each_language_and_missing_support_is_explicit():
    rows, labels, predictions, metadata = evaluation()
    rows[1]["language"] = "en"
    rows[2]["language"] = "ru"
    report = score_evaluation(rows, labels, predictions, metadata)
    assert set(report["model"]["by_language"]) == {"es", "en", "ru"}
    assert report["model"]["by_language"]["en"]["critical_recall"] is None
    assert report["model"]["by_language"]["ru"]["count"] == 1


def test_timing_is_measured_only_when_complete_observations_are_supplied():
    values = evaluation()
    timings = [
        {"ticket_id": item["ticket_id"], "manual_seconds": 20.0, "assisted_seconds": 15.0}
        for item in values[0]
    ]
    report = score_evaluation(*values, timings=timings)
    assert report["operator_timing"]["median_reduction_fraction"] == 0.25
    assert report["illustrative_targets"]["operator_median_reduction_met"] is True
    with pytest.raises(ValueError, match="timing observations"):
        score_evaluation(*values, timings=timings[:-1])


@pytest.mark.parametrize("overlap", ["ticket", "thread"])
def test_heldout_threads_cannot_overlap_supplied_development_set(overlap):
    values = evaluation()
    development = copy.deepcopy(values[0][:1])
    if overlap == "thread":
        development[0]["ticket_id"] = "NEW-DEVELOPMENT-ID"
    with pytest.raises(ValueError, match="disjoint"):
        score_evaluation(*values, development_inputs=development)
    development[0]["ticket_id"] = "NEW-DEVELOPMENT-ID"
    development[0]["thread_id"] = "NEW-DEVELOPMENT-THREAD"
    assert (
        score_evaluation(*values, development_inputs=development)["held_out_thread_check"]
        == "checked"
    )


@pytest.mark.parametrize(
    "kind",
    [
        "missing_label",
        "extra_label",
        "missing_prediction",
        "duplicate_input",
        "duplicate_prediction",
    ],
)
def test_ids_are_complete_and_unique(kind):
    rows, labels, predictions, metadata = evaluation()
    if kind == "missing_label":
        labels.pop(rows[0]["ticket_id"])
    elif kind == "extra_label":
        labels["OTHER"] = "Otros"
    elif kind == "missing_prediction":
        predictions.pop()
    elif kind == "duplicate_input":
        rows.append(copy.deepcopy(rows[0]))
    else:
        predictions.append(copy.deepcopy(predictions[0]))
    with pytest.raises(ValueError):
        score_evaluation(rows, labels, predictions, metadata)


@pytest.mark.parametrize("digest", ["latest", "qwen2.5:3b", "a" * 63, "sha256:" + "a" * 65, ""])
def test_a_model_tag_cannot_stand_in_for_its_digest(digest):
    rows, labels, predictions, metadata = evaluation()
    metadata["model_digest"] = digest
    with pytest.raises(ValidationError):
        score_evaluation(rows, labels, predictions, metadata)


@pytest.mark.parametrize(
    "cost", ["NaN", "Infinity", "-1", "1e3", 1.0, "0.0000000000001", "1000000000"]
)
def test_costs_are_bounded_nonnegative_decimal_strings(cost):
    rows, labels, predictions, metadata = evaluation()
    predictions[0]["cost_usd"] = cost
    with pytest.raises(ValidationError):
        score_evaluation(rows, labels, predictions, metadata)


@pytest.mark.parametrize(
    "content", ['{"duplicate":1,"duplicate":2}', '{"nonfinite":NaN}', '{"nonfinite":Infinity}']
)
def test_json_rejects_duplicate_keys_and_nonfinite_values(tmp_path, content):
    path = tmp_path / "input.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        read_json(path)


def command_inputs(tmp_path):
    rows, labels, predictions, metadata = evaluation()
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Synthetic evaluation prompt\n")
    metadata["prompt_sha256"] = hashlib.sha256(prompt.read_bytes()).hexdigest()
    arguments = []
    for name, value in (
        ("inputs", rows),
        ("labels", labels),
        ("predictions", predictions),
        ("metadata", metadata),
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value))
        arguments.extend(["--" + name, str(path)])
    output = tmp_path / "report.json"
    arguments.extend(["--prompt-file", str(prompt), "--output", str(output)])
    return arguments, output


def test_command_writes_an_exclusive_report_with_pinned_inputs_and_schema(tmp_path):
    arguments, output = command_inputs(tmp_path)
    call_command("evaluate_triage", *arguments)
    report = json.loads(output.read_text())
    assert set(report["files_sha256"]) == {"inputs", "labels", "predictions", "metadata", "prompt"}
    assert report["schema"]["version"] == 2 and len(report["schema"]["fingerprint"]) == 64
    assert report["application"]["git_sha"] is None or len(report["application"]["git_sha"]) == 40
    if os.name != "nt":
        assert output.stat().st_mode & 0o777 == 0o600
    original = output.read_bytes()
    with pytest.raises(CommandError):
        call_command("evaluate_triage", *arguments)
    assert output.read_bytes() == original


def test_command_rejects_changed_prompt_before_writing_report(tmp_path):
    arguments, output = command_inputs(tmp_path)
    (tmp_path / "prompt.txt").write_text("Changed prompt")
    with pytest.raises(CommandError):
        call_command("evaluate_triage", *arguments)
    assert not output.exists()


@pytest.mark.parametrize(
    "source,kind,digest,valid",
    [
        ("model", "synthetic", None, False),
        ("contract_fixture", "synthetic", None, True),
        ("contract_fixture", "customer_approved", None, False),
        ("contract_fixture", "synthetic", "a" * 64, False),
    ],
)
def test_contract_fixtures_have_no_fabricated_model_digest(source, kind, digest, valid):
    rows, labels, predictions, metadata = evaluation()
    metadata.update(prediction_source=source, dataset_kind=kind, model_digest=digest)
    if valid:
        report = score_evaluation(rows, labels, predictions, metadata)
        assert report["metadata"]["model_digest"] is None
    else:
        with pytest.raises(ValidationError):
            score_evaluation(rows, labels, predictions, metadata)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Named pipes are a POSIX boundary")
def test_nonregular_input_is_rejected_without_waiting_for_a_writer(tmp_path):
    path = tmp_path / "input.fifo"
    os.mkfifo(path)
    with pytest.raises(ValueError, match="regular file"):
        read_json(path)
