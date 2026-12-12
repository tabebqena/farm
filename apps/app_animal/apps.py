"""App configuration for the ``app_animal`` (Animal Health) Django application."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AppAnimalConfig(AppConfig):
    """Django app configuration for the animal-health app."""

    name = "apps.app_animal"
    verbose_name = _("Animal Health")
