"""Admin configuration for the notes app.

Deletes go through the project's admin-only soft-delete guard; the user-facing
UI has no delete control.
"""

from django.contrib import admin

from apps.app_base.admin_guard import SoftDeleteAdminGuardMixin

from .models import Note


@admin.register(Note)
class NoteAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`Note`."""

    list_display = ("title", "scope", "project", "visibility", "author", "created_at")
    list_filter = ("scope", "visibility")
    search_fields = ("title", "body", "project__name", "author__username")
    raw_id_fields = ("project", "author")
    readonly_fields = ("created_at", "updated_at", "deleted_at")
