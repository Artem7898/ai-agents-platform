"""Read-only, owner-scoped alert for commercial worker and handoff backlogs."""

import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Min, Q
from django.utils import timezone

from src.runs.models import OutboxMessage
from src.triage.models import TriageHandoff
from src.triage.pilot_policy import load_policy
from src.triage.qualification import (
    PILOT_MODEL,
    PilotQualificationError,
    load_pinned_qualification,
    persisted_pilot_commands,
)


def _snapshot():
    if (
        connection.vendor != "postgresql"
        or not connection.get_autocommit()
        or not settings.TRIAGE_COMMERCIAL_PILOT_ENABLED
        or settings.DEMO_TRIAGE_ENABLED
    ):
        raise PilotQualificationError()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        policy = load_policy()
        if (
            load_pinned_qualification().model != PILOT_MODEL
            or not get_user_model().objects.filter(pk=policy.owner_id, is_active=True).exists()
        ):
            raise PilotQualificationError()
        policy.check_route(policy.owner_id)

        # Pin rotation must not make unfinished work disappear. Scope from the
        # original creation command, including retries without their own pin.
        runs = (
            persisted_pilot_commands()
            .filter(
                run__billing_owner_id=policy.owner_id,
                run__workflow__owner_id=policy.owner_id,
            )
            .values("run_id")
        )
        now = timezone.now()
        due = Q(status="pending", available_at__lte=now)
        # A processing row without an expiry cannot be renewed by the worker.
        expired = Q(status="processing") & (
            Q(lease_expires_at__lte=now) | Q(lease_expires_at__isnull=True)
        )
        commands = (
            OutboxMessage.objects.filter(run_id__in=runs)
            .filter(due | expired)
            .aggregate(
                due_commands=Count("pk", filter=due),
                oldest=Min("available_at", filter=due),
                expired_leases=Count("pk", filter=expired),
            )
        )
        pending = TriageHandoff.objects.filter(run_id__in=runs, accepted_at__isnull=True).aggregate(
            pending_handoffs=Count("pk"), oldest=Min("created_at")
        )
        return {
            "due_commands": commands["due_commands"],
            "oldest_queue_seconds": (now - (commands["oldest"] or now)).total_seconds(),
            "expired_leases": commands["expired_leases"],
            "pending_handoffs": pending["pending_handoffs"],
            "oldest_handoff_seconds": (now - (pending["oldest"] or now)).total_seconds(),
        }


class Command(BaseCommand):
    help = "Report overdue worker commands, lost leases and unacknowledged pilot handoffs."

    def add_arguments(self, parser):
        parser.add_argument("--max-queue-seconds", required=True, type=int)
        parser.add_argument("--max-handoff-seconds", required=True, type=int)

    def handle(self, *args, **options):
        for name in ("max_queue_seconds", "max_handoff_seconds"):
            if type(options[name]) is not int or options[name] <= 0:
                raise CommandError("Both queue and handoff limits must be positive whole seconds")
        try:
            report = _snapshot()
        except (DatabaseError, ValueError, TypeError, OSError, LookupError):
            self.stdout.write(json.dumps({"status": "alert", "alerts": ["snapshot_unavailable"]}))
            raise CommandError("Pilot queue snapshot unavailable") from None
        alerts = []
        if report["oldest_queue_seconds"] > options["max_queue_seconds"]:
            alerts.append("queue_age")
        if report["expired_leases"]:
            alerts.append("expired_leases")
        if report["oldest_handoff_seconds"] > options["max_handoff_seconds"]:
            alerts.append("handoff_age")
        report.update(status="alert" if alerts else "ok", alerts=alerts)
        self.stdout.write(json.dumps(report, sort_keys=True))
        if alerts:
            raise CommandError("Pilot queue needs attention")
