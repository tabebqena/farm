"""Shared model-field factories for repeated audit/line fields."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.app_base.batch import Origin
from apps.app_base.money import MONEY_PLACES


def money_amount_field(label, *, max_digits=22, **kwargs):
    """Decimal money field with the project's standard precision."""
    return models.DecimalField(
        label,
        max_digits=max_digits,
        decimal_places=MONEY_PLACES,
        **kwargs,
    )


def batch_number_field(*, help_text=None):
    """Sequential per-operation/document batch number field."""
    kwargs = {}
    if help_text is not None:
        kwargs["help_text"] = _(help_text)
    return models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        **kwargs,
    )


def origin_model_field(*, help_text=None):
    """Origin marker (AUTO/MANUAL) field for operation-owned rows."""
    kwargs = {}
    if help_text is not None:
        kwargs["help_text"] = _(help_text)
    return models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
        **kwargs,
    )
