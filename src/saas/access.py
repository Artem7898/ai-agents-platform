"""Server-derived tenant and live actor authorization.

Workspace context never changes ``request.user``. The owner is the resource
and billing anchor; membership controls what the actual actor can do.
"""

import uuid

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from rest_framework.exceptions import ValidationError

from src.accounts.revocation import AccountAccessRevoked, account_is_active, account_was_revoked

from .models import GrandfatherRun, Membership, SaasCommandAuthorization, SaasRunScope, Workspace

ROLE_ACTIONS = {
    "owner": {
        "workspace_read",
        "workspace_manage",
        "members_read",
        "members_manage",
        "definitions_read",
        "definitions_manage",
        "runs_read",
        "runs_execute",
        "runs_resume",
        "billing_read",
        "billing_manage",
        "connections_read",
        "connections_manage",
        "review",
    },
    "admin": {
        "workspace_read",
        "workspace_manage",
        "members_read",
        "members_manage",
        "definitions_read",
        "definitions_manage",
        "runs_read",
        "runs_execute",
        "runs_resume",
        "connections_read",
        "review",
    },
    "operator": {"workspace_read", "definitions_read", "runs_read", "runs_resume", "review"},
    "billing": {"workspace_read", "billing_read", "billing_manage"},
}
READ_ACTIONS = {
    "workspace_read",
    "members_read",
    "definitions_read",
    "runs_read",
    "billing_read",
    "connections_read",
}


def local_saas_enabled():
    return bool(settings.DEBUG and getattr(settings, "LOCAL_SAAS_ENABLED", False))


def require_local_saas():
    if not local_saas_enabled():
        raise PermissionDenied("Local SaaS enrollment is disabled outside the explicit local mode")


def _active_actor(user):
    if not user or not user.is_authenticated or not user.is_active:
        raise PermissionDenied("An active account is required")


def require_workspace_role(workspace, user, action, *, allow_inactive=False):
    _active_actor(user)
    if action not in set().union(*ROLE_ACTIONS.values()):
        raise PermissionDenied("Unknown workspace action")
    # A disabled flag must never convert a managed workspace back to legacy.
    if action not in READ_ACTIONS:
        require_local_saas()
    if not account_is_active(workspace.owner_id):
        raise PermissionDenied("The workspace owner is inactive")
    membership = Membership.objects.filter(
        workspace=workspace, user=user, active=True, user__is_active=True
    ).first()
    if membership is None or action not in ROLE_ACTIONS.get(membership.role, set()):
        raise PermissionDenied("This workspace role does not allow this action")
    if (not workspace.active or workspace.closed_at is not None) and not allow_inactive:
        if action not in READ_ACTIONS:
            raise PermissionDenied("The workspace is suspended")
    return membership


def workspace_for_owner(owner_id, *, for_update=False, nowait=False):
    query = Workspace.objects.select_related("owner")
    if for_update:
        query = query.select_for_update(of=("self",), nowait=nowait)
    return query.filter(owner_id=owner_id).first()


def resolve_workspace(request):
    _active_actor(request.user)
    raw = request.headers.get("X-Workspace-ID", "").strip()
    if raw:
        try:
            identifier = uuid.UUID(raw)
        except (ValueError, TypeError, AttributeError):
            raise ValidationError({"workspace": "X-Workspace-ID must be a UUID"}) from None
        workspace = Workspace.objects.select_related("owner").filter(pk=identifier).first()
        if workspace is None:
            raise PermissionDenied("Workspace access denied")
        require_workspace_role(workspace, request.user, "workspace_read")
        return workspace
    workspace = workspace_for_owner(request.user.pk)
    if workspace is not None:
        require_workspace_role(workspace, request.user, "workspace_read")
    return workspace


def effective_owner_id(request, action):
    workspace = resolve_workspace(request)
    if workspace is None:
        return request.user.pk
    require_workspace_role(workspace, request.user, action)
    return workspace.owner_id


def scope_queryset(qs, request, ownerpath="owner_id", action="definitions_read"):
    return qs.filter(**{ownerpath: effective_owner_id(request, action)})


def require_workflow_actor(workflow, user, action="runs_execute"):
    _active_actor(user)
    workspace = workspace_for_owner(workflow.owner_id)
    if workspace is None:
        if workflow.owner_id != user.pk and not user.is_staff:
            raise PermissionDenied("Workflow access denied")
        return None
    require_workspace_role(workspace, user, action)
    return workspace


def workspace_for_run(run, *, for_update=False, nowait=False):
    workspace = workspace_for_owner(run.workflow.owner_id, for_update=for_update, nowait=nowait)
    if workspace is None:
        return None
    scope = SaasRunScope.objects.filter(run_id=run.pk).first()
    if scope is not None:
        if (
            scope.workspace_id != workspace.pk
            or scope.owner_id != workspace.owner_id
            or run.billing_owner_id != workspace.owner_id
        ):
            raise PermissionDenied("The frozen workspace scope is invalid")
        return workspace
    grandfather = GrandfatherRun.objects.filter(run_id=run.pk, workspace=workspace).exists()
    if grandfather:
        # Historical execution remains owner scoped, including after opt-in.
        return None
    if workspace.enrollment_mode == Workspace.Mode.MANAGED:
        raise PermissionDenied("A managed run is missing its immutable workspace scope")
    return workspace


def authorize_run_actor(run, user, action="runs_read"):
    _active_actor(user)
    if action not in READ_ACTIONS:
        _require_run_workspace_open(run)
    workspace = workspace_for_run(run)
    from src.triage.access import is_triage_run, require_review_access

    if is_triage_run(run) and action in {"runs_read", "runs_resume", "review"}:
        # Workspace roles never grant review of a ticket by themselves.
        try:
            require_review_access(run, user)
        except ObjectDoesNotExist:
            raise PermissionDenied("An explicit triage assignment is required") from None
    if workspace is None:
        if not is_triage_run(run) and run.workflow.owner_id != user.pk and not user.is_staff:
            raise PermissionDenied("Run access denied")
        return None
    member = require_workspace_role(workspace, user, action)
    if member.role == Membership.Role.OPERATOR and not is_triage_run(run):
        raise PermissionDenied("Operators require an explicit triage assignment")
    return workspace


def record_run_scope(run, user=None, workspace=None):
    workspace = workspace or workspace_for_owner(run.workflow.owner_id)
    if workspace is None:
        return None
    if user is not None:
        require_workspace_role(workspace, user, "runs_execute")
    if run.workflow.owner_id != workspace.owner_id or run.billing_owner_id != workspace.owner_id:
        raise PermissionDenied("Run ownership does not match its workspace")
    scope, _ = SaasRunScope.objects.get_or_create(
        run=run, defaults={"workspace": workspace, "owner_id": workspace.owner_id}
    )
    if scope.workspace_id != workspace.pk or scope.owner_id != workspace.owner_id:
        raise PermissionDenied("The run already has a different workspace scope")
    return scope


def record_command_authorization(command, user, action="runs_execute"):
    workspace = authorize_run_actor(command.run, user, action)
    if workspace is None:
        return None
    grant, _ = SaasCommandAuthorization.objects.get_or_create(
        command=command, defaults={"actor": user, "workspace": workspace, "action": action}
    )
    if (grant.actor_id, grant.workspace_id, grant.action) != (user.pk, workspace.pk, action):
        raise PermissionDenied("The command already has a different actor authorization")
    return grant


def require_command_account_access(command, *, actor_id=None):
    run = command.run
    issued_at = command.authorization_issued_at or command.created_at
    for user_id in {
        run.workflow.owner_id,
        run.billing_owner_id,
        command.authorized_by_id,
        actor_id,
    } - {None}:
        if not account_is_active(user_id, issued_at=issued_at):
            raise AccountAccessRevoked("The command's account authorization was revoked")


def authorize_command_live(command, *, defer_legacy_review=False):
    _require_run_workspace_open(command.run)
    workspace = workspace_for_run(command.run)
    if workspace is None:
        from src.triage.access import is_triage_run

        # The legacy triage handler records revoked human decisions and keeps the
        # approval open. It verifies the same account fence before applying them.
        legacy_decision = command.topic == "resume_workflow" and is_triage_run(command.run)
        if not defer_legacy_review or not legacy_decision:
            require_command_account_access(command)
        return True
    try:
        grant = SaasCommandAuthorization.objects.select_related("actor").get(command=command)
    except SaasCommandAuthorization.DoesNotExist:
        raise PermissionDenied("A managed command is missing its actor authorization") from None
    if grant.workspace_id != workspace.pk or command.authorized_by_id not in (None, grant.actor_id):
        raise PermissionDenied("The command workspace no longer matches its run")
    require_command_account_access(command, actor_id=grant.actor_id)
    authorize_run_actor(command.run, grant.actor, grant.action)
    return True


def assert_run_execution_actor(run, *, command=None):
    _require_run_workspace_open(run)
    workspace = workspace_for_run(run)
    if command is None and workspace is not None and run.execution_token is None:
        raise PermissionDenied("A managed execution requires a current command")
    if command is None and run.execution_token is not None:
        command = run.commands.filter(execution_token=run.execution_token).first()
    if command is None and workspace is None:
        if account_was_revoked(
            run.workflow.owner_id, run.billing_owner_id, issued_at=run.created_at
        ):
            raise AccountAccessRevoked("The run's account authorization was revoked")
        return None
    if command is None or command.run_id != run.pk:
        raise PermissionDenied("A managed execution requires a matching command")
    authorize_command_live(command)
    return workspace


def _require_run_workspace_open(run):
    # An explicit close/suspension applies to future physical actions even for
    # grandfathered runs. History and settlement do not call this write gate.
    workspace = workspace_for_owner(run.workflow.owner_id)
    if workspace is not None and (not workspace.active or workspace.closed_at is not None):
        raise PermissionDenied("The workspace is closed or suspended")
