"""Documented OpenRouter/Hugging Face PKCE authorization, server-side only.

The API persists a hashed state bound to the user/session and stores the verifier
in the connection secret store. It consumes the state before exchanging a code.
No OAuth support is invented for other providers or consumer subscriptions.
Hugging Face uses a registered public client and the inference-api scope. Tokens
expire locally; no undocumented refresh-token flow is attempted.
"""

import asyncio
import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
from django.conf import settings
from django.http.request import validate_host
from pydantic import SecretStr

from .secret_contracts import RuntimeConfigurationError, validate_secret_value

_AUTH_URL = "https://openrouter.ai/auth"
_EXCHANGE_URL = "https://openrouter.ai/api/v1/auth/keys"
_TOKEN = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


@dataclass(frozen=True, repr=False)
class PKCEChallenge:
    verifier: SecretStr = field(repr=False)
    challenge: str


@dataclass(frozen=True, repr=False)
class AccountToken:
    access_token: SecretStr = field(repr=False)
    expires_at: datetime | None = None
    scopes: tuple[str, ...] = ()


def generate_pkce() -> PKCEChallenge:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode()
        .rstrip("=")
    )
    return PKCEChallenge(verifier=SecretStr(verifier), challenge=challenge)


def validate_openrouter_callback(callback_url: str) -> str:
    try:
        if (
            not isinstance(callback_url, str)
            or not callback_url
            or len(callback_url) > 2048
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in callback_url)
            or "\\" in callback_url
        ):
            raise ValueError
        parsed = urlsplit(callback_url)
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in callback_url
            or "#" in callback_url
            or not parsed.hostname
            or not parsed.path.startswith("/")
        ):
            raise ValueError
        if parsed.scheme != "https":
            if not (
                settings.DEBUG
                and parsed.scheme == "http"
                and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            ):
                raise ValueError
        _ = parsed.port
        if not validate_host(parsed.hostname, settings.ALLOWED_HOSTS):
            raise ValueError
        return callback_url
    except Exception:
        raise RuntimeConfigurationError(
            "OpenRouter account authorization is not configured securely"
        ) from None


def build_openrouter_authorization_url(callback_url: str, state: str, challenge: str) -> str:
    callback = validate_openrouter_callback(callback_url)
    if callback != getattr(settings, "LLM_OPENROUTER_CALLBACK_URL", ""):
        raise RuntimeConfigurationError(
            "OpenRouter account authorization is not configured securely"
        )
    if (
        not isinstance(state, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{43,128}", state) is None
        or not isinstance(challenge, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) is None
    ):
        raise RuntimeConfigurationError("Invalid authorization challenge")
    parsed = urlsplit(callback)
    # Put state in the fixed callback URL: do not depend on undocumented forwarding.
    callback_with_state = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode({"state": state}), "")
    )
    return (
        _AUTH_URL
        + "?"
        + urlencode(
            {
                "callback_url": callback_with_state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )


async def exchange_openrouter_code(code: str, verifier: SecretStr | str) -> SecretStr:
    raw_verifier = verifier.get_secret_value() if isinstance(verifier, SecretStr) else verifier
    if (
        not isinstance(code, str)
        or not 1 <= len(code) <= 4096
        or any(ord(c) < 33 or ord(c) > 126 for c in code)
        or not isinstance(raw_verifier, str)
        or _TOKEN.fullmatch(raw_verifier) is None
    ):
        raise RuntimeConfigurationError("Invalid account authorization response")
    try:
        async with asyncio.timeout(15):
            async with httpx.AsyncClient(
                timeout=10, follow_redirects=False, trust_env=False
            ) as client:
                raw = bytearray()
                async with client.stream(
                    "POST",
                    _EXCHANGE_URL,
                    headers={"Accept-Encoding": "identity"},
                    json={
                        "code": code,
                        "code_verifier": raw_verifier,
                        "code_challenge_method": "S256",
                    },
                ) as response:
                    if response.status_code != 200:
                        raise ValueError
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise ValueError
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 65_536:
                            raise ValueError
                result = json.loads(raw)
                return validate_secret_value(result["key"])
    except Exception:
        raise RuntimeConfigurationError(
            "OpenRouter account authorization failed; start a new connection"
        ) from None


def validate_huggingface_callback(callback_url: str) -> str:
    try:
        return validate_openrouter_callback(callback_url)
    except RuntimeConfigurationError:
        raise RuntimeConfigurationError(
            "Hugging Face account authorization is not configured securely"
        ) from None


def _huggingface_configuration() -> tuple[str, str]:
    client_id = getattr(settings, "LLM_HUGGINGFACE_CLIENT_ID", "")
    callback = validate_huggingface_callback(getattr(settings, "LLM_HUGGINGFACE_CALLBACK_URL", ""))
    if not isinstance(client_id, str) or re.fullmatch(r"[A-Za-z0-9._~-]{1,256}", client_id) is None:
        raise RuntimeConfigurationError(
            "Hugging Face account authorization is not configured securely"
        )
    return client_id, callback


def build_huggingface_authorization_url(callback_url: str, state: str, challenge: str) -> str:
    client_id, callback = _huggingface_configuration()
    if callback_url != callback:
        raise RuntimeConfigurationError(
            "Hugging Face account authorization is not configured securely"
        )
    if (
        not isinstance(state, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{43,128}", state) is None
        or not isinstance(challenge, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) is None
    ):
        raise RuntimeConfigurationError("Invalid authorization challenge")
    return "https://huggingface.co/oauth/authorize?" + urlencode(
        {
            "client_id": client_id,
            "redirect_uri": callback,
            "response_type": "code",
            "scope": "inference-api",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )


async def exchange_huggingface_code(code: str, verifier: SecretStr | str) -> AccountToken:
    client_id, callback = _huggingface_configuration()
    raw_verifier = verifier.get_secret_value() if isinstance(verifier, SecretStr) else verifier
    if (
        not isinstance(code, str)
        or not 1 <= len(code) <= 4096
        or any(ord(c) < 33 or ord(c) > 126 for c in code)
        or not isinstance(raw_verifier, str)
        or _TOKEN.fullmatch(raw_verifier) is None
    ):
        raise RuntimeConfigurationError("Invalid account authorization response")
    started_at = datetime.now(UTC)
    try:
        async with asyncio.timeout(15):
            async with httpx.AsyncClient(
                timeout=10, follow_redirects=False, trust_env=False
            ) as client:
                raw = bytearray()
                async with client.stream(
                    "POST",
                    "https://huggingface.co/oauth/token",
                    headers={"Accept-Encoding": "identity"},
                    data={
                        "grant_type": "authorization_code",
                        "client_id": client_id,
                        "redirect_uri": callback,
                        "code": code,
                        "code_verifier": raw_verifier,
                    },
                ) as response:
                    if response.status_code != 200:
                        raise ValueError
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise ValueError
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 65_536:
                            raise ValueError
                result = json.loads(raw)
                token = validate_secret_value(result["access_token"])
                if (
                    not isinstance(result.get("token_type"), str)
                    or result["token_type"].lower() != "bearer"
                ):
                    raise ValueError
                scope = result.get("scope", "inference-api")
                if (
                    not isinstance(scope, str)
                    or len(scope) > 4096
                    or "inference-api" not in scope.split()
                    or set(scope.split()) - {"inference-api", "openid", "profile", "email"}
                ):
                    raise ValueError
                seconds = result.get("expires_in")
                if type(seconds) is not int or not 1 <= seconds <= 31_536_000:
                    raise ValueError
                expiry = started_at + timedelta(seconds=seconds)
                if expiry <= datetime.now(UTC):
                    raise ValueError
                return AccountToken(
                    access_token=token, expires_at=expiry, scopes=tuple(sorted(set(scope.split())))
                )
    except Exception:
        raise RuntimeConfigurationError(
            "Hugging Face account authorization failed; reconnect the account"
        ) from None
