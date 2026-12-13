"""Admin configuration for the settlement (bad-debt write-off) app."""

from django.contrib import admin

from apps.app_base.admin_guard import SoftDeleteAdminGuardMixin

from .models import ObligationSettlement


@admin.register(ObligationSettlement)
class ObligationSettlementAdmin(SoftDeleteAdminGuardMixin, admin.ModelAdmin):
    """Admin for :class:`ObligationSettlement`."""

    list_display = ["id", "operation", "kind", "amount", "date", "officer"]
    list_filter = ["kind", "date"]
    search_fields = ["operation__description", "reason"]
    readonly_fields = ["created_at", "updated_at"]
    raw_id_fields = ["operation", "officer"]
    date_hierarchy = "date"
