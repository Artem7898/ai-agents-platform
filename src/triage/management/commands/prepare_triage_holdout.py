"""Assemble an independent synthetic cohort without collecting predictions."""

import re
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from src.triage.evaluation import (
    DECISIONS,
    evaluation_inputs,
    read_json,
    write_report,
)

DATA = Path(__file__).resolve().parents[2] / "data" / "evaluation"
LANGUAGES = ("en", "es", "ru")


class Command(BaseCommand):
    help = "Prepare a synthetic holdout excluding all observed TR-07 threads"

    def add_arguments(self, parser):
        parser.add_argument("--output-dir", type=Path, required=True, help="New private directory")

    def handle(self, *args, **options):
        output = options["output_dir"]
        try:
            inputs, labels, manifest = assemble_cohort()
            write_cohort(output, inputs, labels, manifest)
        except (OSError, TypeError, ValueError) as exc:
            raise CommandError(f"Holdout preparation failed: {exc}") from None
        self.stdout.write(str((output / "manifest.json").resolve()))


def validated_exclusions(value, source_threads):
    if (
        not isinstance(value, dict)
        or set(value) != {"source", "application_git_sha", "artifact_sha256", "thread_ids"}
        or value["source"] != "TR-07"
        or not isinstance(value["thread_ids"], list)
        or any(not isinstance(item, str) for item in value["thread_ids"])
        or re.fullmatch(r"[0-9a-f]{40}", str(value["application_git_sha"])) is None
        or re.fullmatch(r"[0-9a-f]{64}", str(value["artifact_sha256"])) is None
    ):
        raise ValueError("Invalid TR-07 exclusion metadata")
    excluded = set(value["thread_ids"])
    if len(value["thread_ids"]) != 36 or len(excluded) != 36 or excluded - source_threads:
        raise ValueError("TR-07 exclusions must contain 36 distinct original thread IDs")
    return excluded


def assemble_cohort():
    files = {}

    def load(relative):
        value, digest = read_json(DATA / relative)
        files[relative] = digest
        return value

    def dataset(directory):
        rows = evaluation_inputs(load(f"{directory}/inputs.json"))
        marks = load(f"{directory}/labels.json")
        if (
            not isinstance(marks, dict)
            or marks.keys() != {row.ticket_id for row in rows}
            or any(mark not in DECISIONS for mark in marks.values())
        ):
            raise ValueError(f"Labels do not match the {directory} ticket IDs and decision schema")
        return rows, marks

    original, original_labels = dataset("pilot")
    supplemental, supplemental_labels = dataset("supplement")
    development = evaluation_inputs(load("inputs.json"))
    exclusions = load("supplement/excluded_threads.json")
    original_threads = {row.thread_id for row in original}
    excluded = validated_exclusions(exclusions, original_threads)

    retained = [row for row in original if row.thread_id not in excluded]
    supplemental_threads = {row.thread_id for row in supplemental}
    if len(supplemental_threads) != len(supplemental):
        raise ValueError("Each supplemental row must have a distinct thread")
    if (
        original_threads & supplemental_threads
        or original_labels.keys() & supplemental_labels.keys()
    ):
        raise ValueError("The supplement overlaps an original pilot thread or ticket ID")

    # Reject copied text anywhere in the original or development data as well as
    # copies within the supplement. Thread IDs alone cannot identify copied rows.
    previous_texts = {" ".join(row.text.casefold().split()) for row in original + development}
    supplemental_texts = {" ".join(row.text.casefold().split()) for row in supplemental}
    if supplemental_texts & previous_texts or len(supplemental_texts) != len(supplemental):
        raise ValueError("The supplement duplicates the text of an existing ticket")
    rows = retained + supplemental
    if {row.thread_id for row in rows} & {row.thread_id for row in development} or {
        row.ticket_id for row in rows
    } & {row.ticket_id for row in development}:
        raise ValueError("The assembled cohort overlaps the development sample")

    labels = {row.ticket_id: original_labels[row.ticket_id] for row in retained}
    labels.update(supplemental_labels)
    language_counts = Counter(row.language for row in rows)
    support = Counter(labels.values())
    if not 300 <= len(rows) <= 500 or any(support[decision] < 30 for decision in DECISIONS):
        raise ValueError("The cohort needs 300–500 cases and at least 30 per decision")
    manifest = {
        "version": 1,
        "dataset_kind": "synthetic",
        "source_sha256": files,
        "exclusions": exclusions,
        "original_rows": len(original),
        "excluded_rows": len(original) - len(retained),
        "retained_rows": len(retained),
        "supplemental_rows": len(supplemental),
        "assembled_rows": len(rows),
        "assembled_threads": len({row.thread_id for row in rows}),
        "language_counts": {language: language_counts[language] for language in LANGUAGES},
        "decision_support": {decision: support[decision] for decision in DECISIONS},
    }
    return [row.model_dump() for row in rows], labels, manifest


def write_cohort(output, inputs, labels, manifest):
    output.mkdir(mode=0o700)
    with ExitStack() as rollback:
        rollback.callback(output.rmdir)
        checksums = {}
        for name, value in (("inputs.json", inputs), ("labels.json", labels)):
            path = output / name
            rollback.callback(path.unlink, missing_ok=True)
            write_report(path, value)
            _, checksums[name] = read_json(path)
        path = output / "manifest.json"
        rollback.callback(path.unlink, missing_ok=True)
        write_report(path, {**manifest, "output_sha256": checksums})
        rollback.pop_all()
