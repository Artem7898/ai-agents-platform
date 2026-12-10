"""A trial is a grant, never an invoice or a simulated payment."""

import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction


class TrialGrantQuerySet(models.QuerySet):
    def update(self, **kwargs):
        protected = set(self.model.frozen_fields) | {"id", "pk", "workspace", "started_by"}
        if protected.intersection(kwargs):
            raise ValidationError("Trial identity, dates and policy are immutable")
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        protected = set(self.model.frozen_fields) | {"id", "pk", "workspace", "started_by"}
        if protected.intersection(fields):
            raise ValidationError("Trial identity, dates and policy are immutable")
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def bulk_create(self, objs, **kwargs):
        for obj in objs:
            obj.full_clean()
        return super().bulk_create(objs, **kwargs)

    def delete(self):
        raise ValidationError("Trial grants are retained for settlement and audit")


class TrialGrant(models.Model):
    objects = TrialGrantQuerySet.as_manager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.OneToOneField(
        "saas.Workspace", on_delete=models.PROTECT, related_name="trial_grant"
    )
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    starts_at = models.DateTimeField(editable=False)
    ends_at = models.DateTimeField(editable=False)
    policy_version = models.CharField(max_length=64, default="local-trial-v1", editable=False)
    run_limit = models.PositiveIntegerField(default=200)
    call_limit = models.PositiveIntegerField(default=1000)
    token_limit = models.PositiveBigIntegerField(default=200000)
    member_limit = models.PositiveIntegerField(default=3)
    workflow_limit = models.PositiveIntegerField(default=1)
    concurrent_command_limit = models.PositiveIntegerField(default=1)
    platform_cost_limit_minor = models.PositiveIntegerField(default=500)
    accepted_runs = models.PositiveBigIntegerField(default=0)
    used_calls = models.PositiveBigIntegerField(default=0)
    reserved_calls = models.PositiveBigIntegerField(default=0)
    used_tokens = models.PositiveBigIntegerField(default=0)
    reserved_tokens = models.PositiveBigIntegerField(default=0)
    used_platform_cost = models.DecimalField(
        max_digits=50, decimal_places=18, default=0, validators=[MinValueValidator(0)]
    )
    reserved_platform_cost = models.DecimalField(
        max_digits=50, decimal_places=18, default=0, validators=[MinValueValidator(0)]
    )

    frozen_fields = (
        "workspace_id",
        "started_by_id",
        "starts_at",
        "ends_at",
        "policy_version",
        "run_limit",
        "call_limit",
        "token_limit",
        "member_limit",
        "workflow_limit",
        "concurrent_command_limit",
        "platform_cost_limit_minor",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="trial_positive_duration",
            ),
        ]

    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.ends_at - self.starts_at != timedelta(days=14):
            raise ValidationError("The trial lasts exactly fourteen UTC days")

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or self._state.db or "default"
        with transaction.atomic(using=using):
            if not self._state.adding:
                previous = type(self).objects.using(using).select_for_update().get(pk=self.pk)
                if any(
                    getattr(self, field) != getattr(previous, field) for field in self.frozen_fields
                ):
                    raise ValidationError("Trial identity, dates and policy are immutable")
            self.full_clean()
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Trial grants are retained for settlement and audit")
