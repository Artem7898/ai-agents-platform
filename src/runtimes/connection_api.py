"""Owner-scoped BYOK management; credential values never enter API responses."""

import hashlib
import json
import secrets
import uuid
from datetime import timedelta
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from pydantic import SecretStr
from rest_framework import serializers, status, viewsets
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ParseError, PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from src.accounts.revocation import AccountAccessRevoked, account_is_active, lock_active_accounts
from src.saas.access import effective_owner_id, scope_queryset

from .models import LLMRuntime, ProviderConnection, ProviderOAuthAttempt
from .schemas import RuntimeCapabilities, RuntimeProfile, default_capabilities
from .secret_contracts import RuntimeConfigurationError, validate_secret_value

_MAX_BODY = 65_536
_UNVERIFIED_MODEL = "__connection_unverified__"
_MAX_CONNECTIONS = 32


class ConnectionAPIError(APIException):
    def __init__(self, code, message, status_code=400):
        self.status_code = status_code
        super().__init__({"code": code, "message": message})


def _storage_error():
    return ConnectionAPIError(
        "secret_store_unavailable", "The server secret store is not configured or available.", 503
    )


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


class ConnectionJSONParser(JSONParser):
    """Bound secret-bearing requests before decoding; reject duplicate JSON keys."""

    def parse(self, stream, media_type=None, parser_context=None):
        raw = stream.read(_MAX_BODY + 1)
        if len(raw) > _MAX_BODY:
            raise ConnectionAPIError("request_too_large", "Use a smaller request body.", 413)
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError, RecursionError):
            raise ParseError("Invalid JSON request.") from None
        if not isinstance(value, dict):
            raise ParseError("A JSON object is required.")
        return value


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - set(self.fields):
            raise serializers.ValidationError(
                {"non_field_errors": ["Unknown or invalid request fields."]}
            )
        return super().to_internal_value(data)


class StrictBooleanField(serializers.BooleanField):
    def to_internal_value(self, data):
        if type(data) is not bool:
            raise serializers.ValidationError("A JSON boolean is required.")
        return data


class CapabilitiesInput(StrictSerializer):
    tools = StrictBooleanField(required=False, default=False)
    structured_outputs = StrictBooleanField(required=False, default=False)


class CreateConnectionInput(StrictSerializer):
    name = serializers.CharField(min_length=1, max_length=128)
    provider_id = serializers.CharField(min_length=1, max_length=32)
    api_key = serializers.CharField(
        write_only=True, max_length=16_384, trim_whitespace=False, required=False
    )
    secret_headers = serializers.DictField(
        child=serializers.CharField(max_length=16_384, trim_whitespace=False),
        required=False,
        default=dict,
        write_only=True,
    )
    base_url = serializers.CharField(max_length=2048, required=False)
    model = serializers.CharField(max_length=128, required=False)


class TestConnectionInput(StrictSerializer):
    model = serializers.CharField(min_length=1, max_length=128, trim_whitespace=False)
    capabilities = CapabilitiesInput(required=False, default=dict)

    def validate_model(self, value):
        if value != value.strip() or any(ord(char) < 32 for char in value):
            raise serializers.ValidationError("Use a valid model identifier.")
        return value


class RotateConnectionInput(StrictSerializer):
    api_key = serializers.CharField(max_length=16_384, trim_whitespace=False, write_only=True)
    secret_headers = serializers.DictField(
        child=serializers.CharField(max_length=16_384, trim_whitespace=False),
        required=False,
        default=dict,
        write_only=True,
    )


class UpdateConnectionInput(StrictSerializer):
    name = serializers.CharField(max_length=128, required=False)
    enabled = StrictBooleanField(required=False)
    fallback_targets = serializers.ListField(
        child=serializers.DictField(), max_length=2, required=False
    )
    fallback_consent = StrictBooleanField(required=False, default=False)


class OAuthStartInput(StrictSerializer):
    name = serializers.CharField(max_length=128, required=False)
    connection_id = serializers.UUIDField(required=False)


class ConnectionSerializer(serializers.ModelSerializer):
    runtime_id = serializers.UUIDField(read_only=True)
    base_url = serializers.CharField(source="runtime.base_url", read_only=True)
    enabled = serializers.SerializerMethodField()
    requires_reauthorization = serializers.SerializerMethodField()
    capabilities = serializers.JSONField(source="runtime.capabilities", read_only=True)
    fallback_targets = serializers.JSONField(source="runtime.fallback_targets", read_only=True)
    models = serializers.JSONField(source="model_catalog", read_only=True)
    allowed_models = serializers.SerializerMethodField()

    class Meta:
        model = ProviderConnection
        fields = (
            "id",
            "name",
            "provider_id",
            "auth_mode",
            "status",
            "enabled",
            "runtime_id",
            "base_url",
            "allowed_models",
            "capabilities",
            "models",
            "catalog_updated_at",
            "last_checked_at",
            "last_error_code",
            "last_error_message",
            "credential_hint",
            "credential_expires_at",
            "requires_reauthorization",
            "fallback_targets",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_allowed_models(self, obj):
        return [name for name in obj.runtime.allowed_models if name in obj.verified_models]

    def get_requires_reauthorization(self, obj):
        return bool(
            obj.auth_mode == "account"
            and obj.credential_expires_at is not None
            and obj.credential_expires_at <= timezone.now()
        )

    def get_enabled(self, obj):
        return bool(obj.runtime.enabled and not self.get_requires_reauthorization(obj))


def _values(serializer_class, request) -> dict[str, Any]:
    serializer = serializer_class(data=request.data)
    serializer.is_valid(raise_exception=True)
    return cast(dict[str, Any], serializer.validated_data)


def _enabled():
    if not getattr(settings, "LLM_CONNECTIONS_ENABLED", True):
        raise ConnectionAPIError("connections_disabled", "Provider connections are disabled.", 503)


def _network_limit(owner_id):
    key = f"provider-connections-network:{owner_id}"
    try:
        cache.add(key, 0, timeout=60)
        try:
            count = cache.incr(key)
        except ValueError:
            cache.add(key, 0, timeout=60)
            count = cache.incr(key)
    except Exception:
        raise ConnectionAPIError(
            "connections_unavailable", "Connection checks are unavailable.", 503
        ) from None
    if count > 20:
        raise ConnectionAPIError("connection_rate_limited", "Try again in one minute.", 429)


def _probe_entitlement(owner_id):
    from src.trials.contracts import TrialPolicyHold
    from src.trials.services import assert_provider_probe_allowed

    try:
        assert_provider_probe_allowed(owner_id)
    except TrialPolicyHold as error:
        raise ConnectionAPIError(
            error.code,
            "Standalone provider checks require metered authorization for this workspace.",
            409,
        ) from None


def _store_configured():
    from .connection_secrets import connection_secret_store_configured

    return connection_secret_store_configured()


def _headers(provider, values):
    allowed = set(provider.secret_headers)
    if not isinstance(values, dict) or set(values) - allowed:
        raise ConnectionAPIError(
            "invalid_secret_headers", "Use only the provider's listed secret headers."
        )
    try:
        return {name: validate_secret_value(value) for name, value in values.items()}
    except RuntimeConfigurationError:
        raise ConnectionAPIError(
            "invalid_credential", "The credential format is invalid."
        ) from None


def _provider(provider_id, base_url=None):
    from .providers import get_provider, validate_provider_endpoint

    try:
        provider = get_provider(provider_id)
        endpoint = base_url or provider.default_base_url
        if not endpoint:
            raise ValueError
        endpoint = validate_provider_endpoint(provider_id, endpoint)
    except (ValueError, DjangoValidationError):
        raise ConnectionAPIError(
            "endpoint_not_permitted", "Select a provider endpoint approved by the server operator."
        ) from None
    return provider, endpoint


def _credential(connection):
    from .connection_secrets import read_connection_secret

    if (
        connection.credential_expires_at is not None
        and connection.credential_expires_at <= timezone.now()
    ):
        raise ConnectionAPIError(
            "account_authorization_expired", "Authorize this provider account again.", 409
        )
    try:
        secret = async_to_sync(read_connection_secret)(connection.pk)
        return secret.api_key, {
            name: value.get_secret_value() for name, value in secret.headers.items()
        }
    except RuntimeConfigurationError:
        raise _storage_error() from None


def _discard_secret(identifier):
    from .connection_secrets import delete_connection_secret

    try:
        async_to_sync(delete_connection_secret)(identifier)
    except RuntimeConfigurationError:
        # Revocation also disables live runtime authorization. Never emit a key or
        # provider exception while best-effort cleanup awaits operator recovery.
        return False
    return True


def _reject_secret_metadata(values, key, headers):
    metadata = [values.get("name", ""), values.get("model", "")]
    for secret in [key, *headers.values()]:
        if any(secret.get_secret_value() in value for value in metadata if value):
            raise ConnectionAPIError(
                "invalid_connection_label",
                "Do not place credentials in names or model identifiers.",
            )


def _require_provider_account(owner_id, *, issued_at=None, lock=False):
    if lock:
        lock_active_accounts(owner_id)
    if not account_is_active(owner_id, issued_at=issued_at):
        raise AccountAccessRevoked("The provider account authorization was revoked")


def _create_connection(owner, values, *, auth_mode="byok", expires_at=None, issued_at=None):
    from .connection_secrets import connection_secret_alias, put_connection_secret

    issued_at = issued_at or timezone.now()
    _require_provider_account(owner.pk, issued_at=issued_at)
    provider, endpoint = _provider(values["provider_id"], values.get("base_url"))
    api_key = values.get("api_key")
    if provider.profile == "ollama" and api_key is None:
        api_key = "ollama"
    try:
        key = validate_secret_value(api_key)
    except RuntimeConfigurationError:
        raise ConnectionAPIError(
            "invalid_credential", "A valid provider key is required."
        ) from None
    headers = _headers(provider, values.get("secret_headers", {}))
    if provider.profile != "ollama":
        _reject_secret_metadata(values, key, headers)
    identifier = uuid.uuid4()
    try:
        async_to_sync(put_connection_secret)(
            identifier,
            key,
            headers=cast(dict[str, SecretStr | str], headers),
            expires_at=expires_at,
        )
    except RuntimeConfigurationError:
        _discard_secret(identifier)
        raise _storage_error() from None
    except BaseException:
        _discard_secret(identifier)
        raise
    try:
        with transaction.atomic():
            _require_provider_account(owner.pk, issued_at=issued_at, lock=True)
            if ProviderConnection.objects.filter(owner=owner).count() >= _MAX_CONNECTIONS:
                raise ConnectionAPIError(
                    "connection_limit", "At most 32 provider connections are allowed."
                )
            runtime = LLMRuntime.objects.create(
                owner=owner,
                name=values["name"],
                profile=provider.profile,
                provider_id=provider.id,
                base_url=endpoint,
                secret_ref=connection_secret_alias(identifier),
                allowed_models=[_UNVERIFIED_MODEL],
                enabled=False,
                capabilities=default_capabilities(
                    cast(RuntimeProfile, provider.profile)
                ).model_dump(mode="json"),
            )
            return ProviderConnection.objects.create(
                id=identifier,
                owner=owner,
                runtime=runtime,
                provider_id=provider.id,
                name=values["name"],
                auth_mode=auth_mode,
                credential_expires_at=expires_at,
                credential_hint="sha256:"
                + hashlib.sha256(key.get_secret_value().encode()).hexdigest()[:12],
            )
    except DjangoValidationError:
        _discard_secret(identifier)
        raise ConnectionAPIError(
            "invalid_connection", "The runtime configuration is invalid."
        ) from None
    except BaseException:
        _discard_secret(identifier)
        raise


def _replace_credential(
    connection,
    owner,
    key,
    headers,
    *,
    auth_mode="byok",
    expires_at=None,
    expected_revision=None,
    issued_at=None,
):
    from .connection_secrets import put_connection_secret

    _reject_secret_metadata({"name": connection.name}, key, headers)
    operation = uuid.uuid4()
    with transaction.atomic():
        _require_provider_account(owner.pk, issued_at=issued_at, lock=True)
        current = ProviderConnection.objects.select_for_update().get(pk=connection.pk, owner=owner)
        if current.operation_id:
            raise ConnectionAPIError("connection_busy", "The connection is being updated.", 409)
        if expected_revision is not None and current.credential_revision != expected_revision:
            raise ConnectionAPIError(
                "connection_changed", "The connection changed; authorize again.", 409
            )
        runtime = LLMRuntime.objects.select_for_update().get(pk=current.runtime_id)
        if runtime.owner_id != owner.pk:
            raise PermissionDenied("This connection is unavailable.")
        runtime.enabled = False
        runtime.save(update_fields=["enabled"])
        current.operation_id = operation
        current.credential_revision += 1
        current.status = "unchecked"
        current.verified_models = {}
        current.save(
            update_fields=[
                "operation_id",
                "credential_revision",
                "status",
                "verified_models",
                "updated_at",
            ]
        )
    succeeded = False
    try:
        async_to_sync(put_connection_secret)(
            connection.pk, key, headers=headers, expires_at=expires_at
        )
        succeeded = True
    except RuntimeConfigurationError:
        raise _storage_error() from None
    finally:
        with transaction.atomic():
            current = ProviderConnection.objects.select_for_update().get(pk=connection.pk)
            if current.operation_id == operation:
                if succeeded:
                    current.operation_id = None
                current.status = "unchecked" if succeeded else "error"
                current.last_error_code = "" if succeeded else "secret_store_unavailable"
                current.last_error_message = (
                    ""
                    if succeeded
                    else "The credential update is unconfirmed; ask the operator to reconcile it."
                )
                if succeeded:
                    current.auth_mode = auth_mode
                    current.credential_expires_at = expires_at
                    current.credential_hint = (
                        "sha256:" + hashlib.sha256(key.get_secret_value().encode()).hexdigest()[:12]
                    )
                current.save()
    current.refresh_from_db()
    return current


def _same_revision(current, previous, runtime=None):
    if current.credential_revision != previous.credential_revision or current.operation_id:
        raise ConnectionAPIError(
            "connection_changed", "The connection changed; repeat the check.", 409
        )
    if current.status == "revoked":
        raise ConnectionAPIError(
            "connection_revoked", "Replace the key before checking this connection.", 409
        )
    runtime = runtime or current.runtime
    if runtime.owner_id != current.owner_id or runtime.revision != previous.runtime.revision:
        raise ConnectionAPIError(
            "connection_changed", "The connection changed; repeat the check.", 409
        )


def _diagnostic_guard(connection, issued_at):
    _require_provider_account(connection.owner_id, issued_at=issued_at)
    _probe_entitlement(connection.owner_id)
    current = ProviderConnection.objects.select_related("runtime").get(pk=connection.pk)
    _same_revision(current, connection)


def _safe_provider_error(connection, error, issued_at):
    with transaction.atomic():
        _require_provider_account(connection.owner_id, issued_at=issued_at, lock=True)
        current = ProviderConnection.objects.select_for_update().get(pk=connection.pk)
        runtime = LLMRuntime.objects.select_for_update().get(pk=current.runtime_id)
        _same_revision(current, connection, runtime)
        # A new model's 404 or a transient failure does not invalidate previously
        # verified models. A definitive rejected credential disables all use.
        if error.code == "invalid_key":
            runtime.enabled = False
            runtime.save(update_fields=["enabled"])
            current.status = "error"
        elif not current.verified_models:
            current.status = "error"
        current.last_error_code = error.code
        current.last_error_message = error.message
        current.last_checked_at = timezone.now()
        current.save(
            update_fields=[
                "status",
                "last_error_code",
                "last_error_message",
                "last_checked_at",
                "updated_at",
            ]
        )
    raise ConnectionAPIError(error.code, error.message, 400)


def _merged_capabilities(verified, profile):
    capabilities = [RuntimeCapabilities.model_validate(value) for value in verified.values()]
    result = default_capabilities(profile).model_dump(mode="json")
    for name in (
        "tools",
        "structured_outputs",
        "streaming",
        "usage",
        "strict_tools",
        "temperature",
    ):
        result[name] = bool(capabilities) and all(getattr(value, name) for value in capabilities)
    parameters = {value.token_limit_parameter for value in capabilities}
    if len(parameters) == 1:
        result["token_limit_parameter"] = parameters.pop()
    return RuntimeCapabilities.model_validate(result).model_dump(mode="json")


@method_decorator(never_cache, name="dispatch")
class ProviderConnectionViewSet(viewsets.GenericViewSet):
    queryset = ProviderConnection.objects.select_related("runtime").all()
    serializer_class = ConnectionSerializer
    authentication_classes = (TokenAuthentication,)
    permission_classes = (IsAuthenticated,)
    parser_classes = (ConnectionJSONParser,)
    http_method_names = ("get", "post", "patch", "head", "options")

    def _workspace_action(self):
        # Revocation removes authority and stays available to the real owner
        # after a trial/workspace is suspended or local enrollment is disabled.
        if self.action == "revoke":
            return "connections_read"
        return (
            "connections_read"
            if self.request.method in {"GET", "HEAD", "OPTIONS"}
            else "connections_manage"
        )

    def initial(self, request, *args, **kwargs):
        self.issued_at = timezone.now()
        super().initial(request, *args, **kwargs)
        owner_id = effective_owner_id(request, self._workspace_action())
        if self.action == "revoke" and owner_id != request.user.pk:
            raise PermissionDenied("Only the credential owner can revoke this connection.")

    def get_queryset(self):
        return scope_queryset(super().get_queryset(), self.request, action=self._workspace_action())

    def _connection(self):
        connection = self.get_object()
        if self.action == "revoke" and connection.owner_id != self.request.user.pk:
            raise PermissionDenied("Only the credential owner can revoke this connection.")
        if connection.runtime.owner_id != effective_owner_id(
            self.request, self._workspace_action()
        ):
            raise PermissionDenied("This connection is unavailable.")
        return connection

    def list(self, request):
        page = self.paginate_queryset(self.get_queryset())
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(self.get_queryset(), many=True).data)

    def retrieve(self, request, pk=None):
        return Response(self.get_serializer(self._connection()).data)

    @action(detail=False, methods=["get"])
    def providers(self, request):
        from .providers import list_provider_definitions

        effective_owner_id(request, "connections_read")
        configured = _store_configured()
        enabled = bool(getattr(settings, "LLM_CONNECTIONS_ENABLED", True))
        return Response(
            {
                "providers": list_provider_definitions(),
                "enabled": enabled,
                "secret_store_configured": configured,
                "account_auth_enabled": {
                    provider: bool(enabled and configured and _oauth_ready(request, provider))
                    for provider in ("openrouter", "huggingface")
                },
                "configuration_message": None
                if configured
                else "Ask the server operator to configure a connection secret store.",
            }
        )

    def create(self, request):
        effective_owner_id(request, "connections_manage")
        _enabled()
        _network_limit(request.user.pk)
        values = _values(CreateConnectionInput, request)
        connection = _create_connection(request.user, values, issued_at=self.issued_at)
        return Response(self.get_serializer(connection).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        _enabled()
        values = _values(UpdateConnectionInput, request)
        connection = self._connection()
        with transaction.atomic():
            _require_provider_account(request.user.pk, issued_at=self.issued_at, lock=True)
            current = ProviderConnection.objects.select_for_update().get(pk=connection.pk)
            runtime = LLMRuntime.objects.select_for_update().get(pk=current.runtime_id)
            if runtime.owner_id != request.user.pk:
                raise PermissionDenied("This connection is unavailable.")
            if current.operation_id:
                raise ConnectionAPIError("connection_busy", "The connection is being updated.", 409)
            if "name" in values:
                current.name = values["name"]
                runtime.name = values["name"]
            if "enabled" in values:
                if values["enabled"] and (
                    current.status != "connected" or not current.verified_models
                ):
                    raise ConnectionAPIError(
                        "connection_unverified", "Check the connection before enabling it."
                    )
                runtime.enabled = values["enabled"]
            if "fallback_targets" in values:
                from .access import validate_fallback_targets

                targets = values["fallback_targets"]
                if targets and values.get("fallback_consent") is not True:
                    raise ConnectionAPIError(
                        "fallback_consent_required",
                        "Confirm sending data to the fallback provider.",
                    )
                try:
                    runtime.fallback_targets = validate_fallback_targets(
                        runtime, targets, request.user.pk
                    )
                except (ValueError, DjangoValidationError):
                    raise ConnectionAPIError(
                        "invalid_fallback",
                        "Choose compatible, enabled models from your connections.",
                    ) from None
            try:
                runtime.save()
            except DjangoValidationError:
                raise ConnectionAPIError(
                    "invalid_connection", "The runtime configuration is invalid."
                ) from None
            current.save(update_fields=["name", "updated_at"])
            current.runtime = runtime
        return Response(self.get_serializer(current).data)

    @action(detail=True, methods=["post"])
    def test(self, request, pk=None):
        from .providers import ProviderRequestError, probe_connection

        _enabled()
        _network_limit(request.user.pk)
        values = _values(TestConnectionInput, request)
        connection = self._connection()
        issued_at = self.issued_at
        _require_provider_account(connection.owner_id, issued_at=issued_at)
        _probe_entitlement(connection.owner_id)
        if connection.status == "revoked" or connection.operation_id:
            raise ConnectionAPIError(
                "connection_unavailable", "Replace the key or wait for the current update.", 409
            )
        key, headers = _credential(connection)
        try:
            result = async_to_sync(probe_connection)(
                connection.provider_id,
                connection.runtime.base_url,
                key.get_secret_value(),
                values["model"],
                extra_headers=headers,
                requested_capabilities=values["capabilities"],
                before_request=sync_to_async(
                    lambda: _diagnostic_guard(connection, issued_at), thread_sensitive=True
                ),
            )
            capabilities = RuntimeCapabilities.model_validate(result["capabilities"]).model_dump(
                mode="json"
            )
        except ProviderRequestError as error:
            _safe_provider_error(connection, error, issued_at)
        except (ValueError, KeyError):
            raise ConnectionAPIError(
                "invalid_probe_result", "The provider check could not be validated.", 502
            ) from None
        with transaction.atomic():
            _require_provider_account(connection.owner_id, issued_at=issued_at, lock=True)
            current = ProviderConnection.objects.select_for_update().get(pk=connection.pk)
            runtime = LLMRuntime.objects.select_for_update().get(pk=current.runtime_id)
            _same_revision(current, connection, runtime)
            verified = dict(current.verified_models)
            verified[values["model"]] = capabilities
            if len(verified) > 64:
                raise ConnectionAPIError(
                    "verified_model_limit", "Use at most 64 verified models per connection."
                )
            runtime.allowed_models = sorted(verified)
            runtime.capabilities = _merged_capabilities(verified, runtime.profile)
            runtime.enabled = True
            runtime.save()
            current.verified_models = verified
            current.status = "connected"
            current.last_checked_at = timezone.now()
            current.last_error_code = current.last_error_message = ""
            current.credential_hint = (
                "sha256:" + hashlib.sha256(key.get_secret_value().encode()).hexdigest()[:12]
            )
            current.save(
                update_fields=[
                    "verified_models",
                    "status",
                    "last_checked_at",
                    "last_error_code",
                    "last_error_message",
                    "credential_hint",
                    "updated_at",
                ]
            )
            current.runtime = runtime
        return Response(self.get_serializer(current).data)

    @action(detail=True, methods=["post"], url_path="sync-models")
    def sync_models(self, request, pk=None):
        from .providers import ProviderRequestError, discover_models

        _enabled()
        _network_limit(request.user.pk)
        if request.data:
            raise ConnectionAPIError("invalid_request", "This action takes an empty JSON object.")
        connection = self._connection()
        issued_at = self.issued_at
        _require_provider_account(connection.owner_id, issued_at=issued_at)
        _probe_entitlement(connection.owner_id)
        if connection.status == "revoked" or connection.operation_id:
            raise ConnectionAPIError(
                "connection_unavailable", "Replace the key or wait for the current update.", 409
            )
        key, headers = _credential(connection)
        try:
            models = async_to_sync(discover_models)(
                connection.provider_id,
                connection.runtime.base_url,
                key.get_secret_value(),
                extra_headers=headers,
                before_request=sync_to_async(
                    lambda: _diagnostic_guard(connection, issued_at), thread_sensitive=True
                ),
            )
        except ProviderRequestError as error:
            raise ConnectionAPIError(error.code, error.message, 400) from None
        with transaction.atomic():
            _require_provider_account(connection.owner_id, issued_at=issued_at, lock=True)
            current = ProviderConnection.objects.select_for_update().get(pk=connection.pk)
            _same_revision(current, connection)
            current.model_catalog = models
            current.catalog_updated_at = timezone.now()
            current.save(update_fields=["model_catalog", "catalog_updated_at", "updated_at"])
        return Response(self.get_serializer(current).data)

    @action(detail=True, methods=["post"], url_path="rotate-key")
    def rotate_key(self, request, pk=None):
        from .providers import get_provider

        _enabled()
        _network_limit(request.user.pk)
        values = _values(RotateConnectionInput, request)
        connection = self._connection()
        try:
            key = validate_secret_value(values["api_key"])
        except RuntimeConfigurationError:
            raise ConnectionAPIError(
                "invalid_credential", "The credential format is invalid."
            ) from None
        headers = _headers(get_provider(connection.provider_id), values["secret_headers"])
        current = _replace_credential(
            connection, request.user, key, headers, issued_at=self.issued_at
        )
        return Response(self.get_serializer(current).data)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        if request.data:
            raise ConnectionAPIError("invalid_request", "This action takes an empty JSON object.")
        connection = self._connection()
        operation = uuid.uuid4()
        with transaction.atomic():
            _require_provider_account(request.user.pk, issued_at=self.issued_at, lock=True)
            current = ProviderConnection.objects.select_for_update().get(pk=connection.pk)
            if current.operation_id:
                raise ConnectionAPIError("connection_busy", "The connection is being updated.", 409)
            runtime = LLMRuntime.objects.select_for_update().get(pk=current.runtime_id)
            if runtime.owner_id != request.user.pk:
                raise PermissionDenied("This connection is unavailable.")
            runtime.enabled = False
            runtime.save(update_fields=["enabled"])
            current.status = "revoked"
            current.operation_id = operation
            current.credential_revision += 1
            current.verified_models = {}
            current.save(
                update_fields=[
                    "status",
                    "operation_id",
                    "credential_revision",
                    "verified_models",
                    "updated_at",
                ]
            )
            current.runtime = runtime
        cleaned = False
        try:
            cleaned = _discard_secret(current.pk)
        finally:
            pending = ProviderConnection.objects.filter(pk=current.pk, operation_id=operation)
            if cleaned:
                pending.update(operation_id=None)
                current.operation_id = None
            else:
                pending.update(
                    last_error_code="secret_cleanup_pending",
                    last_error_message="Secret erasure is unconfirmed; ask the operator to reconcile it.",
                )
                current.last_error_code = "secret_cleanup_pending"
                current.last_error_message = (
                    "Secret erasure is unconfirmed; ask the operator to reconcile it."
                )
        result = self.get_serializer(current).data
        result["secret_cleanup_pending"] = not cleaned
        return Response(result)

    @action(
        detail=False,
        methods=["post"],
        url_path="oauth/(?P<provider_id>openrouter|huggingface)/start",
    )
    def oauth_start(self, request, provider_id=None):
        from .connection_secrets import put_connection_secret
        from .oauth_cleanup import cleanup_oauth_attempts
        from .provider_oauth import (
            build_huggingface_authorization_url,
            build_openrouter_authorization_url,
            generate_pkce,
        )

        effective_owner_id(request, "connections_manage")
        _enabled()
        if not isinstance(provider_id, str) or provider_id not in {"openrouter", "huggingface"}:
            raise ConnectionAPIError(
                "unsupported_account_provider",
                "This provider does not support account authorization.",
            )
        if not isinstance(request.successful_authenticator, SessionAuthentication):
            raise PermissionDenied("Start account authorization from the signed-in console.")
        _network_limit(request.user.pk)
        values = _values(OAuthStartInput, request)
        callback = _oauth_callback_url(request, provider_id)
        connection = None
        if "connection_id" in values:
            connection = self.get_queryset().filter(pk=values["connection_id"]).first()
            if (
                connection is None
                or connection.provider_id != provider_id
                or connection.runtime.owner_id != request.user.pk
            ):
                raise PermissionDenied("This account connection is unavailable.")
            if connection.operation_id:
                raise ConnectionAPIError(
                    "connection_busy",
                    "Ask the operator to reconcile the interrupted credential update.",
                    409,
                )
        challenge = generate_pkce()
        state_value = secrets.token_urlsafe(32)
        builder = (
            build_huggingface_authorization_url
            if provider_id == "huggingface"
            else build_openrouter_authorization_url
        )
        try:
            url = builder(callback, state_value, challenge.challenge)
        except RuntimeConfigurationError:
            raise ConnectionAPIError(
                "account_auth_unavailable", "Account authorization is not configured securely.", 503
            ) from None
        cleanup_oauth_attempts(owner_id=request.user.pk, limit=20, apply=True)
        with transaction.atomic():
            _require_provider_account(request.user.pk, issued_at=self.issued_at, lock=True)
            pending = ProviderOAuthAttempt.objects.filter(
                owner=request.user, verifier_deleted_at__isnull=True
            )
            if pending.count() >= 5:
                raise ConnectionAPIError(
                    "account_authorization_limit",
                    "Finish an existing authorization or wait for it to expire.",
                    429,
                )
            attempt = ProviderOAuthAttempt.objects.create(
                owner=request.user,
                provider_id=provider_id,
                state_digest=hashlib.sha256(state_value.encode()).hexdigest(),
                session_digest=_session_digest(request),
                name=connection.name
                if connection
                else values.get(
                    "name", "Hugging Face" if provider_id == "huggingface" else "OpenRouter"
                ),
                connection=connection,
                connection_revision=connection.credential_revision if connection else None,
                expires_at=timezone.now() + timedelta(minutes=10),
            )
        succeeded = False
        try:
            async_to_sync(put_connection_secret)(
                attempt.verifier_ref, challenge.verifier, expires_at=attempt.expires_at
            )
            succeeded = True
        except RuntimeConfigurationError:
            raise _storage_error() from None
        finally:
            if not succeeded:
                ProviderOAuthAttempt.objects.filter(pk=attempt.pk).update(used_at=timezone.now())
                _cleanup_attempt(attempt)
        return Response({"authorization_url": url})


def _server_side_session():
    return settings.SESSION_ENGINE in {
        "django.contrib.sessions.backends.db",
        "django.contrib.sessions.backends.cached_db",
        "django.contrib.sessions.backends.cache",
        "django.contrib.sessions.backends.file",
    }


def _session_digest(request):
    if not _server_side_session():
        raise ConnectionAPIError(
            "account_auth_unavailable", "Account authorization requires server-side sessions.", 503
        )
    session = request.session
    if not session.session_key:
        session.save()
    return hashlib.sha256(session.session_key.encode()).hexdigest()


def _oauth_callback_url(request, provider_id="openrouter"):
    from .provider_oauth import validate_huggingface_callback, validate_openrouter_callback

    if not _server_side_session() or provider_id not in {"openrouter", "huggingface"}:
        raise ConnectionAPIError(
            "account_auth_unavailable", "Account authorization requires server-side sessions.", 503
        )
    if provider_id == "huggingface":
        value = getattr(settings, "LLM_HUGGINGFACE_CALLBACK_URL", "")
        validator = validate_huggingface_callback
        if not getattr(settings, "LLM_HUGGINGFACE_CLIENT_ID", ""):
            raise ConnectionAPIError(
                "account_auth_unavailable", "The Hugging Face application is not configured.", 503
            )
    else:
        value = getattr(settings, "LLM_OPENROUTER_CALLBACK_URL", "")
        validator = validate_openrouter_callback
    try:
        validator(value)
        parsed = urlsplit(value)
        if (
            parsed.netloc != request.get_host()
            or parsed.path != f"/console/api/provider-connections/oauth/{provider_id}/callback/"
        ):
            raise ValueError
    except (RuntimeConfigurationError, ValueError):
        raise ConnectionAPIError(
            "account_auth_unavailable",
            "The server account-authorization callback is not configured.",
            503,
        ) from None
    return value


def _oauth_ready(request, provider_id):
    try:
        _oauth_callback_url(request, provider_id)
        return True
    except ConnectionAPIError:
        return False


def _oauth_redirect(*, connection_id=None, error=None):
    query = (
        {"connection": str(connection_id)}
        if connection_id
        else {"provider_error": error or "account_auth_failed"}
    )
    response = HttpResponseRedirect("/console/connections/?" + urlencode(query))
    response["Referrer-Policy"] = "no-referrer"
    return response


def _cleanup_attempt(attempt):
    if _discard_secret(attempt.verifier_ref):
        ProviderOAuthAttempt.objects.filter(pk=attempt.pk).update(
            verifier_deleted_at=timezone.now()
        )


def _account_callback(request, provider_id):
    from .connection_secrets import read_connection_secret
    from .provider_oauth import exchange_huggingface_code, exchange_openrouter_code

    if not request.user.is_authenticated or not request.user.is_active:
        return _oauth_redirect(error="authentication_required")
    try:
        effective_owner_id(request, "connections_manage")
        _enabled()
        _oauth_callback_url(request, provider_id)
    except (ConnectionAPIError, DjangoPermissionDenied):
        return _oauth_redirect(error="account_auth_unavailable")
    state_value, code = request.GET.get("state", ""), request.GET.get("code", "")
    if not 32 <= len(state_value) <= 128 or not 1 <= len(code) <= 2048:
        return _oauth_redirect(error="invalid_account_callback")
    state_digest = hashlib.sha256(state_value.encode()).hexdigest()
    with transaction.atomic():
        try:
            _require_provider_account(request.user.pk, lock=True)
        except AccountAccessRevoked:
            return _oauth_redirect(error="authentication_required")
        attempt = (
            ProviderOAuthAttempt.objects.select_for_update()
            .filter(
                state_digest=state_digest,
                owner=request.user,
                provider_id=provider_id,
                session_digest=_session_digest(request),
                used_at__isnull=True,
            )
            .first()
        )
        if attempt is None or attempt.expires_at <= timezone.now():
            return _oauth_redirect(error="invalid_account_callback")
        attempt.used_at = timezone.now()
        attempt.save(update_fields=["used_at"])
    try:
        secret = async_to_sync(read_connection_secret)(attempt.verifier_ref)
        _require_provider_account(request.user.pk, issued_at=attempt.created_at)
        if provider_id == "huggingface":
            token = async_to_sync(exchange_huggingface_code)(code, secret.api_key)
            api_key, expires_at = token.access_token, token.expires_at
        else:
            api_key = async_to_sync(exchange_openrouter_code)(code, secret.api_key)
            expires_at = None
        if attempt.connection_id:
            existing = (
                ProviderConnection.objects.select_related("runtime")
                .filter(
                    pk=attempt.connection_id,
                    owner=request.user,
                    provider_id=provider_id,
                )
                .first()
            )
            if existing is None:
                raise ValueError
            connection = _replace_credential(
                existing,
                request.user,
                api_key,
                {},
                auth_mode="account",
                expires_at=expires_at,
                expected_revision=attempt.connection_revision,
                issued_at=attempt.created_at,
            )
        else:
            connection = _create_connection(
                request.user,
                {
                    "name": attempt.name,
                    "provider_id": provider_id,
                    "api_key": api_key.get_secret_value(),
                    "secret_headers": {},
                },
                auth_mode="account",
                expires_at=expires_at,
                issued_at=attempt.created_at,
            )
    except (AccountAccessRevoked, RuntimeConfigurationError, ConnectionAPIError, ValueError):
        return _oauth_redirect(error="account_auth_failed")
    finally:
        _cleanup_attempt(attempt)
    return _oauth_redirect(connection_id=connection.pk)


@never_cache
@require_GET
def openrouter_callback(request):
    return _account_callback(request, "openrouter")


@never_cache
@require_GET
def huggingface_callback(request):
    return _account_callback(request, "huggingface")
