"""Local, opt-in account lifecycle. No notification leaves this process."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from typing import cast
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Field
from django.utils import timezone
from rest_framework.authtoken.models import Token as ApiToken

from .models import AccountToken, Identity, LocalNotification
from .outbox import _cipher, require_local_accounts, seal

_TOKEN = re.compile(r"^[0-9a-f]{32}\.[A-Za-z0-9_-]{43}$")


def normalize_email(value):
    if not isinstance(value, str):
        raise ValidationError("A valid email is required")
    value = value.strip().casefold()
    if not 1 <= len(value) <= 254:
        raise ValidationError("A valid email is required")
    validate_email(value)
    return value


def identity_is_verified(user_or_id):
    user_id = getattr(user_or_id, "pk", user_or_id)
    return Identity.objects.filter(
        user_id=user_id,
        verified_at__isnull=False,
        verification_source="local",
        user__is_active=True,
    ).exists()


def require_verified_identity(user_or_id):
    user_id = getattr(user_or_id, "pk", user_or_id)
    identity = Identity.objects.filter(
        user_id=user_id,
        verified_at__isnull=False,
        verification_source="local",
        user__is_active=True,
    ).first()
    if identity is None:
        raise PermissionDenied("Complete local identity verification first")
    return identity


def _ttl(purpose):
    setting = (
        "LOCAL_ACCOUNT_INVITE_TTL_SECONDS"
        if purpose == AccountToken.Purpose.INVITE
        else "LOCAL_ACCOUNT_TOKEN_TTL_SECONDS"
    )
    value = getattr(settings, setting, 172800 if purpose == AccountToken.Purpose.INVITE else 3600)
    if isinstance(value, bool) or not isinstance(value, int) or not 60 <= value <= 604800:
        raise ValidationError("The local token lifetime is invalid")
    return timedelta(seconds=value)


def _issue(*, purpose, email, identity=None, workspace=None, invited_by=None, role=""):
    now = timezone.now()
    identifier = UUID(bytes=secrets.token_bytes(16), version=4)
    raw = identifier.hex + "." + secrets.token_urlsafe(32)
    # Seal before inserting any account token. Missing encryption configuration
    # cannot leave an un-deliverable account lifecycle transaction committed.
    payload = seal(
        {"purpose": purpose, "recipient": email, "token": raw, "verification_source": "local"}
    )
    row = AccountToken.objects.create(
        id=identifier,
        purpose=purpose,
        digest=hashlib.sha256(raw.encode()).hexdigest(),
        identity=identity,
        workspace=workspace,
        invited_by=invited_by,
        normalized_email=email,
        role=role,
        credential_fingerprint=(
            hashlib.sha256(identity.user.password.encode()).hexdigest()
            if purpose == AccountToken.Purpose.RESET and identity is not None
            else ""
        ),
        expires_at=now + _ttl(purpose),
    )
    LocalNotification.objects.create(token=row, encrypted_payload=payload)
    return row


def _identifier(raw):
    if not isinstance(raw, str) or not _TOKEN.fullmatch(raw):
        raise ValidationError("The local token is invalid or expired")
    return UUID(hex=raw[:32])


def _check(row, raw, purpose):
    if (
        row is None
        or row.purpose != purpose
        or row.consumed_at is not None
        or row.expires_at <= timezone.now()
        or not hmac.compare_digest(row.digest, hashlib.sha256(raw.encode()).hexdigest())
    ):
        raise ValidationError("The local token is invalid or expired")


def register(*, username, email, password, workspace_name):
    require_local_accounts()
    _cipher()
    email = normalize_email(email)
    if (
        not isinstance(username, str)
        or not 1 <= len(username) <= 150
        or username != username.strip()
        or not isinstance(password, str)
        or not 1 <= len(password) <= 1024
        or not isinstance(workspace_name, str)
        or not 1 <= len(workspace_name.strip()) <= 120
    ):
        raise ValidationError("The registration data is invalid")
    User = get_user_model()
    cast(Field, User._meta.get_field("username")).run_validators(username)
    candidate = User(username=username, email=email, is_staff=False, is_superuser=False)
    validate_password(password, candidate)
    encoded = make_password(password)
    try:
        with transaction.atomic():
            if (
                User.objects.filter(username__iexact=username).exists()
                or Identity.objects.filter(normalized_email=email).exists()
                # Do not allow public onboarding to claim the email of a legacy
                # account. That account can enroll through its authenticated session.
                or User.objects.filter(email__iexact=email).exists()
            ):
                return
            candidate.password = encoded
            candidate.is_active = False
            candidate.save(force_insert=True)
            identity = Identity.objects.create(
                user=candidate, normalized_email=email, pending_signup_activation=True
            )
            from src.saas.services import create_workspace

            create_workspace(
                candidate,
                workspace_name.strip(),
                enrollment_mode="managed",
                allow_inactive_owner=True,
            )
            _issue(purpose=AccountToken.Purpose.VERIFY, email=email, identity=identity)
    except IntegrityError:
        # A concurrent request for the same identity has the same public result.
        return


@transaction.atomic
def request_verification(user, email):
    """Explicit enrollment for an authenticated legacy user; never binds another user."""
    require_local_accounts()
    _cipher()
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied("Authentication is required")
    user = get_user_model().objects.select_for_update().filter(pk=user.pk).first()
    if user is None or not user.is_active:
        raise PermissionDenied("Authentication is required")
    normalized = normalize_email(email)
    identity = Identity.objects.select_for_update().filter(user=user).first()
    if identity is None:
        if Identity.objects.filter(normalized_email=normalized).exists():
            return
        # A different legacy user cannot be silently rebound through onboarding.
        if get_user_model().objects.filter(email__iexact=normalized).exclude(pk=user.pk).exists():
            return
        try:
            with transaction.atomic():
                identity = Identity.objects.create(user=user, normalized_email=normalized)
        except IntegrityError:
            return
    if identity.normalized_email != normalized or identity.verified_at is not None:
        return
    AccountToken.objects.filter(identity=identity, purpose="verify", consumed_at=None).update(
        consumed_at=timezone.now()
    )
    _issue(purpose=AccountToken.Purpose.VERIFY, email=normalized, identity=identity)


@transaction.atomic
def verify(raw):
    require_local_accounts()
    metadata = AccountToken.objects.filter(pk=_identifier(raw)).first()
    _check(metadata, raw, AccountToken.Purpose.VERIFY)
    assert metadata is not None
    identity_metadata = Identity.objects.get(pk=metadata.identity_id)
    user = get_user_model().objects.select_for_update().get(pk=identity_metadata.user_id)
    identity = Identity.objects.select_for_update().get(pk=metadata.identity_id)
    row = AccountToken.objects.select_for_update().filter(pk=metadata.pk).first()
    _check(row, raw, AccountToken.Purpose.VERIFY)
    assert row is not None
    if (
        identity.verified_at is not None
        or identity.normalized_email != row.normalized_email
        or (
            not user.is_active
            and (
                not identity.pending_signup_activation
                or getattr(user, "is_staff", True)
                or getattr(user, "is_superuser", True)
            )
        )
    ):
        raise ValidationError("The local token is invalid or expired")
    now = timezone.now()
    identity.verified_at = now
    identity.pending_signup_activation = False
    identity.save(update_fields=["verified_at", "pending_signup_activation"])
    if not user.is_active:
        user.is_active = True
        user.save(update_fields=["is_active"])
    AccountToken.objects.filter(identity=identity, purpose="verify", consumed_at=None).update(
        consumed_at=now
    )


@transaction.atomic
def request_reset(email):
    require_local_accounts()
    _cipher()
    email = normalize_email(email)
    metadata = Identity.objects.filter(
        normalized_email=email, verified_at__isnull=False, user__is_active=True
    ).first()
    if metadata is None:
        return
    user = get_user_model().objects.select_for_update().get(pk=metadata.user_id)
    identity = Identity.objects.select_for_update().get(pk=metadata.pk)
    if not user.is_active or identity.verified_at is None:
        return
    AccountToken.objects.filter(identity=identity, purpose="reset", consumed_at=None).update(
        consumed_at=timezone.now()
    )
    _issue(purpose=AccountToken.Purpose.RESET, email=email, identity=identity)


@transaction.atomic
def confirm_reset(raw, password):
    require_local_accounts()
    metadata = AccountToken.objects.filter(pk=_identifier(raw)).first()
    _check(metadata, raw, AccountToken.Purpose.RESET)
    assert metadata is not None
    identity_metadata = Identity.objects.get(pk=metadata.identity_id)
    user = get_user_model().objects.select_for_update().get(pk=identity_metadata.user_id)
    identity = Identity.objects.select_for_update().get(pk=metadata.identity_id)
    row = AccountToken.objects.select_for_update().filter(pk=metadata.pk).first()
    _check(row, raw, AccountToken.Purpose.RESET)
    assert row is not None
    if (
        identity.verified_at is None
        or not user.is_active
        or not hmac.compare_digest(
            row.credential_fingerprint, hashlib.sha256(user.password.encode()).hexdigest()
        )
        or not isinstance(password, str)
        or not 1 <= len(password) <= 1024
    ):
        raise ValidationError("The local token is invalid or expired")
    validate_password(password, user)
    user.set_password(password)
    user.save(update_fields=["password"])
    # Existing browser sessions fail Django's password-hash check. Delete static
    # DRF credentials too: changing a password must not preserve API access.
    ApiToken.objects.filter(user=user).delete()
    AccountToken.objects.filter(identity=identity, consumed_at=None).update(
        consumed_at=timezone.now()
    )


@transaction.atomic
def invite(*, actor, workspace, email, role):
    require_local_accounts()
    _cipher()
    from src.saas.access import require_workspace_role
    from src.saas.models import Membership, Workspace
    from src.saas.services import require_billing_membership_owner

    workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    require_workspace_role(workspace, actor, "members_manage")
    email = normalize_email(email)
    if role not in {"admin", "operator", "billing"}:
        raise ValidationError("The invitation role is invalid")
    require_billing_membership_owner(workspace, actor, role)
    if Membership.objects.filter(
        workspace=workspace, active=True, user__local_identity__normalized_email=email
    ).exists():
        return
    pending = (
        AccountToken.objects.filter(
            workspace=workspace,
            purpose="invite",
            consumed_at=None,
            expires_at__gt=timezone.now(),
        )
        .exclude(normalized_email=email)
        .count()
    )
    from src.trials.services import require_member_capacity

    require_member_capacity(workspace)
    limit = getattr(settings, "LOCAL_SAAS_MAX_MEMBERS", 3)
    if Membership.objects.filter(workspace=workspace, active=True).count() + pending >= limit:
        raise ValidationError("The workspace invitation limit is reached")
    AccountToken.objects.filter(
        workspace=workspace, purpose="invite", normalized_email=email, consumed_at=None
    ).update(consumed_at=timezone.now())
    _issue(
        purpose=AccountToken.Purpose.INVITE,
        email=email,
        workspace=workspace,
        invited_by=actor,
        role=role,
    )


@transaction.atomic
def accept_invitation(*, actor, raw):
    require_local_accounts()
    from src.saas.models import Workspace
    from src.saas.services import set_membership

    identifier = _identifier(raw)
    metadata = AccountToken.objects.filter(pk=identifier, purpose="invite").first()
    _check(metadata, raw, AccountToken.Purpose.INVITE)
    assert metadata is not None
    workspace = Workspace.objects.select_for_update().get(pk=metadata.workspace_id)
    row = AccountToken.objects.select_for_update().get(pk=identifier)
    identity = require_verified_identity(actor)
    _check(row, raw, AccountToken.Purpose.INVITE)
    if identity.normalized_email != row.normalized_email:
        raise PermissionDenied("This invitation belongs to another identity")
    from src.trials.services import require_member_capacity

    require_member_capacity(workspace)
    # Recheck the inviter's present authority, rather than trusting the snapshot
    # from invitation creation after an administrator has been removed.
    set_membership(row.invited_by, workspace, actor, role=row.role, active=True)
    row.consumed_at = timezone.now()
    row.save(update_fields=["consumed_at"])
    return workspace
