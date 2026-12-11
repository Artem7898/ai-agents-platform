"""Retention preserves usable account tokens and previews the same bounded policy."""

import json
from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from src.accounts.models import AccountToken, Identity, LocalNotification

pytestmark = pytest.mark.django_db


def test_account_notification_retention_previews_then_purges_only_eligible_records():
    now = timezone.now()
    owner = get_user_model().objects.create_user(username="retention-owner")
    operator = get_user_model().objects.create_user(username="retention-staff", is_staff=True)
    identity = Identity.objects.create(user=owner, normalized_email="fixture@example.test")

    def token(*, expires, consumed=None):
        row = AccountToken.objects.create(
            identity=identity,
            purpose=AccountToken.Purpose.VERIFY,
            normalized_email=identity.normalized_email,
            digest="a" * 64,
            expires_at=now + timedelta(days=1),
        )
        AccountToken.objects.filter(pk=row.pk).update(
            created_at=now - timedelta(days=30), expires_at=expires, consumed_at=consumed
        )
        LocalNotification.objects.create(token=row, encrypted_payload="synthetic ciphertext")
        return row.pk

    expired = token(expires=now - timedelta(days=9))
    consumed = token(expires=now + timedelta(days=1), consumed=now - timedelta(days=8))
    recent = token(expires=now - timedelta(days=1))
    current = token(expires=now + timedelta(hours=1))

    def report(**options):
        out = StringIO()
        call_command("retain_account_notifications", stdout=out, **options)
        assert identity.normalized_email not in out.getvalue()
        return json.loads(out.getvalue())

    assert report()["eligible_tokens"] == 2
    assert AccountToken.objects.count() == LocalNotification.objects.count() == 4
    with pytest.raises(CommandError, match="active staff"):
        report(apply=True, operator=owner.username)
    with pytest.raises(CommandError, match="Retention days"):
        report(retention_days=0)
    assert report(apply=True, operator=operator.username, limit=1)["removed_tokens"] == 1
    result = report(apply=True, operator=operator.username)
    assert result["removed_tokens"] == result["removed_notifications"] == 1
    assert set(AccountToken.objects.values_list("pk", flat=True)) == {recent, current}
    assert not LocalNotification.objects.filter(token_id__in=[expired, consumed]).exists()
    assert report(apply=True, operator=operator.username)["removed_tokens"] == 0
