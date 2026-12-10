from django.urls import path

from .api import (
    MemberDetailView,
    MemberListView,
    WorkspaceCloseView,
    WorkspaceDetailView,
    WorkspaceExportView,
    WorkspaceListView,
)

urlpatterns = [
    path("", WorkspaceListView.as_view(), name="saas-workspaces"),
    path("<uuid:workspace_id>/", WorkspaceDetailView.as_view(), name="saas-workspace"),
    path("<uuid:workspace_id>/close/", WorkspaceCloseView.as_view(), name="saas-workspace-close"),
    path(
        "<uuid:workspace_id>/export/", WorkspaceExportView.as_view(), name="saas-workspace-export"
    ),
    path("<uuid:workspace_id>/members/", MemberListView.as_view(), name="saas-members"),
    path(
        "<uuid:workspace_id>/members/<int:membership_id>/",
        MemberDetailView.as_view(),
        name="saas-member",
    ),
]
