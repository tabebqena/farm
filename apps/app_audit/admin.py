"""Read-only admin registrations for the audit trail.

Audit records are written by the app and the ``purge_savelogs`` command only;
the admin is a read/inspection surface, so add/change/delete are all disabled.
"""

from django.contrib import admin

from .models import (
    DB_Event,
    ActionTrace,
    AuditRevision,
    SaveLog,
)


@admin.register(ActionTrace)
class ActionTraceAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "actor",
        "method",
        "action",
        "path",
        "status",
        "duration_ms",
    )
    list_filter = ("status", "method", "created_at")
    search_fields = ("path", "action", "actor__username", "error")
    date_hierarchy = "created_at"
    readonly_fields = (
        "created_at",
        "actor",
        "method",
        "path",
        "action",
        "view_kwargs",
        "payload",
        "status",
        "error",
        "root_app",
        "root_model",
        "root_pk",
        "group_key",
        "duration_ms",
        "ip",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SaveLog)
class SaveLogAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "app_label",
        "model",
        "object_id",
        "kind",
        "is_derived",
        "role",
        "reason_code",
        "trace",
    )
    list_filter = ("is_derived", "kind", "app_label", "model", "created_at")
    search_fields = ("object_id", "object_repr", "role", "reason_code")
    date_hierarchy = "created_at"
    readonly_fields = (
        "trace",
        "created_at",
        "actor",
        "app_label",
        "model",
        "object_id",
        "object_repr",
        "kind",
        "new_shape",
        "is_derived",
        "role",
        "reason_code",
        "reason_text",
        "origin",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditRevision)
class AuditRevisionAdmin(admin.ModelAdmin):
    list_display = (
        "recorded_at",
        "git_commit",
        "version",
        "is_baseline",
        "label",
    )
    list_filter = ("is_baseline", "version", "git_commit")
    date_hierarchy = "recorded_at"
    readonly_fields = (
        "recorded_at",
        "git_commit",
        "version",
        "applied_migrations",
        "sequence_high_water",
        "is_baseline",
        "label",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DB_Event)
class DB_EventAdmin(admin.ModelAdmin):
    list_display = (
        "occurred_at",
        "action",
        "app_label",
        "model",
        "object_id",
        "actor",
        "request_id",
        "is_baseline",
        "is_derived",
    )
    list_filter = (
        "action",
        "is_baseline",
        "is_derived",
        "app_label",
        "model",
        "occurred_at",
    )
    search_fields = ("object_id", "object_repr", "request_id", "actor__username", "role")
    date_hierarchy = "occurred_at"
    readonly_fields = (
        "occurred_at",
        "revision",
        "request_id",
        "actor",
        "action",
        "app_label",
        "model",
        "object_id",
        "object_repr",
        "new_state",
        "old_state",
        "state_hash",
        "is_derived",
        "role",
        "reason_code",
        "reason_text",
        "origin",
        "is_baseline",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
