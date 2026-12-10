"""Trusted shell access to a local simulation, never an email delivery receipt."""

import json

from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from src.accounts.models import LocalNotification
from src.accounts.outbox import inspect_notification, require_local_accounts


class Command(BaseCommand):
    help = "Inspect the encrypted local account outbox; no email is sent. Trusted local shell only."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--list", action="store_true", help="List metadata only")
        group.add_argument("--message", type=str, help="Decrypt one message UUID")

    def handle(self, *args, **options):
        try:
            require_local_accounts()
            if options["list"]:
                rows = LocalNotification.objects.select_related("token").order_by("-created_at")[
                    :100
                ]
                for row in rows:
                    self.stdout.write(
                        json.dumps(
                            {
                                "id": str(row.pk),
                                "purpose": row.token.purpose,
                                "created_at": row.created_at.isoformat(),
                                "expired_or_consumed": bool(
                                    row.token.consumed_at is not None
                                    or row.token.expires_at <= timezone.now()
                                ),
                            }
                        )
                    )
                return
            try:
                row = LocalNotification.objects.get(pk=options["message"])
            except (LocalNotification.DoesNotExist, ValueError, ValidationError):
                raise CommandError("The local notification was not found") from None
            self.stdout.write(json.dumps(inspect_notification(row), ensure_ascii=False))
        except (PermissionDenied, ImproperlyConfigured) as error:
            raise CommandError(str(error)) from None
