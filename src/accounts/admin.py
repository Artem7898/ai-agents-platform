from django.contrib import admin

from .models import AccountToken, Identity, LocalNotification


@admin.register(Identity)
class IdentityAdmin(admin.ModelAdmin):
    list_display = ("user", "normalized_email", "verified_at", "verification_source")
    readonly_fields = (
        "user",
        "normalized_email",
        "verified_at",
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
