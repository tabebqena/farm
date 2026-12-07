"""Notes domain model.

A :class:`Note` is a free-text record with two independent axes:

* **Scope** — a ``project`` note belongs to one Project entity; an ``app``
  (app-wide) note is general and has no project.
* **Visibility** — a ``private`` note is visible only to its author (staff can
  see and edit every note); a ``visible`` note is readable by any logged-in
  user.

Bodies are stored in full but rendered truncated in lists (see
:attr:`Note.body_excerpt`); the templates expand the remainder with a
"Show more" link, so long notes never bloat a list page.
"""

from django.contrib.auth import get_user_model
from django.db import models
from django.db.models import Q
from django.forms import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_base.logging_utils import audit_logger
from apps.app_base.managers import ActiveManager, DefaultManager, SafeQuerySet
from apps.app_base.models import BaseModel
from apps.app_entity.models import EntityType

User = get_user_model()

# Number of body characters rendered before the "Show more" link.
NOTE_EXCERPT_LENGTH = 240


class NoteScope(models.TextChoices):
    """Whether a note belongs to a project or to the whole app."""

    PROJECT = "project", _("Project")
    APP = "app", _("App")


class NoteVisibility(models.TextChoices):
    """Who may read a note."""

    PRIVATE = "private", _("Private")
    VISIBLE = "visible", _("Visible")


class NoteQuerySet(SafeQuerySet):
    """Queryset helpers for the visibility rules."""

    def visible_to(self, user):
        """Return the notes *user* may read.

        Anonymous users see nothing. Staff users see every note (they may also
        edit any note); everyone else sees visible notes plus their own private
        notes.
        """
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        if user.is_staff:
            return self
        return self.filter(Q(visibility=NoteVisibility.VISIBLE) | Q(author=user))


class NoteManager(ActiveManager):
    """Live notes only, with the visibility helper."""

    def get_queryset(self):
        return NoteQuerySet(self.model, using=self._db).filter(
            deleted_at__isnull=True
        )

    def visible_to(self, user):
        return self.get_queryset().visible_to(user)


class Note(BaseModel):
    """A project-scoped or app-wide note with private/visible visibility."""

    title = models.CharField(_("title"), max_length=200)
    body = models.TextField(_("body"))
    scope = models.CharField(
        _("scope"), max_length=10, choices=NoteScope, default=NoteScope.APP
    )
    project = models.ForeignKey(
        "app_entity.Entity",
        on_delete=models.PROTECT,
        related_name="notes",
        verbose_name=_("project"),
        null=True,
        blank=True,
    )
    visibility = models.CharField(
        _("visibility"),
        max_length=10,
        choices=NoteVisibility,
        default=NoteVisibility.PRIVATE,
    )
    author = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="notes",
        verbose_name=_("author"),
    )

    objects = NoteManager()
    all_objects = DefaultManager

    def clean(self) -> None:
        """Keep ``scope`` and ``project`` consistent."""
        super().clean()
        if self.scope == NoteScope.PROJECT:
            if self.project_id is None:
                raise ValidationError(
                    {"project": _("A project is required for a project note.")}
                )
            if self.project.entity_type != EntityType.PROJECT:
                raise ValidationError(
                    {"project": _("The selected entity is not a project.")}
                )
        elif self.project_id is not None:
            raise ValidationError(
                {"project": _("An app-wide note cannot be linked to a project.")}
            )

    def _split_body(self):
        """Return ``(excerpt, remainder)`` for the truncated body display."""
        body = self.body or ""
        if len(body) <= NOTE_EXCERPT_LENGTH:
            return body, ""
        cut = body[:NOTE_EXCERPT_LENGTH]
        boundary = cut.rfind(" ")
        if boundary >= NOTE_EXCERPT_LENGTH // 2:
            cut = cut[:boundary]
        excerpt = cut.rstrip()
        return excerpt, body[len(excerpt):]

    @property
    def body_excerpt(self) -> str:
        """The leading part of the body shown in lists."""
        return self._split_body()[0]

    @property
    def body_remainder(self) -> str:
        """The rest of the body, revealed by "Show more" (empty if short)."""
        return self._split_body()[1]

    @property
    def is_truncated(self) -> bool:
        """True when the body is longer than the excerpt."""
        return bool(self._split_body()[1])

    def save(self, *args, **kwargs):
        """Persist the note and record it on the audit channel."""
        is_new = self.pk is None
        result = super().save(*args, **kwargs)
        audit_logger.info(
            f"note_{'created' if is_new else 'updated'} | Note:{self.pk} | "
            f"user={self.author} | scope={self.scope} | "
            f"project={self.project_id or '-'} | visibility={self.visibility}"
        )
        return result

    def __str__(self):
        return self.title

    class Meta:
        verbose_name = _("note")
        verbose_name_plural = _("notes")
        ordering = ["-created_at"]
