"""Score supplied V2 predictions without sending data to an LLM or helpdesk."""

import hashlib
import json
import subprocess
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError

from src.triage.evaluation import (
    CATEGORIES,
    read_json,
    read_regular_bytes,
    score_evaluation,
    write_report,
)


class Command(BaseCommand):
    help = "Score held-out triage predictions, a keyword baseline, language errors and supplied costs/timings"

    def add_arguments(self, parser):
        for name in ("inputs", "labels", "prompt-file", "output"):
            parser.add_argument("--" + name, required=True)
        parser.add_argument("--predictions")
        parser.add_argument("--metadata")
        parser.add_argument("--collected", help="Bundle from collect_triage_predictions")
        parser.add_argument("--development-inputs")
        parser.add_argument("--operator-timings")
        parser.add_argument(
            "--baseline-report",
            help="Compare against a prior evaluation of the same input, labels and development data",
        )
        parser.add_argument("--critical-category", choices=CATEGORIES, default="Facturación")
        parser.add_argument(
            "--commercial-pilot",
            action="store_true",
            help="Compute the commercial model qualification checks using the local policy",
        )

    def handle(self, *args, **options):
        files = {}
        values = {}
        try:
            collected = options.get("collected")
            supplied = [options.get(name) for name in ("predictions", "metadata")]
            if (collected and any(supplied)) or (not collected and not all(supplied)):
                raise ValueError("Provide the collected bundle or predictions and metadata")
            for name in (
                "inputs",
                "labels",
                "predictions",
                "metadata",
                "development_inputs",
                "operator_timings",
            ):
                if options.get(name):
                    values[name], files[name] = read_json(options[name])
            if collected:
                bundle, files["collected"] = read_json(collected)
                if not isinstance(bundle, dict) or set(bundle) != {"metadata", "predictions"}:
                    raise ValueError("The collected bundle is invalid")
                for name, value in bundle.items():
                    values[name] = value
                    encoded = json.dumps(
                        value,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                    files[name] = hashlib.sha256(encoded).hexdigest()
            prompt = Path(options["prompt_file"])
            prompt_bytes = read_regular_bytes(prompt, limit=64_000)
            if not prompt_bytes.decode("utf-8").strip():
                raise ValueError("The evaluation prompt must not be empty")
            prompt_digest = hashlib.sha256(prompt_bytes).hexdigest()
            if (
                not isinstance(values["metadata"], dict)
                or values["metadata"].get("prompt_sha256") != prompt_digest
            ):
                raise ValueError("The prompt digest does not match the declared model evaluation")
            declared_input = values["metadata"].get("inputs_sha256")
            if (collected or declared_input is not None) and declared_input != files["inputs"]:
                raise ValueError("The prediction metadata does not match the input bytes")
            files["prompt"] = prompt_digest
            report = score_evaluation(
                values["inputs"],
                values["labels"],
                values["predictions"],
                values["metadata"],
                development_inputs=values.get("development_inputs"),
                timings=values.get("operator_timings"),
                critical_category=options["critical_category"],
            )
            report["files_sha256"] = files
            try:
                revision = subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=settings.BASE_DIR,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                ).stdout.strip()
                dirty = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=settings.BASE_DIR,
                    capture_output=True,
                    check=True,
                    timeout=10,
                ).stdout
                report["application"] = {"git_sha": revision, "source_dirty": bool(dirty)}
            except (OSError, subprocess.SubprocessError):
                report["application"] = {"git_sha": None, "source_dirty": None}
            from src.workflows.output_schemas import OutputSchemaRegistry

            contract = OutputSchemaRegistry.get({"id": "ticket_classification", "version": 2})
            report["schema"] = {
                "id": contract.id,
                "version": contract.version,
                "fingerprint": contract.fingerprint,
            }
            if options["commercial_pilot"]:
                from src.triage.qualification import assess_pilot_report

                report["commercial_pilot"] = assess_pilot_report(report)
            if options["baseline_report"]:
                from src.triage.qualification import (
                    compare_pilot_reports,
                    read_pilot_evaluation_report,
                )

                try:
                    baseline, digest = read_pilot_evaluation_report(options["baseline_report"])
                    report["baseline_comparison"] = compare_pilot_reports(report, baseline, digest)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    raise CommandError(
                        "Baseline comparison rejected: check scored report format, dataset hashes, "
                        "critical category, schema fingerprint and recorded metrics"
                    ) from None
            if options["commercial_pilot"]:
                report["ready_for_new_admission"] = (
                    report["commercial_pilot"]["eligible_for_supervised_admission"]
                    and report.get("baseline_comparison", {}).get("passed") is True
                )
            write_report(options["output"], report)
        except (OSError, ValueError, TypeError, ValidationError):
            raise CommandError(
                "Evaluation rejected: check bounded input contracts, IDs, held-out threads, prompt digest and a fresh output path"
            ) from None
        self.stdout.write(str(Path(options["output"]).resolve()))
