"""Exercise the offline Solana demo through its Django command contract."""

import json
import os
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError


def demo(**options):
    output = StringIO()
    call_command("solana_demo", stdout=output, **options)
    return json.loads(output.getvalue())


def check_report(report, count):
    from solders.pubkey import Pubkey
    from solders.signature import Signature

    assert set(report) == {
        "network",
        "count",
        "payer",
        "starting_balance_lamports",
        "ending_balance_lamports",
        "total_lamports",
        "total_fee_lamports",
        "replay_verified",
        "verified",
        "transactions",
    }
    assert report["network"] == "litesvm"
    assert report["count"] == count
    assert str(Pubkey.from_string(report["payer"])) == report["payer"]
    assert report["starting_balance_lamports"] == 1_000_000_000
    assert report["replay_verified"] is True
    assert report["verified"] is True

    transactions = report["transactions"]
    assert len(transactions) == count
    for index, transaction in enumerate(transactions, start=1):
        assert set(transaction) == {
            "intent_key",
            "signature",
            "recipient",
            "lamports",
            "fee_lamports",
            "recipient_balance_lamports",
            "status",
            "reconciled",
        }
        assert isinstance(transaction["intent_key"], str) and transaction["intent_key"]
        assert str(Signature.from_string(transaction["signature"])) == transaction["signature"]
        assert str(Pubkey.from_string(transaction["recipient"])) == transaction["recipient"]
        assert transaction["recipient"] != report["payer"]
        assert transaction["lamports"] == index * 1_000_000
        assert transaction["recipient_balance_lamports"] == transaction["lamports"]
        assert isinstance(transaction["fee_lamports"], int) and transaction["fee_lamports"] > 0
        assert transaction["status"] == "accepted"
        assert transaction["reconciled"] is True

    for field in ("intent_key", "signature", "recipient"):
        assert len({transaction[field] for transaction in transactions}) == count
    assert report["total_lamports"] == sum(item["lamports"] for item in transactions)
    assert report["total_fee_lamports"] == sum(item["fee_lamports"] for item in transactions)
    assert report["ending_balance_lamports"] == (
        report["starting_balance_lamports"]
        - report["total_lamports"]
        - report["total_fee_lamports"]
    )
    return {
        "ending_balance_lamports": report["ending_balance_lamports"],
        "transactions": [
            (item["intent_key"], item["lamports"], item["fee_lamports"]) for item in transactions
        ],
    }


@pytest.mark.parametrize("count", [3, 4])
def test_solana_demo_repeats_and_reconciles_transfers(count):
    pytest.importorskip("solders.litesvm")
    report = demo() if count == 4 else demo(count=count)
    repeated = demo(count=count)

    # Each invocation starts a fresh simulator with a disposable signer.
    assert check_report(report, count) == check_report(repeated, count)


@pytest.mark.parametrize("count", [0, 5])
def test_solana_demo_rejects_counts_outside_the_supported_range(count):
    with pytest.raises(CommandError):
        demo(count=count)


def test_missing_solana_dependency_leaves_other_commands_available():
    # A fresh process ensures imports from successful LiteSVM tests cannot hide
    # an eager optional import or leave its modules cached for this check.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys

import django
from django.core.management import call_command
from django.core.management.base import CommandError

sys.modules["solders"] = None
django.setup()
call_command("check")
try:
    call_command("solana_demo")
except CommandError as error:
    assert "--extra solana" in str(error), str(error)
else:
    raise AssertionError("The demo accepted a missing Solana dependency")
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
