"""Retry PKCE verifier erasure without deleting an in-flight exchange's secret."""

from datetime import timedelta

from asgiref.sync import async_to_sync
from django.db.models import Q
from django.utils import timezone

from .connection_secrets import delete_connection_secret
from .models import ProviderOAuthAttempt
from .secret_contracts import RuntimeConfigurationError


def cleanup_oauth_attempts(*, limit=100, owner_id=None, apply=False):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Use a cleanup limit from 1 to 1000")
    now = timezone.now()
    # An unused expired state cannot begin exchange. A consumed state receives a
    # grace period longer than bounded exchange/store timeouts before retrying.
    eligible = Q(used_at__isnull=True, expires_at__lte=now) | Q(
        used_at__lte=now - timedelta(minutes=15)
    )
    rows = ProviderOAuthAttempt.objects.filter(eligible, verifier_deleted_at__isnull=True)
    if owner_id is not None:
        rows = rows.filter(owner_id=owner_id)
    rows = list(rows.order_by("created_at", "pk")[:limit])
    deleted = 0
    if apply:
        for row in rows:
            try:
                async_to_sync(delete_connection_secret)(row.verifier_ref)
            except RuntimeConfigurationError:
                continue
            ProviderOAuthAttempt.objects.filter(pk=row.pk, verifier_deleted_at__isnull=True).update(
                verifier_deleted_at=timezone.now()
            )
            deleted += 1
    return {
        "dry_run": not apply,
        "eligible": len(rows),
        "deleted": deleted,
        "pending": len(rows) - deleted,
    }
