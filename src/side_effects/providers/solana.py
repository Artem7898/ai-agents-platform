"""Native SOL transfers confined to one disposable, in-process Solana VM.

Import this optional adapter only for the prototype. Nothing here selects an
RPC endpoint, imports a wallet, or registers a tool with the workflow engine.
"""

import hashlib
import json
from dataclasses import dataclass
from threading import Lock

from solders.account import Account
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import ID as SYSTEM_PROGRAM_ID
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction
from solders.transaction_metadata import FailedTransactionMetadata, TransactionResult

from .base import Finding, ProviderCapabilities, ReconciliationFinding

_STARTING_LAMPORTS = 1_000_000_000
_INTENT_LIMIT = 64


@dataclass(frozen=True, slots=True)
class _Intent:
    payload_hash: str
    signature: Signature


def _transfer_fields(payload: bytes) -> tuple[Pubkey, int]:
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError
        return fields

    if not isinstance(payload, bytes) or not 1 <= len(payload) <= 512:
        raise ValueError("A bounded Solana transfer payload is required")
    try:
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_fields)
        if not isinstance(data, dict) or data.keys() != {"recipient", "lamports"}:
            raise ValueError
        recipient, amount = data["recipient"], data["lamports"]
        if not isinstance(recipient, str) or not 32 <= len(recipient) <= 44:
            raise ValueError
        if type(amount) is not int or not 1 <= amount <= _STARTING_LAMPORTS:
            raise ValueError
        return Pubkey.from_string(recipient), amount
    except ValueError:
        raise ValueError("Expected a Solana public key and positive integer lamports") from None


def _validate_transfer(payer: Pubkey, intent_key: str, payload: bytes) -> tuple[Pubkey, int]:
    if not isinstance(intent_key, str) or not 1 <= len(intent_key) <= 512 or not intent_key.strip():
        raise ValueError("A bounded intent key is required")
    recipient, amount = _transfer_fields(payload)
    if recipient in (payer, SYSTEM_PROGRAM_ID):
        raise ValueError("Select a different recipient for the test transfer")
    return recipient, amount


def _sign_transfer(vm: LiteSVM, signer: Keypair, recipient: Pubkey, amount: int) -> Transaction:
    # Identical transfers under distinct keys must have different signatures.
    vm.expire_blockhash()
    payer = signer.pubkey()
    instruction = transfer(TransferParams(from_pubkey=payer, to_pubkey=recipient, lamports=amount))
    tx = Transaction.new_signed_with_payer([instruction], payer, [signer], vm.latest_blockhash())
    tx.verify()
    return tx


def _unknown(reason: str) -> ReconciliationFinding:
    return ReconciliationFinding(Finding.UNKNOWN, event_type="unknown", error_kind=reason)


def _observation(intent: _Intent, result: TransactionResult | None) -> ReconciliationFinding:
    if result is None:
        return _unknown("solana_history_missing")
    failed = isinstance(result, FailedTransactionMetadata)
    metadata = result.meta() if failed else result
    if metadata.signature() != intent.signature:
        return _unknown("solana_signature_mismatch")
    # The fact under review is the transfer. Even a failed transaction may
    # incur a fee in the VM. The adapter never retries a failed transaction.
    signature = str(intent.signature)
    return ReconciliationFinding(
        Finding.NOT_ACCEPTED_PROVEN if failed else Finding.ACCEPTED,
        provider_reference=signature,
        authoritative=True,
        completeness_scope="intent",
        external_event_id=f"litesvm:{signature}",
        event_type="not_accepted" if failed else "accepted",
        evidence_hash=hashlib.sha256(bytes(result)).hexdigest(),
        error_kind="solana_transfer_failed" if failed else "",
    )


class SolanaAdapter:
    """ProviderAdapter for a single local ledger, with no cross-process retry guarantee."""

    capabilities = ProviderCapabilities()

    def __init__(self) -> None:
        # LiteSVM can evict old entries before the configured history capacity.
        # Keep headroom so all 64 intents remain independently verifiable.
        self._vm = LiteSVM().with_transaction_history(4 * _INTENT_LIMIT)
        self._signer = Keypair()
        self.payer = str(self._signer.pubkey())
        self._vm.set_account(
            self._signer.pubkey(), Account(_STARTING_LAMPORTS, b"", SYSTEM_PROGRAM_ID)
        )
        self.binding_hash = hashlib.sha256(f"litesvm:sol:v1:{self.payer}".encode()).hexdigest()
        self._intents: dict[str, _Intent] = {}
        self._lock = Lock()

    def balance(self, address: str) -> int:
        with self._lock:
            return self._vm.get_balance(Pubkey.from_string(address)) or 0

    def fee_lamports(self, intent_key: str) -> int | None:
        with self._lock:
            intent = self._intents.get(intent_key)
            if intent is None:
                return None
            result = self._vm.get_transaction(intent.signature)
            if result is None:
                return None
            metadata = result.meta() if isinstance(result, FailedTransactionMetadata) else result
            return metadata.fee() if metadata.signature() == intent.signature else None

    async def send(self, *, intent_key: str, payload: bytes) -> ReconciliationFinding:
        """Sign once per intent. A replay is a lookup, including after an interruption."""
        recipient, amount = _validate_transfer(self._signer.pubkey(), intent_key, payload)
        digest = hashlib.sha256(payload).hexdigest()
        with self._lock:
            previous = self._intents.get(intent_key)
            if previous is not None:
                if previous.payload_hash != digest:
                    raise ValueError("Intent key is bound to different transfer data")
                return self._lookup(previous)
            if len(self._intents) >= _INTENT_LIMIT:
                raise ValueError("Solana demo history is full")
            tx = _sign_transfer(self._vm, self._signer, recipient, amount)
            intent = _Intent(digest, tx.signatures[0])
            self._intents[intent_key] = intent
            try:
                result = self._vm.send_transaction(tx)
            except Exception:
                # An exception cannot rule out execution. Keep the signed identity
                # reserved even if the VM has no record when we look it up later.
                return _unknown("solana_dispatch_interrupted")
            return _observation(intent, result)

    def _lookup(self, intent: _Intent) -> ReconciliationFinding:
        try:
            result = self._vm.get_transaction(intent.signature)
        except Exception:
            return _unknown("solana_lookup_unavailable")
        return _observation(intent, result)

    async def reconcile(
        self,
        *,
        intent_key: str,
        provider_reference: str | None,
        payload_hash: str | None = None,
    ) -> ReconciliationFinding:
        """Only inspect a transaction bound to this intent and VM."""
        with self._lock:
            intent = self._intents.get(intent_key)
            if intent is None:
                return _unknown("solana_intent_missing")
            if (provider_reference is not None and provider_reference != str(intent.signature)) or (
                payload_hash is not None and payload_hash != intent.payload_hash
            ):
                return _unknown("solana_intent_mismatch")
            return self._lookup(intent)
