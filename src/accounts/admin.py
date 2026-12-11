from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.core.exceptions import PermissionDenied
from django.db import transaction

from .models import AccountToken, Identity, LocalNotification
from .revocation import suspend_account

User = get_user_model()


admin.site.unregister(User)


@admin.register(User)
class AccountUserAdmin(UserAdmin):
    actions = ("disable_and_revoke_local_tokens",)

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        if not change:
            return super().save_model(request, obj, form, change)
        current = User.objects.select_for_update().get(pk=obj.pk)
        # The form may have been loaded before a concurrent verification or
        # password change. Preserve the locked copy of every untouched field.
        for field in User._meta.concrete_fields:
            if field.name not in form.changed_data:
                setattr(obj, field.attname, getattr(current, field.attname))
        if obj.is_active and not current.is_active:
            from .models import AccountDeletionRequest

            if AccountDeletionRequest.objects.filter(account_id=obj.pk).exists():
                raise PermissionDenied("Account deletion has been requested")
        super().save_model(request, obj, form, change)
        if current.is_active and not obj.is_active:
            suspend_account(obj.pk)

    @admin.action(
        permissions=["change"], description="Disable selected users and revoke account access"
    )
    @transaction.atomic
    def disable_and_revoke_local_tokens(self, request, queryset):
        selected = queryset.order_by().values("pk")
        users = User.objects.select_for_update().filter(pk__in=selected).order_by("pk")
        for user in users:
            suspend_account(user.pk)
            self.log_change(request, user, "Disabled account and revoked account access.")


@admin.register(Identity)
class IdentityAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "normalized_email",
        "verified_at",
        "verification_source",
        "pending_signup_activation",
    )
    readonly_fields = (
        "user",
        "normalized_email",
        "verified_at",
        "pending_signup_activation",
        "verification_source",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AccountToken)
class AccountTokenAdmin(admin.ModelAdmin):
    list_display = ("id", "purpose", "created_at", "expires_at", "consumed_at")
    fields = ("id", "purpose", "created_at", "expires_at", "consumed_at")
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LocalNotification)
class LocalNotificationAdmin(admin.ModelAdmin):
    list_display = ("id", "token", "created_at")
    fields = ("id", "token", "created_at")
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
