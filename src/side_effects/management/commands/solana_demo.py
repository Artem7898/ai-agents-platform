"""Run a bounded native SOL transfer exercise without network or database access."""

import asyncio
import hashlib
import json

from django.core.management.base import BaseCommand, CommandError

from src.side_effects.providers.base import Finding


async def _demo(count: int) -> dict:
    try:
        from solders.pubkey import Pubkey

        from src.side_effects.providers.solana import SolanaAdapter
    except ModuleNotFoundError as exc:
        if exc.name == "solders" or (exc.name or "").startswith("solders."):
            raise CommandError(
                "Install the optional adapter with uv sync --frozen --extra solana"
            ) from None
        raise

    adapter = SolanaAdapter()
    starting = adapter.balance(adapter.payer)
    transactions = []
    signatures = set()
    total = fees = 0
    for index in range(1, count + 1):
        key = f"solana-demo-{index}"
        recipient = str(Pubkey.new_unique())
        amount = index * 1_000_000
        payload = json.dumps({"recipient": recipient, "lamports": amount}).encode()
        result = await adapter.send(intent_key=key, payload=payload)
        signature = result.provider_reference
        if not signature or result.finding != Finding.ACCEPTED or not result.complete:
            raise CommandError(f"{key} was not verified: {result.error_kind or 'unknown'}")
        observed = await adapter.reconcile(
            intent_key=key,
            provider_reference=signature,
            payload_hash=hashlib.sha256(payload).hexdigest(),
        )
        fee = adapter.fee_lamports(key)
        balance = adapter.balance(recipient)
        if observed != result or signature in signatures or fee is None or balance != amount:
            raise CommandError(f"{key} failed signature, history or balance verification")
        signatures.add(signature)
        total += amount
        fees += fee
        transactions.append(
            {
                "intent_key": key,
                "signature": signature,
                "recipient": recipient,
                "lamports": amount,
                "fee_lamports": fee,
                "recipient_balance_lamports": balance,
                "status": result.finding.value,
                "reconciled": True,
            }
        )
        # A second invocation must return exactly the original evidence.
        if await adapter.send(intent_key=key, payload=payload) != result:
            raise CommandError(f"{key} produced a different receipt on replay")
    ending = adapter.balance(adapter.payer)
    if starting - ending != total + fees:
        raise CommandError("Payer debit does not match the transfers and fees")
    return {
        "network": "litesvm",
        "payer": adapter.payer,
        "count": len(transactions),
        "transactions": transactions,
        "total_lamports": total,
        "total_fee_lamports": fees,
        "starting_balance_lamports": starting,
        "ending_balance_lamports": ending,
        "replay_verified": True,
        "verified": True,
    }


class Command(BaseCommand):
    help = "Execute and verify one to four synthetic SOL transfers in a disposable LiteSVM"

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=4, help="Number of transfers (1–4)")

    def handle(self, *args, **options):
        count = options["count"]
        if type(count) is not int or not 1 <= count <= 4:
            raise CommandError("Transfer count must be between 1 and 4")
        self.stdout.write(json.dumps(asyncio.run(_demo(count)), sort_keys=True))
