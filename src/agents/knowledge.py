"""Owner-scoped, bounded search contract for an operator-provisioned service.

The provider must enforce document permissions *before* returning fragments.
The response scope is checked again here; it is not an external attestation of
the provider's index or a replacement for the provider's ACL implementation.
"""

import asyncio
import json
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from src.runtimes.policies import canonicalize_endpoint
from src.runtimes.secrets import credential_is_current, resolve_runtime_credential_async
from src.usage.contracts import provider_quota_denied

from .tool_access import authorize_tool_execution
from .tool_context import ToolExecutionContext


class KnowledgeTransportError(ValueError):
    """Transient read failure. Never include service details in diagnostics."""

    def __init__(self, code: str):
        super().__init__(
            "The search service did not return a successful result"
            if code.startswith("http_")
            else "The search service request failed"
        )
        self.code = code


async def _temporary_limit(response: httpx.Response, max_bytes: int) -> bool:
    # A plain 429 is rate limiting. A structured error may instead report a
    # permanent quota denial. Never trust an unbounded/compressed error body.
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        return False
    limit = min(max_bytes, 4096)
    data = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=limit + 1):
        if len(data) + len(chunk) > limit:
            return False
        data.extend(chunk)
    if not data:
        return True
    try:
        error = json.loads(data, object_pairs_hook=_strict_object)
    except (ValueError, RecursionError):
        return False
    if not isinstance(error, dict):
        return False
    details = error.get("error", error)
    if not isinstance(details, dict):
        return False
    code = details.get("code")
    if provider_quota_denied(code, details.get("type")):
        return False
    return code in (
        "rate_limit_exceeded",
        "rate_limited",
        "too_many_requests",
        "temporary",
    )


class KnowledgeProfile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    endpoint: str
    secret_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    authorization_contract: Literal["owner_only_v1"]
    max_response_bytes: int = Field(default=262_144, ge=1024, le=1_048_576)
    max_fragments: int = Field(default=20, ge=1, le=50)
    timeout_seconds: float = Field(default=15, gt=0, le=30, allow_inf_nan=False)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        try:
            canonical = canonicalize_endpoint(value)
        except DjangoValidationError:
            raise ValueError("The search endpoint is invalid") from None
        parsed = urlsplit(canonical)
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Search requires HTTPS except for an explicitly local service")
        # Unlike an LLM base URL, a REST operation may distinguish /search/
        # from /search. Keep the operator-selected trailing slash; redirects
        # remain disabled rather than silently changing the operation.
        if urlsplit(value).path.endswith("/") and not canonical.endswith("/"):
            canonical += "/"
        return canonical


class KnowledgeFragment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    document_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    version: str = Field(min_length=1, max_length=128)
    owner_id: int = Field(ge=1)
    title: str = Field(default="", max_length=256)
    text: str = Field(min_length=1, max_length=16_384)


class KnowledgeSearchResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    contract_version: Literal[1]
    owner_id: int = Field(ge=1)
    documents: list[KnowledgeFragment] = Field(max_length=50)

    @field_validator("contract_version", mode="before")
    @classmethod
    def version_is_integer(cls, value):
        if type(value) is not int:
            raise ValueError("The contract version must be an integer")
        return value


def profile_for_owner(owner_id: int | None) -> KnowledgeProfile:
    profiles = getattr(settings, "KNOWLEDGE_BASE_PROFILES", {})
    if owner_id is None or not isinstance(profiles, dict):
        raise ValueError("Search requires an explicitly provisioned owner profile")
    profile = profiles.get(str(owner_id))
    if not isinstance(profile, dict):
        raise ValueError("Search is not provisioned for this owner")
    try:
        return KnowledgeProfile.model_validate(profile)
    except ValidationError:
        raise ValueError("The owner's search profile is invalid") from None


def search_profile_configured(owner_id: int | None) -> bool:
    """Safe capability signal; no secret resolution, endpoint or health probe."""
    try:
        profile_for_owner(owner_id)
    except ValueError:
        return False
    return True


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("The search service returned duplicate object keys")
        result[key] = value
    return result


async def search(
    query: str,
    limit: int,
    *,
    context: ToolExecutionContext,
    tool_id: UUID,
) -> list[dict]:
    await authorize_tool_execution(context, tool_id)
    profile = profile_for_owner(context.owner_id)
    limit = min(limit, profile.max_fragments)
    credential = await resolve_runtime_credential_async("openai", profile.secret_ref)
    # Secret retrieval can await external I/O. Recheck authority and config at
    # the actual dispatch boundary, rather than trusting an earlier snapshot.
    await authorize_tool_execution(context, tool_id)
    if profile_for_owner(context.owner_id) != profile or not credential_is_current(
        credential, "openai", profile.secret_ref
    ):
        raise ValueError("Search authorization changed before dispatch")
    headers = {
        "Authorization": "Bearer " + credential.value.get_secret_value(),
        "Idempotency-Key": context.idempotency_key,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    body = {"q": query, "limit": limit, "owner_id": context.owner_id, "contract_version": 1}
    data = bytearray()
    try:
        async with (
            asyncio.timeout(profile.timeout_seconds),
            httpx.AsyncClient(
                timeout=httpx.Timeout(
                    profile.timeout_seconds, connect=min(3, profile.timeout_seconds)
                ),
                follow_redirects=False,
                trust_env=False,
            ) as client,
        ):
            async with client.stream(
                "POST", profile.endpoint, json=body, headers=headers
            ) as response:
                if response.status_code in (502, 503, 504) or (
                    response.status_code == 429
                    and await _temporary_limit(response, profile.max_response_bytes)
                ):
                    raise KnowledgeTransportError(f"http_{response.status_code}")
                if response.status_code != 200:
                    raise ValueError("The search service did not return a successful result")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("Compressed search responses are not accepted")
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                if content_type != "application/json":
                    raise ValueError("The search service did not return JSON")
                length = response.headers.get("Content-Length")
                if length is not None and (
                    not length.isascii()
                    or not length.isdecimal()
                    or len(length) > 10
                    or int(length) > profile.max_response_bytes
                ):
                    raise ValueError("The search response exceeds its byte limit")
                async for chunk in response.aiter_bytes(
                    chunk_size=min(8192, profile.max_response_bytes + 1)
                ):
                    if len(data) + len(chunk) > profile.max_response_bytes:
                        raise ValueError("The search response exceeds its byte limit")
                    data.extend(chunk)
    except httpx.NetworkError:
        raise KnowledgeTransportError("connection_error") from None
    except (httpx.TimeoutException, TimeoutError):
        raise KnowledgeTransportError("timeout") from None
    except httpx.HTTPError:
        # Provider error text, URLs and auth headers may contain client data.
        raise ValueError("The search service request failed") from None
    try:
        raw = json.loads(bytes(data).decode("utf-8"), object_pairs_hook=_strict_object)
        result = KnowledgeSearchResult.model_validate(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("The search service returned an invalid scoped result") from None
    if (
        result.owner_id != context.owner_id
        or len(result.documents) > limit
        or any(document.owner_id != context.owner_id for document in result.documents)
        or len({(row.document_id, row.version) for row in result.documents})
        != len(result.documents)
    ):
        raise ValueError("The search result is outside the authorized document scope")
    # No result cache is retained. In-flight revocations must fail before any
    # fragment reaches checkpoint/history/LLM context.
    await authorize_tool_execution(context, tool_id)
    if profile_for_owner(context.owner_id) != profile:
        raise ValueError("Search authorization changed before result delivery")
    return [document.model_dump(mode="json") for document in result.documents]
