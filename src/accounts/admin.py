from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.db import transaction
from django.utils import timezone

from .models import AccountToken, Identity, LocalNotification

User = get_user_model()


def _revoke_local_verification_and_reset(user_id):
    # Callers hold the user row lock, as do verification and reset services.
    Identity.objects.filter(user_id=user_id, pending_signup_activation=True).update(
        pending_signup_activation=False
    )
    AccountToken.objects.filter(identity__user_id=user_id, consumed_at=None).update(
        consumed_at=timezone.now()
    )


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
        super().save_model(request, obj, form, change)
        if current.is_active and not obj.is_active:
            _revoke_local_verification_and_reset(obj.pk)

    @admin.action(
        permissions=["change"], description="Disable selected users and revoke local account tokens"
    )
    @transaction.atomic
    def disable_and_revoke_local_tokens(self, request, queryset):
        selected = queryset.order_by().values("pk")
        users = User.objects.select_for_update().filter(pk__in=selected).order_by("pk")
        for user in users:
            if user.is_active:
                user.is_active = False
                user.save(update_fields=["is_active"])
            _revoke_local_verification_and_reset(user.pk)
            self.log_change(request, user, "Disabled account and revoked local tokens.")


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
