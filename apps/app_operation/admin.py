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
from .models.proxies import PROXY_MAP


@admin.register(Operation)
class OperationAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin view of an :class:`Operation` with entity links."""

    list_display = (
        "id",
        "operation_type",
        "source",
        "destination",
        "amount",
        "date",
        "officer",
    )
    list_filter = ("operation_type", "date")
    search_fields = ("description", "source__name", "destination__name")
    date_hierarchy = "date"
    list_select_related = ("source", "destination", "officer")
    readonly_fields = ("source_link", "destination_link")
    fieldsets = (
        ("Entities", {"fields": ("source_link", "destination_link")}),
        (
            "Operation Details",
            {"fields": ("operation_type", "amount", "date", "description")},
        ),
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


class OperationProxyAdmin(OperationAdmin):
    """Operation admin filtered to the operation types a proxy owns."""

    operation_types = ()

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if not self.operation_types:
            return queryset
        return queryset.filter(operation_type__in=self.operation_types)


def _register_operation_proxies():
    """Register every concrete operation proxy with a type-filtered admin."""
    proxy_types: dict[type, list[str]] = {}
    for operation_type, proxy in PROXY_MAP.items():
        proxy_types.setdefault(proxy, []).append(operation_type)
    for proxy, operation_types in proxy_types.items():
        admin.site.register(
            proxy,
            type(
                f"{proxy.__name__}Admin",
                (OperationProxyAdmin,),
                {"operation_types": tuple(operation_types)},
            ),
        )


_register_operation_proxies()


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
