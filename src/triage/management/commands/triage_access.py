"""Privileged local administration of explicit owner-scoped review grants."""

import json
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand, CommandError

from src.triage.access import assign_run, create_team, set_membership


class Command(BaseCommand):
    help = "Manage triage team grants from a trusted application administration host"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["create-team", "grant", "revoke", "assign"])
        parser.add_argument("--owner", required=True)
        parser.add_argument("--name")
        parser.add_argument("--team", type=uuid.UUID)
        parser.add_argument("--user")
        parser.add_argument("--run-id", type=uuid.UUID)

    def handle(self, *args, **options):
        try:
            owner = get_user_model().objects.get(username=options["owner"], is_active=True)
            action = options["action"]
            if action == "create-team":
                obj = create_team(owner, options["name"])
            else:
                if options["team"] is None:
                    raise ValueError("--team is required")
                user = None
                if options["user"]:
                    user = get_user_model().objects.get(username=options["user"])
                if action in {"grant", "revoke"}:
                    if user is None:
                        raise ValueError("--user is required")
                    obj = set_membership(owner, options["team"], user, active=action == "grant")
                else:
                    if options["run_id"] is None:
                        raise ValueError("--run-id is required")
                    obj = assign_run(owner, options["run_id"], options["team"], user)
        except ObjectDoesNotExist:
            raise CommandError("Select existing resources belonging to the active owner") from None
        except ValueError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(json.dumps({"action": action, "id": str(obj.pk)}))
