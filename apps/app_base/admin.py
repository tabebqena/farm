"""Admin configuration for the base app.

Registers the custom :class:`User` model with the auth admin, keeping the
project's soft-delete guard authoritative for admin deletes.
"""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .admin_guard import SoftDeleteAdminGuardMixin
from .models import User


@admin.register(User)
class UserAdmin(SoftDeleteAdminGuardMixin, DjangoUserAdmin):
    """Admin for the custom user model (``AbstractUser`` + ``BaseModel``)."""

    list_display = (
        "username",
        "email",
        "first_name",
        "last_name",
        "is_staff",
        "is_active",
    )
    list_filter = ("is_staff", "is_superuser", "is_active", "groups")
    search_fields = ("username", "first_name", "last_name", "email")
