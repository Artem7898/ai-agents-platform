"""Recover a stale connection operation after the operator stops its writers."""

import json
import uuid

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from src.runtimes.connection_recovery import recover_connection_operation


class Command(BaseCommand):
    help = "Inspect/recover an interrupted provider key update; always keep the runtime disabled."

    def add_arguments(self, parser):
        parser.add_argument("--connection-id", type=uuid.UUID, required=True)
        parser.add_argument("--operator", required=True)
        parser.add_argument("--operation-id", type=uuid.UUID)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--confirm-process-stopped", action="store_true")
        parser.add_argument("--delete-key", action="store_true")

    def handle(self, *args, **options):
        operator = (
            get_user_model()
            .objects.filter(
                username=options["operator"],
                is_active=True,
                is_staff=True,
            )
            .first()
        )
        if operator is None:
            raise CommandError("Select an existing active staff operator")
        try:
            result = recover_connection_operation(
                options["connection_id"],
                operator,
                apply=options["apply"],
                confirm_process_stopped=options["confirm_process_stopped"],
                operation_id=options["operation_id"],
                delete_key=options["delete_key"],
            )
        except ValueError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(json.dumps(result))
