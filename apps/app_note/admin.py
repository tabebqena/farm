"""Admin configuration for the notes app.

Admin deletion is banned for every model; the user-facing UI has no delete
control either (deletion is a guarded code-level ``delete()`` only).
"""

from django.contrib import admin

from apps.app_base.admin_guard import NoDeleteModelAdminMixin

from .models import Note


@admin.register(Note)
class NoteAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`Note`."""

    list_display = ("title", "scope", "project", "visibility", "author", "created_at")
    list_filter = ("scope", "visibility")
    search_fields = ("title", "body", "project__name", "author__username")
    raw_id_fields = ("project", "author")
    readonly_fields = ("created_at", "updated_at")
