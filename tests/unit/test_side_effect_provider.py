"""The local provider contract must fail closed on ambiguous observations."""

import asyncio
import hashlib
import json
from dataclasses import FrozenInstanceError

import httpx
import pytest

from src.side_effects.providers.base import Finding, ProviderCapabilities, ReconciliationFinding
from src.side_effects.providers.fake_email import FakeEmailProvider

KEY = "82b4a095-58c4-4e3c-b116-f14408d1b6af:notify:tool"
PAYLOAD = json.dumps(
    {
        "recipient_ref": "demo-recipient-001",
        "template_id": "demo_notification_v1",
        "correlation_id": "case-001",
    },
    sort_keys=True,
    separators=(",", ":"),
).encode()
PAYLOAD_HASH = hashlib.sha256(PAYLOAD).hexdigest()
DEMO_TOKEN = "synthetic-test-credential-0001"


def receipt(**changes):
    result = {
        "finding": "accepted",
        "intent_key": KEY,
        "payload_hash": PAYLOAD_HASH,
        "provider_reference": "msg-001",
        "event_id": "event-001",
        "authoritative": True,
        "completeness_scope": "intent",
        "event_type": "accepted",
        "provider_occurred_at": "2026-01-01T12:00:00+00:00",
    }
    return result | changes


def provider(handler):
    return FakeEmailProvider(
        "http://127.0.0.1:18232",
        DEMO_TOKEN,
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_fake_provider_binds_the_http_receipt_to_the_original_intent():
    observed = []

    def handler(request):
        observed.append(request)
        return httpx.Response(200, json=receipt())

    result = await provider(handler).send(intent_key=KEY, payload=PAYLOAD)
    assert result.finding == Finding.ACCEPTED
    assert result.provider_reference == "msg-001"
    assert result.authoritative and result.complete
    assert result.external_event_id == "event-001"
    assert len(result.evidence_hash) == 64
    assert result.event_type == "accepted"
    assert observed[0].url.path == "/send"
    assert observed[0].headers["X-Side-Effects-Demo-Token"] == DEMO_TOKEN
    assert json.loads(observed[0].content) == {
        "intent_key": KEY,
        "payload": json.loads(PAYLOAD),
        "payload_hash": PAYLOAD_HASH,
    }


@pytest.mark.asyncio
async def test_fake_reconciliation_requires_authoritative_exhaustive_negative_evidence():
    observed = []

    def handler(request):
        observed.append(request)
        return httpx.Response(
            200,
            json=receipt(
                finding="not_accepted_proven", provider_reference=None, event_type="not_accepted"
            ),
        )

    result = await provider(handler).reconcile(
        intent_key=KEY, provider_reference=None, payload_hash=PAYLOAD_HASH
    )
    assert result.finding == Finding.NOT_ACCEPTED_PROVEN
    assert result.complete and result.authoritative
    assert observed[0].url.path == "/reconcile"
    assert json.loads(observed[0].content) == {
        "intent_key": KEY,
        "provider_reference": None,
        "payload_hash": PAYLOAD_HASH,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        receipt(intent_key="a-different-intent"),
        receipt(payload_hash="b" * 64),
        receipt(authoritative=False),
        receipt(provider_reference=None),
        receipt(provider_occurred_at="2026-01-01T12:00:00"),
        receipt(provider_reference="recipient@example.invalid"),
        receipt(extra="untrusted-secret-value"),
        receipt(finding="not_accepted_proven", authoritative=False, event_type="not_accepted"),
        receipt(
            finding="not_accepted_proven", completeness_scope="none", event_type="not_accepted"
        ),
    ],
)
async def test_missing_incomplete_or_mismatched_receipts_remain_unknown(body):
    result = await provider(lambda _: httpx.Response(200, json=body)).reconcile(
        intent_key=KEY, provider_reference=None, payload_hash=PAYLOAD_HASH
    )
    assert result.finding == Finding.UNKNOWN
    assert not result.authoritative and not result.complete
    assert "untrusted-secret-value" not in repr(result)
    assert "recipient@example.invalid" not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [202, 204, 301, 404, 409, 429, 500, 503])
async def test_http_status_alone_does_not_prove_non_acceptance(status):
    result = await provider(
        lambda _: httpx.Response(status, text="recipient@example.invalid credential-leak")
    ).reconcile(intent_key=KEY, provider_reference=None, payload_hash=PAYLOAD_HASH)
    assert result.finding == Finding.UNKNOWN
    assert result.error_kind == "provider_http_error"
    assert "credential-leak" not in repr(result)


@pytest.mark.asyncio
async def test_lost_response_does_not_become_a_safe_retry_finding():
    def handler(request):
        raise httpx.ReadTimeout("recipient@example.invalid credential-leak", request=request)

    result = await provider(handler).send(intent_key=KEY, payload=PAYLOAD)
    assert result.finding == Finding.UNKNOWN
    assert result.error_kind == "provider_timeout"
    assert "credential-leak" not in repr(result)


@pytest.mark.asyncio
async def test_provider_response_is_bounded_and_does_not_retain_untrusted_body():
    result = await provider(lambda _: httpx.Response(200, text="sensitive-value" * 20_000)).send(
        intent_key=KEY, payload=PAYLOAD
    )
    assert result.finding == Finding.UNKNOWN
    assert result.error_kind == "provider_response_too_large"
    assert "sensitive-value" not in repr(result)


@pytest.mark.asyncio
async def test_total_provider_deadline_bounds_even_a_transport_that_keeps_waiting():
    async def delayed(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=receipt())

    client = FakeEmailProvider(
        "http://127.0.0.1:18232",
        DEMO_TOKEN,
        timeout_seconds=0.1,
        transport=httpx.MockTransport(delayed),
    )
    result = await client.send(intent_key=KEY, payload=PAYLOAD)
    assert result.finding == Finding.UNKNOWN
    assert result.error_kind == "provider_timeout"


@pytest.mark.asyncio
async def test_next_hop_delivery_is_recorded_as_provider_acceptance_not_read():
    result = await provider(
        lambda _: httpx.Response(200, json=receipt(event_type="delivered_to_next_hop"))
    ).send(intent_key=KEY, payload=PAYLOAD)
    assert result.finding == Finding.ACCEPTED
    assert result.event_type == "delivered_to_next_hop"


@pytest.mark.asyncio
async def test_no_lookup_without_a_frozen_payload_identity():
    calls = []
    result = await provider(lambda request: calls.append(request)).reconcile(
        intent_key=KEY, provider_reference=None
    )
    assert result.finding == Finding.UNKNOWN
    assert result.error_kind == "missing_payload_identity"
    assert calls == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://example.invalid:443",
        "http://127.0.0.1",
        "http://127.0.0.1:18300/send",
        "http://127.0.0.1:18300?secret=key",
        "http://127.0.0.1:18300#fragment",
        "http://user:pass@127.0.0.1:18300",
        "file:///tmp/email",
        "http://127.0.0.1:99999",
    ],
)
def test_fake_provider_destinations_are_operator_configured_loopback_origins(endpoint):
    with pytest.raises(ValueError, match="loopback"):
        FakeEmailProvider(endpoint, DEMO_TOKEN)


def test_finding_is_immutable_and_never_calls_unknown_complete():
    observation = ReconciliationFinding(Finding.UNKNOWN)
    assert not observation.complete
    with pytest.raises(FrozenInstanceError):
        observation.authoritative = True


@pytest.mark.parametrize(
    "capabilities",
    [
        {"supports_idempotent_dispatch": True},
        {"supports_idempotent_dispatch": False, "idempotency_window_seconds": 10},
        {"supports_idempotent_dispatch": True, "idempotency_window_seconds": 86401},
        {"supports_idempotent_dispatch": True, "idempotency_window_seconds": float("nan")},
    ],
)
def test_idempotent_retries_require_an_explicit_bounded_provider_window(capabilities):
    with pytest.raises(ValueError):
        ProviderCapabilities(**capabilities)
