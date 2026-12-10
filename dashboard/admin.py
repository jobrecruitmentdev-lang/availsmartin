from django.contrib import admin
from .models import AdminPortalConfig, AdminPortalSlugHistory, AdminLoginAttempt


@admin.register(AdminPortalConfig)
class AdminPortalConfigAdmin(admin.ModelAdmin):
    list_display = ('admin_slug', 'previous_slug', 'updated_by', 'updated_at')
    readonly_fields = ('previous_slug', 'updated_by', 'updated_at')


@admin.register(AdminPortalSlugHistory)
class AdminPortalSlugHistoryAdmin(admin.ModelAdmin):
    list_display = ('old_slug', 'new_slug', 'changed_by', 'changed_from_ip', 'changed_at')
    readonly_fields = ('old_slug', 'new_slug', 'changed_by', 'changed_from_ip', 'changed_at')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AdminLoginAttempt)
class AdminLoginAttemptAdmin(admin.ModelAdmin):
    list_display = ('ip_address', 'email', 'failed_attempts', 'locked_until', 'last_attempt_at')
    readonly_fields = ('ip_address', 'email', 'failed_attempts', 'locked_until', 'last_attempt_at')
