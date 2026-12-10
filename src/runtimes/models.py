"""Validated runtime records; credentials are resolved outside the database."""

import uuid
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from pydantic import ValidationError as PydanticValidationError

from .policies import validate_runtime_endpoint
from .schemas import LLMRuntimeSpec, RuntimeCapabilities, default_capabilities


class LLMRuntime(models.Model):
    if TYPE_CHECKING:
        owner_id: Any

    class Profile(models.TextChoices):
        OPENAI = "openai", "OpenAI"
        OLLAMA = "ollama", "Ollama"
        OPENAI_COMPATIBLE = "openai_compatible", "OpenAI-compatible"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="llm_runtimes",
    )
    name = models.CharField(max_length=128)
    profile = models.CharField(max_length=24, choices=Profile.choices, default=Profile.OPENAI)
    base_url = models.URLField(max_length=2048, default="https://api.openai.com/v1")
    provider_id = models.CharField(max_length=32, null=True, blank=True, default=None)
    secret_ref = models.CharField(max_length=128, null=True, blank=True)
    allowed_models = models.JSONField(default=list)
    capabilities = models.JSONField(default=dict, blank=True)
    fallback_targets = models.JSONField(default=list, blank=True)
    enabled = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    CONFIG_FIELDS = (
        "owner_id",
        "name",
        "profile",
        "base_url",
        "provider_id",
        "secret_ref",
        "allowed_models",
        "capabilities",
        "fallback_targets",
        "enabled",
    )

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "LLM runtime"
        verbose_name_plural = "LLM runtimes"

    def clean(self):
        super().clean()
        if (
            not self._state.adding
            and ProviderConnection.objects.filter(runtime_id=self.pk)
            .exclude(owner_id=self.owner_id)
            .exists()
        ):
            raise ValidationError({"owner": "A provider connection's owner cannot be transferred."})
        try:
            self.base_url = validate_runtime_endpoint(self.base_url, self.profile)
        except ValidationError as exc:
            raise ValidationError({"base_url": exc.messages}) from exc
        if self.provider_id is not None:
            from .providers import get_provider, validate_provider_endpoint

            try:
                provider = get_provider(self.provider_id)
                if self.profile != provider.profile:
                    raise ValueError
                self.base_url = validate_provider_endpoint(self.provider_id, self.base_url)
            except (ValueError, ValidationError):
                raise ValidationError(
                    {"provider_id": "Provider and endpoint do not match."}
                ) from None
        if self.secret_ref == "":
            self.secret_ref = None
        try:
            defaults = default_capabilities(self.profile).model_dump(mode="json")
            capabilities = RuntimeCapabilities.model_validate(
                {**defaults, **self.capabilities}
                if isinstance(self.capabilities, dict)
                else self.capabilities
            )
            owner_id = getattr(self, "owner_id")
            spec = LLMRuntimeSpec.model_validate(
                {
                    "id": str(self.id),
                    "owner_id": str(owner_id) if owner_id is not None else None,
                    "name": self.name,
                    "profile": self.profile,
                    "base_url": self.base_url,
                    "provider_id": self.provider_id,
                    "secret_ref": self.secret_ref,
                    "allowed_models": self.allowed_models,
                    "capabilities": capabilities,
                    "fallback_targets": self.fallback_targets,
                    "enabled": self.enabled,
                    "revision": self.revision,
                }
            )
        except PydanticValidationError as exc:
            errors = {}
            for error in exc.errors(include_input=False):
                field = str(error["loc"][0]) if error["loc"] else "capabilities"
                errors.setdefault(field, []).append(error["msg"])
            raise ValidationError(errors) from exc
        self.allowed_models = list(spec.allowed_models)
        self.capabilities = spec.capabilities.model_dump(mode="json")
        self.fallback_targets = [target.model_dump(mode="json") for target in spec.fallback_targets]

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and not update_fields:
            return
        using = kwargs.get("using") or self._state.db or "default"
        with transaction.atomic(using=using):
            previous = None
            if not self._state.adding:
                previous = type(self).objects.using(using).select_for_update().get(pk=self.pk)
                self.revision = previous.revision
            else:
                self.revision = 1
            self.full_clean()
            config_fields = self.CONFIG_FIELDS
            if update_fields is not None:
                names = set(update_fields)
                if "owner" in names:
                    names.add("owner_id")
                config_fields = tuple(field for field in config_fields if field in names)
            changed = previous is not None and any(
                getattr(self, field) != getattr(previous, field) for field in config_fields
            )
            if changed:
                self.revision += 1
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {"revision", "updated_at"}
            return super().save(*args, **kwargs)

    def to_spec(self) -> LLMRuntimeSpec:
        owner_id = getattr(self, "owner_id")
        return LLMRuntimeSpec.model_validate(
            {
                "id": str(self.pk),
                "owner_id": str(owner_id) if owner_id is not None else None,
                "name": self.name,
                "profile": self.profile,
                "base_url": self.base_url,
                "provider_id": self.provider_id,
                "secret_ref": self.secret_ref,
                "allowed_models": self.allowed_models,
                "capabilities": self.capabilities,
                "fallback_targets": self.fallback_targets,
                "enabled": self.enabled,
                "revision": self.revision,
            }
        )

    def __str__(self):
        return f"{self.name} ({self.profile}, revision {self.revision})"


class ProviderConnection(models.Model):
    """Customer-owned metadata; key material lives only in the secret store."""

    if TYPE_CHECKING:
        owner_id: Any
        runtime_id: uuid.UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="provider_connections"
    )
    runtime = models.OneToOneField(
        LLMRuntime, on_delete=models.PROTECT, related_name="provider_connection"
    )
    provider_id = models.CharField(max_length=32)
    name = models.CharField(max_length=128)
    auth_mode = models.CharField(max_length=16, default="byok")
    status = models.CharField(max_length=16, default="unchecked")
    credential_revision = models.PositiveIntegerField(default=1)
    credential_hint = models.CharField(max_length=32, blank=True)
    credential_expires_at = models.DateTimeField(null=True, blank=True)
    operation_id = models.UUIDField(null=True, blank=True, editable=False)
    model_catalog = models.JSONField(default=list, blank=True)
    verified_models = models.JSONField(default=dict, blank=True)
    catalog_updated_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    last_error_message = models.CharField(max_length=256, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return self.name


class ProviderOAuthAttempt(models.Model):
    """Single-use OAuth state; PKCE verifier itself is held in the secret store."""

    if TYPE_CHECKING:
        connection_id: uuid.UUID | None

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="provider_oauth_attempts"
    )
    state_digest = models.CharField(max_length=64, unique=True)
    provider_id = models.CharField(max_length=32, default="openrouter")
    connection = models.ForeignKey(
        ProviderConnection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="authorization_attempts",
    )
    connection_revision = models.PositiveIntegerField(null=True, blank=True)
    session_digest = models.CharField(max_length=64)
    verifier_ref = models.UUIDField(default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=128, default="OpenRouter")
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    verifier_deleted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
