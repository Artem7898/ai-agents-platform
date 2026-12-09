"""Minimal append-only tombstones for explicit run-content retention."""

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class ErasureQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("Content erasure records are append-only")

    def delete(self):
        raise ValueError("Content erasure records are append-only")

    def bulk_create(
        self,
        objs,
        batch_size=None,
        ignore_conflicts=False,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    ):
        if update_conflicts:
            raise ValueError("Content erasure records are append-only")
        return super().bulk_create(
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=False,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class ContentErasure(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.OneToOneField(
        "runs.WorkflowRun", on_delete=models.PROTECT, related_name="content_erasure"
    )
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.PROTECT,
        related_name="content_erasures",
    )
    erased_at = models.DateTimeField(default=timezone.now, editable=False)
    cutoff = models.DateTimeField()
    scope = models.CharField(max_length=32, default="run_content_only", editable=False)
    policy_version = models.CharField(max_length=32, default="run-content-v1", editable=False)
    objects = ErasureQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Content erasure records are append-only")
        kwargs["force_insert"] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Content erasure records are append-only")
