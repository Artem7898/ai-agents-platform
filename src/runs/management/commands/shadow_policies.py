"""Operator-only rule comparison. No worker, network calls, or writes."""

import json
import time
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from src.runs.models import WorkflowRun
from src.runs.shadow import ShadowPolicy, ShadowStream


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return record


def _policy(path, label):
    try:
        with open(path, "rb") as stream:
            data = stream.read(65_537)
        if len(data) <= 65_536:
            return ShadowPolicy.model_validate(
                json.loads(data.decode("utf-8"), object_pairs_hook=_unique), strict=True
            )
    except (OSError, ValueError, RecursionError):
        pass
    # JSON/Pydantic exceptions may quote operator-supplied data.
    raise CommandError(f"Invalid {label} policy. Expect a UTF-8 JSON policy up to 64 KiB.")


class Command(BaseCommand):
    help = "Compare shadow rules and limits on ordered run events without taking any action"

    def add_arguments(self, parser):
        parser.add_argument("--run-id", required=True, action="append", metavar="UUID[:SEQUENCE]")
        parser.add_argument(
            "--baseline", help="Baseline JSON policy. Defaults to frozen run limits"
        )
        parser.add_argument("--candidate", required=True, help="Candidate JSON policy")
        parser.add_argument(
            "--limit", type=int, default=500, help="Events per run per page (1–1000)"
        )
        parser.add_argument("--examples", type=int, default=10, help="Differences per run (0–20)")
        parser.add_argument("--follow", action="store_true", help="Emit new pages as JSON Lines")
        parser.add_argument("--poll-seconds", type=int, default=2)

    def handle(self, *args, **options):
        if not 1 <= len(options["run_id"]) <= 16 or not 1 <= options["poll_seconds"] <= 60:
            raise CommandError("Select 1–16 distinct runs and a poll interval of 1–60 seconds")
        baseline = (
            _policy(options["baseline"], "baseline")
            if options["baseline"] is not None
            else ShadowPolicy()
        )
        candidate = _policy(options["candidate"], "candidate")
        try:
            positions = {}
            for raw in options["run_id"]:
                key, sep, position = raw.partition(":")
                run_id = UUID(key)
                if run_id in positions or (sep and not position.isdecimal()):
                    raise ValueError("Invalid run or cursor")
                positions[run_id] = int(position) if sep else 0
            streams = [ShadowStream(key, cursor) for key, cursor in positions.items()]
            first = True
            while True:
                reports = [
                    stream.compare(
                        baseline, candidate, limit=options["limit"], examples=options["examples"]
                    )
                    for stream in streams
                ]
                if first or any(r["processed"] for r in reports):
                    result = {"mode": "shadow", "runs": reports}
                    self.stdout.write(json.dumps(result, sort_keys=True))
                    self.stdout.flush()
                if not options["follow"]:
                    return
                first = False
                if not any(r["has_more"] for r in reports):
                    time.sleep(options["poll_seconds"])
        except (WorkflowRun.DoesNotExist, ValueError):
            raise CommandError(
                "Check the run IDs, page bounds and cursors. Shadow replay requires "
                "a complete, non-erased run history of up to 100,000 events."
            ) from None
        except KeyboardInterrupt:
            return
