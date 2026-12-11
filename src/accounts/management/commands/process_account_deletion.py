"""Preview or apply one already-authorized account's local erasure request."""

import json
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.management.base import BaseCommand, CommandError

from src.accounts.deletion import process_account_deletion


class Command(BaseCommand):
    help = "Preview or apply a requested account deletion; local scope only"

    def add_arguments(self, parser):
        parser.add_argument("--request-id", type=UUID, required=True)
        parser.add_argument(
            "--limit", type=int, default=100, help="Maximum run content rows per call"
        )
        parser.add_argument("--apply", action="store_true")
        parser.add_argument(
            "--operator", help="Active staff with process_account_deletion permission"
        )

    def handle(self, *args, **options):
        operator = None
        if options["apply"]:
            operator = get_user_model().objects.filter(username=options["operator"]).first()
        try:
            report = process_account_deletion(
                options["request_id"],
                operator=operator,
                apply=options["apply"],
                limit=options["limit"],
            )
        except ObjectDoesNotExist:
            raise CommandError("Account deletion request was not found") from None
        except PermissionDenied:
            raise CommandError(
                "--apply requires an active staff operator with deletion permission"
            ) from None
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(json.dumps(report, sort_keys=True))
