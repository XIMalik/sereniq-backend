from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ['email', 'name', 'role', 'is_active', 'date_joined']
    list_filter = ['role', 'is_active', 'is_staff']
    search_fields = ['email', 'name']
    ordering = ['-date_joined']
    
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Personal Info', {'fields': ('name', 'phone_number')}),
        ('Permissions', {'fields': ('role', 'is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )
    
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'name', 'password1', 'password2', 'role'),
        }),
    )
    
    readonly_fields = ['date_joined', 'last_login']

    # Non-superusers with user permissions (see "User Support") may only manage ordinary accounts. Without these
    # limits they could make themselves superuser, or reset a staff password and sign in as that person.
    PRIVILEGE_FIELDS = ['role', 'is_staff', 'is_superuser', 'groups', 'user_permissions']

    def _protected(self, request, obj):
        if request.user.is_superuser or obj is None:
            return False
        return obj.is_superuser or obj.is_staff or obj.role in ('admin', 'staff')

    def has_change_permission(self, request, obj=None):
        # also guards the admin's change-password page
        return not self._protected(request, obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._protected(request, obj) and super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None and not request.user.is_superuser:
            fields += self.PRIVILEGE_FIELDS
        return fields

    def get_fieldsets(self, request, obj=None):
        if obj is None and not request.user.is_superuser:
            # new accounts get the model default role (team_member)
            return ((None, {'classes': ('wide',), 'fields': ('email', 'name', 'password1', 'password2')}),)
        return super().get_fieldsets(request, obj)


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ['name', 'content_type', 'codename']
    list_filter = ['content_type__app_label']
    search_fields = ['name', 'codename']


class ReadOnlyAdmin(admin.ModelAdmin):
    """For system tables a superuser should be able to inspect but not edit by hand."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(LogEntry)
class LogEntryAdmin(ReadOnlyAdmin):
    list_display = ['action_time', 'user', 'content_type', 'object_repr', 'action_flag']
    list_filter = ['action_flag', 'content_type']
    search_fields = ['object_repr', 'change_message']
    date_hierarchy = 'action_time'


@admin.register(ContentType)
class ContentTypeAdmin(ReadOnlyAdmin):
    list_display = ['app_label', 'model']
    list_filter = ['app_label']

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Session)
class SessionAdmin(ReadOnlyAdmin):
    list_display = ['session_key', 'expire_date']
    ordering = ['-expire_date']
