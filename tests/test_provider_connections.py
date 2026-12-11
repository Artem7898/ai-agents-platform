"""Credentials, owner boundaries, verified activation and account authorization."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection, connections
from django.test import Client
from django.utils import timezone
from pydantic import SecretStr
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from src.runtimes.connection_secrets import ConnectionSecret
from src.runtimes.models import LLMRuntime, ProviderConnection, ProviderOAuthAttempt
from src.runtimes.providers import ProviderRequestError
from src.runtimes.schemas import RuntimeCapabilities
from src.runtimes.secret_contracts import RuntimeConfigurationError

pytestmark = pytest.mark.django_db(transaction=True)
BASE = "/api/v1/provider-connections/"
SESSION_BASE = "/console/api/provider-connections/"
KEY = "sk-private-customer-key-never-in-a-response"


@pytest.fixture(autouse=True)
def connection_environment(settings):
    cache.clear()
    settings.LLM_CONNECTIONS_ENABLED = True
    settings.LLM_CONNECTION_SECRET_BACKEND = "vault"
    settings.LLM_ALLOWED_BASE_URLS = [
        "https://api.openai.com/v1",
        "https://openrouter.ai/api/v1",
        "https://api.portkey.ai/v1",
        "https://gateway.example/v1",
        "https://router.huggingface.co/v1",
    ]
    yield
    cache.clear()


@pytest.fixture
def store(monkeypatch):
    from src.runtimes import connection_recovery, connection_secrets, oauth_cleanup

    values = {}

    async def put(identifier, api_key, *, headers=None, expires_at=None):
        if not isinstance(api_key, SecretStr):
            api_key = SecretStr(api_key)
        value = ConnectionSecret(
            api_key=api_key,
            headers={
                name: value if isinstance(value, SecretStr) else SecretStr(value)
                for name, value in (headers or {}).items()
            },
            version=uuid.uuid4().hex,
            expires_at=expires_at,
        )
        values[str(identifier)] = value
        return value

    async def read(identifier):
        if str(identifier) not in values:
            raise RuntimeConfigurationError("Secret unavailable")
        return values[str(identifier)]

    async def delete(identifier):
        values.pop(str(identifier), None)

    monkeypatch.setattr(connection_secrets, "put_connection_secret", put)
    monkeypatch.setattr(connection_secrets, "read_connection_secret", read)
    monkeypatch.setattr(connection_secrets, "delete_connection_secret", delete)
    monkeypatch.setattr(oauth_cleanup, "delete_connection_secret", delete)
    monkeypatch.setattr(connection_recovery, "delete_connection_secret", delete)
    return values


@pytest.fixture
def identities():
    result = {}
    for name in ("alice", "bob", "staff"):
        user = get_user_model().objects.create_user(username=name, is_staff=name == "staff")
        token = Token.objects.create(user=user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        result[name] = user, client
    return result


def create(client, **changes):
    response = client.post(
        BASE,
        {
            "provider_id": "openai",
            "name": "Private connection",
            "api_key": KEY,
            **changes,
        },
        format="json",
    )
    assert response.status_code == 201, response.data
    return response.json()


def patch_probe(monkeypatch, *, tools=False, structured_outputs=False, callback=None):
    from src.runtimes import providers

    async def probe(provider_id, base_url, api_key, model, **kwargs):
        if callback:
            await sync_to_async(callback, thread_sensitive=True)()
        return {
            "ok": True,
            "model": model,
            "capabilities": RuntimeCapabilities(
                tools=tools,
                structured_outputs=structured_outputs,
                usage=True,
            ).model_dump(mode="json"),
            "warnings": [],
        }

    monkeypatch.setattr(providers, "probe_connection", probe)


def test_create_is_owner_scoped_unverified_and_never_persists_key(identities, store):
    owner, client = identities["alice"]
    body = create(client)
    assert body["status"] == "unchecked" and body["enabled"] is False
    assert body["allowed_models"] == []
    row = ProviderConnection.objects.select_related("runtime").get(pk=body["id"])
    assert row.owner_id == owner.pk and row.runtime.owner_id == owner.pk
    assert row.runtime.secret_ref == "conn." + row.pk.hex
    assert store[str(row.pk)].api_key.get_secret_value() == KEY
    assert KEY not in json.dumps(list(ProviderConnection.objects.values()), default=str)
    assert KEY not in json.dumps(list(LLMRuntime.objects.values()), default=str)
    for endpoint in (BASE, BASE + body["id"] + "/"):
        response = client.get(endpoint)
        assert KEY not in response.content.decode()
        assert "no-store" in response["Cache-Control"]
        assert "secret_ref" not in response.content.decode()


def test_suspension_during_model_probe_cannot_enable_runtime_after_reactivation(
    identities, store, monkeypatch
):
    from src.accounts.revocation import suspend_account

    owner, client = identities["alice"]
    body = create(client)

    def suspend_and_restore():
        suspend_account(owner.pk)
        get_user_model().objects.filter(pk=owner.pk).update(is_active=True)

    patch_probe(monkeypatch, callback=suspend_and_restore)
    response = client.post(f"{BASE}{body['id']}/test/", {"model": "fast-small"}, format="json")
    assert response.status_code == 403
    connection = ProviderConnection.objects.select_related("runtime").get(pk=body["id"])
    assert connection.status == "unchecked" and not connection.runtime.enabled


@pytest.mark.parametrize("actor", ["bob", "staff"])
def test_even_staff_cannot_read_or_modify_another_users_key(identities, store, actor):
    connection = create(identities["alice"][1])
    client = identities[actor][1]
    identifier = connection["id"]
    assert client.get(BASE).json()["results"] == []
    assert client.get(BASE + identifier + "/").status_code == 404
    assert (
        client.patch(BASE + identifier + "/", {"enabled": True}, format="json").status_code == 404
    )
    for action, body in (
        ("test", {"model": "gpt-4o"}),
        ("sync-models", {}),
        ("rotate-key", {"api_key": "new-private-key"}),
        ("revoke", {}),
    ):
        assert (
            client.post(BASE + identifier + f"/{action}/", body, format="json").status_code == 404
        )
    assert store[identifier].api_key.get_secret_value() == KEY


def test_token_and_csrf_boundaries_are_preserved(identities, store):
    user, _ = identities["alice"]
    assert APIClient().get(BASE).status_code == 401
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(user)
    assert browser.get(BASE).status_code == 401
    assert browser.get(SESSION_BASE).status_code == 200
    data = {"provider_id": "openai", "name": "Browser key", "api_key": KEY}
    assert (
        browser.post(SESSION_BASE, json.dumps(data), content_type="application/json").status_code
        == 403
    )
    csrf = browser.get("/console/api/session/").json()["csrf_token"]
    response = browser.post(
        SESSION_BASE, json.dumps(data), content_type="application/json", HTTP_X_CSRFTOKEN=csrf
    )
    assert response.status_code == 201
    assert KEY not in response.content.decode()


@pytest.mark.parametrize(
    "extra",
    [
        {"owner": 20},
        {"secret_ref": "server-secret"},
        {"capabilities": {"tools": True}},
        {"secret_headers": {"Authorization": "attacker-value"}},
    ],
)
def test_caller_cannot_supply_owner_secrets_or_unverified_capabilities(identities, store, extra):
    response = identities["alice"][1].post(
        BASE,
        {
            "provider_id": "openai",
            "name": "Rejected",
            "api_key": KEY,
            **extra,
        },
        format="json",
    )
    assert response.status_code == 400
    assert not ProviderConnection.objects.exists() and store == {}


def test_endpoint_binding_and_operator_allowlist_are_both_required(identities, store):
    client = identities["alice"][1]
    for provider, endpoint in (
        ("openai", "https://gateway.example/v1"),
        ("llm_gateway", "http://169.254.169.254/latest"),
        ("unknown", "https://api.openai.com/v1"),
    ):
        response = client.post(
            BASE,
            {"provider_id": provider, "name": "Rejected", "api_key": KEY, "base_url": endpoint},
            format="json",
        )
        assert response.status_code == 400
    body = create(client, provider_id="llm_gateway", base_url="https://gateway.example/v1")
    assert body["base_url"] == "https://gateway.example/v1"


def test_check_enables_only_real_verified_model_capabilities_and_intersects(
    identities, store, monkeypatch
):
    client = identities["alice"][1]
    connection = create(client)
    url = BASE + connection["id"] + "/test/"
    patch_probe(monkeypatch, tools=True, structured_outputs=True)
    response = client.post(
        url, {"model": "tool-model", "capabilities": {"tools": True}}, format="json"
    )
    assert response.status_code == 200, response.data
    assert response.json()["enabled"] is True
    assert response.json()["capabilities"]["tools"] is True
    assert response.json()["allowed_models"] == ["tool-model"]
    patch_probe(monkeypatch)
    response = client.post(url, {"model": "text-only"}, format="json")
    assert response.status_code == 200
    assert response.json()["allowed_models"] == ["text-only", "tool-model"]
    assert response.json()["capabilities"]["tools"] is False
    assert response.json()["capabilities"]["structured_outputs"] is False


def test_check_failure_disables_runtime_without_exposing_vendor_content(
    identities, store, monkeypatch
):
    from src.runtimes import providers

    client = identities["alice"][1]
    connection = create(client)
    patch_probe(monkeypatch)
    url = BASE + connection["id"] + "/test/"
    assert client.post(url, {"model": "model"}, format="json").status_code == 200

    async def denied(*args, **kwargs):
        raise ProviderRequestError(
            "invalid_key", "The provider rejected this key.", status_code=401
        )

    monkeypatch.setattr(providers, "probe_connection", denied)
    response = client.post(url, {"model": "model"}, format="json")
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_key"
    row = ProviderConnection.objects.select_related("runtime").get(pk=connection["id"])
    assert row.status == "error" and row.runtime.enabled is False
    assert KEY not in response.content.decode()


def test_concurrent_disable_during_check_is_not_overridden(identities, store, monkeypatch):
    client = identities["alice"][1]
    connection = create(client)
    row = ProviderConnection.objects.get(pk=connection["id"])

    def changed():
        runtime = LLMRuntime.objects.get(pk=row.runtime_id)
        runtime.name = "Operator changed configuration"
        runtime.save(update_fields=["name"])

    patch_probe(monkeypatch, callback=changed)
    response = client.post(BASE + connection["id"] + "/test/", {"model": "model"}, format="json")
    assert response.status_code == 409
    row.runtime.refresh_from_db()
    assert row.runtime.enabled is False


def test_rotate_requires_reverification_and_revoke_prevents_future_checks(
    identities, store, monkeypatch
):
    client = identities["alice"][1]
    connection = create(client)
    patch_probe(monkeypatch)
    url = BASE + connection["id"] + "/"
    assert client.post(url + "test/", {"model": "model"}, format="json").status_code == 200
    response = client.post(url + "rotate-key/", {"api_key": "rotated-private-key"}, format="json")
    assert response.status_code == 200
    assert response.json()["enabled"] is False and response.json()["allowed_models"] == []
    assert "rotated-private-key" not in response.content.decode()
    assert store[connection["id"]].api_key.get_secret_value() == "rotated-private-key"
    assert client.patch(url, {"enabled": True}, format="json").status_code == 400
    assert client.post(url + "test/", {"model": "model"}, format="json").status_code == 200
    response = client.post(url + "revoke/", {}, format="json")
    assert response.status_code == 200 and response.json()["status"] == "revoked"
    assert connection["id"] not in store
    assert client.post(url + "test/", {"model": "model"}, format="json").status_code == 409


def test_catalog_does_not_enable_unverified_provider_claims(identities, store, monkeypatch):
    from src.runtimes import providers

    client = identities["alice"][1]
    connection = create(client)

    async def catalog(*args, **kwargs):
        return [
            {
                "id": "claim-tools",
                "tools": True,
                "vision": True,
                "context_length": 1000,
                "input_price_per_million": None,
                "output_price_per_million": None,
            }
        ]

    monkeypatch.setattr(providers, "discover_models", catalog)
    response = client.post(BASE + connection["id"] + "/sync-models/", {}, format="json")
    assert response.status_code == 200 and response.json()["models"][0]["vision"] is True
    assert response.json()["enabled"] is False
    assert response.json()["allowed_models"] == []
    assert response.json()["capabilities"]["tools"] is False


def test_secret_store_failure_and_body_limits_are_safe(identities, store, monkeypatch):
    from src.runtimes import connection_secrets

    async def failed(*args, **kwargs):
        raise RuntimeConfigurationError("storage internal detail")

    monkeypatch.setattr(connection_secrets, "put_connection_secret", failed)
    client = identities["alice"][1]
    response = client.post(
        BASE, {"provider_id": "openai", "name": "Private", "api_key": KEY}, format="json"
    )
    assert response.status_code == 503
    assert "storage internal detail" not in response.content.decode()
    assert KEY not in response.content.decode()
    assert not ProviderConnection.objects.exists()
    response = client.generic(
        "POST", BASE, b'{"api_key":"' + b"x" * 66_000 + b'"}', content_type="application/json"
    )
    assert response.status_code == 413
    response = client.generic(
        "POST", BASE, b'{"name":"one","name":"two"}', content_type="application/json"
    )
    assert response.status_code == 400


def test_network_actions_are_bounded_per_owner(identities, store):
    owner, client = identities["alice"]
    cache.set(f"provider-connections-network:{owner.pk}", 20, timeout=60)
    response = client.post(
        BASE, {"provider_id": "openai", "name": "Blocked", "api_key": KEY}, format="json"
    )
    assert response.status_code == 429 and store == {}


def test_fallback_requires_consent_and_same_owner(identities, store, monkeypatch):
    client = identities["alice"][1]
    first = create(client)
    second = create(client, name="Backup")
    foreign = create(identities["bob"][1], name="Foreign")
    patch_probe(monkeypatch)
    for body, actor in ((first, client), (second, client), (foreign, identities["bob"][1])):
        assert (
            actor.post(BASE + body["id"] + "/test/", {"model": "model"}, format="json").status_code
            == 200
        )
    url = BASE + first["id"] + "/"
    target = [{"runtime_id": second["runtime_id"], "model_name": "model"}]
    assert client.patch(url, {"fallback_targets": target}, format="json").status_code == 400
    response = client.patch(
        url, {"fallback_targets": target, "fallback_consent": True}, format="json"
    )
    assert response.status_code == 200, response.data
    assert response.json()["fallback_targets"] == target
    assert (
        client.patch(
            url,
            {
                "fallback_targets": [{"runtime_id": foreign["runtime_id"], "model_name": "model"}],
                "fallback_consent": True,
            },
            format="json",
        ).status_code
        == 400
    )


def oauth_browser(user, settings, *, provider_id="openrouter", connection_id=None):
    settings.DEBUG = True
    settings.LLM_OPENROUTER_CALLBACK_URL = (
        "http://localhost/console/api/provider-connections/oauth/openrouter/callback/"
    )
    settings.LLM_HUGGINGFACE_CLIENT_ID = "registered-public-client"
    settings.LLM_HUGGINGFACE_CALLBACK_URL = (
        "http://localhost/console/api/provider-connections/oauth/huggingface/callback/"
    )
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(user)
    csrf = browser.get("/console/api/session/", HTTP_HOST="localhost").json()["csrf_token"]
    response = browser.post(
        SESSION_BASE + f"oauth/{provider_id}/start/",
        json.dumps({"connection_id": connection_id} if connection_id else {}),
        content_type="application/json",
        HTTP_X_CSRFTOKEN=csrf,
        HTTP_HOST="localhost",
    )
    assert response.status_code == 200, response.content
    authorization = parse_qs(urlsplit(response.json()["authorization_url"]).query)
    if provider_id == "openrouter":
        callback = urlsplit(authorization["callback_url"][0])
        state_value = parse_qs(callback.query)["state"][0]
    else:
        state_value = authorization["state"][0]
    return browser, state_value


def test_account_authorization_state_is_bound_single_use_and_verifier_not_in_db(
    identities, store, settings, monkeypatch
):
    from src.runtimes import provider_oauth

    owner, _ = identities["alice"]
    browser, state_value = oauth_browser(owner, settings)
    attempt = ProviderOAuthAttempt.objects.get(owner=owner)
    verifier = store[str(attempt.verifier_ref)].api_key.get_secret_value()
    assert verifier not in json.dumps(list(ProviderOAuthAttempt.objects.values()), default=str)
    assert state_value not in json.dumps(list(ProviderOAuthAttempt.objects.values()), default=str)
    exchanges = []

    async def exchange(code, pkce):
        assert pkce.get_secret_value() == verifier
        exchanges.append(code)
        return SecretStr(KEY)

    monkeypatch.setattr(provider_oauth, "exchange_openrouter_code", exchange)
    path = SESSION_BASE + "oauth/openrouter/callback/"
    response = browser.get(
        path, {"state": state_value, "code": "provider-code"}, HTTP_HOST="localhost"
    )
    assert response.status_code == 302 and "connection=" in response["Location"]
    assert response["Referrer-Policy"] == "no-referrer"
    assert KEY not in response["Location"]
    assert str(attempt.verifier_ref) not in store
    assert ProviderConnection.objects.get(owner=owner).auth_mode == "account"
    assert (
        browser.get(
            path, {"state": state_value, "code": "provider-code"}, HTTP_HOST="localhost"
        ).status_code
        == 302
    )
    assert exchanges == ["provider-code"] and ProviderConnection.objects.count() == 1


@pytest.mark.parametrize("different_session,expired", [(True, False), (False, True)])
def test_account_authorization_rejects_wrong_session_and_expiry(
    identities, store, settings, monkeypatch, different_session, expired
):
    from src.runtimes import provider_oauth

    owner, _ = identities["alice"]
    browser, state_value = oauth_browser(owner, settings)
    if expired:
        ProviderOAuthAttempt.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    if different_session:
        browser = Client()
        browser.force_login(owner)

    async def forbidden(*args):
        pytest.fail("Invalid callback must not exchange a code")

    monkeypatch.setattr(provider_oauth, "exchange_openrouter_code", forbidden)
    response = browser.get(
        SESSION_BASE + "oauth/openrouter/callback/",
        {"state": state_value, "code": "provider-code"},
        HTTP_HOST="localhost",
    )
    assert "invalid_account_callback" in response["Location"]
    assert not ProviderConnection.objects.exists()


def test_token_api_cannot_start_browser_account_authorization(identities, store):
    response = identities["alice"][1].post(BASE + "oauth/openrouter/start/", {}, format="json")
    assert response.status_code == 403
    assert not ProviderOAuthAttempt.objects.exists()


@pytest.mark.parametrize(
    "code", ["not_found", "rate_limited", "provider_unavailable", "access_denied"]
)
def test_new_model_or_transient_probe_failure_does_not_disable_verified_models(
    identities, store, monkeypatch, code
):
    from src.runtimes import providers

    client = identities["alice"][1]
    connection = create(client)
    patch_probe(monkeypatch)
    url = BASE + connection["id"] + "/test/"
    assert client.post(url, {"model": "good-model"}, format="json").status_code == 200

    async def failed(*args, **kwargs):
        raise ProviderRequestError(code, "The requested check failed safely.")

    monkeypatch.setattr(providers, "probe_connection", failed)
    assert client.post(url, {"model": "different-model"}, format="json").status_code == 400
    result = client.get(BASE + connection["id"] + "/").json()
    assert result["enabled"] is True and result["status"] == "connected"
    assert result["allowed_models"] == ["good-model"]


def test_connection_runtime_cannot_be_transferred_but_legacy_runtime_can(identities, store):
    from django.core.exceptions import ValidationError

    owner, client = identities["alice"]
    other, _ = identities["bob"]
    connection = create(client)
    runtime = LLMRuntime.objects.get(pk=connection["runtime_id"])
    runtime.owner = other
    with pytest.raises(ValidationError):
        runtime.save()
    runtime.refresh_from_db()
    assert runtime.owner_id == owner.pk
    legacy = LLMRuntime.objects.create(
        owner=owner, name="Legacy", secret_ref="configured-alias", allowed_models=["m"]
    )
    legacy.owner = other
    legacy.save()
    assert legacy.owner_id == other.pk


def test_connection_label_must_not_echo_primary_or_auxiliary_key(identities, store):
    response = identities["alice"][1].post(
        BASE,
        {
            "provider_id": "openai",
            "name": "Name " + KEY,
            "api_key": KEY,
        },
        format="json",
    )
    assert response.status_code == 400 and KEY not in response.content.decode()
    assert store == {} and not ProviderConnection.objects.exists()


def test_alibaba_approved_regional_endpoint_matches_runtime_validation(identities, store, settings):
    endpoint = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    settings.LLM_ALLOWED_BASE_URLS = [*settings.LLM_ALLOWED_BASE_URLS, endpoint]
    body = create(identities["alice"][1], provider_id="alibaba", base_url=endpoint)
    assert body["base_url"] == endpoint and body["enabled"] is False


def test_oauth_rejects_client_side_signed_cookie_sessions(identities, store, settings):
    user, _ = identities["alice"]
    settings.SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
    settings.DEBUG = True
    settings.LLM_OPENROUTER_CALLBACK_URL = (
        "http://localhost/console/api/provider-connections/oauth/openrouter/callback/"
    )
    browser = Client()
    browser.force_login(user)
    response = browser.post(
        SESSION_BASE + "oauth/openrouter/start/",
        "{}",
        content_type="application/json",
        HTTP_HOST="localhost",
    )
    assert response.status_code == 503 and store == {}
    assert not ProviderOAuthAttempt.objects.exists()


def test_oauth_attempts_are_bounded_and_expired_verifiers_are_erased(identities, store, settings):
    from src.runtimes.oauth_cleanup import cleanup_oauth_attempts

    user, _ = identities["alice"]
    browser, _ = oauth_browser(user, settings)
    original = ProviderOAuthAttempt.objects.get(owner=user)
    for index in range(4):
        ProviderOAuthAttempt.objects.create(
            owner=user,
            state_digest=f"state-{index}",
            session_digest="s",
            expires_at=timezone.now() + timedelta(minutes=10),
        )
    csrf = browser.get("/console/api/session/", HTTP_HOST="localhost").json()["csrf_token"]
    response = browser.post(
        SESSION_BASE + "oauth/openrouter/start/",
        "{}",
        content_type="application/json",
        HTTP_X_CSRFTOKEN=csrf,
        HTTP_HOST="localhost",
    )
    assert response.status_code == 429
    ProviderOAuthAttempt.objects.filter(pk=original.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert cleanup_oauth_attempts(apply=False)["eligible"] == 1
    assert str(original.verifier_ref) in store
    assert cleanup_oauth_attempts(apply=True)["deleted"] == 1
    assert str(original.verifier_ref) not in store
    original.refresh_from_db()
    assert original.verifier_deleted_at is not None
    assert cleanup_oauth_attempts(apply=True)["eligible"] == 0


def test_oauth_cleanup_retries_failures_and_preserves_recent_exchange(
    identities, store, monkeypatch
):
    from src.runtimes import oauth_cleanup

    user, _ = identities["alice"]
    recent = ProviderOAuthAttempt.objects.create(
        owner=user,
        state_digest="recent",
        session_digest="s",
        used_at=timezone.now(),
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    old = ProviderOAuthAttempt.objects.create(
        owner=user,
        state_digest="old",
        session_digest="s",
        used_at=timezone.now() - timedelta(minutes=20),
        expires_at=timezone.now() - timedelta(minutes=10),
    )

    async def failed(*args):
        raise RuntimeConfigurationError("secret backend unavailable")

    monkeypatch.setattr(oauth_cleanup, "delete_connection_secret", failed)
    result = oauth_cleanup.cleanup_oauth_attempts(apply=True)
    assert result == {"dry_run": False, "eligible": 1, "deleted": 0, "pending": 1}
    recent.refresh_from_db()
    old.refresh_from_db()
    assert recent.verifier_deleted_at is None and old.verifier_deleted_at is None


def test_oauth_state_cannot_cross_providers(identities, store, settings, monkeypatch):
    from src.runtimes import provider_oauth

    user, _ = identities["alice"]
    browser, state_value = oauth_browser(user, settings)

    async def forbidden(*args):
        pytest.fail("A state from another provider must not exchange")

    monkeypatch.setattr(provider_oauth, "exchange_huggingface_code", forbidden)
    response = browser.get(
        SESSION_BASE + "oauth/huggingface/callback/",
        {"state": state_value, "code": "code"},
        HTTP_HOST="localhost",
    )
    assert "invalid_account_callback" in response["Location"]
    assert ProviderOAuthAttempt.objects.get(owner=user).used_at is None


def test_huggingface_account_expiry_and_reauthorization_keep_runtime_identity(
    identities, store, settings, monkeypatch
):
    from src.runtimes import provider_oauth

    user, client = identities["alice"]
    expiration = timezone.now() + timedelta(hours=1)
    tokens = iter(["first-hf-access-token", "second-hf-access-token"])

    async def exchange(*args):
        return provider_oauth.AccountToken(
            access_token=SecretStr(next(tokens)), expires_at=expiration, scopes=("inference-api",)
        )

    monkeypatch.setattr(provider_oauth, "exchange_huggingface_code", exchange)
    browser, state_value = oauth_browser(user, settings, provider_id="huggingface")
    callback = SESSION_BASE + "oauth/huggingface/callback/"
    assert (
        "connection="
        in browser.get(callback, {"state": state_value, "code": "code"}, HTTP_HOST="localhost")[
            "Location"
        ]
    )
    connection = ProviderConnection.objects.get(owner=user)
    initial_id, runtime_id = connection.pk, connection.runtime_id
    assert connection.auth_mode == "account" and connection.credential_expires_at == expiration
    assert store[str(connection.pk)].expires_at == expiration
    ProviderConnection.objects.filter(pk=connection.pk).update(
        credential_expires_at=timezone.now() - timedelta(seconds=1)
    )
    result = client.get(BASE + str(connection.pk) + "/").json()
    assert result["requires_reauthorization"] is True and result["enabled"] is False
    response = client.post(BASE + str(connection.pk) + "/test/", {"model": "model"}, format="json")
    assert (
        response.status_code == 409 and response.json()["code"] == "account_authorization_expired"
    )
    browser, next_state = oauth_browser(
        user, settings, provider_id="huggingface", connection_id=str(connection.pk)
    )
    assert (
        "connection="
        in browser.get(
            callback, {"state": next_state, "code": "second-code"}, HTTP_HOST="localhost"
        )["Location"]
    )
    connection.refresh_from_db()
    assert (
        ProviderConnection.objects.count() == 1
        and connection.pk == initial_id
        and connection.runtime_id == runtime_id
    )
    assert connection.status == "unchecked" and connection.runtime.enabled is False
    assert store[str(connection.pk)].api_key.get_secret_value() == "second-hf-access-token"


def test_account_callback_does_not_overwrite_a_key_rotated_after_start(
    identities, store, settings, monkeypatch
):
    from src.runtimes import provider_oauth

    user, client = identities["alice"]
    connection = create(client, provider_id="openrouter")
    browser, state_value = oauth_browser(user, settings, connection_id=connection["id"])
    assert (
        client.post(
            BASE + connection["id"] + "/rotate-key/", {"api_key": "newer-manual-key"}, format="json"
        ).status_code
        == 200
    )

    async def exchange(*args):
        return SecretStr("late-account-key")

    monkeypatch.setattr(provider_oauth, "exchange_openrouter_code", exchange)
    response = browser.get(
        SESSION_BASE + "oauth/openrouter/callback/",
        {"state": state_value, "code": "late-code"},
        HTTP_HOST="localhost",
    )
    assert "account_auth_failed" in response["Location"]
    assert store[connection["id"]].api_key.get_secret_value() == "newer-manual-key"


@pytest.mark.postgresql
def test_concurrent_oauth_callbacks_exchange_once_under_postgresql_row_lock(
    identities, store, settings, monkeypatch
):
    import asyncio

    from src.runtimes import provider_oauth

    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locking")
    user, _ = identities["alice"]
    browser, state_value = oauth_browser(user, settings)
    exchanges = []

    async def exchange(code, verifier):
        exchanges.append(code)
        await asyncio.sleep(0.03)
        return SecretStr(KEY)

    monkeypatch.setattr(provider_oauth, "exchange_openrouter_code", exchange)

    def callback():
        client = Client()
        client.cookies = browser.cookies.copy()
        try:
            response = client.get(
                SESSION_BASE + "oauth/openrouter/callback/",
                {"state": state_value, "code": "same-code"},
                HTTP_HOST="localhost",
            )
            return response["Location"]
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        locations = list(executor.map(lambda _: callback(), range(2)))
    assert exchanges == ["same-code"]
    assert sum("connection=" in location for location in locations) == 1
    assert sum("invalid_account_callback" in location for location in locations) == 1
    assert ProviderConnection.objects.filter(owner=user).count() == 1


def interrupted_connection(client, *, age_seconds=360):
    body = create(client)
    operation = uuid.uuid4()
    ProviderConnection.objects.filter(pk=body["id"]).update(
        operation_id=operation,
        updated_at=timezone.now() - timedelta(seconds=age_seconds),
    )
    return ProviderConnection.objects.select_related("runtime").get(pk=body["id"]), operation


def test_recovery_dry_run_is_read_only_and_young_operation_is_refused(identities, store):
    from src.runtimes.connection_recovery import recover_connection_operation

    row, operation = interrupted_connection(identities["alice"][1], age_seconds=1)
    operator, _ = identities["staff"]
    revision = row.credential_revision
    result = recover_connection_operation(row.pk, operator)
    assert result["dry_run"] is True and result["eligible"] is False
    assert result["operation_id"] == str(operation)
    with pytest.raises(ValueError, match="five minutes"):
        recover_connection_operation(
            row.pk, operator, apply=True, confirm_process_stopped=True, operation_id=operation
        )
    row.refresh_from_db()
    assert row.operation_id == operation and row.credential_revision == revision


def test_recovery_requires_active_staff_process_confirmation_and_exact_operation(identities, store):
    from src.runtimes.connection_recovery import recover_connection_operation

    row, operation = interrupted_connection(identities["alice"][1])
    staff, _ = identities["staff"]
    for actor in (identities["alice"][0],):
        with pytest.raises(ValueError, match="active staff"):
            recover_connection_operation(row.pk, actor)
    with pytest.raises(ValueError, match="confirm-process-stopped"):
        recover_connection_operation(row.pk, staff, apply=True, operation_id=operation)
    with pytest.raises(ValueError, match="operation ID"):
        recover_connection_operation(
            row.pk, staff, apply=True, confirm_process_stopped=True, operation_id=uuid.uuid4()
        )
    staff.is_active = False
    staff.save(update_fields=["is_active"])
    with pytest.raises(ValueError, match="active staff"):
        recover_connection_operation(row.pk, staff)
    row.refresh_from_db()
    assert row.operation_id == operation


def test_recovery_command_keeps_runtime_disabled_and_requires_new_verification(identities, store):
    from io import StringIO

    from django.core.management import call_command

    row, operation = interrupted_connection(identities["alice"][1])
    LLMRuntime.objects.filter(pk=row.runtime_id).update(enabled=True)
    old_revision = row.credential_revision
    output = StringIO()
    call_command(
        "recover_provider_connection",
        connection_id=row.pk,
        operator=identities["staff"][0].username,
        apply=True,
        operation_id=operation,
        confirm_process_stopped=True,
        stdout=output,
    )
    result = json.loads(output.getvalue())
    assert result["recovered"] is True and result["runtime_enabled"] is False
    assert result["requires_verification"] is True and KEY not in output.getvalue()
    row.refresh_from_db()
    row.runtime.refresh_from_db()
    assert row.operation_id is None and row.credential_revision == old_revision + 1
    assert row.status == "unchecked" and row.runtime.enabled is False
    assert row.credential_hint == "" and row.verified_models == {}
    assert str(row.pk) in store


def test_recovery_fences_a_late_http_rotation_completion(identities, store, monkeypatch):
    from src.runtimes import connection_secrets
    from src.runtimes.connection_recovery import recover_connection_operation

    client = identities["alice"][1]
    body = create(client)
    operator, _ = identities["staff"]
    original_put = connection_secrets.put_connection_secret

    def recover_while_old_operation_finishes():
        current = ProviderConnection.objects.get(pk=body["id"])
        ProviderConnection.objects.filter(pk=current.pk).update(
            updated_at=timezone.now() - timedelta(minutes=6)
        )
        return recover_connection_operation(
            current.pk,
            operator,
            apply=True,
            confirm_process_stopped=True,
            operation_id=current.operation_id,
        )

    async def late_put(identifier, key, **kwargs):
        await sync_to_async(recover_while_old_operation_finishes, thread_sensitive=True)()
        return await original_put(identifier, key, **kwargs)

    monkeypatch.setattr(connection_secrets, "put_connection_secret", late_put)
    response = client.post(
        BASE + body["id"] + "/rotate-key/", {"api_key": "late-rotation-key"}, format="json"
    )
    assert response.status_code == 200
    row = ProviderConnection.objects.select_related("runtime").get(pk=body["id"])
    assert row.operation_id is None and row.runtime.enabled is False
    assert row.credential_revision == 3
    assert row.last_error_code == "recovery_requires_verification"
    assert row.credential_hint == "" and row.verified_models == {}


def test_recovery_keeps_busy_fence_until_key_deletion_finishes(identities, store, monkeypatch):
    from src.runtimes import connection_recovery

    client = identities["alice"][1]
    row, operation = interrupted_connection(client)
    original_delete = connection_recovery.delete_connection_secret
    interleaving = []

    async def delayed_delete(identifier):
        def attempted_rotation():
            response = client.post(
                BASE + str(row.pk) + "/rotate-key/",
                {"api_key": "blocked-concurrent-key"},
                format="json",
            )
            interleaving.append(response.status_code)

        await sync_to_async(attempted_rotation, thread_sensitive=True)()
        assert store[str(row.pk)].api_key.get_secret_value() == KEY
        await original_delete(identifier)

    monkeypatch.setattr(connection_recovery, "delete_connection_secret", delayed_delete)
    result = connection_recovery.recover_connection_operation(
        row.pk,
        identities["staff"][0],
        apply=True,
        confirm_process_stopped=True,
        operation_id=operation,
        delete_key=True,
    )
    assert interleaving == [409] and result["secret_cleanup_pending"] is False
    row.refresh_from_db()
    assert row.operation_id is None and row.status == "revoked" and str(row.pk) not in store
    assert (
        client.post(
            BASE + str(row.pk) + "/rotate-key/",
            {"api_key": "fresh-key-after-delete"},
            format="json",
        ).status_code
        == 200
    )
    assert store[str(row.pk)].api_key.get_secret_value() == "fresh-key-after-delete"


def test_failed_recovery_erasure_remains_disabled_and_blocks_rotation(
    identities, store, monkeypatch
):
    from src.runtimes import connection_recovery

    client = identities["alice"][1]
    row, operation = interrupted_connection(client)

    async def failed_delete(*args):
        raise RuntimeConfigurationError("Secret deletion could not be confirmed")

    monkeypatch.setattr(connection_recovery, "delete_connection_secret", failed_delete)
    result = connection_recovery.recover_connection_operation(
        row.pk,
        identities["staff"][0],
        apply=True,
        confirm_process_stopped=True,
        operation_id=operation,
        delete_key=True,
    )
    assert result["secret_cleanup_pending"] is True
    row.refresh_from_db()
    row.runtime.refresh_from_db()
    assert row.operation_id is not None and row.operation_id != operation
    assert row.runtime.enabled is False and row.status == "revoked"
    assert row.last_error_code == "secret_cleanup_pending"
    assert (
        client.post(
            BASE + str(row.pk) + "/rotate-key/", {"api_key": "unsafe-key"}, format="json"
        ).status_code
        == 409
    )


@pytest.mark.parametrize("action", ["rotate-key", "revoke"])
def test_unconfirmed_credential_mutation_stays_blocked_for_operator_reconciliation(
    identities, store, monkeypatch, action
):
    from src.runtimes import connection_secrets

    client = identities["alice"][1]
    body = create(client)

    async def uncertain(*args, **kwargs):
        raise RuntimeConfigurationError("The backend outcome is unconfirmed")

    if action == "rotate-key":
        monkeypatch.setattr(connection_secrets, "put_connection_secret", uncertain)
        payload = {"api_key": "uncertain-replacement-key"}
        expected_status = 503
    else:
        monkeypatch.setattr(connection_secrets, "delete_connection_secret", uncertain)
        payload = {}
        expected_status = 200
    response = client.post(BASE + body["id"] + "/" + action + "/", payload, format="json")
    assert response.status_code == expected_status
    row = ProviderConnection.objects.select_related("runtime").get(pk=body["id"])
    assert row.operation_id is not None and row.runtime.enabled is False
    assert (
        client.post(
            BASE + body["id"] + "/rotate-key/", {"api_key": "later-key"}, format="json"
        ).status_code
        == 409
    )
    assert (
        client.post(BASE + body["id"] + "/test/", {"model": "model"}, format="json").status_code
        == 409
    )
