"""App configuration for the ``app_settlement`` Django application."""

from django.apps import AppConfig


class AppSettlementConfig(AppConfig):
    """Django app configuration for the settlement (bad-debt write-off) app."""

    name = "apps.app_settlement"
