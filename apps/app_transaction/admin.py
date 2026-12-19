"""Admin configuration for the transaction app (registers :class:`Transaction`)."""

from django.contrib import admin

from apps.app_base.admin_guard import NoDeleteModelAdminMixin

from .models import Transaction


# Register your models here.
@admin.register(Transaction)
class TransactionAdmin(NoDeleteModelAdminMixin, admin.ModelAdmin):
    """Admin for :class:`Transaction`."""

    pass
