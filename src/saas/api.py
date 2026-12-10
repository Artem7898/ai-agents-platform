"""Authenticated local workspace management; invitation tokens live in accounts."""

from typing import Any, cast

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .access import READ_ACTIONS, ROLE_ACTIONS, local_saas_enabled, require_workspace_role
from .models import Membership, Workspace
from .services import close_workspace, create_workspace, set_membership, update_workspace


class WorkspaceCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    enrollment_mode = serializers.ChoiceField(choices=["managed"], default="managed")


class WorkspaceUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    active = serializers.BooleanField(required=False)


class MembershipUpdateSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=["admin", "operator", "billing"], required=False)
    active = serializers.BooleanField(required=False)


def workspace_payload(workspace, user):
    membership = require_workspace_role(workspace, user, "workspace_read")
    capabilities = ROLE_ACTIONS[membership.role]
    if not local_saas_enabled() or not workspace.active or workspace.closed_at is not None:
        capabilities = capabilities & READ_ACTIONS
    return {
        "id": str(workspace.pk),
        "name": workspace.name,
        "owner_id": workspace.owner_id,
        "role": membership.role,
        "active": workspace.active,
        "enrollment_mode": workspace.enrollment_mode,
        "enrolled_at": workspace.enrolled_at.isoformat() if workspace.enrolled_at else None,
        "created_at": workspace.created_at.isoformat(),
        "closed_at": workspace.closed_at.isoformat() if workspace.closed_at else None,
        "capabilities": sorted(capabilities),
    }


def membership_payload(member):
    return {
        "id": member.pk,
        "user_id": member.user_id,
        "username": member.user.username,
        "role": member.role,
        "active": member.active,
    }


class LocalWorkspaceView(APIView):
    authentication_classes = (SessionAuthentication, TokenAuthentication)
    permission_classes = (IsAuthenticated,)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


class WorkspaceListView(LocalWorkspaceView):
    def get(self, request):
        if not request.user.is_active:
            raise PermissionDenied("An active account is required")
        workspaces = (
            Workspace.objects.filter(
                memberships__user=request.user,
                memberships__active=True,
                owner__is_active=True,
            )
            .select_related("owner")
            .order_by("created_at")
        )
        return Response(
            {
                "local_saas_enabled": local_saas_enabled(),
                "results": [workspace_payload(workspace, request.user) for workspace in workspaces],
            }
        )

    def post(self, request):
        serializer = WorkspaceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = cast(dict[str, Any], serializer.validated_data)
        try:
            workspace = create_workspace(
                request.user,
                data["name"],
                data["enrollment_mode"],
            )
        except ValueError as error:
            raise ValidationError({"detail": str(error)}) from None
        return Response({"workspace": workspace_payload(workspace, request.user)}, status=201)


class WorkspaceDetailView(LocalWorkspaceView):
    def get(self, request, workspace_id):
        workspace = get_object_or_404(Workspace.objects.select_related("owner"), pk=workspace_id)
        return Response({"workspace": workspace_payload(workspace, request.user)})

    def patch(self, request, workspace_id):
        workspace = get_object_or_404(Workspace, pk=workspace_id)
        serializer = WorkspaceUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = cast(dict[str, Any], serializer.validated_data)
        try:
            workspace = update_workspace(
                request.user,
                workspace,
                name=data.get("name"),
                active=data.get("active"),
            )
        except ValueError as error:
            raise ValidationError({"detail": str(error)}) from None
        return Response({"workspace": workspace_payload(workspace, request.user)})


class MemberListView(LocalWorkspaceView):
    def get(self, request, workspace_id):
        workspace = get_object_or_404(Workspace.objects.select_related("owner"), pk=workspace_id)
        require_workspace_role(workspace, request.user, "members_read")
        members = (
            Membership.objects.filter(workspace=workspace)
            .select_related("user")
            .order_by("created_at", "pk")
        )
        return Response({"results": [membership_payload(member) for member in members]})


class MemberDetailView(LocalWorkspaceView):
    def patch(self, request, workspace_id, membership_id):
        workspace = get_object_or_404(Workspace.objects.select_related("owner"), pk=workspace_id)
        require_workspace_role(workspace, request.user, "members_manage")
        membership = get_object_or_404(
            Membership.objects.select_related("user"), pk=membership_id, workspace=workspace
        )
        serializer = MembershipUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = cast(dict[str, Any], serializer.validated_data)
        try:
            membership = set_membership(
                request.user,
                workspace,
                membership.user,
                role=data.get("role"),
                active=data.get("active", membership.active),
            )
        except ValueError as error:
            raise ValidationError({"detail": str(error)}) from None
        return Response({"membership": membership_payload(membership)})


class WorkspaceCloseView(LocalWorkspaceView):
    def post(self, request, workspace_id):
        workspace = get_object_or_404(Workspace.objects.select_related("owner"), pk=workspace_id)
        workspace = close_workspace(request.user, workspace)
        return Response({"workspace": workspace_payload(workspace, request.user)})


class WorkspaceExportView(LocalWorkspaceView):
    def get(self, request, workspace_id):
        workspace = get_object_or_404(Workspace.objects.select_related("owner"), pk=workspace_id)
        if not request.user.is_active or request.user.pk != workspace.owner_id:
            raise PermissionDenied("Only the active workspace owner can export metadata")
        from src.agents.models import Agent
        from src.runs.models import WorkflowRun
        from src.workflows.models import Workflow

        # This is deliberately a bounded metadata export, not a claim of full
        # personal-data portability. No request text or credential is included.
        limit = 1000
        queries = {
            "memberships": Membership.objects.filter(workspace=workspace).values(
                "user_id", "user__username", "role", "active"
            ),
            "agents": Agent.objects.filter(owner_id=workspace.owner_id).values("id", "status"),
            "workflows": Workflow.objects.filter(owner_id=workspace.owner_id).values(
                "id", "version"
            ),
            "runs": WorkflowRun.objects.filter(workflow__owner_id=workspace.owner_id).values(
                "id", "status"
            ),
        }
        payload = {
            "format": "workspace_metadata.v1",
            "scope": "bounded metadata only",
            "workspace": workspace_payload(workspace, request.user),
            "limit_per_collection": limit,
            "collections": {},
            "truncated": {},
        }
        for name, query in queries.items():
            rows = list(query.order_by("pk")[: limit + 1])
            payload["truncated"][name] = len(rows) > limit
            payload["collections"][name] = rows[:limit]
        response = Response(payload)
        response["Content-Disposition"] = (
            f'attachment; filename="workspace-{workspace.pk}-metadata.json"'
        )
        return response
