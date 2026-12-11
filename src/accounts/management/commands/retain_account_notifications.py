"""Enforce the local notification and one-use token retention window."""

import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from src.accounts.models import AccountToken, LocalNotification


class Command(BaseCommand):
    help = "Preview or purge expired and consumed local account tokens and their notifications"

    def add_arguments(self, parser):
        parser.add_argument("--retention-days", type=int, default=7)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--operator", help="Active staff username required for --apply")

    @transaction.atomic
    def handle(self, *args, **options):
        days, limit = options["retention_days"], options["limit"]
        if type(days) is not int or not 1 <= days <= 365:
            raise CommandError("Retention days must be between 1 and 365")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise CommandError("Batch limit must be between 1 and 1000")
        apply = options["apply"]
        operator_id = None
        if apply:
            operator_id = (
                get_user_model()
                .objects.filter(username=options["operator"], is_staff=True, is_active=True)
                .values_list("pk", flat=True)
                .first()
            )
            if operator_id is None:
                raise CommandError("--apply requires an existing active staff --operator")

        cutoff = timezone.now() - timedelta(days=days)
        candidates = AccountToken.objects.filter(
            Q(expires_at__lte=cutoff) | Q(consumed_at__lte=cutoff)
        ).order_by("expires_at", "pk")
        if apply:
            candidates = candidates.select_for_update()
        token_ids = list(candidates.values_list("pk", flat=True)[:limit])
        notifications = LocalNotification.objects.filter(token_id__in=token_ids)
        eligible_notifications = notifications.count() if not apply else notifications.delete()[0]
        removed_tokens = AccountToken.objects.filter(pk__in=token_ids).delete()[0] if apply else 0
        self.stdout.write(
            json.dumps(
                {
                    "mode": "apply" if apply else "dry_run",
                    "operator_id": operator_id,
                    "cutoff": cutoff.isoformat(),
                    "retention_days": days,
                    "eligible_tokens": len(token_ids),
                    "eligible_notifications": eligible_notifications,
                    "removed_tokens": removed_tokens,
                    "removed_notifications": eligible_notifications if apply else 0,
                },
                allow_nan=False,
            )
        )
