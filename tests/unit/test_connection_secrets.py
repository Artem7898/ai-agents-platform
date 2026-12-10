"""Credentials remain outside the DB and cannot outlive a failed/rotated lease."""

import asyncio
import json
import os
import shutil
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from pydantic import SecretStr

from src.runtimes import connection_secrets as store
from src.runtimes.secret_contracts import RuntimeConfigurationError
from src.runtimes.secrets import (
    credential_is_current,
    resolve_runtime_credential,
    resolve_runtime_credential_async,
)


@pytest.fixture
def file_store(settings, tmp_path):
    settings.DEBUG = True
    settings.LLM_CONNECTION_SECRET_BACKEND = "file"
    settings.LLM_CONNECTION_SECRET_DIRECTORY = str(tmp_path / "vault")
    settings.LLM_CONNECTION_ENCRYPTION_KEYS = [SecretStr(Fernet.generate_key().decode())]
    return tmp_path / "vault"


async def test_ciphertext_only_on_disk_private_permissions_and_redacted_objects(file_store):
    identifier = uuid4()
    saved = await store.put_connection_secret(
        identifier, "sk-fictional-primary", headers={"x-portkey-virtual-key": "fictional-virtual"}
    )
    path = file_store / (identifier.hex + ".secret")
    raw = path.read_bytes()
    assert b"sk-fictional-primary" not in raw and b"fictional-virtual" not in raw
    assert "sk-fictional-primary" not in repr(saved)
    read = await store.read_connection_secret(identifier)
    assert read.api_key.get_secret_value() == "sk-fictional-primary"
    assert read.headers["x-portkey-virtual-key"].get_secret_value() == "fictional-virtual"
    assert saved.version == read.version
    if os.name == "posix":
        assert file_store.stat().st_mode & 0o777 == 0o700
        assert path.stat().st_mode & 0o777 == 0o600


async def test_resolver_rotates_one_coherent_key_and_headers_version(file_store):
    identifier = uuid4()
    alias = store.connection_secret_alias(identifier)
    await store.put_connection_secret(
        identifier, "old-key", headers={"x-portkey-virtual-key": "old-virtual"}
    )
    old = await resolve_runtime_credential_async("openai_compatible", alias)
    assert credential_is_current(old, "openai_compatible", alias)
    await store.put_connection_secret(
        identifier, "new-key", headers={"x-portkey-virtual-key": "new-virtual"}
    )
    assert not credential_is_current(old, "openai_compatible", alias)
    current = await resolve_runtime_credential_async("openai_compatible", alias)
    assert current.value.get_secret_value() == "new-key"
    assert current.headers["x-portkey-virtual-key"].get_secret_value() == "new-virtual"
    assert current._version != old._version
    assert credential_is_current(current, "openai_compatible", alias)
    await store.delete_connection_secret(identifier)
    assert not credential_is_current(current, "openai_compatible", alias)
    with pytest.raises(RuntimeConfigurationError):
        await resolve_runtime_credential_async("openai_compatible", alias)


async def test_next_lease_reads_rotation_by_another_process(file_store):
    identifier = uuid4()
    alias = store.connection_secret_alias(identifier)
    await store.put_connection_secret(identifier, "old-key")
    old = await resolve_runtime_credential_async("openai_compatible", alias)
    # Bypass the local generation table, as an independent web process would.
    await asyncio.to_thread(
        store._file_operation,
        "write",
        identifier.hex,
        store._payload(identifier.hex, "other-process-key", {}),
    )
    new = await resolve_runtime_credential_async("openai_compatible", alias)
    assert new.value.get_secret_value() == "other-process-key"
    assert not credential_is_current(old, "openai_compatible", alias)


async def test_parallel_reads_of_same_version_all_succeed(file_store):
    identifier = uuid4()
    await store.put_connection_secret(identifier, "same-key")
    results = await asyncio.gather(*(store.read_connection_secret(identifier) for _ in range(8)))
    assert len({result.version for result in results}) == 1


async def test_cancelled_write_finishes_before_compensating_delete(file_store, monkeypatch):
    original = store._file_operation
    started, proceed = threading.Event(), threading.Event()

    def blocked(operation, identifier, payload):
        if operation == "write":
            started.set()
            assert proceed.wait(3)
        return original(operation, identifier, payload)

    monkeypatch.setattr(store, "_file_operation", blocked)
    identifier = uuid4()
    pending = asyncio.create_task(store.put_connection_secret(identifier, "cancelled-key"))
    assert await asyncio.to_thread(started.wait, 2)
    pending.cancel()
    await asyncio.sleep(0)
    assert not pending.done()
    proceed.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert (file_store / (identifier.hex + ".secret")).exists()
    await store.delete_connection_secret(identifier)
    assert not (file_store / (identifier.hex + ".secret")).exists()


async def test_delayed_old_read_cannot_override_new_rotation(file_store, monkeypatch):
    identifier = uuid4()
    await store.put_connection_secret(
        identifier, "old-key", headers={"x-portkey-virtual-key": "old-virtual"}
    )
    original = store._operate
    started, proceed = asyncio.Event(), asyncio.Event()
    delayed = True

    async def operate(operation, identity, payload=None):
        nonlocal delayed
        if operation == "read" and delayed:
            delayed = False
            result = await original(operation, identity, payload)
            started.set()
            await proceed.wait()
            return result
        return await original(operation, identity, payload)

    monkeypatch.setattr(store, "_operate", operate)
    old_read = asyncio.create_task(store.read_connection_secret(identifier))
    await started.wait()
    newest = await store.put_connection_secret(
        identifier, "new-key", headers={"x-portkey-virtual-key": "new-virtual"}
    )
    proceed.set()
    retried = await old_read
    assert retried.version == newest.version
    assert retried.api_key.get_secret_value() == "new-key"
    assert retried.headers["x-portkey-virtual-key"].get_secret_value() == "new-virtual"
    assert (await store.read_connection_secret(identifier)).version == newest.version


async def test_encryption_key_ring_rewraps_without_plaintext(file_store, settings):
    identifier = uuid4()
    old_key = settings.LLM_CONNECTION_ENCRYPTION_KEYS[0]
    new_key = SecretStr(Fernet.generate_key().decode())
    await store.put_connection_secret(identifier, "rotatable-key")
    settings.LLM_CONNECTION_ENCRYPTION_KEYS = [new_key, old_key]
    assert (
        await store.read_connection_secret(identifier)
    ).api_key.get_secret_value() == "rotatable-key"
    await store.put_connection_secret(identifier, "rotatable-key")
    settings.LLM_CONNECTION_ENCRYPTION_KEYS = [old_key]
    with pytest.raises(RuntimeConfigurationError):
        await store.read_connection_secret(identifier)
    settings.LLM_CONNECTION_ENCRYPTION_KEYS = [new_key]
    assert (
        await store.read_connection_secret(identifier)
    ).api_key.get_secret_value() == "rotatable-key"


async def test_ciphertext_is_bound_to_its_connection_identity(file_store):
    first, second = uuid4(), uuid4()
    await store.put_connection_secret(first, "first-owner-key")
    shutil.copyfile(file_store / (first.hex + ".secret"), file_store / (second.hex + ".secret"))
    if os.name == "posix":
        (file_store / (second.hex + ".secret")).chmod(0o600)
    with pytest.raises(RuntimeConfigurationError):
        await store.read_connection_secret(second)


@pytest.mark.parametrize("source", ["env", "external"])
async def test_generated_uuid_alias_never_falls_back_to_legacy_binding(source, settings):
    alias = store.connection_secret_alias(uuid4())
    settings.LLM_CONNECTION_SECRET_BACKEND = "disabled"
    settings.LLM_RUNTIME_SECRETS = {alias: SecretStr("must-not-be-used")}
    settings.LLM_SECRET_BINDINGS = (
        {alias: {"backend": "vault", "path": "legacy", "field": "api_key"}}
        if source == "external"
        else {}
    )
    with pytest.raises(RuntimeConfigurationError):
        resolve_runtime_credential("openai", alias)
    with pytest.raises(RuntimeConfigurationError):
        await resolve_runtime_credential_async("openai", alias)


async def test_explicit_legacy_conn_name_preserves_environment_resolution(settings):
    settings.LLM_CONNECTION_SECRET_BACKEND = "disabled"
    settings.LLM_RUNTIME_SECRETS = {"conn.openai": SecretStr("legacy-configured-key")}
    assert not store.is_connection_alias("conn.openai")
    sync = resolve_runtime_credential("openai", "conn.openai")
    resolved = await resolve_runtime_credential_async("openai", "conn.openai")
    assert sync.value.get_secret_value() == "legacy-configured-key"
    assert resolved.value.get_secret_value() == "legacy-configured-key"


async def test_explicit_legacy_conn_name_preserves_external_resolution(settings, monkeypatch):
    import src.runtimes.secrets as resolver
    from src.runtimes.secret_contracts import FetchedSecret

    settings.LLM_CONNECTION_SECRET_BACKEND = "disabled"
    settings.LLM_SECRET_BINDINGS = {
        "conn.openai": {"backend": "vault", "path": "legacy", "field": "api_key"}
    }

    class Provider:
        async def fetch(self, alias, binding):
            assert alias == "conn.openai" and binding["path"] == "legacy"
            return FetchedSecret(value=SecretStr("legacy-vault-key"), version="1")

        async def close(self):
            pass

    monkeypatch.setattr(resolver, "_create_provider", lambda backend: Provider())
    try:
        resolved = await resolve_runtime_credential_async("openai", "conn.openai")
        assert resolved.value.get_secret_value() == "legacy-vault-key"
    finally:
        await resolver.close_runtime_secret_resolvers()


@pytest.mark.parametrize("alias", ["conn.invalid", "conn." + "f" * 31])
async def test_unconfigured_non_uuid_alias_does_not_use_global_key(alias, settings):
    settings.OPENAI_API_KEY = "global-key-must-not-be-used"
    settings.LLM_RUNTIME_SECRETS = {}
    settings.LLM_SECRET_BINDINGS = {}
    with pytest.raises(RuntimeConfigurationError):
        await resolve_runtime_credential_async("openai", alias)


@pytest.mark.parametrize(
    "backend,debug", [("disabled", True), ("file", False), ("unexpected", True)]
)
async def test_disabled_or_insecure_backend_fails_closed(settings, tmp_path, backend, debug):
    settings.DEBUG = debug
    settings.LLM_CONNECTION_SECRET_BACKEND = backend
    settings.LLM_CONNECTION_SECRET_DIRECTORY = str(tmp_path / "not-created")
    with pytest.raises(RuntimeConfigurationError):
        await store.put_connection_secret(uuid4(), "never-plaintext")
    assert not (tmp_path / "not-created").exists()


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "override"},
        {"Host": "attacker.test"},
        {"x-portkey-virtual-key": "key\r\nInjected: true"},
        {"X-Portkey-Virtual-Key": "one", "x-portkey-virtual-key": "two"},
    ],
)
async def test_unapproved_or_injected_headers_are_rejected(file_store, headers):
    with pytest.raises(RuntimeConfigurationError):
        await store.put_connection_secret(uuid4(), "primary", headers=headers)
    assert not file_store.exists()


async def test_size_and_secret_errors_do_not_echo_values(file_store):
    sensitive = "private-value" * 2000
    with pytest.raises(RuntimeConfigurationError) as caught:
        await store.put_connection_secret(uuid4(), sensitive)
    assert sensitive not in str(caught.value)
    assert not file_store.exists()


async def test_symlink_target_is_never_followed(file_store, tmp_path):
    if not hasattr(os, "symlink"):
        pytest.skip("Symlinks unavailable")
    identifier = uuid4()
    file_store.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.write_text("unchanged")
    target = file_store / (identifier.hex + ".secret")
    try:
        target.symlink_to(outside)
    except OSError:
        pytest.skip("Symlink permission unavailable")
    for operation in (
        store.read_connection_secret(identifier),
        store.put_connection_secret(identifier, "private"),
        store.delete_connection_secret(identifier),
    ):
        with pytest.raises(RuntimeConfigurationError):
            await operation
    assert outside.read_text() == "unchanged"


async def test_vault_directory_cannot_be_public(file_store, settings):
    settings.MEDIA_ROOT = str(file_store.parent)
    with pytest.raises(RuntimeConfigurationError):
        await store.put_connection_secret(uuid4(), "private")
    assert not file_store.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission invariant")
async def test_loose_permissions_fail_closed(file_store):
    identifier = uuid4()
    await store.put_connection_secret(identifier, "private")
    target = file_store / (identifier.hex + ".secret")
    target.chmod(0o644)
    with pytest.raises(RuntimeConfigurationError):
        await store.read_connection_secret(identifier)
    target.chmod(0o600)
    file_store.chmod(0o755)
    with pytest.raises(RuntimeConfigurationError):
        await store.read_connection_secret(identifier)


async def test_vault_kv_write_read_purge_use_only_fixed_namespace(settings):
    settings.DEBUG = False
    settings.LLM_CONNECTION_SECRET_BACKEND = "vault"
    settings.LLM_CONNECTION_SECRET_PREFIX = "service/connections"
    settings.LLM_VAULT_URL = "https://vault.example"
    settings.LLM_VAULT_MOUNT = "secret"
    settings.LLM_VAULT_TOKEN = SecretStr("bootstrap-test-token")
    settings.LLM_VAULT_TOKEN_FILE = None
    identifier = uuid4()
    address = f"https://vault.example/v1/secret/data/service/connections/{identifier.hex}"
    payload = None

    def write(request):
        nonlocal payload
        assert request.headers["X-Vault-Token"] == "bootstrap-test-token"
        payload = json.loads(request.content)["data"]["value"]
        return httpx.Response(200, json={"data": {"version": 1}})

    def read(request):
        return httpx.Response(
            200,
            json={
                "data": {
                    "data": {"value": payload},
                    "metadata": {"version": 1, "destroyed": False, "deletion_time": ""},
                }
            },
        )

    with respx.mock(assert_all_called=True) as router:
        router.post(address).mock(side_effect=write)
        router.get(address).mock(side_effect=read)
        router.delete(address.replace("/data/", "/metadata/")).respond(204)
        saved = await store.put_connection_secret(identifier, "vault-user-key")
        current = await store.read_connection_secret(identifier)
        assert saved.version == current.version
        assert current.api_key.get_secret_value() == "vault-user-key"
        await store.delete_connection_secret(identifier)


@pytest.mark.parametrize("status", [301, 403, 500])
async def test_vault_errors_never_echo_provider_body(settings, status):
    settings.LLM_CONNECTION_SECRET_BACKEND = "vault"
    settings.LLM_VAULT_URL = "https://vault.example"
    settings.LLM_VAULT_TOKEN = SecretStr("bootstrap-test-token")
    settings.LLM_VAULT_TOKEN_FILE = None
    with respx.mock() as router:
        router.post(url__regex=r"https://vault.example/.*").respond(
            status,
            text="bootstrap-test-token private-user-key vendor-error",
            headers={"Location": "https://attacker.example"},
        )
        with pytest.raises(RuntimeConfigurationError) as caught:
            await store.put_connection_secret(uuid4(), "private-user-key")
        assert "private-user-key" not in str(caught.value)
        assert "bootstrap-test-token" not in str(caught.value)


class AwsError(Exception):
    def __init__(self, code):
        super().__init__("private-vendor-message")
        self.response = {"Error": {"Code": code}}


async def test_aws_create_rotate_read_and_purge(settings, monkeypatch):
    import src.runtimes.aws_secrets as aws

    settings.LLM_CONNECTION_SECRET_BACKEND = "aws"
    settings.LLM_CONNECTION_SECRET_PREFIX = "service/connections"
    records = {}

    def create(**kwargs):
        if kwargs["Name"] in records:
            raise AwsError("ResourceExistsException")
        records[kwargs["Name"]] = (kwargs["SecretString"], kwargs["ClientRequestToken"])
        return {"VersionId": kwargs["ClientRequestToken"]}

    def update(**kwargs):
        records[kwargs["SecretId"]] = (kwargs["SecretString"], kwargs["ClientRequestToken"])
        return {"VersionId": kwargs["ClientRequestToken"]}

    def get(**kwargs):
        assert kwargs["VersionStage"] == "AWSCURRENT"
        raw, version = records[kwargs["SecretId"]]
        return {"SecretString": raw, "VersionId": version, "VersionStages": ["AWSCURRENT"]}

    def delete(**kwargs):
        assert kwargs["ForceDeleteWithoutRecovery"] is True
        records.pop(kwargs["SecretId"], None)

    client = SimpleNamespace(
        create_secret=Mock(side_effect=create),
        put_secret_value=Mock(side_effect=update),
        get_secret_value=Mock(side_effect=get),
        delete_secret=Mock(side_effect=delete),
        close=Mock(),
    )
    monkeypatch.setattr(aws, "_create_client", lambda *args: client)
    identifier = uuid4()
    await store.put_connection_secret(identifier, "first")
    assert (await store.read_connection_secret(identifier)).api_key.get_secret_value() == "first"
    await store.put_connection_secret(identifier, "second")
    assert (await store.read_connection_secret(identifier)).api_key.get_secret_value() == "second"
    assert set(records) == {"service/connections/" + identifier.hex}
    await store.delete_connection_secret(identifier)
    assert not records and client.close.call_count == 5


async def test_aws_denial_never_falls_back_to_local_key(settings, monkeypatch):
    import src.runtimes.aws_secrets as aws

    settings.LLM_CONNECTION_SECRET_BACKEND = "aws"
    client = SimpleNamespace(
        create_secret=Mock(side_effect=AwsError("AccessDeniedException")), close=Mock()
    )
    monkeypatch.setattr(aws, "_create_client", lambda *args: client)
    with pytest.raises(RuntimeConfigurationError) as caught:
        await store.put_connection_secret(uuid4(), "private-user-key")
    assert "private" not in str(caught.value)
    client.close.assert_called_once()


async def test_gcp_create_rotate_crc_read_and_delete(settings, monkeypatch):
    import src.runtimes.gcp_secrets as gcp

    AlreadyExists = pytest.importorskip("google.api_core.exceptions").AlreadyExists

    settings.LLM_CONNECTION_SECRET_BACKEND = "gcp"
    settings.LLM_CONNECTION_SECRET_PREFIX = "service/connections"
    settings.LLM_GCP_PROJECT = "123456789012"
    data = None
    version = 0
    created = False

    def create(*, request, timeout, retry):
        nonlocal created
        assert retry is None
        if created:
            raise AlreadyExists("exists")
        created = True

    def add(*, request, timeout, retry):
        nonlocal data, version
        assert retry is None
        data = request["payload"]["data"]
        assert request["payload"]["data_crc32c"] == gcp._checksum(data)
        version += 1
        return SimpleNamespace(name=request["parent"] + f"/versions/{version}")

    def access(*, request, timeout, retry):
        assert retry is None
        return SimpleNamespace(
            name=request["name"].replace("latest", str(version)),
            payload=SimpleNamespace(data=data, data_crc32c=gcp._checksum(data)),
        )

    client = SimpleNamespace(
        create_secret=Mock(side_effect=create),
        add_secret_version=Mock(side_effect=add),
        access_secret_version=Mock(side_effect=access),
        delete_secret=Mock(),
        close=Mock(),
    )
    monkeypatch.setattr(gcp, "_create_client", lambda: client)
    identifier = uuid4()
    await store.put_connection_secret(identifier, "first")
    assert (await store.read_connection_secret(identifier)).api_key.get_secret_value() == "first"
    await store.put_connection_secret(identifier, "second")
    assert (await store.read_connection_secret(identifier)).api_key.get_secret_value() == "second"
    await store.delete_connection_secret(identifier)
    client.delete_secret.assert_called_once_with(
        request={"name": f"projects/123456789012/secrets/service-connections-{identifier.hex}"},
        timeout=5.0,
        retry=None,
    )
    assert client.close.call_count == 5


def test_configured_check_never_creates_local_vault(file_store):
    assert store.connection_secret_store_configured()
    assert not file_store.exists()


def test_configured_check_rejects_production_file_and_missing_keys(file_store, settings):
    settings.DEBUG = False
    assert not store.connection_secret_store_configured()
    settings.DEBUG = True
    settings.LLM_CONNECTION_ENCRYPTION_KEYS = []
    assert not store.connection_secret_store_configured()


def test_configured_check_rejects_missing_vault_credentials(settings):
    settings.LLM_CONNECTION_SECRET_BACKEND = "vault"
    settings.LLM_VAULT_URL = "https://vault.example"
    settings.LLM_VAULT_TOKEN = None
    settings.LLM_VAULT_TOKEN_FILE = None
    assert not store.connection_secret_store_configured()
    settings.LLM_VAULT_TOKEN = SecretStr("bootstrap")
    assert store.connection_secret_store_configured()


async def test_django_signing_key_cannot_double_as_vault_master_key(file_store, settings):
    settings.SECRET_KEY = settings.LLM_CONNECTION_ENCRYPTION_KEYS[0].get_secret_value()
    assert not store.connection_secret_store_configured()
    with pytest.raises(RuntimeConfigurationError):
        await store.put_connection_secret(uuid4(), "private")
    assert not file_store.exists()


async def test_configuration_change_during_read_fails_closed(file_store, settings, monkeypatch):
    identifier = uuid4()
    await store.put_connection_secret(identifier, "private")
    original = store._operate

    async def changing(*args):
        result = await original(*args)
        settings.LLM_CONNECTION_SECRET_PREFIX = "different/namespace"
        return result

    monkeypatch.setattr(store, "_operate", changing)
    with pytest.raises(RuntimeConfigurationError):
        await store.read_connection_secret(identifier)


async def test_secret_directory_symlink_is_rejected(file_store, tmp_path, settings):
    target = tmp_path / "actual-vault"
    target.mkdir(mode=0o700)
    try:
        file_store.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink permission unavailable")
    assert not store.connection_secret_store_configured()
    with pytest.raises(RuntimeConfigurationError):
        await store.put_connection_secret(uuid4(), "private")
    assert not list(target.iterdir())


async def test_oauth_token_expiry_blocks_read_and_cached_client_lease(file_store, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current

    current = Clock(2030, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(store, "datetime", Clock)
    identifier = uuid4()
    alias = store.connection_secret_alias(identifier)
    expiry = current + timedelta(minutes=5)
    saved = await store.put_connection_secret(identifier, "oauth-token", expires_at=expiry)
    assert saved.expires_at == expiry
    credential = await resolve_runtime_credential_async("openai_compatible", alias)
    assert credential_is_current(credential, "openai_compatible", alias)
    current += timedelta(minutes=5)
    assert not credential_is_current(credential, "openai_compatible", alias)
    with pytest.raises(RuntimeConfigurationError):
        await store.read_connection_secret(identifier)
    with pytest.raises(RuntimeConfigurationError):
        await resolve_runtime_credential_async("openai_compatible", alias)


@pytest.mark.parametrize("expiry", [datetime(2020, 1, 1, tzinfo=UTC), datetime(2030, 1, 1)])
async def test_expired_and_naive_authorization_cannot_be_stored(file_store, expiry):
    with pytest.raises(RuntimeConfigurationError):
        await store.put_connection_secret(uuid4(), "oauth-token", expires_at=expiry)
    assert not file_store.exists()


async def test_existing_payload_without_expiry_is_backwards_compatible(file_store):
    identifier = uuid4()
    payload = json.loads(store._payload(identifier.hex, "existing-byok-key", {}))
    payload.pop("expires_at")
    await asyncio.to_thread(store._file_operation, "write", identifier.hex, json.dumps(payload))
    result = await store.read_connection_secret(identifier)
    assert result.api_key.get_secret_value() == "existing-byok-key"
    assert result.expires_at is None


async def test_real_secret_resolver_and_sdk_lease_preserve_oauth_deadline(file_store, settings):
    from src.runtimes.clients import RuntimeClientPool
    from src.runtimes.schemas import RuntimeCapabilities, RuntimeSpec

    identifier = uuid4()
    expiry = datetime.now(UTC) + timedelta(hours=1)
    alias = store.connection_secret_alias(identifier)
    await store.put_connection_secret(identifier, "fictional-oauth-token", expires_at=expiry)
    credential = await resolve_runtime_credential_async("openai_compatible", alias)
    assert credential.expires_at == expiry
    runtime = RuntimeSpec(
        id=str(identifier),
        owner_id="1",
        name="OAuth deadline",
        profile="openai_compatible",
        base_url="https://api.openai.com/v1",
        secret_ref=alias,
        allowed_models=("model",),
        capabilities=RuntimeCapabilities(),
        revision=1,
    )
    settings.LLM_ALLOWED_BASE_URLS = ["https://api.openai.com/v1"]
    pool = RuntimeClientPool()
    try:
        async with pool.lease(runtime) as client:
            assert getattr(client, "_platform_credential_expires_at") == expiry
            assert client.api_key == "fictional-oauth-token"
    finally:
        await pool.close()
