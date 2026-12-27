"""Native Solana transfers and reconciliation on a disposable LiteSVM ledger."""

import hashlib
import json

import pytest

from src.side_effects.providers.base import Finding, ProviderAdapter

pytest.importorskip("solders.litesvm")

from solders.pubkey import Pubkey  # noqa: E402
from solders.signature import Signature  # noqa: E402
from solders.system_program import ID as SYSTEM_PROGRAM_ID  # noqa: E402

from src.side_effects.providers.solana import SolanaAdapter  # noqa: E402


def transfer(recipient, lamports=1_000_000):
    return json.dumps({"recipient": str(recipient), "lamports": lamports}).encode()


async def test_distinct_intents_sign_distinct_transactions_even_for_identical_transfers(
    monkeypatch,
):
    adapter = SolanaAdapter()
    provider: ProviderAdapter = adapter
    recipient = Pubkey.new_unique()
    payload = transfer(recipient)
    starting = adapter.balance(adapter.payer)
    submitted = []
    dispatch = adapter._vm.send_transaction

    def record(tx):
        submitted.append(tx)
        return dispatch(tx)

    monkeypatch.setattr(adapter._vm, "send_transaction", record)
    for index in range(4):
        key = f"payment-{index}"
        result = await provider.send(intent_key=key, payload=payload)
        assert result.finding == Finding.ACCEPTED and result.complete
        assert result == await provider.send(intent_key=key, payload=payload)
        assert result == await provider.reconcile(
            intent_key=key,
            provider_reference=result.provider_reference,
            payload_hash=hashlib.sha256(payload).hexdigest(),
        )
        assert len(submitted) == index + 1
        tx = submitted[-1]
        payer = Pubkey.from_string(adapter.payer)
        assert tx.signatures == [Signature.from_string(result.provider_reference)]
        assert tx.signatures[0].verify(payer, tx.message_data())
        assert tx.message.account_keys == [payer, recipient, SYSTEM_PROGRAM_ID]
        assert adapter.fee_lamports(key) == 5000

    assert len({str(tx.signatures[0]) for tx in submitted}) == 4
    assert adapter.balance(str(recipient)) == 4_000_000
    assert adapter.balance(adapter.payer) == starting - 4_000_000 - 20_000


async def test_reconciliation_requires_matching_ledger_intent_reference_and_payload():
    adapter = SolanaAdapter()
    other = SolanaAdapter()
    assert adapter.binding_hash != other.binding_hash
    assert not adapter.capabilities.supports_idempotent_dispatch
    recipient = Pubkey.new_unique()
    payload = transfer(recipient)
    sent = await adapter.send(intent_key="one", payload=payload)
    reference = sent.provider_reference
    with pytest.raises(ValueError, match="bound"):
        await adapter.send(intent_key="one", payload=transfer(recipient, 2_000_000))

    for ledger, key, ref, digest in [
        (other, "one", reference, None),
        (adapter, "two", reference, None),
        (adapter, "one", "unrelated", None),
        (adapter, "one", reference, "0" * 64),
    ]:
        result = await ledger.reconcile(intent_key=key, provider_reference=ref, payload_hash=digest)
        assert result.finding == Finding.UNKNOWN and not result.complete
    assert other.fee_lamports("one") is None
    assert adapter.balance(str(recipient)) == 1_000_000


@pytest.mark.parametrize("executed", [False, True])
async def test_interrupted_send_only_checks_history_and_never_resubmits(monkeypatch, executed):
    adapter = SolanaAdapter()
    recipient = Pubkey.new_unique()
    payload = transfer(recipient)
    dispatch = adapter._vm.send_transaction
    calls = []

    def interrupted(tx):
        calls.append(tx)
        if executed:
            dispatch(tx)
        raise TimeoutError("private test payload")

    monkeypatch.setattr(adapter._vm, "send_transaction", interrupted)
    result = await adapter.send(intent_key="transfer", payload=payload)
    assert result.finding == Finding.UNKNOWN and not result.complete
    assert result.error_kind == "solana_dispatch_interrupted"
    assert "private" not in repr(result)
    observed = await adapter.reconcile(
        intent_key="transfer",
        provider_reference=None,
        payload_hash=hashlib.sha256(payload).hexdigest(),
    )
    replay = await adapter.send(intent_key="transfer", payload=payload)
    if executed:
        assert observed == replay
        assert observed.finding == Finding.ACCEPTED and observed.complete
        assert observed.provider_reference == str(calls[0].signatures[0])
        assert adapter.fee_lamports("transfer") == 5000
    else:
        assert observed.finding == replay.finding == Finding.UNKNOWN
        assert replay.error_kind == "solana_history_missing"
        assert adapter.fee_lamports("transfer") is None
    assert len(calls) == 1
    assert adapter.balance(str(recipient)) == (1_000_000 if executed else 0)


async def test_unavailable_or_wrong_history_is_never_proof(monkeypatch):
    adapter = SolanaAdapter()
    payload = transfer(Pubkey.new_unique())
    one = await adapter.send(intent_key="one", payload=payload)
    two = await adapter.send(intent_key="two", payload=payload)
    another = adapter._vm.get_transaction(Signature.from_string(two.provider_reference))

    def unavailable(signature):
        raise RuntimeError("VM offline")

    monkeypatch.setattr(adapter._vm, "get_transaction", unavailable)
    replay = await adapter.send(intent_key="one", payload=payload)
    assert replay.finding == Finding.UNKNOWN and replay.error_kind == "solana_lookup_unavailable"
    monkeypatch.setattr(adapter._vm, "get_transaction", lambda signature: another)
    observed = await adapter.reconcile(intent_key="one", provider_reference=one.provider_reference)
    assert (
        observed.finding == Finding.UNKNOWN and observed.error_kind == "solana_signature_mismatch"
    )


async def test_insufficient_balance_after_fees_is_a_confirmed_failure_without_a_second_fee():
    adapter = SolanaAdapter()
    recipient = Pubkey.new_unique()
    starting = adapter.balance(adapter.payer)
    payload = transfer(recipient, starting)
    result = await adapter.send(intent_key="overdraw", payload=payload)
    assert result.finding == Finding.NOT_ACCEPTED_PROVEN and result.complete
    assert result.error_kind == "solana_transfer_failed"
    assert result == await adapter.send(intent_key="overdraw", payload=payload)
    assert result == await adapter.reconcile(
        intent_key="overdraw", provider_reference=result.provider_reference
    )
    assert adapter.balance(str(recipient)) == 0
    assert adapter.fee_lamports("overdraw") == 5000
    assert adapter.balance(adapter.payer) == starting - 5000


async def test_invalid_transfers_cannot_spend_or_reserve_an_intent():
    adapter = SolanaAdapter()
    starting = adapter.balance(adapter.payer)
    recipient = Pubkey.new_unique()
    payload = transfer(recipient)
    invalid = [
        b"\xff",
        b"[]",
        b"{}",
        b"x" * 513,
        payload[:-1] + b', "lamports": 2000000}',
        payload[:-1] + b', "extra": 1}',
        transfer(adapter.payer),
        transfer(SYSTEM_PROGRAM_ID),
        transfer("0" * 32),
        *(transfer(recipient, value) for value in (0, -1, True, 1.1, "1000000", 1_000_000_001)),
    ]
    for bad in invalid:
        with pytest.raises(ValueError):
            await adapter.send(intent_key="test", payload=bad)
    for key in ["", " ", "k" * 513]:
        with pytest.raises(ValueError, match="intent"):
            await adapter.send(intent_key=key, payload=payload)
    assert adapter.balance(adapter.payer) == starting
    assert (await adapter.send(intent_key="test", payload=payload)).finding == Finding.ACCEPTED


async def test_history_limit_preserves_previously_issued_receipts():
    adapter = SolanaAdapter()
    payload = transfer(Pubkey.new_unique())
    receipts = [await adapter.send(intent_key=str(i), payload=payload) for i in range(64)]
    with pytest.raises(ValueError, match="history"):
        await adapter.send(intent_key="overflow", payload=payload)
    for index, receipt in enumerate(receipts):
        assert receipt.finding == Finding.ACCEPTED
        assert receipt == await adapter.send(intent_key=str(index), payload=payload)


def test_one_lamport_is_a_positive_integer():
    from src.side_effects.providers.solana import _transfer_fields

    assert _transfer_fields(transfer(Pubkey.new_unique(), 1))[1] == 1
