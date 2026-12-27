"""PostgreSQL-backed, synthetic Solana ledger. There is no RPC or remote wallet.

LiteSVM evaluates one signed transaction against the last committed balances.
The VM is disposable. Only the atomic database commit creates a durable effect.
A worker checkpoint is intentionally outside that transaction.
"""

import hashlib
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection, transaction
from django.utils import timezone
from solders.account import Account
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.message import Message
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import ID as SYSTEM_PROGRAM_ID
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction
from solders.transaction_metadata import FailedTransactionMetadata, TransactionMetadata

from ..models import SolanaLedger, SolanaReceipt, SolanaTransfer
from .base import Finding, ProviderCapabilities, ReconciliationFinding
from .solana import (
    _INTENT_LIMIT,
    _STARTING_LAMPORTS,
    _Intent,
    _observation,
    _sign_transfer,
    _unknown,
    _validate_transfer,
)


class LedgerError(Exception):
    """An unapproved or inconsistent ledger must never cause a new debit."""


def _intent(row: SolanaTransfer) -> _Intent:
    return _Intent(hashlib.sha256(row.payload).hexdigest(), Signature.from_string(row.signature))


def _lookup(row: SolanaTransfer) -> ReconciliationFinding:
    receipt = getattr(row, "receipt", None)
    if receipt is None:
        return _unknown("solana_history_missing")
    raw = bytes(receipt.metadata)
    if hashlib.sha256(raw).hexdigest() != receipt.evidence_hash:
        return _unknown("solana_invalid_evidence")
    kind = TransactionMetadata if receipt.successful else FailedTransactionMetadata
    try:
        result = kind.from_bytes(raw)
        metadata = result.meta() if isinstance(result, FailedTransactionMetadata) else result
        if metadata.fee() != receipt.fee_lamports:
            return _unknown("solana_invalid_evidence")
        return _observation(_intent(row), result)
    except ValueError:
        return _unknown("solana_invalid_evidence")


def fee_blocked(ledger: SolanaLedger, row: SolanaTransfer) -> bool:
    # All v1 batches use LiteSVM's default single-signature transfer fee.
    # Only the next position can be assessed from the committed balance.
    return row.position == ledger.committed_count + 1 and ledger.balance_lamports < 5_000


def _apply(ledger: SolanaLedger, row: SolanaTransfer) -> ReconciliationFinding:
    """Called only with the payer locked and the next uncommitted position selected."""
    payer = Pubkey.from_string(ledger.payer)
    recipient, amount = _validate_transfer(payer, row.intent_key, bytes(row.payload))
    previous = (
        SolanaReceipt.objects.filter(transfer__ledger=ledger, recipient=str(recipient))
        .order_by("-transfer__position")
        .first()
    )
    prior = previous.recipient_balance_lamports if previous else 0
    vm = LiteSVM()
    vm.set_account(payer, Account(ledger.balance_lamports, b"", SYSTEM_PROGRAM_ID))
    if prior:
        vm.set_account(recipient, Account(prior, b"", SYSTEM_PROGRAM_ID))
    # Recreate the deterministic LiteSVM blockhash used at preparation. Keep
    # signature and blockhash verification enabled, including after restart.
    for _ in range(row.position):
        vm.expire_blockhash()
    tx = Transaction.from_bytes(bytes(row.signed_transaction))
    instruction = transfer(TransferParams(from_pubkey=payer, to_pubkey=recipient, lamports=amount))
    if tx.message != Message.new_with_blockhash(
        [instruction], payer, vm.latest_blockhash()
    ) or tx.signatures != [_intent(row).signature]:
        raise LedgerError("Signed transfer differs from the approved intent")
    tx.verify()
    result = vm.send_transaction(tx)
    observation = _observation(_intent(row), result)
    if not observation.complete:
        raise LedgerError("Unable to verify the simulator result")
    successful = observation.finding == Finding.ACCEPTED
    metadata = result.meta() if isinstance(result, FailedTransactionMetadata) else result
    fee = metadata.fee()
    balance = vm.get_balance(payer) or 0
    received = vm.get_balance(recipient) or 0
    value = amount if successful else 0
    if ledger.balance_lamports - balance != value + fee or received != prior + value:
        raise LedgerError("Simulator balances differ from the signed transfer and fee")
    SolanaReceipt.objects.create(
        transfer=row,
        successful=successful,
        metadata=bytes(result),
        evidence_hash=observation.evidence_hash,
        recipient=str(recipient),
        recipient_balance_lamports=received,
        payer_balance_lamports=balance,
        fee_lamports=fee,
    )
    ledger.balance_lamports = balance
    ledger.committed_count = row.position
    ledger.save(update_fields=["balance_lamports", "committed_count"])
    return observation


class PostgresSolanaAdapter:
    """One persistent synthetic batch. Reopen it by UUID, never by re-signing."""

    capabilities = ProviderCapabilities()

    def __init__(self, ledger_id: UUID):
        if connection.vendor != "postgresql":
            raise LedgerError("The recovery demo requires PostgreSQL")
        self.ledger_id = ledger_id
        self.binding_hash = hashlib.sha256(f"litesvm:postgres:v1:{ledger_id}".encode()).hexdigest()

    @classmethod
    @transaction.atomic(durable=True)
    def prepare(cls, transfers: list[tuple[str, bytes]]) -> "PostgresSolanaAdapter":
        if not 1 <= len(transfers) <= _INTENT_LIMIT:
            raise ValueError("A bounded transfer batch is required")
        if len({key for key, _ in transfers}) != len(transfers):
            raise ValueError("Each transfer requires a distinct intent key")
        signer, vm = Keypair(), LiteSVM()
        ledger = SolanaLedger(
            payer=str(signer.pubkey()),
            starting_lamports=_STARTING_LAMPORTS,
            balance_lamports=_STARTING_LAMPORTS,
        )
        adapter = cls(ledger.pk)
        ledger.save(force_insert=True)
        for position, (key, payload) in enumerate(transfers, 1):
            recipient, amount = _validate_transfer(signer.pubkey(), key, payload)
            tx = _sign_transfer(vm, signer, recipient, amount)
            SolanaTransfer.objects.create(
                ledger=ledger,
                position=position,
                intent_key=key,
                payload=payload,
                signed_transaction=bytes(tx),
                signature=str(tx.signatures[0]),
            )
        return adapter

    @transaction.atomic(durable=True)
    def authorize(self) -> None:
        ledger = SolanaLedger.objects.select_for_update().get(pk=self.ledger_id)
        if ledger.authorized_at is None:
            ledger.authorized_at = timezone.now()
            ledger.save(update_fields=["authorized_at"])

    @transaction.atomic(durable=True)
    def apply_once(self, *, intent_key: str, payload: bytes) -> tuple[ReconciliationFinding, bool]:
        """Return the observation and whether this call actually committed a transfer."""
        ledger = SolanaLedger.objects.select_for_update().get(pk=self.ledger_id)
        if ledger.authorized_at is None:
            raise LedgerError("Review and authorize the batch first")
        row = SolanaTransfer.objects.select_related("receipt").get(
            ledger=ledger, intent_key=intent_key
        )
        if bytes(row.payload) != payload:
            raise ValueError("Intent key is bound to different transfer data")
        if row.position <= ledger.committed_count:
            return _lookup(row), False
        if row.position != ledger.committed_count + 1 or hasattr(row, "receipt"):
            raise LedgerError("The ledger must be reconciled in order")
        if fee_blocked(ledger, row):
            raise LedgerError(
                f"Transfer {row.position} blocked: insufficient balance for the simulator "
                f"fee ({ledger.balance_lamports} lamports available). No transaction submitted"
            )
        return _apply(ledger, row), True

    @sync_to_async
    def send(self, *, intent_key: str, payload: bytes) -> ReconciliationFinding:
        return self.apply_once(intent_key=intent_key, payload=payload)[0]

    @sync_to_async
    def reconcile(
        self, *, intent_key: str, provider_reference: str | None, payload_hash: str | None = None
    ) -> ReconciliationFinding:
        row = (
            SolanaTransfer.objects.select_related("receipt")
            .filter(ledger_id=self.ledger_id, intent_key=intent_key)
            .first()
        )
        if row is None:
            return _unknown("solana_intent_missing")
        if (provider_reference is not None and provider_reference != row.signature) or (
            payload_hash is not None and payload_hash != _intent(row).payload_hash
        ):
            return _unknown("solana_intent_mismatch")
        return _lookup(row)
