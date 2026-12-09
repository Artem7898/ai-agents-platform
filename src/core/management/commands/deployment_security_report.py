"""Print a bounded deployment report without credentials or application content."""

import json

from django.core.management.base import BaseCommand, CommandError

from src.core.deployment import deployment_report


class Command(BaseCommand):
    help = "Inspect installed versions, safe configuration flags and PostgreSQL runtime privileges"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--process-label",
            choices=("web", "worker", "release", "unspecified"),
            default="unspecified",
        )
        parser.add_argument("--fail-on-unsafe-role", action="store_true")

    def handle(self, *args, **options):
        try:
            report = deployment_report(process_label=options["process_label"])
        except Exception as error:
            # A driver error can include a connection string; do not copy it.
            raise CommandError("Deployment inspection failed: " + type(error).__name__) from None
        self.stdout.write(json.dumps(report, sort_keys=True))
        if options["fail_on_unsafe_role"] and not report["database_role"]["safe_runtime_role"]:
            raise CommandError("The current database role is unsuitable for a long-lived runtime")
