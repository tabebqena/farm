"""Admin configuration for the adjustment app.

Registers :class:`Adjustment`, :class:`InvoiceItemAdjustment` and
:class:`InvoiceItemAdjustmentLine`, and provides
:class:`FinancialAdjustmentTypeFilter`, an admin list filter that exposes only
user-facing financial adjustment types (internal item-correction types are
hidden).
"""

from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from apps.app_base.admin_guard import NoDeleteModelAdminMixin

from .models import (
    Adjustment,
    AdjustmentType,
    ExpenseLineAdjustment,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentLine,
)


class FinancialAdjustmentTypeFilter(admin.SimpleListFilter):
    """Show only user-facing financial adjustment types in the admin filter,
    excluding internal item-correction types."""

    title = _("type")
    parameter_name = "type"

    def lookups(self, request, model_admin):
        return [
            (t.value, t.label)
            for t in AdjustmentType
            if not AdjustmentType.is_item_correction(t)
        ]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(type=self.value())
        return queryset


@admin.register(Adjustment)
class AdjustmentAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`Adjustment` with a user-facing financial-type filter."""

    list_display = ["id", "operation", "type", "amount", "date", "officer"]
    list_filter = [FinancialAdjustmentTypeFilter]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(InvoiceItemAdjustment)
class InvoiceItemAdjustmentAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`InvoiceItemAdjustment`."""

    list_display = ("id", "operation", "type", "adjustment", "date", "officer")
    list_filter = ("type", "date")
    search_fields = ("operation__description", "reason")
    raw_id_fields = ("operation", "adjustment", "officer")
    date_hierarchy = "date"


@admin.register(InvoiceItemAdjustmentLine)
class InvoiceItemAdjustmentLineAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`InvoiceItemAdjustmentLine`."""

    list_display = (
        "id",
        "adjustment",
        "invoice_item",
        "new_quantity",
        "new_unit_price",
        "batch_number",
        "origin",
    )
    list_filter = ("origin", "batch_number")
    search_fields = ("adjustment__reason", "invoice_item__description")
    raw_id_fields = ("adjustment", "invoice_item")


@admin.register(ExpenseLineAdjustment)
class ExpenseLineAdjustmentAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`ExpenseLineAdjustment`."""

    list_display = (
        "id",
        "operation",
        "expense_line",
        "kind",
        "previous_amount",
        "new_amount",
        "delta",
        "adjustment",
        "date",
        "officer",
    )
    list_filter = ("kind", "origin", "date")
    search_fields = ("operation__description", "reason", "expense_line__description")
    raw_id_fields = ("operation", "expense_line", "adjustment", "officer")
    date_hierarchy = "date"
