"""Explicit opt-in and membership changes; no external service is contacted."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .access import require_local_saas, require_workspace_role
from .models import GrandfatherRun, Membership, Workspace


@transaction.atomic
def create_workspace(owner, name, enrollment_mode="managed", *, allow_inactive_owner=False):
    require_local_saas()
    if not owner.pk or (not owner.is_active and not allow_inactive_owner):
        raise PermissionDenied("An active owner is required")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        raise ValueError("Workspace name must contain 1 to 120 characters")
    if enrollment_mode not in Workspace.Mode.values:
        raise ValueError("Unknown workspace enrollment mode")
    if enrollment_mode == Workspace.Mode.LEGACY:
        from src.accounts.models import Identity

        if Identity.objects.filter(user_id=owner.pk).exists():
            raise ValueError("Self-service accounts cannot opt out of managed enrollment")
    # Serialize enrollment for this immutable billing owner. Existing runs are
    # grandfathered as a concrete set, never by trusting a missing scope.
    get_user_model().objects.select_for_update().get(pk=owner.pk)
    if Workspace.objects.filter(owner=owner).exists():
        raise ValueError("This account already owns a workspace")
    workspace = Workspace.objects.create(
        owner=owner,
        name=name.strip(),
        enrollment_mode=enrollment_mode,
        enrolled_at=timezone.now() if enrollment_mode == Workspace.Mode.MANAGED else None,
    )
    Membership.objects.create(workspace=workspace, user=owner, role=Membership.Role.OWNER)
    from src.runs.models import WorkflowRun

    GrandfatherRun.objects.bulk_create(
        [
            GrandfatherRun(run_id=identifier, workspace=workspace)
            for identifier in WorkflowRun.objects.filter(workflow__owner=owner).values_list(
                "pk", flat=True
            )
        ]
    )
    return workspace


def require_billing_membership_owner(workspace, actor, *roles):
    if Membership.Role.BILLING in roles and actor.pk != workspace.owner_id:
        raise PermissionDenied("Only the workspace owner can manage billing membership")


@transaction.atomic
def set_membership(actor, workspace, user, *, role=None, active=True):
    workspace = Workspace.objects.select_for_update().select_related("owner").get(pk=workspace.pk)
    require_workspace_role(workspace, actor, "members_manage")
    if type(active) is not bool:
        raise ValueError("Membership active must be a boolean")
    if user.pk == workspace.owner_id:
        raise ValueError("The workspace owner membership cannot be changed")
    if active and not user.is_active:
        raise ValueError("A member must be an active account")
    existing = Membership.objects.filter(workspace=workspace, user=user).first()
    target_role = role if role is not None else existing.role if existing else None
    if target_role not in {
        Membership.Role.ADMIN,
        Membership.Role.OPERATOR,
        Membership.Role.BILLING,
    }:
        raise ValueError("Choose admin, operator or billing")
    require_billing_membership_owner(
        workspace, actor, target_role, existing.role if existing else None
    )
    if active and (existing is None or not existing.active):
        if workspace.enrollment_mode == Workspace.Mode.MANAGED:
            from src.trials.contracts import TrialPolicyHold
            from src.trials.services import require_member_capacity

            try:
                require_member_capacity(workspace)
            except TrialPolicyHold as error:
                raise ValueError(error.code) from None
        limit = getattr(settings, "LOCAL_SAAS_MAX_MEMBERS", 3)
        if Membership.objects.filter(workspace=workspace, active=True).count() >= limit:
            raise ValueError("The local workspace member limit has been reached")
    membership = existing or Membership(workspace=workspace, user=user)
    membership.role = target_role
    membership.active = active
    membership.save()
    return membership


@transaction.atomic
def update_workspace(actor, workspace, *, name=None, active=None):
    workspace = Workspace.objects.select_for_update().select_related("owner").get(pk=workspace.pk)
    require_workspace_role(workspace, actor, "workspace_manage", allow_inactive=True)
    if name is not None:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise ValueError("Workspace name must contain 1 to 120 characters")
        workspace.name = name.strip()
    if active is not None:
        if actor.pk != workspace.owner_id:
            raise PermissionDenied("Only the owner can suspend or reopen a workspace")
        if type(active) is not bool:
            raise ValueError("Workspace active must be a boolean")
        if active and workspace.closed_at is not None:
            raise ValueError("A closed workspace cannot be reactivated")
        workspace.active = active
    workspace.save(update_fields=["name", "active"])
    return workspace


@transaction.atomic
def close_workspace(actor, workspace):
    """Retain financial, deduplication and recovery evidence; close new work only."""
    workspace = Workspace.objects.select_for_update().select_related("owner").get(pk=workspace.pk)
    if not actor.is_authenticated or not actor.is_active or actor.pk != workspace.owner_id:
        raise PermissionDenied("Only the active workspace owner can close it")
    if workspace.closed_at is None:
        workspace.closed_at = timezone.now()
        workspace.active = False
        workspace.save(update_fields=["closed_at", "active"])
    return workspace
