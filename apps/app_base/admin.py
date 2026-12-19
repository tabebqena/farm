"""Admin configuration for the base app.

Registers the custom :class:`User` model with the auth admin. Admin deletion
is banned for every model (see ``admin_guard``), including auth groups.
"""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import Group

from .admin_guard import NoDeleteModelAdminMixin
from .models import NumberCounter, User

# The admin index adds a "Database export" card with the NotebookLLM Markdown
# download (see ``admin_export.py`` and ``templates/admin/farm_index.html``).
admin.site.index_template = "admin/farm_index.html"


# Django registers a deletable Group admin by default; replace it with the
# delete-banned variant so the admin delete ban covers auth groups too.
admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for auth groups (delete banned like every other model)."""


@admin.register(NumberCounter)
class NumberCounterAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Persistent batch/tag counters (internal state; delete banned)."""

    list_display = ("kind", "scope_content_type", "scope_id", "scope_id_2", "next_value")
    list_filter = ("kind",)
    search_fields = ("scope_id", "scope_id_2")


@admin.register(User)
class UserAdmin(NoDeleteModelAdminMixin, DjangoUserAdmin):
    """Admin for the custom user model (``AbstractUser`` + ``BaseModel``)."""

    list_display = (
        "username",
        "email",
        "first_name",
        "last_name",
        "is_staff",
        "is_active",
    )
    list_filter = ("is_staff", "is_superuser", "is_active", "groups")
    search_fields = ("username", "first_name", "last_name", "email")
