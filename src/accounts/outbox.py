"""Encrypted local inspection outbox. This module cannot send email."""

import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from pydantic import SecretStr


def require_local_accounts():
    if not settings.DEBUG or not getattr(settings, "LOCAL_SAAS_ENABLED", False):
        raise PermissionDenied("Local account onboarding is disabled")


def _cipher():
    require_local_accounts()
    keys = getattr(settings, "LOCAL_ACCOUNT_OUTBOX_KEYS", [])
    if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= 4:
        raise ImproperlyConfigured("A dedicated local account outbox encryption key is required")
    try:
        raw = [key.get_secret_value() if isinstance(key, SecretStr) else key for key in keys]
        if any(not isinstance(key, str) or key == settings.SECRET_KEY for key in raw):
            raise ValueError
        return MultiFernet([Fernet(key.encode("ascii")) for key in raw])
    except (ValueError, TypeError, UnicodeError):
        raise ImproperlyConfigured("The local account outbox encryption key is invalid") from None


def seal(payload):
    return _cipher().encrypt(json.dumps(payload, separators=(",", ":")).encode()).decode("ascii")


def inspect_notification(notification):
    """Trusted management command only; never exposed through an HTTP endpoint."""
    require_local_accounts()
    try:
        return json.loads(_cipher().decrypt(notification.encrypted_payload.encode("ascii")))
    except (InvalidToken, ValueError, UnicodeError):
        raise ImproperlyConfigured("The local notification cannot be decrypted") from None
