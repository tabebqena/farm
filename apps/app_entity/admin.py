"""Admin configuration for the entity app.

Registers the :class:`Entity`, :class:`EntityFile`, :class:`ContactInfo`,
:class:`Stakeholder`, :class:`FinancialCategory` and
:class:`FinancialCategoriesEntitiesRelations` models.
"""

from django.contrib import admin

from apps.app_base.admin_guard import NoDeleteModelAdminMixin

from .models import (
    ContactInfo,
    Entity,
    EntityFile,
    EntityNotebookExport,
    Stakeholder,
)
from .models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)


@admin.register(Entity)
class EntityClass(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`Entity`."""

    ...


@admin.register(EntityFile)
class EntityFileClass(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`EntityFile`."""

    ...


@admin.register(EntityNotebookExport)
class EntityNotebookExportAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for the per-entity NotebookLM export range."""

    list_display = (
        "entity",
        "exported_from",
        "exported_through",
        "last_source_name",
    )
    raw_id_fields = ("entity",)


@admin.register(ContactInfo)
class ContactInfoAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`ContactInfo` (phone / email / address / website)."""

    list_display = ("entity", "contact_type", "value", "label", "is_primary")
    list_filter = ("contact_type", "label", "is_primary")
    search_fields = ("value", "entity__name")
    raw_id_fields = ("entity",)


@admin.register(FinancialCategoriesEntitiesRelations)
class FinancialCategoriesEntitiesRelationsAdmin(
    NoDeleteModelAdminMixin, admin.ModelAdmin
):
    """Admin for the category ↔ entity through model."""

    list_display = ("entity", "category", "max_limit", "is_active")
    list_filter = ("is_active", "category__aspect")
    search_fields = ("entity__name", "category__name")
    raw_id_fields = ("entity", "category")


@admin.register(Stakeholder)
class StakeholderClass(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`Stakeholder`."""

    ...


@admin.register(FinancialCategory)
class FinancialCategoryAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`FinancialCategory` — create/edit expense categories."""

    list_display = ("name", "aspect", "description")
    search_fields = ("name", "aspect", "description")
