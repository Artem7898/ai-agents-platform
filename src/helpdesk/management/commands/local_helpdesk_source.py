"""Trusted-host provisioning; no public endpoint grants connector authority."""

import json
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from src.helpdesk.models import HelpdeskSource
from src.workflows.models import Workflow


class Command(BaseCommand):
    help = "Provision or revoke an opt-in, owner-scoped local helpdesk source"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["create", "disable-writes", "disable-source"])
        parser.add_argument("--owner", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--workflow", type=uuid.UUID)
        parser.add_argument("--secret-name")
        parser.add_argument("--mode", choices=HelpdeskSource.Mode.values, default="observe")
        parser.add_argument("--enable", action="store_true")
        parser.add_argument("--enable-writes", action="store_true")

    def handle(self, *args, **options):
        try:
            owner = get_user_model().objects.get(username=options["owner"])
            if options["action"] == "create":
                if not owner.is_active or not options["workflow"] or not options["secret_name"]:
                    raise ValueError("Use an active owner, --workflow and --secret-name")
                workflow = Workflow.objects.get(pk=options["workflow"], owner=owner)
                record = HelpdeskSource.objects.create(
                    owner=owner, workflow=workflow, name=options["name"],
                    secret_name=options["secret_name"], mode=options["mode"],
                    enabled=options["enable"], writes_enabled=options["enable_writes"],
                )
            else:
                record = HelpdeskSource.objects.get(owner=owner, name=options["name"])
                record.writes_enabled = False
                if options["action"] == "disable-source":
                    record.enabled = False
                record.save()
        except (ObjectDoesNotExist, ValidationError, IntegrityError, ValueError):
            raise CommandError("Select valid owned resources and an unused source name") from None
        self.stdout.write(json.dumps({
            "source_id": str(record.pk), "mode": record.mode,
            "enabled": record.enabled, "writes_enabled": record.writes_enabled,
            "endpoint": f"/api/integrations/local-helpdesk/{record.pk}/events/",
            "scope": "local_contract_only",
        }))
