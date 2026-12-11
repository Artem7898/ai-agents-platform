"""Keep platform finance authority separate from selected workspace roles."""

from rest_framework.permissions import SAFE_METHODS, BasePermission

from src.saas.access import resolve_workspace, workspace_for_owner


def is_platform_finance_account(user):
    return bool(user.is_active and user.is_staff and workspace_for_owner(user.pk) is None)


def is_platform_finance_actor(request):
    user = request.user
    return bool(user.is_active and user.is_staff and resolve_workspace(request) is None)


class PlatformFinancePermission(BasePermission):
    def has_permission(self, request, view):
        return is_platform_finance_actor(request)


class PlatformFinanceWritePermission(PlatformFinancePermission):
    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or super().has_permission(request, view)
