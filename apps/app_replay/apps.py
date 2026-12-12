"""App configuration for the ``app_replay`` Django application."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AppReplayConfig(AppConfig):
    """Django app configuration for the audit export/replay engine.

    The engine is deliberately model-light: the journal (``ActionTrace`` /
    ``SaveLog``) lives in :mod:`apps.app_audit`, and bundles are JSON files.
    The only table here is :class:`apps.app_replay.models.ReplayRun`, an
    operational log of what was replayed into which database.
    """

    name = "apps.app_replay"
    verbose_name = _("Action Replay")
