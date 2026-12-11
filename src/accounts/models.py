"""Identity and single-use local notifications, separate from legacy users."""

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class AccountAccessRevocation(models.Model):
    """Durable fence for credentials and authorizations issued before suspension."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="access_revocation"
    )
    revoked_at = models.DateTimeField()


class Identity(models.Model):
    if TYPE_CHECKING:
        user_id: int

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="local_identity"
    )
    normalized_email = models.EmailField(max_length=254, unique=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    pending_signup_activation = models.BooleanField(default=False, editable=False)
    verification_source = models.CharField(max_length=16, default="local", editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.pk:
            original = (
                type(self)
                .objects.filter(pk=self.pk)
                .values("user_id", "normalized_email", "verification_source")
                .first()
            )
            if original and any(getattr(self, key) != value for key, value in original.items()):
                raise ValidationError("The local identity binding is immutable")
        if self.verification_source != "local":
            raise ValidationError("Only local verification is supported")
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(verification_source="local"), name="account_local_source_only"
            ),
            models.CheckConstraint(
                condition=models.Q(pending_signup_activation=False)
                | models.Q(verified_at__isnull=True),
                name="account_pending_signup_unverified",
            ),
        ]


class AccountToken(models.Model):
    if TYPE_CHECKING:
        identity_id: int | None
        workspace_id: uuid.UUID | None
        invited_by_id: int | None

    class Purpose(models.TextChoices):
        VERIFY = "verify", "Local verification"
        RESET = "reset", "Password reset"
        INVITE = "invite", "Workspace invitation"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    purpose = models.CharField(max_length=12, choices=Purpose.choices)
    digest = models.CharField(max_length=64, editable=False)
    identity = models.ForeignKey(Identity, null=True, on_delete=models.PROTECT)
    workspace = models.ForeignKey("saas.Workspace", null=True, on_delete=models.PROTECT)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    normalized_email = models.EmailField(max_length=254)
    role = models.CharField(max_length=12, blank=True)
    credential_fingerprint = models.CharField(max_length=64, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["workspace", "purpose", "expires_at"])]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        purpose="invite",
                        identity__isnull=True,
                        workspace__isnull=False,
                        invited_by__isnull=False,
                        role__in=["admin", "operator", "billing"],
                    )
                    | models.Q(
                        purpose__in=["verify", "reset"],
                        identity__isnull=False,
                        workspace__isnull=True,
                        invited_by__isnull=True,
                        role="",
                    )
                ),
                name="account_token_target_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")),
                name="account_token_positive_lifetime",
            ),
        ]


class LocalNotification(models.Model):
    """No plaintext token or notification body is stored in the database."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token = models.OneToOneField(AccountToken, on_delete=models.PROTECT)
    encrypted_payload = models.TextField(editable=False)
    created_at = models.DateTimeField(auto_now_add=True)


class AccountDeletionRequest(models.Model):
    """Durable request and timestamps for the explicitly scoped local erasure."""

    if TYPE_CHECKING:
        account_id: int

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="deletion_request"
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    profile_erased_at = models.DateTimeField(null=True, editable=False)
    local_completed_at = models.DateTimeField(null=True, editable=False)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="processed_account_deletions",
    )

    class Meta:
        permissions = [("process_account_deletion", "Can process account deletion requests")]
