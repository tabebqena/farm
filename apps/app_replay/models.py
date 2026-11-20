"""Operational tables for the replay engine.

The journal itself stays in :mod:`apps.app_audit`; this app only records
*replay runs* so a target database can tell whether a bundle has already been
applied. It uses a plain ``Model`` on purpose: it is operational metadata, not
audited business data, so it must not enter the ``SaveLog`` journal.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _


class ReplayRun(models.Model):
    """One execution of ``replay_action_traces`` against this database."""

    bundle_sha256 = models.CharField(
        _("bundle sha256"), max_length=64, db_index=True
    )
    bundle_path = models.CharField(_("bundle path"), max_length=512, blank=True, default="")
    source_version = models.CharField(
        _("source version"), max_length=64, blank=True, default=""
    )
    replayed_at = models.DateTimeField(_("replayed at"), auto_now_add=True, db_index=True)
    traces_ok = models.PositiveIntegerField(_("traces replayed"), default=0)
    traces_skipped = models.PositiveIntegerField(_("traces skipped"), default=0)
    traces_failed = models.PositiveIntegerField(_("traces failed"), default=0)
    users_created = models.PositiveIntegerField(_("users created"), default=0)
    prelude_created = models.PositiveIntegerField(_("prelude rows created"), default=0)
    notes = models.JSONField(_("notes"), default=dict, blank=True)

    class Meta:
        verbose_name = _("replay run")
        verbose_name_plural = _("replay runs")
        ordering = ["-replayed_at", "-pk"]

    def __str__(self):
        return f"{self.bundle_sha256[:12]} @ {self.replayed_at:%Y-%m-%d %H:%M}"
