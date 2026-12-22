"""Audit / provenance models powering the "What happened & why" views.

Two records work together:

- :class:`ActionTrace` — one row per mutating user action. It stores the raw
  request input (the ``payload``) so a user can see exactly what they submitted
  (display level 1: *USERINPUT*).
- :class:`SaveLog` — one row per :meth:`BaseModel.save`. It stores the row's
  full post-save shape. Every row is display level 3 (*Every save*); rows whose
  ``is_derived`` flag is set are display level 2 (*Auto-created rows*), carrying
  the ``role`` / ``reason`` that explains why the app created them.

These are infrastructure models, so they deliberately subclass
``django.db.models.Model`` rather than :class:`apps.app_base.models.BaseModel`:
they are append-only, must never be soft-deleted, and must not be tracked by
themselves. They are physically removed with ``manage.py purge_savelogs``.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.app_audit.reasons import reason_display as _reason_display


class SaveKind(models.TextChoices):
    """How a tracked row was written."""

    CREATE = "create", _("Create")
    UPDATE = "update", _("Update")
    # Historical only: emitted by the pre-hard-delete soft-delete era, never
    # written any more. Kept so old journal rows stay valid/displayable.
    SOFT_DELETE = "soft_delete", _("Soft delete")
    HARD_DELETE = "hard_delete", _("Hard delete")


class TraceStatus(models.TextChoices):
    """Outcome of a traced user action."""

    IN_PROGRESS = "in_progress", _("In progress")
    SUCCESS = "success", _("Success")
    FAILED = "failed", _("Failed")


class ActionTrace(models.Model):
    """One mutating user action (a request) and the input that triggered it.

    Display level 1 (*USERINPUT*). The row is created lazily: the middleware
    stashes a draft for every mutating request, and the draft is flushed the
    first time the request writes a tracked row — inside the same transaction
    as that write. A request that never writes anything (failed validation,
    guard rejection, session-only wizard step) leaves no trace, and a rolled
    back write takes its trace with it.
    """

    created_at = models.DateTimeField(_("created at"), auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("actor"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="action_traces",
    )
    method = models.CharField(_("method"), max_length=10, blank=True, default="")
    path = models.CharField(_("path"), max_length=512, blank=True, default="")
    action = models.CharField(_("action"), max_length=200, blank=True, default="")
    view_kwargs = models.JSONField(_("view kwargs"), default=dict, blank=True)
    payload = models.JSONField(_("payload"), default=dict, blank=True)
    status = models.CharField(
        _("status"),
        max_length=20,
        choices=TraceStatus.choices,
        default=TraceStatus.IN_PROGRESS,
        db_index=True,
    )
    error = models.TextField(_("error"), blank=True, default="")
    root_app = models.CharField(_("root app"), max_length=100, blank=True, default="")
    root_model = models.CharField(_("root model"), max_length=100, blank=True, default="")
    root_pk = models.CharField(_("root pk"), max_length=64, blank=True, default="")
    group_key = models.CharField(
        _("group key"), max_length=128, blank=True, default="", db_index=True
    )
    duration_ms = models.PositiveIntegerField(_("duration (ms)"), null=True, blank=True)
    ip = models.GenericIPAddressField(_("ip"), null=True, blank=True)

    class Meta:
        verbose_name = _("action trace")
        verbose_name_plural = _("action traces")
        ordering = ("-created_at", "-pk")
        indexes = [
            models.Index(fields=("status", "created_at")),
            models.Index(fields=("actor", "created_at")),
        ]

    def __str__(self):
        who = self.actor.username if self.actor else _("anonymous")
        return _("%(action)s by %(who)s @ %(when)s") % {
            "action": self.action or self.path,
            "who": who,
            "when": f"{self.created_at:%Y-%m-%d %H:%M:%S}",
        }

    @property
    def derived_saves(self):
        """The auto-created rows recorded for this action (display level 2)."""
        return self.saves.filter(is_derived=True)

    @property
    def all_saves(self):
        """Every tracked save for this action (display level 3)."""
        return self.saves.all()


class DBEventAction(models.TextChoices):
    """DB-level audit event actions."""

    CREATE = "create", _("Create")
    UPDATE = "update", _("Update")
    DELETE = "delete", _("Delete")


class AuditRevision(models.Model):
    """Deployment / audit-baseline snapshot metadata.

    ``applied_migrations`` and ``sequence_high_water`` are audit-only snapshots;
    they never drive schema creation or application logic.
    """

    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)
    git_commit = models.CharField(max_length=80, blank=True, default="")
    version = models.CharField(max_length=40, blank=True, default="")
    applied_migrations = models.JSONField(default=list, blank=True)
    sequence_high_water = models.JSONField(default=dict, blank=True)
    is_baseline = models.BooleanField(default=False, db_index=True)
    label = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        verbose_name = _("audit revision")
        verbose_name_plural = _("audit revisions")
        ordering = ("-recorded_at", "-pk")

    def __str__(self):
        kind = "baseline" if self.is_baseline else "revision"
        return f"{kind} {self.git_commit or 'unknown'} @ {self.recorded_at}"


class DB_Event(models.Model):
    """One DB-level create/update/delete event (new state of the row).

    ``new_state`` holds the post-save shape for create/update; delete events
    keep the pre-delete (removed) shape in ``old_state``. This is the new
    source of truth for DB audit/replay; legacy :class:`SaveLog` rows are kept
    untouched for manual inspection.
    """

    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    revision = models.ForeignKey(
        AuditRevision,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="events",
    )
    request_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="db_events",
    )
    action = models.CharField(max_length=20, choices=DBEventAction.choices)
    app_label = models.CharField(max_length=100)
    model = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)
    object_repr = models.CharField(max_length=255, blank=True, default="")
    new_state = models.JSONField(default=dict, blank=True)
    old_state = models.JSONField(default=dict, blank=True)
    state_hash = models.CharField(max_length=64, blank=True, default="")
    is_derived = models.BooleanField(default=False, db_index=True)
    role = models.CharField(max_length=100, blank=True, default="")
    reason_code = models.CharField(max_length=100, blank=True, default="")
    reason_text = models.TextField(blank=True, default="")
    origin = models.CharField(max_length=32, blank=True, default="")
    is_baseline = models.BooleanField(default=False, db_index=True)

    class Meta:
        verbose_name = _("DB event")
        verbose_name_plural = _("DB events")
        ordering = ("occurred_at", "pk")
        indexes = [
            models.Index(fields=("app_label", "model", "object_id")),
            models.Index(fields=("action", "occurred_at")),
            models.Index(fields=("request_id", "occurred_at")),
            models.Index(fields=("is_baseline", "occurred_at")),
        ]

    def __str__(self):
        return f"{self.action} {self.app_label}.{self.model}:{self.object_id}"

    @property
    def reason_display(self):
        return _reason_display(self.reason_code) or self.reason_text


class SaveLog(models.Model):
    """One ``save()`` of a tracked model, storing the row's new shape.

    ``new_shape`` holds the row's full field values *after* the save (for
    ``hard_delete`` rows: the pre-delete shape), so it is self-contained and
    survives a later physical deletion of the row. Derived rows
    (``is_derived=True``) also carry ``role`` / ``reason_code`` / ``reason_text``
    describing which app rule created them and why.
    """

    trace = models.ForeignKey(
        ActionTrace,
        verbose_name=_("action trace"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="saves",
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("actor"),
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="save_logs",
    )
    app_label = models.CharField(_("app label"), max_length=100)
    model = models.CharField(_("model"), max_length=100)
    object_id = models.CharField(_("object id"), max_length=64)
    object_repr = models.CharField(_("object"), max_length=255, blank=True, default="")
    kind = models.CharField(_("kind"), max_length=20, choices=SaveKind.choices)
    new_shape = models.JSONField(_("new shape"), default=dict, blank=True)
    is_derived = models.BooleanField(_("auto-created"), default=False, db_index=True)
    role = models.CharField(_("role"), max_length=100, blank=True, default="")
    reason_code = models.CharField(
        _("reason code"), max_length=100, blank=True, default=""
    )
    reason_text = models.TextField(_("reason"), blank=True, default="")
    origin = models.CharField(_("origin"), max_length=32, blank=True, default="")

    class Meta:
        verbose_name = _("save log")
        verbose_name_plural = _("save logs")
        ordering = ("pk",)
        indexes = [
            models.Index(fields=("app_label", "model", "object_id")),
            models.Index(fields=("trace", "created_at")),
            models.Index(fields=("is_derived", "created_at")),
        ]

    def __str__(self):
        tag = f" [{self.role}]" if self.is_derived else ""
        return f"{self.app_label}.{self.model}:{self.object_id} ({self.kind}){tag}"

    @property
    def reason_display(self):
        """Translated explanation for known codes; stored text otherwise."""
        return _reason_display(self.reason_code) or self.reason_text
