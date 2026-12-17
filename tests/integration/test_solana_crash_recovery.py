"""Recover committed synthetic Solana transfers across a real process death."""

import json
import os
import signal
import subprocess
import sys
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import UUID

import pytest
from django.db import connection

from config.settings.base import env
from src.side_effects.models import SolanaReceipt

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.postgresql,
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="Requires POSIX SIGKILL"),
]

AMOUNTS = [1_000_000, 2_000_000, 3_000_000, 4_000_000]
STARTING_BALANCE = 1_000_000_000
FEE_LAMPORTS = 5_000


@pytest.fixture
def recovery_cli(settings):
    if connection.vendor != "postgresql":
        pytest.skip("The recovery subprocesses require PostgreSQL")
    pytest.importorskip("solders.litesvm")

    database = str(connection.settings_dict["NAME"])
    configured_url = urlsplit(env.DATABASE_URL)
    if (
        not database.startswith("test_")
        or database == unquote(configured_url.path[1:])
        or "dbname" in parse_qs(configured_url.query)
    ):
        pytest.fail("Solana recovery subprocesses require a separate pytest test database")
    database_url = configured_url._replace(path=f"/{quote(database, safe='')}").geturl()
    child_env = dict(
        os.environ,
        DJANGO_SETTINGS_MODULE="config.settings.test",
        DATABASE_URL=database_url,
        BILLING_ENABLED="false",
        DEMO_TRIAGE_ENABLED="false",
        LOCAL_SAAS_ENABLED="false",
        SIDE_EFFECTS_ENABLED="false",
        LLM_CONNECTIONS_ENABLED="false",
    )

    def invoke(*args, expected_returncode=0):
        result = subprocess.run(
            [sys.executable, "manage.py", "solana_recovery", *args],
            cwd=settings.BASE_DIR,
            env=child_env,
            capture_output=True,
            text=True,
            timeout=35,
        )
        assert result.returncode == expected_returncode, result.stdout + result.stderr
        if expected_returncode == 0:
            return json.loads(result.stdout)

    return invoke


def assert_debits(report, debit_count, accepted_count):
    amount = sum(AMOUNTS[:debit_count])
    fees = FEE_LAMPORTS * debit_count
    assert report["debit_count"] == debit_count
    assert report["accepted_count"] == accepted_count
    assert report["total_lamports"] == amount
    assert report["total_fee_lamports"] == fees
    assert report["starting_balance_lamports"] == STARTING_BALANCE
    assert report["ending_balance_lamports"] == STARTING_BALANCE - amount - fees


def assert_plan(report, prepared):
    for field in ("ledger_id", "payer"):
        assert report[field] == prepared[field]
    assert [
        (entry["index"], entry["recipient"], entry["lamports"]) for entry in report["transactions"]
    ] == [
        (entry["index"], entry["recipient"], entry["lamports"])
        for entry in prepared["transactions"]
    ]


@pytest.mark.parametrize("crash_at", [1, 4], ids=["first-debit", "last-debit"])
def test_solana_cli_recovers_after_debit_commits(recovery_cli, crash_at):
    from solders.pubkey import Pubkey
    from solders.signature import Signature

    prepared = recovery_cli("prepare")
    ledger = str(UUID(prepared["ledger_id"]))
    payer = Pubkey.from_string(prepared["payer"])
    plan = prepared["transactions"]
    assert_debits(prepared, 0, 0)
    assert [entry["index"] for entry in plan] == [1, 2, 3, 4]
    assert [entry["lamports"] for entry in plan] == AMOUNTS
    assert [entry["status"] for entry in plan] == ["prepared"] * 4
    recipients = {Pubkey.from_string(entry["recipient"]) for entry in plan}
    assert len(recipients) == 4 and payer not in recipients

    recovery_cli(
        "run",
        "--ledger",
        ledger,
        "--crash-after-commit",
        str(crash_at),
        expected_returncode=-signal.SIGKILL,
    )

    interrupted = recovery_cli("status", "--ledger", ledger)
    assert_plan(interrupted, prepared)
    assert_debits(interrupted, crash_at, crash_at - 1)
    interrupted_entries = interrupted["transactions"]
    assert [entry["status"] for entry in interrupted_entries] == (
        ["accepted"] * (crash_at - 1) + ["outcome_unknown"] + ["prepared"] * (4 - crash_at)
    )
    assert all(entry["recovered"] is False for entry in interrupted_entries)
    for entry in interrupted_entries[:crash_at]:
        assert str(Signature.from_string(entry["signature"])) == entry["signature"]
        assert entry["fee_lamports"] == FEE_LAMPORTS
    assert all(not entry["signature"] for entry in interrupted_entries[crash_at:])
    receipts = SolanaReceipt.objects.filter(transfer__ledger_id=ledger).order_by(
        "transfer__position"
    )
    assert list(receipts.values_list("acknowledgement__recovered", flat=True)) == (
        [False] * (crash_at - 1) + [None]
    )
    receipt_facts = receipts.values_list("pk", "committed_at", "payer_balance_lamports")
    original_receipts = list(receipt_facts)

    recovered = recovery_cli("recover", "--ledger", ledger)
    assert_plan(recovered, prepared)
    assert_debits(recovered, 4, 4)
    recovered_entries = recovered["transactions"]
    assert [entry["status"] for entry in recovered_entries] == ["accepted"] * 4
    assert [entry["index"] for entry in recovered_entries if entry["recovered"]] == [crash_at]
    assert [entry["signature"] for entry in recovered_entries[:crash_at]] == [
        entry["signature"] for entry in interrupted_entries[:crash_at]
    ]
    assert len({Signature.from_string(entry["signature"]) for entry in recovered_entries}) == 4
    assert all(entry["fee_lamports"] == FEE_LAMPORTS for entry in recovered_entries)
    recovered_receipts = list(receipt_facts.all())
    assert len(recovered_receipts) == 4
    assert recovered_receipts[:crash_at] == original_receipts
    assert list(receipts.values_list("acknowledgement__recovered", flat=True)) == [
        index == crash_at for index in range(1, 5)
    ]

    assert recovery_cli("run", "--ledger", ledger) == recovered
    assert recovery_cli("status", "--ledger", ledger) == recovered
    assert list(receipt_facts.all()) == recovered_receipts
