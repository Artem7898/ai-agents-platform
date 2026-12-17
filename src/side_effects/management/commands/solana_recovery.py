"""Prepare, run, inspect and recover a local PostgreSQL-backed LiteSVM batch."""

import json
import os
import signal
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Run or resume an isolated four-transfer Solana ledger on PostgreSQL"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("prepare", "run", "status", "recover"))
        parser.add_argument("--ledger", type=UUID, help="Ledger UUID printed by prepare")
        parser.add_argument(
            "--crash-after-commit",
            type=int,
            choices=range(1, 5),
            help="Run only. Kill this CLI worker after a new debit, before acknowledgement",
        )

    def handle(self, *args, **options):
        action, ledger = options["action"], options["ledger"]
        crash = options["crash_after_commit"]
        if (action == "prepare") != (ledger is None):
            raise CommandError("Omit --ledger for prepare and provide it for every other action")
        if crash is not None and (
            action != "run"
            or not getattr(self, "_called_from_command_line", False)
            or not hasattr(signal, "SIGKILL")
        ):
            raise CommandError("Crash injection requires a standalone POSIX run command")

        try:
            from src.side_effects.providers.solana_postgres import (
                LedgerError,
                PostgresSolanaAdapter,
            )
            from src.side_effects.solana_worker import prepare_demo, process_batch, report
        except ModuleNotFoundError as exc:
            if (exc.name or "").split(".")[0] == "solders":
                raise CommandError("Install the optional adapter with --extra solana") from None
            raise

        try:
            adapter = prepare_demo() if ledger is None else PostgresSolanaAdapter(ledger)
            if action == "run":
                adapter.authorize()
            if action in {"run", "recover"}:
                if process_batch(adapter, interrupt_after=crash):
                    # Only the dedicated CLI process may be killed. Browser
                    # exercises stop at the same boundary without killing HTTP.
                    os.kill(os.getpid(), signal.SIGKILL)
            self.stdout.write(json.dumps(report(adapter), sort_keys=True))
        except ObjectDoesNotExist:
            raise CommandError("Solana demo ledger or receipt not found") from None
        except LedgerError as exc:
            raise CommandError(str(exc)) from exc
