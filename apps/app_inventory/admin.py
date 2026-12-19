"""Admin configuration for the inventory app.

Registers :class:`ProductTemplate`, :class:`Product`,
:class:`ProductCapitalValuation`, :class:`InvoiceItem` and
:class:`InventoryMovementLine`, and provides the :class:`InvoiceItemInline`
tabular inline.
"""

from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from apps.app_base.admin_guard import NoDeleteModelAdminMixin

from .models import (
    InventoryMovementLine,
    InvoiceItem,
    Product,
    ProductCapitalValuation,
    ProductTemplate,
)


class InvoiceItemInline(NoDeleteModelAdminMixin, admin.TabularInline):
    """Tabular inline for editing an entity's invoice items."""

    model = InvoiceItem
    extra = 1
    fields = ("product", "description", "quantity", "unit_price")


@admin.register(InvoiceItem)
class InvoiceItemAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`InvoiceItem` (priced invoice lines)."""

    list_display = (
        "id",
        "operation",
        "product_template",
        "description",
        "quantity",
        "unit_price",
        "batch_number",
        "origin",
    )
    list_filter = ("origin", "product_template__nature")
    search_fields = (
        "description",
        "product_template__name",
        "operation__description",
    )
    raw_id_fields = ("operation", "product_template")


@admin.register(ProductTemplate)
class ProductTemplateAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`ProductTemplate`."""

    list_display = (
        "name",
        "nature",
        "animal_type",
        "gender",
        "sub_category",
        "can_die",
        "can_be_consumed",
        "default_unit",
    )
    list_filter = ("nature", "gender", "can_die", "can_be_consumed")
    search_fields = ("name", "animal_type", "tag_prefix")
    filter_horizontal = ("produces",)
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "name_ar",
                    "nature",
                    "sub_category",
                    "default_unit",
                )
            },
        ),
        (
            _("Tagging"),
            {"fields": ("has_tag", "tag_prefix", "minimum_quantity")},
        ),
        (
            _("Animal attributes"),
            {
                "fields": (
                    "animal_type",
                    "gender",
                    "produces",
                    "gives_birth_to",
                    "can_die",
                    "can_be_consumed",
                ),
                "classes": ("wide",),
            },
        ),
        (_("Entities"), {"fields": ("entities",)}),
    )


@admin.register(Product)
class ProductAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`Product` (individual animals / commodities)."""

    list_display = (
        "unique_id",
        "product_template",
        "entity",
        "gender",
        "birth_date",
        "mother",
        "quantity",
        "unit_price",
    )
    list_filter = ("product_template__nature", "gender")
    search_fields = ("unique_id", "product_template__name")
    raw_id_fields = ("entity", "mother")


@admin.register(ProductCapitalValuation)
class ProductCapitalValuationAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`ProductCapitalValuation`."""

    list_display = ("product", "amount", "date", "operation", "officer")
    list_filter = ("operation__operation_type", "date")
    search_fields = ("product__unique_id", "product__product_template__name")
    raw_id_fields = ("product", "operation")


@admin.register(InventoryMovementLine)
class InventoryMovementLineAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`InventoryMovementLine` (receipts and dispatches)."""

    list_display = (
        "id",
        "operation",
        "invoice_item",
        "product",
        "quantity",
        "date",
        "group_key",
        "origin",
    )
    list_filter = ("origin", "date")
    search_fields = (
        "operation__description",
        "invoice_item__description",
        "product__unique_id",
    )
    raw_id_fields = (
        "operation",
        "invoice_item",
        "product",
        "officer",
        "reversal_of",
    )
    date_hierarchy = "date"
