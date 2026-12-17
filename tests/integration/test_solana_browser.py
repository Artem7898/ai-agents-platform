"""The second sandbox exercise uses session-owned, fixed synthetic transfers."""

import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.contrib.auth import SESSION_KEY
from django.db import connection
from django.test import Client

from src.billing.models import Invoice
from src.side_effects.models import SolanaAcknowledgement, SolanaLedger, SolanaReceipt

ROOT = Path(__file__).resolve().parents[2]
OLD_URL = "/sandbox/"
URL = "/sandbox/solana/"
pytestmark = pytest.mark.django_db(transaction=True)


def post(client, action, *, url=URL, **fields):
    return client.post(
        url,
        urlencode({"action": action, **fields}),
        content_type="application/x-www-form-urlencoded",
    )


def snapshot(client, stage):
    page = client.get(URL)
    assert page.status_code == 200
    assert page.context["stage"] == stage
    return page.context["report"]


@pytest.fixture
def lab(settings):
    if connection.vendor != "postgresql":
        pytest.skip("Solana recovery requires PostgreSQL")
    pytest.importorskip("solders.litesvm")
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = settings.SANDBOX_SOLANA = True
    settings.SESSION_COOKIE_NAME = "agentops_sandbox"
    settings.CSRF_COOKIE_NAME = "agentops_sandbox_csrf"
    settings.SESSION_COOKIE_PATH = settings.CSRF_COOKIE_PATH = OLD_URL
    settings.SESSION_COOKIE_SECURE = settings.CSRF_COOKIE_SECURE = False


def test_solana_requires_both_sandbox_and_explicit_opt_in(client, settings):
    assert client.get(URL).status_code == 404
    assert post(client, "start").status_code == 404
    settings.ROOT_URLCONF = "src.sandbox.urls"
    settings.BROWSER_SANDBOX = True
    settings.SANDBOX_SOLANA = False
    assert client.get(URL).status_code == 404
    assert post(client, "start").status_code == 404
    original = client.get(OLD_URL)
    assert original.status_code == 200 and URL not in original.content.decode()
    settings.SANDBOX_SOLANA = True
    settings.BROWSER_SANDBOX = False
    assert client.get(URL).status_code == 404


def test_only_the_originating_session_can_confirm_fixed_transfers(lab, client):
    assert post(Client(enforce_csrf_checks=True), "start").status_code == 403
    assert post(client, "interrupt").status_code == 409
    assert post(client, "start").status_code == 302
    prepared = snapshot(client, "ready")
    assert prepared["debit_count"] == prepared["accepted_count"] == 0
    assert prepared["ending_balance_lamports"] == prepared["starting_balance_lamports"]
    assert [row["lamports"] for row in prepared["transactions"]] == [
        1_000_000,
        2_000_000,
        3_000_000,
        4_000_000,
    ]
    assert SolanaLedger.objects.get().authorized_at is None
    assert post(client, "recover").status_code == 409
    assert post(client, "replay").status_code == 409
    assert post(client, "interrupt", lamports=1).status_code == 400
    assert post(client, "interrupt", recipient="override").status_code == 400
    assert (
        client.post(
            URL, "action=interrupt&action=replay", content_type="application/x-www-form-urlencoded"
        ).status_code
        == 400
    )
    other = Client()
    ledger = str(prepared["ledger_id"])
    assert ledger not in other.get(URL, {"ledger_id": ledger}).content.decode()
    assert post(other, "interrupt", ledger_id=ledger).status_code == 400
    assert post(other, "interrupt").status_code == 409
    assert post(other, "start").status_code == 302
    assert snapshot(other, "ready")["ledger_id"] != prepared["ledger_id"]
    assert snapshot(client, "ready")["debit_count"] == 0
    assert not SolanaReceipt.objects.exists()
    assert post(client, "interrupt").status_code == 302
    interrupted = snapshot(client, "interrupted")
    assert interrupted["accepted_count"] == 3
    assert post(client, "interrupt").status_code == 409
    assert post(client, "replay").status_code == 409
    assert interrupted["transactions"][-1]["status"] == "outcome_unknown"
    assert post(other, "recover").status_code == 409
    assert snapshot(other, "ready")["debit_count"] == 0
    assert snapshot(client, "interrupted")["debit_count"] == 4


def test_recovery_replay_and_reset_preserve_legacy_exercise(lab, client):
    assert post(client, "register", url=OLD_URL).status_code == 302
    tester = client.session[SESSION_KEY]
    assert post(client, "start").status_code == 302
    assert post(client, "interrupt").status_code == 302
    interrupted = snapshot(client, "interrupted")
    signatures = [item["signature"] for item in interrupted["transactions"]]
    receipt_ids = set(SolanaReceipt.objects.values_list("pk", flat=True))
    assert len(receipt_ids) == 4 and SolanaAcknowledgement.objects.count() == 3
    assert len(set(signatures)) == 4 and all(signatures)
    for action, stage in (("recover", "recovered"), ("replay", "replayed"), ("replay", "replayed")):
        assert post(client, action).status_code == 302
        report = snapshot(client, stage)
        assert report["ledger_id"] == interrupted["ledger_id"]
        assert report["debit_count"] == report["accepted_count"] == 4
        assert report["total_lamports"] == 10_000_000
        assert report["total_fee_lamports"] == 20_000
        assert (
            report["ending_balance_lamports"]
            == interrupted["ending_balance_lamports"]
            == 989_980_000
        )
        assert report["transactions"][-1]["recovered"] is True
        assert [item["signature"] for item in report["transactions"]] == signatures
    assert post(client, "reset").status_code == 302
    assert snapshot(client, "new") is None
    assert set(SolanaReceipt.objects.values_list("pk", flat=True)) == receipt_ids
    assert SolanaAcknowledgement.objects.count() == 4
    assert client.session[SESSION_KEY] == tester
    assert client.get(OLD_URL).context["user"].is_authenticated
    assert not Invoice.objects.exists()


@pytest.mark.skipif(os.environ.get("CONSOLE_BROWSER_TESTS") != "1", reason="Requires Chromium")
def test_solana_sandbox_chromium(lab, live_server, tmp_path):
    environment = os.environ.copy()
    if chromium := shutil.which("chromium") or shutil.which("chromium-browser"):
        environment.setdefault("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", chromium)
    subprocess.run(
        ["node", "tests/browser/solana.mjs", live_server.url, str(tmp_path)],
        cwd=ROOT,
        env=environment,
        check=True,
        timeout=60,
    )
