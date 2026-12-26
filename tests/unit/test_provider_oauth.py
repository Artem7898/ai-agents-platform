"""PKCE uses a fixed callback, bounded exchange, and redacted failures."""

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import respx
from pydantic import SecretStr

from src.runtimes.provider_oauth import (
    build_huggingface_authorization_url,
    build_openrouter_authorization_url,
    exchange_huggingface_code,
    exchange_openrouter_code,
    generate_pkce,
    validate_openrouter_callback,
)
from src.runtimes.secret_contracts import RuntimeConfigurationError


@pytest.fixture
def callback(settings):
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["app.example.com"]
    settings.LLM_OPENROUTER_CALLBACK_URL = (
        "https://app.example.com/console/api/provider-connections/oauth/openrouter/callback/"
    )
    return settings.LLM_OPENROUTER_CALLBACK_URL


def test_pkce_verifier_is_redacted_and_challenge_matches_s256():
    first, second = generate_pkce(), generate_pkce()
    raw = first.verifier.get_secret_value()
    expected = base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()).decode().rstrip("=")
    assert first.challenge == expected and first.challenge != second.challenge
    assert raw not in repr(first)


def test_account_url_has_only_fixed_callback_with_embedded_state(callback):
    challenge = generate_pkce()
    state = "s" * 64
    url = build_openrouter_authorization_url(callback, state, challenge.challenge)
    parsed = urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "openrouter.ai" and parsed.path == "/auth"
    query = parse_qs(parsed.query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [challenge.challenge]
    cb = urlsplit(query["callback_url"][0])
    assert cb.netloc == "app.example.com" and parse_qs(cb.query) == {"state": [state]}
    assert challenge.verifier.get_secret_value() not in url


@pytest.mark.parametrize(
    "bad",
    [
        "http://app.example.com/callback",
        "https://attacker.example/callback",
        "https://user:pass@app.example.com/callback",
        "https://app.example.com/callback?next=evil",
        "https://app.example.com/callback#fragment",
        "https://app.example.com/\x00callback",
        "https://app.example.com\\@attacker.example/callback",
    ],
)
def test_untrusted_callbacks_are_rejected(callback, bad):
    with pytest.raises(RuntimeConfigurationError):
        validate_openrouter_callback(bad)


def test_different_allowed_callback_cannot_override_server_configuration(callback):
    with pytest.raises(RuntimeConfigurationError):
        build_openrouter_authorization_url("https://app.example.com/other", "s" * 64, "c" * 43)


def test_loopback_http_is_development_only(settings):
    settings.ALLOWED_HOSTS = ["localhost"]
    settings.DEBUG = True
    assert validate_openrouter_callback("http://localhost:8010/callback")
    settings.DEBUG = False
    with pytest.raises(RuntimeConfigurationError):
        validate_openrouter_callback("http://localhost:8010/callback")


async def test_exchange_keeps_verifier_and_key_on_server():
    challenge = generate_pkce()
    with respx.mock() as router:
        route = router.post("https://openrouter.ai/api/v1/auth/keys").respond(
            200, json={"key": "fictional-new-provider-key"}
        )
        key = await exchange_openrouter_code("fictional-code", challenge.verifier)
        payload = json.loads(route.calls[0].request.content)
        assert payload == {
            "code": "fictional-code",
            "code_verifier": challenge.verifier.get_secret_value(),
            "code_challenge_method": "S256",
        }
        assert isinstance(key, SecretStr) and key.get_secret_value() == "fictional-new-provider-key"
        assert "fictional-new-provider-key" not in repr(key)


@pytest.mark.parametrize("status", [301, 400, 401, 500])
async def test_provider_errors_do_not_leak_key_or_response_body(status):
    with respx.mock() as router:
        router.post("https://openrouter.ai/api/v1/auth/keys").respond(
            status,
            text="private-key private-verifier",
            headers={"Location": "https://attacker.example"},
        )
        with pytest.raises(RuntimeConfigurationError) as caught:
            await exchange_openrouter_code("code", generate_pkce().verifier)
        assert "private" not in str(caught.value)


async def test_oversized_and_malformed_exchange_responses_are_rejected():
    with respx.mock() as router:
        route = router.post("https://openrouter.ai/api/v1/auth/keys")
        route.respond(200, content=b"x" * 65_537)
        with pytest.raises(RuntimeConfigurationError):
            await exchange_openrouter_code("code", generate_pkce().verifier)
        route.respond(200, json={"key": "bad\r\nkey"})
        with pytest.raises(RuntimeConfigurationError):
            await exchange_openrouter_code("code", generate_pkce().verifier)


async def test_invalid_verifier_never_sends_request():
    with respx.mock(assert_all_called=False) as router:
        with pytest.raises(RuntimeConfigurationError):
            await exchange_openrouter_code("code", "short-verifier")
        assert not router.calls


@pytest.fixture
def hf_callback(settings):
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["app.example.com"]
    settings.LLM_HUGGINGFACE_CLIENT_ID = "public-app-id"
    settings.LLM_HUGGINGFACE_CALLBACK_URL = (
        "https://app.example.com/console/api/provider-connections/oauth/huggingface/callback/"
    )
    return settings.LLM_HUGGINGFACE_CALLBACK_URL


def test_huggingface_public_pkce_uses_inference_scope_and_registered_callback(hf_callback):
    pkce = generate_pkce()
    url = build_huggingface_authorization_url(hf_callback, "s" * 64, pkce.challenge)
    parsed = urlsplit(url)
    assert parsed.netloc == "huggingface.co" and parsed.path == "/oauth/authorize"
    query = parse_qs(parsed.query)
    assert query == {
        "client_id": ["public-app-id"],
        "redirect_uri": [hf_callback],
        "response_type": ["code"],
        "scope": ["inference-api"],
        "state": ["s" * 64],
        "code_challenge": [pkce.challenge],
        "code_challenge_method": ["S256"],
    }
    assert pkce.verifier.get_secret_value() not in url
    assert "client_secret" not in url


async def test_huggingface_code_exchange_is_form_encoded_and_expiry_is_retained(hf_callback):
    pkce = generate_pkce()
    before = datetime.now(UTC)
    with respx.mock() as router:
        route = router.post("https://huggingface.co/oauth/token").respond(
            200,
            json={
                "access_token": "hf-fictional-token",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "inference-api profile",
                "refresh_token": "unused-refresh-not-stored",
            },
        )
        token = await exchange_huggingface_code("fictional-code", pkce.verifier)
        request = route.calls[0].request
        assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
        assert parse_qs(request.content.decode()) == {
            "grant_type": ["authorization_code"],
            "client_id": ["public-app-id"],
            "redirect_uri": [hf_callback],
            "code": ["fictional-code"],
            "code_verifier": [pkce.verifier.get_secret_value()],
        }
        assert token.access_token.get_secret_value() == "hf-fictional-token"
        assert token.expires_at is not None
        assert (
            before + timedelta(seconds=3599)
            < token.expires_at
            <= datetime.now(UTC) + timedelta(hours=1)
        )
        assert "inference-api" in token.scopes
        assert "hf-fictional-token" not in repr(token)
        assert not hasattr(token, "refresh_token")


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": "profile"},
        {"scope": None},
        {"scope": "inference-api write-repos"},
        {"token_type": "Basic"},
        {"token_type": None},
        {"expires_in": 0},
        {"expires_in": None},
        {"expires_in": "3600"},
        {"expires_in": True},
        {"access_token": "invalid\r\ntoken"},
    ],
)
async def test_huggingface_invalid_tokens_and_scope_fail_closed(hf_callback, changes):
    body = {
        "access_token": "hf-private",
        "token_type": "bearer",
        "expires_in": 3600,
        "scope": "inference-api",
        **changes,
    }
    with respx.mock() as router:
        router.post("https://huggingface.co/oauth/token").respond(200, json=body)
        with pytest.raises(RuntimeConfigurationError) as caught:
            await exchange_huggingface_code("code", generate_pkce().verifier)
        assert "hf-private" not in str(caught.value)


async def test_huggingface_denial_never_leaks_response_or_redirects(hf_callback):
    with respx.mock() as router:
        router.post("https://huggingface.co/oauth/token").respond(
            302,
            text="private-token private-verifier",
            headers={"Location": "https://attacker.example"},
        )
        with pytest.raises(RuntimeConfigurationError) as caught:
            await exchange_huggingface_code("code", generate_pkce().verifier)
        assert "private-token" not in str(caught.value)


def test_huggingface_missing_public_app_or_callback_override_is_rejected(hf_callback, settings):
    with pytest.raises(RuntimeConfigurationError):
        build_huggingface_authorization_url("https://app.example.com/other", "s" * 64, "c" * 43)
    settings.LLM_HUGGINGFACE_CLIENT_ID = ""
    with pytest.raises(RuntimeConfigurationError):
        build_huggingface_authorization_url(hf_callback, "s" * 64, "c" * 43)


async def test_huggingface_missing_expiry_is_rejected(hf_callback):
    with respx.mock() as router:
        router.post("https://huggingface.co/oauth/token").respond(
            200,
            json={"access_token": "hf-private", "token_type": "bearer", "scope": "inference-api"},
        )
        with pytest.raises(RuntimeConfigurationError):
            await exchange_huggingface_code("code", generate_pkce().verifier)


async def test_huggingface_response_already_expired_in_transit_is_rejected(
    hf_callback, monkeypatch
):
    from types import SimpleNamespace

    import src.runtimes.provider_oauth as oauth

    now = datetime.now(UTC)
    moments = iter([now, now + timedelta(seconds=2)])
    monkeypatch.setattr(oauth, "datetime", SimpleNamespace(now=lambda tz: next(moments)))
    with respx.mock() as router:
        router.post("https://huggingface.co/oauth/token").respond(
            200,
            json={
                "access_token": "hf-private",
                "token_type": "bearer",
                "scope": "inference-api",
                "expires_in": 1,
            },
        )
        with pytest.raises(RuntimeConfigurationError):
            await exchange_huggingface_code("code", generate_pkce().verifier)


@pytest.mark.parametrize("provider", ["openrouter", "huggingface"])
async def test_oauth_http_client(provider, observed_http_client, hf_callback):
    verifier = generate_pkce().verifier
    with respx.mock() as router:
        if provider == "openrouter":
            router.post("https://openrouter.ai/api/v1/auth/keys").respond(
                200, json={"key": "synthetic-openrouter"}
            )
            token = await exchange_openrouter_code("test-code", verifier)
            assert token.get_secret_value() == "synthetic-openrouter"
        else:
            router.post("https://huggingface.co/oauth/token").respond(
                200,
                json={
                    "access_token": "synthetic-huggingface",
                    "token_type": "bearer",
                    "expires_in": 3600,
                },
            )
            account = await exchange_huggingface_code("test-code", verifier)
            assert account.access_token.get_secret_value() == "synthetic-huggingface"
        assert len(router.calls) == 1
    client, _ = observed_http_client()
    assert client.timeout.read == client.timeout.connect == 10
    assert client.is_closed


@pytest.mark.parametrize("provider", ["openrouter", "huggingface"])
@pytest.mark.parametrize("failure", ["redirect", "timeout", "invalid_token"])
async def test_t03_oauth_failures_are_redacted(provider, failure, hf_callback, caplog, capsys):
    import traceback

    import httpx
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    code = "synthetic-code-marker"
    verifier = generate_pkce().verifier
    key = "synthetic-key-marker"
    body = "synthetic-response-marker"
    if provider == "openrouter":
        exchange = exchange_openrouter_code
        url = "https://openrouter.ai/api/v1/auth/keys"
    else:
        exchange = exchange_huggingface_code
        url = "https://huggingface.co/oauth/token"
    spans = InMemorySpanExporter()
    tracing = TracerProvider()
    tracing.add_span_processor(SimpleSpanProcessor(spans))
    tracer = tracing.get_tracer("oauth-test")
    try:
        with respx.mock() as router:
            route = router.post(url)
            if failure == "redirect":
                route.respond(
                    302, text=body + key, headers={"Location": "https://redirect.invalid/"}
                )
            elif failure == "timeout":
                route.mock(side_effect=httpx.ReadTimeout(body + key))
            else:
                route.respond(
                    200,
                    json={
                        "key": key + "\r\n" + body,
                        "access_token": key + "\r\n" + body,
                        "token_type": "bearer",
                        "expires_in": 3600,
                    },
                )
            with pytest.raises(
                RuntimeConfigurationError, match="account authorization failed"
            ) as caught:
                with tracer.start_as_current_span("oauth.exchange"):
                    await exchange(code, verifier)
            assert route.call_count == len(router.calls) == 1
            assert set(route.calls[0].request.extensions["timeout"].values()) == {10}
        [span] = spans.get_finished_spans()
        assert span.events
        captured = capsys.readouterr()
        diagnostics = "".join(traceback.format_exception(caught.value)) + span.to_json()
        diagnostics += caplog.text + captured.out + captured.err + str(caught.value)
        for marker in (code, verifier.get_secret_value(), key, body):
            assert marker not in diagnostics
    finally:
        tracing.shutdown()
