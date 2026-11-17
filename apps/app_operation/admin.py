"""Admin configuration for the operation app.

Registers :class:`Operation` and :class:`FinancialPeriod` with custom admin
classes.
"""

from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from apps.app_base.admin_guard import SoftDeleteAdminGuardMixin
from apps.app_entity.models import EntityType

from .models.attachments import OperationAttachment
from .models.expense_line import ExpenseLine
from .models.operation import Operation
from .models.period import FinancialPeriod


@admin.register(Operation)
class OpeartionAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Read-only admin view of an :class:`Operation` with entity links."""

    readonly_fields = ("source_link", "destination_link")
    fieldsets = (
        ("Entities", {"fields": ("source_link", "destination_link")}),
        ("Operation Details", {"fields": ("operation_type", "amount", "date", "description")}),
        ("Period", {"fields": ("period",)}),
        ("Officer", {"fields": ("officer",)}),
    )

    def source_link(self, obj):
        if obj.source.entity_type in (EntityType.SYSTEM, EntityType.WORLD):
            return obj.source.name
        url = reverse(
            "admin:app_entity_entity_change",
            args=[obj.source.pk],
        )
        return format_html(
            '<a href="{}">{}</a>',
            url,
            obj.source.name,
        )

    source_link.short_description = "Source"

    def destination_link(self, obj):
        if obj.destination.entity_type in (
            EntityType.SYSTEM,
            EntityType.WORLD,
        ):
            return obj.destination.name
        url = reverse(
            "admin:app_entity_entity_change",
            args=[obj.destination.pk],
        )
        return format_html(
            '<a href="{}">{}</a>',
            url,
            obj.destination.name,
        )

    destination_link.short_description = "Destination"


@admin.register(FinancialPeriod)
class FinancialPeriodAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`FinancialPeriod`, showing open/closed state."""

    list_display = ("entity", "start_date", "end_date", "is_closed")
    list_filter = ("end_date",)
    readonly_fields = ("entity", "start_date")

    @admin.display(boolean=True)
    def is_closed(self, obj):
        return obj.is_closed


@admin.register(OperationAttachment)
class OperationAttachmentAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`OperationAttachment`."""

    list_display = ("operation", "title", "date")
    readonly_fields = ("operation",)


@admin.register(ExpenseLine)
class ExpenseLineAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`ExpenseLine` (read-only view; lines follow their operation)."""

    list_display = ("operation", "description", "category", "amount")
    readonly_fields = ("operation", "description", "category", "amount")
