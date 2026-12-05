"""Read-only admin registration for the replay app.

:class:`ReplayRun` rows are written by the replay engine, not by users, so the
admin is an inspection surface only.
"""

from django.contrib import admin

from .models import ReplayRun


@admin.register(ReplayRun)
class ReplayRunAdmin(admin.ModelAdmin):
    """Read-only admin for :class:`ReplayRun`."""

    list_display = (
        "replayed_at",
        "bundle_sha256",
        "source_version",
        "traces_ok",
        "traces_skipped",
        "traces_failed",
    )
    list_filter = ("source_version", "replayed_at")
    search_fields = ("bundle_sha256", "bundle_path", "source_version")
    date_hierarchy = "replayed_at"
    readonly_fields = (
        "bundle_sha256",
        "bundle_path",
        "source_version",
        "replayed_at",
        "traces_ok",
        "traces_skipped",
        "traces_failed",
        "users_created",
        "prelude_created",
        "notes",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
