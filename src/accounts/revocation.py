"""Account suspension fences fresh authorization and preserves existing evidence."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.authtoken.models import Token

from .models import AccountAccessRevocation, AccountToken, Identity


class AccountAccessRevoked(PermissionDenied):
    code = "account_access_revoked"


def account_is_active(user_id, *, issued_at=None):
    accounts = get_user_model().objects.filter(pk=user_id, is_active=True)
    if issued_at is not None:
        accounts = accounts.exclude(access_revocation__revoked_at__gte=issued_at)
    return accounts.exists()


def lock_active_accounts(*user_ids):
    ids = {user_id for user_id in user_ids if user_id is not None}
    active = list(
        get_user_model()
        .objects.select_for_update()
        .filter(pk__in=ids, is_active=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    if len(active) != len(ids):
        raise AccountAccessRevoked("An active account is required")


def account_was_revoked(*user_ids, issued_at):
    return AccountAccessRevocation.objects.filter(
        user_id__in={user_id for user_id in user_ids if user_id is not None},
        revoked_at__gte=issued_at,
    ).exists()


@transaction.atomic
def suspend_account(user_id):
    from src.runtimes.models import ProviderOAuthAttempt

    user = get_user_model().objects.select_for_update().get(pk=user_id)
    now = timezone.now()
    if user.is_active:
        user.is_active = False
        user.save(update_fields=["is_active"])
    AccountAccessRevocation.objects.update_or_create(user=user, defaults={"revoked_at": now})
    Token.objects.filter(user=user).delete()
    Identity.objects.filter(user=user, pending_signup_activation=True).update(
        pending_signup_activation=False
    )
    AccountToken.objects.filter(
        Q(identity__user=user) | Q(invited_by=user), consumed_at=None
    ).update(consumed_at=now)
    # Keep the attempt so the existing verifier cleanup can retry if its store is down.
    ProviderOAuthAttempt.objects.filter(owner=user, used_at=None).update(used_at=now)


def session_revision(user_id):
    revoked_at = (
        AccountAccessRevocation.objects.filter(user_id=user_id)
        .values_list("revoked_at", flat=True)
        .first()
    )
    return revoked_at.isoformat() if revoked_at is not None else None
