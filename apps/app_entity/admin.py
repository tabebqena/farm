"""Admin configuration for the entity app.

Registers the :class:`Entity`, :class:`Stakeholder` and
:class:`FinancialCategory` models.
"""

from django.contrib import admin

from apps.app_base.admin_guard import SoftDeleteAdminGuardMixin

from .models import Entity, EntityFile, Stakeholder
from .models.category import FinancialCategory


@admin.register(Entity)
class EntityClass(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`Entity`."""

    ...


@admin.register(EntityFile)
class EntityFileClass(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`EntityFile`."""

    ...



@admin.register(Stakeholder)
class StakeholderClass(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`Stakeholder`."""

    ...


@admin.register(FinancialCategory)
class FinancialCategoryAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`FinancialCategory` — create/edit expense categories."""

    list_display = ("name", "aspect", "description")
    search_fields = ("name", "aspect", "description")
