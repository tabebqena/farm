"""App configuration for the ``app_base`` Django application."""

from django.apps import AppConfig


class AppBaseConfig(AppConfig):
    """Django app configuration for the shared base app."""

    name = "apps.app_base"

    def ready(self):
        from django.core.checks import register

        from .admin_guard import check_admin_delete_ban

        register(check_admin_delete_ban)
