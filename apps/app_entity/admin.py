"""Admin configuration for the entity app.

Registers the :class:`Entity`, :class:`EntityFile`, :class:`ContactInfo`,
:class:`Stakeholder`, :class:`FinancialCategory` and
:class:`FinancialCategoriesEntitiesRelations` models.
"""

from django.contrib import admin

from apps.app_base.admin_guard import SoftDeleteAdminGuardMixin

from .models import ContactInfo, Entity, EntityFile, Stakeholder
from .models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)


@admin.register(Entity)
class EntityClass(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`Entity`."""

    ...


@admin.register(EntityFile)
class EntityFileClass(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`EntityFile`."""

    ...


@admin.register(ContactInfo)
class ContactInfoAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`ContactInfo` (phone / email / address / website)."""

    list_display = ("entity", "contact_type", "value", "label", "is_primary")
    list_filter = ("contact_type", "label", "is_primary")
    search_fields = ("value", "entity__name")
    raw_id_fields = ("entity",)


@admin.register(FinancialCategoriesEntitiesRelations)
class FinancialCategoriesEntitiesRelationsAdmin(
    SoftDeleteAdminGuardMixin, admin.ModelAdmin
):
    """Admin for the category ↔ entity through model."""

    list_display = ("entity", "category", "max_limit", "is_active")
    list_filter = ("is_active", "category__aspect")
    search_fields = ("entity__name", "category__name")
    raw_id_fields = ("entity", "category")


@admin.register(Stakeholder)
class StakeholderClass(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`Stakeholder`."""

    ...


@admin.register(FinancialCategory)
class FinancialCategoryAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`FinancialCategory` — create/edit expense categories."""

    list_display = ("name", "aspect", "description")
    search_fields = ("name", "aspect", "description")
