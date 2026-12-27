"""Process a previously signed, explicitly authorized local Solana batch."""

import json

from django.db import transaction
from solders.pubkey import Pubkey

from .models import SolanaAcknowledgement, SolanaLedger, SolanaReceipt, SolanaTransfer
from .providers.base import Finding
from .providers.solana import _transfer_fields
from .providers.solana_postgres import LedgerError, PostgresSolanaAdapter, _lookup, fee_blocked


def prepare_demo() -> PostgresSolanaAdapter:
    return PostgresSolanaAdapter.prepare(
        [
            (
                f"solana-demo-{index}",
                json.dumps(
                    {"recipient": str(Pubkey.new_unique()), "lamports": index * 1_000_000}
                ).encode(),
            )
            for index in range(1, 5)
        ]
    )


def process_batch(adapter: PostgresSolanaAdapter, *, interrupt_after: int | None = None) -> bool:
    """Stop before acknowledgement only for a new commit at the chosen position.

    A new worker can always start at the beginning. The adapter checks the
    persisted receipt under the payer lock before allowing any VM execution.
    """
    rows = SolanaTransfer.objects.filter(ledger_id=adapter.ledger_id).order_by("position")
    for row in rows:
        finding, committed = adapter.apply_once(
            intent_key=row.intent_key, payload=bytes(row.payload)
        )
        if committed and row.position == interrupt_after:
            return True
        if not finding.complete or finding.provider_reference != row.signature:
            raise LedgerError("Receipt unavailable or inconsistent. No retry was issued")
        # A concurrent recovery may already have acknowledged this receipt.
        # The one-to-one constraint also fences this checkpoint across workers.
        receipt = SolanaReceipt.objects.get(transfer=row, evidence_hash=finding.evidence_hash)
        SolanaAcknowledgement.objects.get_or_create(
            receipt=receipt, defaults={"recovered": not committed}
        )
        if finding.finding != Finding.ACCEPTED:
            raise LedgerError("The simulator declined a transfer. Its receipt was retained")
    return False


@transaction.atomic
def report(adapter: PostgresSolanaAdapter) -> dict:
    """Read a consistent snapshot and cross-check receipts against payer and recipient totals."""
    ledger = SolanaLedger.objects.select_for_update().get(pk=adapter.ledger_id)
    rows = (
        SolanaTransfer.objects.filter(ledger=ledger)
        .select_related("receipt__acknowledgement")
        .order_by("position")
    )
    transactions = []
    balances: dict[str, int] = {}
    total = fees = accepted = debits = 0
    for row in rows:
        recipient, amount = _transfer_fields(bytes(row.payload))
        address = str(recipient)
        receipt = getattr(row, "receipt", None)
        ack = getattr(receipt, "acknowledgement", None)
        status = "prepared"
        if (row.position <= ledger.committed_count) != (receipt is not None):
            raise LedgerError("Missing or unexpected receipt")
        if receipt is not None:
            finding = _lookup(row)
            if not finding.complete or finding.provider_reference != row.signature:
                raise LedgerError("Receipt did not match the signed transfer")
            fees += receipt.fee_lamports
            if receipt.successful:
                total += amount
                debits += 1
                balances[address] = balances.get(address, 0) + amount
            if (
                receipt.recipient != address
                or receipt.recipient_balance_lamports != balances.get(address, 0)
                or receipt.payer_balance_lamports != ledger.starting_lamports - total - fees
            ):
                raise LedgerError("Receipt balances do not reconcile")
            status = finding.finding.value if ack is not None else "outcome_unknown"
            accepted += int(status == "accepted")
        # Reconstruct the same stop on every restart from the durable ledger.
        # A preflight stop has no receipt and proves no provider refusal.
        elif fee_blocked(ledger, row):
            status = "blocked"
        transactions.append(
            {
                "index": row.position,
                "intent_key": row.intent_key,
                "recipient": address,
                "lamports": amount,
                "signature": row.signature if receipt else "",
                "fee_lamports": receipt.fee_lamports if receipt else 0,
                "status": status,
                "recovered": bool(ack and ack.recovered),
                "committed_at": receipt.committed_at.isoformat() if receipt else None,
                "acknowledged_at": ack.acknowledged_at.isoformat() if ack else None,
            }
        )
        if status == "blocked":
            transactions[-1]["blocked_reason"] = "insufficient_fee_balance"
    if ledger.balance_lamports != ledger.starting_lamports - total - fees:
        raise LedgerError("Payer balance does not reconcile")
    return {
        "ledger_id": str(ledger.pk),
        "network": "litesvm",
        "payer": ledger.payer,
        "authorized": ledger.authorized_at is not None,
        "starting_balance_lamports": ledger.starting_lamports,
        "ending_balance_lamports": ledger.balance_lamports,
        "total_lamports": total,
        "total_fee_lamports": fees,
        "debit_count": debits,
        "accepted_count": accepted,
        "transactions": transactions,
    }
