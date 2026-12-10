"""Explicit workspace enrollment without rewriting historical ownership.

The owner remains the immutable billing anchor. Execution scope and actor
records are durable authorization evidence, rather than request context.
"""

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models


class _IdentityQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if set(kwargs) - {"name", "active"}:
            raise ValueError("Workspace identity and enrollment are immutable")
        if kwargs.get("active") is True and self.filter(closed_at__isnull=False).exists():
            raise ValueError("A closed workspace cannot be reactivated")
        return super().update(**kwargs)


class Workspace(models.Model):
    if TYPE_CHECKING:
        owner_id: int

    class Mode(models.TextChoices):
        LEGACY = "legacy", "Legacy owner access"
        MANAGED = "managed", "Managed local trial"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="saas_workspace"
    )
    name = models.CharField(max_length=120)
    active = models.BooleanField(default=True)
    enrollment_mode = models.CharField(max_length=16, choices=Mode, default=Mode.LEGACY)
    enrolled_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = _IdentityQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            if self.owner_id != original.owner_id:
                raise ValueError("A workspace's billing owner is immutable")
            if (self.enrollment_mode, self.enrolled_at) != (
                original.enrollment_mode,
                original.enrolled_at,
            ):
                raise ValueError("Workspace enrollment is immutable")
            if original.closed_at is not None and self.closed_at != original.closed_at:
                raise ValueError("Workspace closure is immutable")
        if self.closed_at is not None and self.active:
            raise ValueError("A closed workspace cannot be reactivated")
        if (self.enrollment_mode == self.Mode.MANAGED) != (self.enrolled_at is not None):
            raise ValueError("Managed enrollment requires an explicit enrollment timestamp")
        return super().save(*args, **kwargs)


class _MembershipQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if set(kwargs) - {"active", "role"}:
            raise ValueError("Membership identity is immutable")
        if self.filter(role="owner").exists():
            raise ValueError("The workspace owner membership is immutable")
        if "role" in kwargs and kwargs["role"] not in {"admin", "operator", "billing"}:
            raise ValueError("Choose admin, operator or billing")
        if "active" in kwargs and type(kwargs["active"]) is not bool:
            raise ValueError("Membership active must be a boolean")
        return super().update(**kwargs)

    def delete(self):
        raise ValueError("Revoke memberships instead of deleting their history")


class Membership(models.Model):
    if TYPE_CHECKING:
        workspace_id: uuid.UUID
        user_id: int

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Administrator"
        OPERATOR = "operator", "Operator"
        BILLING = "billing", "Billing"

    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="saas_memberships"
    )
    role = models.CharField(max_length=16, choices=Role)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = _MembershipQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "user"], name="saas_unique_member"),
            models.UniqueConstraint(
                fields=["workspace"],
                condition=models.Q(role="owner"),
                name="saas_one_workspace_owner",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.role not in self.Role.values:
            raise ValueError("Unknown membership role")
        if self.user_id == self.workspace.owner_id:
            if self.role != self.Role.OWNER or not self.active:
                raise ValueError("The owner membership must remain active")
        elif self.role == self.Role.OWNER:
            raise ValueError("Only the immutable billing owner has the owner role")
        if not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            if (self.workspace_id, self.user_id) != (original.workspace_id, original.user_id):
                raise ValueError("Membership identity is immutable")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Revoke memberships instead of deleting their history")


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("Workspace execution evidence is immutable")

    def delete(self):
        raise ValueError("Workspace execution evidence is immutable")


class _AppendOnly(models.Model):
    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Workspace execution evidence is immutable")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Workspace execution evidence is immutable")


class SaasRunScope(_AppendOnly):
    if TYPE_CHECKING:
        run_id: uuid.UUID
        workspace_id: uuid.UUID
        owner_id: int
    run = models.OneToOneField(
        "runs.WorkflowRun", on_delete=models.PROTECT, related_name="saas_scope"
    )
    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="run_scopes")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if (
            self.owner_id != self.workspace.owner_id
            or self.run.workflow.owner_id != self.owner_id
            or self.run.billing_owner_id != self.owner_id
        ):
            raise ValueError("A run scope must retain its workflow and billing owner")
        return super().save(*args, **kwargs)


class GrandfatherRun(_AppendOnly):
    if TYPE_CHECKING:
        run_id: uuid.UUID
        workspace_id: uuid.UUID
    """An explicit set frozen during opt-in, never inferred from a missing scope."""

    run = models.OneToOneField(
        "runs.WorkflowRun", on_delete=models.PROTECT, related_name="saas_grandfather"
    )
    workspace = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, related_name="grandfather_runs"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.run.workflow.owner_id != self.workspace.owner_id:
            raise ValueError("A historical run must belong to its workspace owner")
        return super().save(*args, **kwargs)


class SaasCommandAuthorization(_AppendOnly):
    if TYPE_CHECKING:
        command_id: uuid.UUID
        actor_id: int
        workspace_id: uuid.UUID
    command = models.OneToOneField(
        "runs.OutboxMessage", on_delete=models.PROTECT, related_name="saas_authorization"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, related_name="command_grants"
    )
    action = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.command.run.workflow.owner_id != self.workspace.owner_id:
            raise ValueError("A command must retain its workspace owner")
        return super().save(*args, **kwargs)
