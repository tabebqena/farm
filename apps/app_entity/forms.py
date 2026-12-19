"""Forms for editing :class:`Entity` records.

:class:`PersonForm` and :class:`ProjectForm` create / update person and project
entities, enforcing that the entity name is unique (excluding the instance being
edited) and styling the fields for the project UI.
"""

from datetime import date

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.app_base.form_logging import LoggingFormMixin
from apps.app_base.logging_utils import logger
from apps.app_entity.models import Entity, EntityType, normalize_notebook_uid


class _NotebookUidFormMixin:
    """Normalize the NotebookLM notebook id entered on entity edit forms."""

    def clean_notebook_uid(self):
        value = self.cleaned_data.get("notebook_uid")
        try:
            return normalize_notebook_uid(value)
        except ValueError as exc:
            raise forms.ValidationError(exc) from exc


class PersonForm(_NotebookUidFormMixin, LoggingFormMixin, forms.ModelForm):
    """Form for editing a Person entity."""

    start_date = forms.DateField(
        required=False,
        initial=date.today,
        label=_("Start Date"),
        help_text=_("Entries cannot be dated before this date."),
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={"type": "date", "class": "form-control"},
        ),
    )

    locked_through = forms.DateField(
        required=False,
        label=_("Books locked through"),
        help_text=_(
            "Staff only: entries dated on or before this day are locked. "
            "Can only move forward."
        ),
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={"type": "date", "class": "form-control"},
        ),
    )

    class Meta:
        model = Entity
        fields = (
            "name",
            "description",
            "notebook_uid",
            "is_worker",
            "is_vendor",
            "is_client",
            "is_shareholder",
            "is_internal",
            "active",
            "locked_through",
        )
        widgets = {
            "name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": _("Full name")}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": _("Personal notes"),
                }
            ),
            "notebook_uid": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": _("NotebookLM notebook UID"),
                    "autocomplete": "off",
                }
            ),
            "is_worker": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_vendor": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_client": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_shareholder": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_internal": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "name": _("Name"),
            "description": _("Private Description"),
            "notebook_uid": _("NotebookLM notebook UID"),
            "is_worker": _("Worker"),
            "is_vendor": _("Vendor"),
            "is_client": _("Client"),
            "is_shareholder": _("Shareholder"),
            "is_internal": _("Internal Entity"),
            "active": _("Active"),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        self.instance.entity_type = EntityType.PERSON
        if self.instance.pk and user is not None and getattr(user, "is_staff", False):
            pass  # staff may set the books lock on existing entities
        else:
            self.fields.pop("locked_through", None)

        if "start_date" in self.fields:
            self.fields["start_date"].widget.attrs["max"] = date.today().isoformat()
        if self.instance.pk:
            self.fields.pop("start_date", None)

    def clean_start_date(self):
        value = self.cleaned_data.get("start_date")
        if value is not None and value > date.today():
            raise forms.ValidationError(_("Start date cannot be in the future."))
        return value or date.today()

    def clean_locked_through(self):
        value = self.cleaned_data.get("locked_through")
        if value is not None and value > date.today():
            raise forms.ValidationError(_("Locked-through date cannot be in the future."))
        current = getattr(self.instance, "locked_through", None)
        if value is not None and current is not None and value < current:
            raise forms.ValidationError(
                _("The lock date can only move forward (currently %(current)s).")
                % {"current": current}
            )
        if value is None and current is not None:
            raise forms.ValidationError(
                _("The lock date can only move forward (currently %(current)s).")
                % {"current": current}
            )
        return value

    def clean_name(self):
        name = self.cleaned_data.get("name")
        logger.debug(
            f"PersonForm.clean_name() | name={name[:50] if name else ''} | "
            f"is_update={bool(self.instance and self.instance.pk)}"
        )

        if not name:
            logger.warning("Name is required")
            raise forms.ValidationError(_("Name is required."))

        # Check uniqueness excluding current instance
        existing = Entity.objects.filter(name=name)
        if self.instance.pk:
            existing = existing.exclude(pk=self.instance.pk)

        if existing.exists():
            logger.warning(f"Entity with this name already exists | name={name}")
            raise forms.ValidationError(_("An entity with this name already exists."))

        logger.debug(f"Name validation passed | name={name[:50] if name else ''}")
        return name


class ProjectForm(_NotebookUidFormMixin, LoggingFormMixin, forms.ModelForm):
    """Form for editing a Project entity."""

    locked_through = forms.DateField(
        required=False,
        label=_("Books locked through"),
        help_text=_(
            "Staff only: entries dated on or before this day are locked. "
            "Can only move forward."
        ),
        widget=forms.DateInput(
            format="%Y-%m-%d",
            attrs={"type": "date", "class": "form-control"},
        ),
    )

    class Meta:
        model = Entity
        fields = (
            "name",
            "description",
            "notebook_uid",
            "is_client",
            "is_vendor",
            "is_internal",
            "active",
            "locked_through",
        )
        widgets = {
            "name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": _("Project name")}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": _("Project scope and goals"),
                }
            ),
            "notebook_uid": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": _("NotebookLM notebook UID"),
                    "autocomplete": "off",
                }
            ),
            "is_client": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_vendor": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_internal": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "name": _("Project Name"),
            "description": _("Description / Scope"),
            "notebook_uid": _("NotebookLM notebook UID"),
            "is_client": _("Act as Client (Can receive invoices)"),
            "is_vendor": _("Act as Vendor (Can charge expenses)"),
            "is_internal": _("Internal Project"),
            "active": _("Active"),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        if self.instance.pk and user is not None and getattr(user, "is_staff", False):
            pass  # staff may set the books lock on existing entities
        else:
            self.fields.pop("locked_through", None)

    def clean_locked_through(self):
        value = self.cleaned_data.get("locked_through")
        if value is not None and value > date.today():
            raise forms.ValidationError(_("Locked-through date cannot be in the future."))
        current = getattr(self.instance, "locked_through", None)
        if value is not None and current is not None and value < current:
            raise forms.ValidationError(
                _("The lock date can only move forward (currently %(current)s).")
                % {"current": current}
            )
        if value is None and current is not None:
            raise forms.ValidationError(
                _("The lock date can only move forward (currently %(current)s).")
                % {"current": current}
            )
        return value

    def clean_name(self):
        name = self.cleaned_data.get("name")
        logger.debug(
            f"ProjectForm.clean_name() | name={name[:50] if name else ''} | "
            f"is_update={bool(self.instance and self.instance.pk)}"
        )

        if not name:
            logger.warning("Project name is required")
            raise forms.ValidationError(_("Project name is required."))

        # Check uniqueness excluding current instance
        existing = Entity.objects.filter(name=name)
        if self.instance.pk:
            existing = existing.exclude(pk=self.instance.pk)

        if existing.exists():
            logger.warning(f"Project with this name already exists | name={name}")
            raise forms.ValidationError(_("A project with this name already exists."))

        logger.debug(f"Project name validation passed | name={name[:50] if name else ''}")
        return name
