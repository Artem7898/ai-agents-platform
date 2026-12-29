"""Collect both pinned Qwen runs from scratch and compare the very same holdout."""

import hashlib
import io
import json
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from src.triage.evaluation import (
    DECISIONS,
    EvaluationMetadata,
    decode_json,
    read_regular_bytes,
    validate_cohort,
)
from src.triage.pilot_policy import check_policy_report, load_policy
from src.triage.prompts import get_pilot_prompt
from src.triage.qualification import PILOT_MODEL, read_pilot_evaluation_report

OLLAMA_VERSION = "0.6.5"
QWEN_DIGEST = "845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e"


def _snapshot(options, folder):
    paths, data, hashes = {}, {}, {}
    for name in ("inputs", "labels", "development_inputs"):
        raw = read_regular_bytes(options[name])
        hashes[name] = hashlib.sha256(raw).hexdigest()
        data[name] = decode_json(raw)
        path = folder / f"{name}.json"
        path.write_bytes(raw)
        paths[name] = str(path)
    rows = validate_cohort(**data, check_text=True)
    if not 300 <= len(rows) <= 500:
        raise ValueError("Expected 300–500 tickets")
    if options["dataset_kind"] == "customer_approved":
        counts = Counter(data["labels"].values())
        if any(counts[label] < 30 for label in DECISIONS):
            raise ValueError("Insufficient outcome support")
        policy = load_policy()
        policy.check_files(hashes)
        policy.check_route(policy.owner_id)
        if policy.model_digest != QWEN_DIGEST or policy.model_version != OLLAMA_VERSION:
            raise ValueError("Unapproved recipe")
    return paths


def _pair(options, paths, output, rollback):
    baseline = None
    for revision, name in (("legacy", "baseline"), ("revised", "qualification")):
        bundle = output / f"{revision}-predictions.json"
        report = output / f"{name}.json"
        rollback.callback(bundle.unlink, missing_ok=True)
        call_command(
            "collect_triage_predictions",
            base_url=options["base_url"],
            model_version=OLLAMA_VERSION,
            model_digest=QWEN_DIGEST,
            prompt_revision=revision,
            dataset_kind=options["dataset_kind"],
            inputs=paths["inputs"],
            timeout=options["timeout"],
            output=str(bundle),
            stdout=io.StringIO(),
        )
        rollback.callback(report.unlink, missing_ok=True)
        call_command(
            "evaluate_triage",
            **paths,
            prompt_file=str(get_pilot_prompt(revision).path),
            collected=str(bundle),
            commercial_pilot=True,
            baseline_report=baseline,
            output=str(report),
            stdout=io.StringIO(),
        )
        if baseline is None:
            baseline = str(report)
    return read_pilot_evaluation_report(output / "qualification.json")


class Command(BaseCommand):
    help = "Run fresh legacy and revised Qwen assessments. Never enables the commercial pilot."

    def add_arguments(self, parser):
        for name in ("base-url", "inputs", "labels", "development-inputs", "output-dir"):
            parser.add_argument("--" + name, required=True)
        parser.add_argument(
            "--dataset-kind",
            choices=["synthetic", "public_engineering", "customer_approved"],
            default="synthetic",
        )
        parser.add_argument("--timeout", type=int, default=90)

    def handle(self, *args, **options):
        customer = options["dataset_kind"] == "customer_approved"
        output = Path(options["output_dir"])
        try:
            if settings.TRIAGE_COMMERCIAL_PILOT_MODEL != PILOT_MODEL:
                raise ValueError("Unexpected candidate")
            with ExitStack() as rollback, TemporaryDirectory(dir=output.parent) as staging:
                paths = _snapshot(options, Path(staging))
                output.mkdir(mode=0o700)
                rollback.callback(output.rmdir)
                report, digest = _pair(options, paths, output, rollback)
                if customer:
                    check_policy_report(
                        report, EvaluationMetadata.model_validate(report["metadata"])
                    )
                comparison = report["baseline_comparison"]
                result = {
                    "dataset_kind": options["dataset_kind"],
                    "ticket_count": report["model"]["overall"]["count"],
                    "baseline_sha256": comparison["baseline_report_sha256"],
                    "qualification_sha256": digest,
                    "metrics": comparison["metrics"],
                    "ready_for_new_admission": report["ready_for_new_admission"],
                }
                rollback.pop_all()
        except (OSError, TypeError, ValueError, KeyError, RecursionError):
            raise CommandError(
                "Qualification blocked. Check the cohort, approval, route, model and fresh output directory."
            ) from None
        self.stdout.write(json.dumps(result, sort_keys=True))
        if customer and not result["ready_for_new_admission"]:
            raise CommandError(
                "Qualification failed. Review the saved metrics before any admission."
            )
