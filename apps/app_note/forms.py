"""Forms for creating and editing notes.

:class:`NoteForm` is the full form (scope and project included);
:class:`ProjectNoteForm` is the compact form used on a project's detail page.
"""

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.app_entity.models import Entity, EntityType

from .models import Note, NoteScope


class NoteForm(forms.ModelForm):
    """Create or edit a note, including its scope and project."""

    class Meta:
        model = Note
        fields = ("title", "body", "scope", "project", "visibility")
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": _("Short summary"),
                    "maxlength": 200,
                }
            ),
            "body": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 6,
                    "placeholder": _("Write the note…"),
                }
            ),
            "scope": forms.Select(attrs={"class": "form-select", "id": "note-scope"}),
            "project": forms.Select(
                attrs={"class": "form-select", "id": "note-project"}
            ),
            "visibility": forms.Select(attrs={"class": "form-select"}),
        }
        labels = {
            "title": _("Title"),
            "body": _("Note"),
            "scope": _("Scope"),
            "project": _("Project"),
            "visibility": _("Visibility"),
        }
        help_texts = {
            "scope": _(
                "Project notes belong to one project; app notes are general."
            ),
            "visibility": _(
                "Private notes are visible only to you; visible notes are "
                "readable by every logged-in user."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = Entity.objects.filter(
            entity_type=EntityType.PROJECT
        ).order_by("name")
        self.fields["project"].required = False
        self.fields["project"].empty_label = _("— Select a project —")

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError(_("A title is required."))
        return title

    def clean(self):
        cleaned = super().clean()
        scope = cleaned.get("scope")
        project = cleaned.get("project")
        if scope == NoteScope.PROJECT and project is None:
            self.add_error(
                "project", _("A project is required for a project note.")
            )
        elif scope == NoteScope.APP and project is not None:
            cleaned["project"] = None
        return cleaned


class ProjectNoteForm(forms.ModelForm):
    """The compact note form shown on a project's detail page."""

    class Meta:
        model = Note
        fields = ("title", "body", "visibility")
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "placeholder": _("Title"),
                    "maxlength": 200,
                }
            ),
            "body": forms.Textarea(
                attrs={
                    "class": "form-control form-control-sm",
                    "rows": 3,
                    "placeholder": _("Write a note about this project…"),
                }
            ),
            "visibility": forms.Select(attrs={"class": "form-select form-select-sm"}),
        }
        labels = {
            "title": _("Title"),
            "body": _("Note"),
            "visibility": _("Visibility"),
        }

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError(_("A title is required."))
        return title
