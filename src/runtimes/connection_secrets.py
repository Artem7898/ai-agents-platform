"""Writable connection secrets, outside the application database.

The file backend is encrypted and development-only. Production writes use a
dedicated namespace in Vault KV v2, AWS Secrets Manager, or Google Secret Manager.
Neither an unavailable backend nor a malformed connection alias falls back to an
environment key. Each lease obtains one coherent key/header version.
"""

import asyncio
import hashlib
import importlib.util
import json
import os
import re
import stat
import threading
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings
from pydantic import SecretStr

from .secret_contracts import RuntimeConfigurationError, validate_secret_value

_ALIAS = re.compile(r"^conn\.([0-9a-f]{32})$")
_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HEADERS = frozenset({"x-portkey-virtual-key"})
_MAX_PAYLOAD = 16_384
_MAX_FILE = 65_536
_VERSIONS: OrderedDict[str, tuple[int, str | None, datetime | None]] = OrderedDict()
_LOCK = threading.Lock()
_GENERATION = 0


class _ConnectionSecretChanged(RuntimeConfigurationError):
    pass


@dataclass(frozen=True, repr=False)
class ConnectionSecret:
    api_key: SecretStr = field(repr=False)
    headers: dict[str, SecretStr] = field(default_factory=dict, repr=False)
    version: str = field(default="", repr=False)
    expires_at: datetime | None = field(default=None, repr=False)


def _unavailable() -> RuntimeConfigurationError:
    return RuntimeConfigurationError("The connection secret is unavailable")


def _invalid_configuration() -> RuntimeConfigurationError:
    return RuntimeConfigurationError("The connection secret store is not configured securely")


def _identifier(value: UUID | str) -> str:
    try:
        return UUID(str(value)).hex
    except (ValueError, TypeError, AttributeError):
        raise RuntimeConfigurationError("Invalid connection secret identity") from None


def connection_secret_alias(connection_id: UUID | str) -> str:
    return "conn." + _identifier(connection_id)


def connection_id_from_alias(alias: str) -> UUID:
    match = _ALIAS.fullmatch(alias) if isinstance(alias, str) else None
    if match is None:
        raise RuntimeConfigurationError("Invalid connection secret alias")
    return UUID(hex=match[1])


def is_connection_alias(alias: str | None) -> TypeGuard[str]:
    # Only generated UUID aliases are reserved. Existing operator-configured
    # names such as conn.openai retain their original env/Secret Manager meaning.
    return isinstance(alias, str) and _ALIAS.fullmatch(alias) is not None


def _value(value: SecretStr | str) -> SecretStr:
    return validate_secret_value(
        value.get_secret_value() if isinstance(value, SecretStr) else value
    )


def _expiry(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError
        result = value.astimezone(UTC)
        if result <= datetime.now(UTC):
            raise ValueError
        return result
    except Exception:
        raise RuntimeConfigurationError(
            "The connection authorization is expired or invalid; reconnect the account"
        ) from None


def _payload(
    connection_id: str,
    api_key: SecretStr | str,
    headers: Any,
    expires_at: datetime | None = None,
) -> str:
    if headers is None:
        headers = {}
    if not isinstance(headers, dict) or len(headers) > len(_HEADERS):
        raise RuntimeConfigurationError("Invalid connection secret headers")
    normalized = {}
    for name, value in headers.items():
        if not isinstance(name, str) or name.lower() not in _HEADERS:
            raise RuntimeConfigurationError("Invalid connection secret headers")
        name = name.lower()
        if name in normalized:
            raise RuntimeConfigurationError("Invalid connection secret headers")
        normalized[name] = _value(value).get_secret_value()
    expiry = _expiry(expires_at)
    encoded = json.dumps(
        {
            "id": connection_id,
            "api_key": _value(api_key).get_secret_value(),
            "headers": normalized,
            "version": uuid4().hex,
            "expires_at": expiry.isoformat() if expiry is not None else None,
        },
        ensure_ascii=True,
        separators=(",", ":"),
    )
    if len(encoded.encode()) > _MAX_PAYLOAD:
        raise RuntimeConfigurationError("The connection secret is too large")
    return encoded


def _object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate field")
        result[name] = value
    return result


def _decode(connection_id: str, raw: str, external_version: str) -> ConnectionSecret:
    try:
        if not isinstance(raw, str) or len(raw.encode()) > _MAX_PAYLOAD:
            raise ValueError
        payload = json.loads(raw, object_pairs_hook=_object)
        if (
            not isinstance(payload, dict)
            or set(payload)
            not in (
                {"id", "api_key", "headers", "version"},
                {"id", "api_key", "headers", "version", "expires_at"},
            )
            or payload["id"] != connection_id
            or not isinstance(payload["version"], str)
            or re.fullmatch(r"[0-9a-f]{32}", payload["version"]) is None
        ):
            raise ValueError
        # Reuse the write validator, but keep the stored version unchanged.
        expiry = _expiry(payload.get("expires_at"))
        _payload(connection_id, payload["api_key"], payload["headers"], expiry)
        fingerprint = hashlib.sha256((raw + "\0" + external_version).encode()).hexdigest()
        return ConnectionSecret(
            api_key=_value(payload["api_key"]),
            headers={name: _value(value) for name, value in payload["headers"].items()},
            version=fingerprint,
            expires_at=expiry,
        )
    except Exception:
        raise _unavailable() from None


def _configuration_fingerprint() -> str:
    names = (
        "LLM_CONNECTION_SECRET_BACKEND",
        "LLM_CONNECTION_SECRET_DIRECTORY",
        "LLM_CONNECTION_ENCRYPTION_KEYS",
        "LLM_CONNECTION_SECRET_PREFIX",
        "LLM_VAULT_URL",
        "LLM_VAULT_MOUNT",
        "LLM_VAULT_NAMESPACE",
        "LLM_VAULT_TOKEN",
        "LLM_VAULT_TOKEN_FILE",
        "LLM_AWS_REGION",
        "LLM_GCP_PROJECT",
        "DEBUG",
    )

    def normalize(value):
        if isinstance(value, SecretStr):
            return hashlib.sha256(value.get_secret_value().encode()).hexdigest()
        if isinstance(value, (list, tuple)):
            return [normalize(item) for item in value]
        return value

    return hashlib.sha256(
        json.dumps(
            {name: normalize(getattr(settings, name, None)) for name in names},
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()


def _begin(alias: str, *, invalidate: bool = False) -> int:
    global _GENERATION
    with _LOCK:
        _GENERATION += 1
        generation = _GENERATION
        if invalidate:
            _VERSIONS[alias] = (generation, None, None)
            _VERSIONS.move_to_end(alias)
            while len(_VERSIONS) > 1024:
                _VERSIONS.popitem(last=False)
        return generation


def _remember(alias: str, generation: int, value: ConnectionSecret, scope: str) -> ConnectionSecret:
    version = hashlib.sha256((value.version + scope).encode()).hexdigest()
    with _LOCK:
        latest = _VERSIONS.get(alias)
        if latest is not None and latest[0] > generation and latest[1] != version:
            raise _ConnectionSecretChanged("Connection credential changed before dispatch")
        if latest is None or latest[0] <= generation:
            _VERSIONS[alias] = (generation, version, value.expires_at)
            _VERSIONS.move_to_end(alias)
            while len(_VERSIONS) > 1024:
                _VERSIONS.popitem(last=False)
    return ConnectionSecret(
        api_key=value.api_key, headers=value.headers, version=version, expires_at=value.expires_at
    )


def connection_credential_is_current(alias: str, version: str, scope: str) -> bool:
    try:
        connection_id_from_alias(alias)
        with _LOCK:
            current = _VERSIONS.get(alias)
        return bool(
            current
            and current[1] == version
            and scope == _configuration_fingerprint()
            and (current[2] is None or datetime.now(UTC) < current[2])
        )
    except Exception:
        return False


def connection_configuration_scope() -> str:
    return _configuration_fingerprint()


def _backend() -> str:
    backend = getattr(settings, "LLM_CONNECTION_SECRET_BACKEND", "disabled")
    if backend not in {"file", "vault", "aws", "gcp"}:
        raise _invalid_configuration()
    if backend == "file" and not settings.DEBUG:
        raise _invalid_configuration()
    return backend


def _prefix() -> str:
    value = getattr(settings, "LLM_CONNECTION_SECRET_PREFIX", "ai-agents/connections")
    if (
        not isinstance(value, str)
        or len(value) > 128
        or any(_SEGMENT.fullmatch(segment) is None for segment in value.split("/"))
    ):
        raise _invalid_configuration()
    return value


def _fernet() -> MultiFernet:
    keys = getattr(settings, "LLM_CONNECTION_ENCRYPTION_KEYS", [])
    if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= 8:
        raise _invalid_configuration()
    try:
        raw = [key.get_secret_value() if isinstance(key, SecretStr) else key for key in keys]
        if any(not isinstance(key, str) or key == settings.SECRET_KEY for key in raw) or len(
            set(raw)
        ) != len(raw):
            raise ValueError
        return MultiFernet([Fernet(key.encode("ascii")) for key in raw])
    except Exception:
        raise _invalid_configuration() from None


def _file_root(*, create: bool = True) -> Path:
    configured = getattr(settings, "LLM_CONNECTION_SECRET_DIRECTORY", "")
    if not isinstance(configured, (str, Path)) or not configured or "\x00" in str(configured):
        raise _invalid_configuration()
    path = Path(configured)
    if not path.is_absolute():
        path = Path(settings.BASE_DIR) / path
    path = path.absolute()
    try:
        for component in (path, *path.parents):
            if component.is_symlink():
                raise _invalid_configuration()
        path = path.resolve(strict=False)
        for name in ("STATIC_ROOT", "MEDIA_ROOT"):
            public = getattr(settings, name, None)
            if public and path.is_relative_to(Path(public).resolve(strict=False)):
                raise _invalid_configuration()
        if path.is_relative_to(Path(settings.BASE_DIR) / "src" / "console" / "static"):
            raise _invalid_configuration()
        if create:
            path.mkdir(parents=True, mode=0o700, exist_ok=True)
        elif not path.exists():
            return path
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise _invalid_configuration()
        if os.name == "posix" and (info.st_mode & 0o077 or info.st_uid != os.getuid()):
            raise _invalid_configuration()
        return path
    except RuntimeConfigurationError:
        raise
    except Exception:
        raise _invalid_configuration() from None


def _file_operation(operation: str, connection_id: str, payload: str | None) -> tuple[str, str]:
    crypto = _fernet() if operation != "delete" else None
    root = _file_root()
    target = root / (connection_id + ".secret")
    temporary = root / ("." + uuid4().hex + ".tmp")
    descriptor = None
    try:
        if target.is_symlink():
            raise _unavailable()
        if operation == "read":
            descriptor = os.open(
                target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            )
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE:
                raise _unavailable()
            if os.name == "posix" and (info.st_mode & 0o077 or info.st_uid != os.getuid()):
                raise _unavailable()
            with os.fdopen(descriptor, "rb", closefd=False) as file:
                raw = file.read(_MAX_FILE + 1)
            if len(raw) > _MAX_FILE:
                raise _unavailable()
            assert crypto is not None
            return crypto.decrypt(raw).decode("ascii"), hashlib.sha256(raw).hexdigest()
        if operation == "delete":
            if target.exists() and not target.is_file():
                raise _unavailable()
            target.unlink(missing_ok=True)
            return "", ""
        assert payload is not None
        assert crypto is not None
        sealed = crypto.encrypt(payload.encode("ascii"))
        descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        with os.fdopen(descriptor, "wb", closefd=False) as file:
            file.write(sealed)
            file.flush()
            os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        os.replace(temporary, target)
        if os.name == "posix":
            directory = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return payload, hashlib.sha256(sealed).hexdigest()
    except RuntimeConfigurationError:
        raise
    except Exception:
        raise _unavailable() from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


async def _vault_operation(
    operation: str, connection_id: str, payload: str | None
) -> tuple[str, str]:
    from .vault import VaultSecretProvider

    path = _prefix() + "/" + connection_id
    provider = VaultSecretProvider.from_settings()
    try:
        if operation == "read":
            value = await provider.fetch(
                connection_secret_alias(connection_id),
                {"backend": "vault", "path": path, "field": "value"},
            )
            return value.value.get_secret_value(), value.version
        headers = {"X-Vault-Token": await provider._request_token(), "Accept-Encoding": "identity"}
        if provider._namespace:
            headers["X-Vault-Namespace"] = provider._namespace
        endpoint = "metadata" if operation == "delete" else "data"
        url = f"{provider._url}/v1/{provider._mount}/{endpoint}/{path}"
        raw = bytearray()
        async with asyncio.timeout(provider._timeout):
            async with provider._client.stream(
                "DELETE" if operation == "delete" else "POST",
                url,
                headers=headers,
                json={"data": {"value": payload}} if operation != "delete" else None,
            ) as response:
                if operation == "delete" and response.status_code in {204, 404}:
                    return "", ""
                if response.status_code != 200:
                    raise _unavailable()
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise _unavailable()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > _MAX_FILE:
                        raise _unavailable()
        version = json.loads(raw)["data"]["version"]
        if type(version) is not int or version < 1:
            raise _unavailable()
        assert payload is not None
        return payload, str(version)
    except Exception:
        raise _unavailable() from None
    finally:
        with suppress(Exception):
            await provider.close()


def _aws_operation(operation: str, connection_id: str, payload: str | None) -> tuple[str, str]:
    from .aws_secrets import _create_client
    from .aws_secrets import _decode as decode_aws

    client = None
    name = _prefix() + "/" + connection_id
    try:
        client = _create_client(
            getattr(settings, "LLM_AWS_REGION", None),
            float(getattr(settings, "LLM_SECRET_TIMEOUT_SECONDS", 5)),
        )
        if operation == "read":
            response = client.get_secret_value(SecretId=name, VersionStage="AWSCURRENT")
            result = decode_aws(response, None)
            return result.value.get_secret_value(), result.version
        if operation == "delete":
            try:
                client.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)
            except Exception as error:
                if (
                    getattr(error, "response", {}).get("Error", {}).get("Code")
                    != "ResourceNotFoundException"
                ):
                    raise
            return "", ""
        assert payload is not None
        token = json.loads(payload)["version"]
        try:
            response = client.create_secret(
                Name=name, SecretString=payload, ClientRequestToken=token
            )
        except Exception as error:
            if (
                getattr(error, "response", {}).get("Error", {}).get("Code")
                != "ResourceExistsException"
            ):
                raise
            response = client.put_secret_value(
                SecretId=name, SecretString=payload, ClientRequestToken=token
            )
        version = response.get("VersionId")
        if not isinstance(version, str) or not version:
            raise _unavailable()
        return payload, version
    except Exception:
        raise _unavailable() from None
    finally:
        if client is not None:
            with suppress(Exception):
                client.close()


def _gcp_operation(operation: str, connection_id: str, payload: str | None) -> tuple[str, str]:
    from .gcp_secrets import _checksum, _checksum_present, _create_client

    client = None
    try:
        from google.api_core.exceptions import AlreadyExists, NotFound

        project = getattr(settings, "LLM_GCP_PROJECT", "")
        if not isinstance(project, str) or re.fullmatch(r"[1-9][0-9]{0,19}", project) is None:
            raise _invalid_configuration()
        secret_id = _prefix().replace("/", "-") + "-" + connection_id
        name = f"projects/{project}/secrets/{secret_id}"
        timeout = float(getattr(settings, "LLM_SECRET_TIMEOUT_SECONDS", 5))
        client = _create_client()
        if operation == "delete":
            try:
                client.delete_secret(request={"name": name}, timeout=timeout, retry=None)
            except NotFound:
                pass
            return "", ""
        if operation == "read":
            response = client.access_secret_version(
                request={"name": name + "/versions/latest"}, timeout=timeout, retry=None
            )
            version_name = response.name
            if not isinstance(version_name, str) or not version_name.startswith(
                name + "/versions/"
            ):
                raise _unavailable()
            version = version_name.rsplit("/", 1)[1]
            data = response.payload.data
            if (
                re.fullmatch(r"[1-9][0-9]{0,18}", version) is None
                or not isinstance(data, bytes)
                or len(data) > _MAX_PAYLOAD
                or not _checksum_present(response.payload)
                or response.payload.data_crc32c != _checksum(data)
            ):
                raise _unavailable()
            return data.decode("ascii"), version
        try:
            client.create_secret(
                request={
                    "parent": f"projects/{project}",
                    "secret_id": secret_id,
                    "secret": {"replication": {"automatic": {}}},
                },
                timeout=timeout,
                retry=None,
            )
        except AlreadyExists:
            pass
        assert payload is not None
        data = payload.encode("ascii")
        response = client.add_secret_version(
            request={"parent": name, "payload": {"data": data, "data_crc32c": _checksum(data)}},
            timeout=timeout,
            retry=None,
        )
        version_name = response.name
        if not isinstance(version_name, str) or not re.fullmatch(
            re.escape(name) + r"/versions/[1-9][0-9]{0,18}", version_name
        ):
            raise _unavailable()
        return payload, version_name.rsplit("/", 1)[1]
    except Exception:
        raise _unavailable() from None
    finally:
        if client is not None:
            with suppress(Exception):
                client.close()


async def _operate(
    operation: str, connection_id: str, payload: str | None = None
) -> tuple[str, str]:
    backend = _backend()
    if backend == "vault":
        task = asyncio.create_task(_vault_operation(operation, connection_id, payload))
    else:
        function = {"file": _file_operation, "aws": _aws_operation, "gcp": _gcp_operation}[backend]
        task = asyncio.create_task(asyncio.to_thread(function, operation, connection_id, payload))
    task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
    if operation == "read":
        return await asyncio.shield(task)
    # A cancelled write must finish before a caller's compensating delete starts.
    # Threads cannot be stopped safely, and a Vault request may already be accepted.
    cancelled = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError as error:
            if task.cancelled():
                raise
            cancelled = error
    if cancelled is not None:
        raise cancelled
    return result


def connection_secret_store_configured() -> bool:
    """Validate prerequisites without network requests or creating directories."""
    try:
        backend = _backend()
        _prefix()
        if backend == "file":
            _fernet()
            _file_root(create=False)
        elif backend == "vault":
            from .vault import _address, _path

            _address(getattr(settings, "LLM_VAULT_URL", ""))
            mount = _path(getattr(settings, "LLM_VAULT_MOUNT", "secret"), maximum=64)
            if "/" in mount:
                return False
            namespace = getattr(settings, "LLM_VAULT_NAMESPACE", "")
            if namespace:
                _path(namespace, maximum=256)
            token = getattr(settings, "LLM_VAULT_TOKEN", None)
            token_file = getattr(settings, "LLM_VAULT_TOKEN_FILE", None)
            if (token is None) == (token_file is None):
                return False
            if token is not None:
                if not isinstance(token, SecretStr):
                    return False
                _value(token)
            elif (
                not isinstance(token_file, str)
                or not 1 <= len(token_file) <= 4096
                or "\x00" in token_file
            ):
                return False
        elif backend == "aws":
            from .aws_secrets import _REGION

            region = getattr(settings, "LLM_AWS_REGION", None)
            if region and (not isinstance(region, str) or _REGION.fullmatch(region) is None):
                return False
            if importlib.util.find_spec("boto3") is None:
                return False
        elif backend == "gcp":
            project = getattr(settings, "LLM_GCP_PROJECT", "")
            if (
                not isinstance(project, str)
                or re.fullmatch(r"[1-9][0-9]{0,19}", project) is None
                or importlib.util.find_spec("google.cloud.secretmanager_v1") is None
                or importlib.util.find_spec("google_crc32c") is None
            ):
                return False
        return True
    except Exception:
        return False


async def put_connection_secret(
    connection_id: UUID | str,
    api_key: SecretStr | str,
    *,
    headers: Mapping[str, SecretStr | str] | None = None,
    expires_at: datetime | None = None,
) -> ConnectionSecret:
    identifier = _identifier(connection_id)
    encoded = _payload(
        identifier, api_key, dict(headers) if headers is not None else None, expires_at
    )
    alias = connection_secret_alias(identifier)
    generation, scope = _begin(alias, invalidate=True), _configuration_fingerprint()
    raw, version = await _operate("write", identifier, encoded)
    if scope != _configuration_fingerprint():
        raise _unavailable()
    return _remember(alias, generation, _decode(identifier, raw, version), scope)


async def read_connection_secret(connection_id: UUID | str) -> ConnectionSecret:
    identifier = _identifier(connection_id)
    alias = connection_secret_alias(identifier)
    for _ in range(4):
        generation, scope = _begin(alias), _configuration_fingerprint()
        raw, version = await _operate("read", identifier)
        if scope != _configuration_fingerprint():
            raise _unavailable()
        try:
            return _remember(alias, generation, _decode(identifier, raw, version), scope)
        except _ConnectionSecretChanged:
            # A delayed old fetch must not retire a newer client's valid key.
            continue
    raise RuntimeConfigurationError("Connection credential changed before dispatch")


async def delete_connection_secret(connection_id: UUID | str) -> None:
    identifier = _identifier(connection_id)
    _begin(connection_secret_alias(identifier), invalidate=True)
    await _operate("delete", identifier)
