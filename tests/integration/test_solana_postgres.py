"""PostgreSQL is the atomic boundary for the local Solana provider."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections

from src.side_effects.models import (
    SolanaAcknowledgement,
    SolanaLedger,
    SolanaReceipt,
    SolanaTransfer,
)
from src.side_effects.providers.base import Finding, ProviderAdapter

pytest.importorskip("solders.litesvm")

from solders.pubkey import Pubkey  # noqa: E402

from src.side_effects import solana_worker  # noqa: E402
from src.side_effects.providers import solana_postgres as provider  # noqa: E402

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


@pytest.fixture(autouse=True)
def require_postgres():
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locking")


def transfer(amount=1_000_000):
    return json.dumps({"recipient": str(Pubkey.new_unique()), "lamports": amount}).encode()


def test_reopen_adapter_uses_signed_identity_and_checks_ledger_and_request():
    payload = transfer()
    original = provider.PostgresSolanaAdapter.prepare([("one", payload), ("two", payload)])
    with pytest.raises(provider.LedgerError, match="authorize"):
        solana_worker.process_batch(original)
    assert not SolanaReceipt.objects.exists()
    original.authorize()
    with pytest.raises(provider.LedgerError, match="in order"):
        original.apply_once(intent_key="two", payload=payload)
    sent = async_to_sync(original.send)(intent_key="one", payload=payload)
    assert sent.finding == Finding.ACCEPTED
    reopened: ProviderAdapter = provider.PostgresSolanaAdapter(original.ledger_id)
    assert reopened.binding_hash == original.binding_hash
    assert async_to_sync(reopened.send)(intent_key="one", payload=payload) == sent
    with pytest.raises(ValueError, match="different transfer"):
        async_to_sync(reopened.send)(intent_key="one", payload=transfer())

    def lookup(adapter, key="one", reference=sent.provider_reference, digest=None):
        return async_to_sync(adapter.reconcile)(
            intent_key=key, provider_reference=reference, payload_hash=digest
        )

    assert lookup(reopened, digest=hashlib.sha256(payload).hexdigest()) == sent
    assert lookup(reopened, reference=None) == sent
    for result in [
        lookup(reopened, digest="0" * 64),
        lookup(reopened, reference="wrong"),
        lookup(reopened, key="two"),
        lookup(reopened, key="missing"),
        lookup(provider.PostgresSolanaAdapter(uuid4())),
    ]:
        assert result.finding == Finding.UNKNOWN and not result.complete
    solana_worker.process_batch(original)
    assert SolanaReceipt.objects.count() == 2
    last = SolanaReceipt.objects.get(transfer__position=2)
    assert last.recipient_balance_lamports == 2_000_000
    assert last.payer_balance_lamports == 997_990_000
    assert last.transfer.signature != sent.provider_reference


def test_uncommitted_debit_and_receipt_roll_back_together(monkeypatch):
    adapter = solana_worker.prepare_demo()
    adapter.authorize()
    apply = provider._apply

    def interrupt(*args):
        apply(*args)
        raise RuntimeError("crash before commit")

    with monkeypatch.context() as patch:
        patch.setattr(provider, "_apply", interrupt)
        with pytest.raises(RuntimeError, match="before commit"):
            solana_worker.process_batch(adapter)
    assert not SolanaReceipt.objects.exists()
    assert solana_worker.report(adapter)["ending_balance_lamports"] == 1_000_000_000
    solana_worker.process_batch(adapter)
    assert solana_worker.report(adapter)["ending_balance_lamports"] == 989_980_000


def test_concurrent_recovery_and_replay_never_reexecute_committed_transfers(monkeypatch):
    adapter = solana_worker.prepare_demo()
    adapter.authorize()
    assert solana_worker.process_batch(adapter, interrupt_after=1)
    prior = SolanaReceipt.objects.get()
    executed = []
    apply = provider._apply

    def record(ledger, row):
        executed.append(row.position)
        return apply(ledger, row)

    monkeypatch.setattr(provider, "_apply", record)
    gate = Barrier(4, timeout=15)

    def resume():
        try:
            gate.wait()
            solana_worker.process_batch(provider.PostgresSolanaAdapter(adapter.ledger_id))
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(resume) for _ in range(4)]
        for future in futures:
            future.result(timeout=30)
    solana_worker.process_batch(adapter)
    assert executed == [2, 3, 4]
    assert SolanaReceipt.objects.count() == SolanaAcknowledgement.objects.count() == 4
    assert SolanaAcknowledgement.objects.get(receipt=prior).recovered
    assert solana_worker.report(adapter)["ending_balance_lamports"] == 989_980_000


def test_failed_transfer_can_charge_one_fee_and_cannot_be_retried():
    payload = transfer(1_000_000_000)
    adapter = provider.PostgresSolanaAdapter.prepare([("failure", payload)])
    adapter.authorize()
    for _ in range(2):
        with pytest.raises(provider.LedgerError, match="declined"):
            solana_worker.process_batch(adapter)
    current = solana_worker.report(adapter)
    assert current["transactions"][0]["status"] == "not_accepted_proven"
    assert current["debit_count"] == current["accepted_count"] == 0
    assert current["total_fee_lamports"] == 5000
    assert current["ending_balance_lamports"] == 999_995_000
    assert not SolanaReceipt.objects.get().successful


def test_bad_batches_do_not_persist_a_partial_plan_and_history_is_append_only():
    for batch in [
        [],
        [("one", transfer()), ("one", transfer())],
        [("one", transfer()), ("two", b"{}")],
    ]:
        with pytest.raises(ValueError):
            provider.PostgresSolanaAdapter.prepare(batch)
    assert not SolanaLedger.objects.exists()
    adapter = solana_worker.prepare_demo()
    adapter.authorize()
    solana_worker.process_batch(adapter)
    for model in [SolanaTransfer, SolanaReceipt, SolanaAcknowledgement]:
        with pytest.raises(ValueError, match="append-only"):
            model.objects.all().delete()
        with pytest.raises(ValueError, match="append-only"):
            model.objects.first().save()


def test_only_explicit_cli_run_can_inject_a_crash_or_authorize():
    adapter = solana_worker.prepare_demo()
    with pytest.raises(CommandError, match="standalone"):
        call_command(
            "solana_recovery",
            "run",
            "--ledger",
            str(adapter.ledger_id),
            "--crash-after-commit",
            "4",
        )
    with pytest.raises(CommandError, match="authorize"):
        call_command("solana_recovery", "recover", "--ledger", str(adapter.ledger_id))
    with pytest.raises(CommandError, match="--ledger"):
        call_command("solana_recovery", "run")
    assert not SolanaReceipt.objects.exists()
    assert SolanaLedger.objects.get().authorized_at is None


def test_corrupted_evidence_blocks_recovery_before_the_next_dispatch(monkeypatch):
    adapter = solana_worker.prepare_demo()
    adapter.authorize()
    assert solana_worker.process_batch(adapter, interrupt_after=1)
    receipt = SolanaReceipt.objects.get()
    original = provider._lookup

    def unreadable(row):
        row.receipt.metadata = b"unreadable"
        return original(row)

    with monkeypatch.context() as patch:
        patch.setattr(provider, "_lookup", unreadable)
        with pytest.raises(provider.LedgerError, match="Receipt unavailable"):
            solana_worker.process_batch(adapter)
    assert SolanaReceipt.objects.get().pk == receipt.pk
    assert not SolanaAcknowledgement.objects.exists()
    assert solana_worker.report(adapter)["ending_balance_lamports"] == 998_995_000
    solana_worker.process_batch(adapter)
    assert solana_worker.report(adapter)["ending_balance_lamports"] == 989_980_000


@pytest.mark.parametrize("position", [1, 2, 3, 4])
def test_same_recipient_second_interruption(position):
    payload = transfer(1_000_000)
    adapter = provider.PostgresSolanaAdapter.prepare([(f"payment-{j}", payload) for j in range(4)])
    adapter.authorize()
    assert solana_worker.process_batch(adapter, interrupt_after=position)
    interrupted = solana_worker.report(adapter)
    assert interrupted["accepted_count"] == position - 1
    assert interrupted["debit_count"] == position
    assert interrupted["total_fee_lamports"] == 5_000 * position
    second = provider.PostgresSolanaAdapter(adapter.ledger_id)
    assert not solana_worker.process_batch(second, interrupt_after=position)
    completed = solana_worker.report(second)
    assert completed["accepted_count"] == completed["debit_count"] == 4
    assert completed["ending_balance_lamports"] == 995_980_000
    assert sum(row["recovered"] for row in completed["transactions"]) == 1
    assert not solana_worker.process_batch(second)
    assert completed == solana_worker.report(second)


@pytest.mark.parametrize("drained", [True, False])
def test_recover_distinguishes_unfunded_fee_from_declined_transfer(drained, monkeypatch):
    adapter = provider.PostgresSolanaAdapter.prepare(
        [
            ("first", transfer(999_995_000 if drained else 1_000_000)),
            ("next", transfer(1_000_000_000)),
            ("later", transfer()),
        ]
    )
    adapter.authorize()
    assert solana_worker.process_batch(adapter, interrupt_after=1)
    apply = provider._apply
    calls = []

    def count(ledger, row):
        calls.append(row.position)
        return apply(ledger, row)

    monkeypatch.setattr(provider, "_apply", count)
    snapshots = []
    for _ in range(2):
        reopened = provider.PostgresSolanaAdapter(adapter.ledger_id)
        reason = "Transfer 2 blocked: .*0 lamports available" if drained else "declined"
        with pytest.raises(provider.LedgerError, match=reason):
            solana_worker.process_batch(reopened)
        snapshots.append(solana_worker.report(reopened))
    current, repeated = snapshots
    assert current == repeated
    assert current["accepted_count"] == current["debit_count"] == 1
    first, next_row, later = current["transactions"]
    assert first["recovered"] and first["status"] == "accepted"
    assert later["status"] == "prepared"
    assert not SolanaReceipt.objects.filter(transfer__position=3).exists()
    if drained:
        assert calls == []
        assert next_row["status"] == "blocked"
        assert next_row["blocked_reason"] == "insufficient_fee_balance"
        assert next_row["committed_at"] is None and next_row["signature"] == ""
        assert not SolanaReceipt.objects.filter(transfer__position=2).exists()
        assert current["ending_balance_lamports"] == 0
        assert current["total_fee_lamports"] == 5_000
    else:
        assert calls == [2]
        assert next_row["status"] == "not_accepted_proven"
        assert not SolanaReceipt.objects.get(transfer__position=2).successful
        assert current["total_fee_lamports"] == 10_000
