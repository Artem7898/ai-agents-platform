"""Bounded HTTP adapter to an explicitly local, synthetic email provider.

This adapter never sends real email. The independent test destination records
acceptance, requests and simulated deliveries outside the application's DB.
Only this contract's authoritative, exhaustive intent lookup can prove absence.
"""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from .base import Finding, ProviderCapabilities, ReconciliationFinding

MAX_RESPONSE_BYTES = 16_384
MAX_REQUEST_BYTES = 16_384
OPAQUE = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
REQUEST_TIMEOUT_SECONDS = 10


@dataclass(frozen=True, slots=True)
class ProviderProfile:
    provider: str
    binding_hash: str
    capabilities: ProviderCapabilities


def _validated_origin(base_url: str) -> str:
    try:
        parsed = urlsplit(base_url)
        port = parsed.port
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and port is not None
            and 1 <= port <= 65535
        )
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ValueError("The fake email provider requires a configured loopback origin")
    return base_url.rstrip("/")


def _profile(origin: str, capabilities: ProviderCapabilities) -> ProviderProfile:
    identity = json.dumps(
        {
            "provider": "fake_email",
            "protocol": "fake-email-v1",
            "origin": origin,
            "supports_idempotent_dispatch": capabilities.supports_idempotent_dispatch,
            "idempotency_window_seconds": float(capabilities.idempotency_window_seconds),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return ProviderProfile("fake_email", hashlib.sha256(identity).hexdigest(), capabilities)


def configured_provider_profile() -> ProviderProfile:
    """A server-controlled identity snapshot; credentials are never fingerprinted."""
    from django.conf import settings

    origin = _validated_origin(getattr(settings, "SIDE_EFFECTS_DEMO_PROVIDER_URL", ""))
    window = float(getattr(settings, "SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS", 0))
    capabilities = ProviderCapabilities(window > 0, window)
    return _profile(origin, capabilities)


def configured_provider() -> "FakeEmailProvider":
    from django.conf import settings

    profile = configured_provider_profile()
    token = getattr(settings, "SIDE_EFFECTS_DEMO_PROVIDER_TOKEN", "")
    if isinstance(token, SecretStr):
        token = token.get_secret_value()
    if not isinstance(token, str):
        raise ValueError("The fake email provider requires a valid demo credential")
    return FakeEmailProvider(
        getattr(settings, "SIDE_EFFECTS_DEMO_PROVIDER_URL", ""),
        token,
        capabilities=profile.capabilities,
    )


class _Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    finding: Literal["accepted", "not_accepted_proven", "unknown"]
    intent_key: str = Field(min_length=1, max_length=512)
    payload_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    provider_reference: str | None = Field(default=None, pattern=OPAQUE)
    event_id: str = Field(min_length=1, max_length=128, pattern=OPAQUE)
    authoritative: bool
    completeness_scope: Literal["none", "intent"]
    event_type: Literal["accepted", "not_accepted", "unknown", "delivered_to_next_hop", "read"]
    provider_occurred_at: str | None = Field(default=None, max_length=64)


def _unknown(code: str, *, evidence_hash: str = "") -> ReconciliationFinding:
    return ReconciliationFinding(
        finding=Finding.UNKNOWN,
        error_kind=code,
        event_type="unknown",
        evidence_hash=evidence_hash,
    )


class FakeEmailProvider:
    """The URL and credential are operator configuration, never tool arguments."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        capabilities: ProviderCapabilities | None = None,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        origin = _validated_origin(base_url)
        if not isinstance(token, str) or not 16 <= len(token) <= 256 or not token.isascii():
            raise ValueError("The fake email provider requires a bounded demo credential")
        if any(character.isspace() or ord(character) < 33 for character in token):
            raise ValueError("The fake email provider requires a valid demo credential")
        if not 0.1 <= timeout_seconds <= 90:
            raise ValueError("Provider timeout is outside the supported bounds")
        self._base_url = origin
        self._token = token
        self._timeout = timeout_seconds
        self._transport = transport
        self.capabilities = capabilities or ProviderCapabilities()
        self.binding_hash = _profile(origin, self.capabilities).binding_hash

    async def send(self, *, intent_key: str, payload: bytes) -> ReconciliationFinding:
        if not isinstance(payload, bytes) or not 1 <= len(payload) <= MAX_REQUEST_BYTES:
            raise ValueError("A bounded, immutable synthetic payload is required")
        try:
            body = json.loads(payload)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("The provider payload must be encoded JSON") from exc
        if not isinstance(body, dict):
            raise ValueError("The provider payload must be a JSON object")
        payload_hash = hashlib.sha256(payload).hexdigest()
        return await self._request(
            "/send",
            {"intent_key": intent_key, "payload": body, "payload_hash": payload_hash},
            expected_key=intent_key,
            expected_hash=payload_hash,
        )

    async def reconcile(
        self,
        *,
        intent_key: str,
        provider_reference: str | None,
        payload_hash: str | None = None,
    ) -> ReconciliationFinding:
        if payload_hash is None:
            # An observation that cannot be bound to the immutable intent is
            # insufficient for either a completion or a safe retry decision.
            return _unknown("missing_payload_identity")
        return await self._request(
            "/reconcile",
            {
                "intent_key": intent_key,
                "provider_reference": provider_reference,
                "payload_hash": payload_hash,
            },
            expected_key=intent_key,
            expected_hash=payload_hash,
        )

    async def _request(
        self,
        path: str,
        body: dict,
        *,
        expected_key: str,
        expected_hash: str,
    ) -> ReconciliationFinding:
        if not isinstance(expected_key, str) or not 1 <= len(expected_key) <= 512:
            raise ValueError("The provider intent key must be bounded")
        try:
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(self._timeout, connect=min(3, self._timeout)),
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport,
                ) as client,
            ):
                async with client.stream(
                    "POST",
                    self._base_url + path,
                    json=body,
                    headers={
                        "X-Side-Effects-Demo-Token": self._token,
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    # A failed lookup, 404 or empty result is never a negative
                    # guarantee. The HTTP code is not provider acceptance proof.
                    if response.status_code != 200:
                        return _unknown("provider_http_error")
                    if response.headers.get("content-encoding", "identity") != "identity":
                        return _unknown("provider_invalid_encoding")
                    raw = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=4096):
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE_BYTES:
                            return _unknown("provider_response_too_large")
        except (TimeoutError, httpx.TimeoutException):
            return _unknown("provider_timeout")
        except httpx.HTTPError:
            return _unknown("provider_transport_error")
        digest = hashlib.sha256(raw).hexdigest()
        try:
            receipt = _Receipt.model_validate_json(bytes(raw))
            if receipt.intent_key != expected_key or receipt.payload_hash != expected_hash:
                return _unknown("provider_identity_mismatch", evidence_hash=digest)
            kind = Finding(receipt.finding)
            expected_events = {
                Finding.ACCEPTED: {"accepted", "delivered_to_next_hop", "read"},
                Finding.NOT_ACCEPTED_PROVEN: {"not_accepted"},
                Finding.UNKNOWN: {"unknown"},
            }
            if receipt.event_type not in expected_events[kind]:
                return _unknown("provider_invalid_event", evidence_hash=digest)
            if kind == Finding.ACCEPTED and (
                not receipt.authoritative or receipt.provider_reference is None
            ):
                return _unknown("provider_unproven_acceptance", evidence_hash=digest)
            if kind == Finding.NOT_ACCEPTED_PROVEN and (
                not receipt.authoritative or receipt.completeness_scope != "intent"
            ):
                return _unknown("provider_incomplete_absence", evidence_hash=digest)
            occurred = (
                datetime.fromisoformat(receipt.provider_occurred_at.replace("Z", "+00:00"))
                if receipt.provider_occurred_at
                else None
            )
            return ReconciliationFinding(
                finding=kind,
                provider_reference=receipt.provider_reference,
                evidence_hash=digest,
                authoritative=receipt.authoritative,
                completeness_scope=receipt.completeness_scope,
                external_event_id=receipt.event_id,
                event_type=receipt.event_type,
                provider_occurred_at=occurred,
            )
        except (ValidationError, ValueError, TypeError):
            return _unknown("provider_invalid_receipt", evidence_hash=digest)
