"""Shared form field and widget factories for repeated form styling."""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

AMOUNT_STEP = "0.0001"


def amount_widget(
    *, small=False, extra_classes="", placeholder=False
) -> forms.NumberInput:
    """Numeric input widget styled for amount/quantity entry."""
    classes = "form-control form-control-sm" if small else "form-control"
    classes = f"{classes} amount-input"
    if extra_classes:
        classes = f"{classes} {extra_classes}"
    attrs = {
        "class": classes,
        "step": AMOUNT_STEP,
        "inputmode": "decimal",
    }
    if placeholder:
        attrs["placeholder"] = "0.00"
    return forms.NumberInput(attrs=attrs)


def amount_field(
    label,
    *,
    min_value=Decimal("0.01"),
    max_digits=22,
    required=True,
    small=False,
    extra_classes="",
    placeholder=False,
    **kwargs,
) -> forms.DecimalField:
    """Decimal field with the project's standard 4-place amount widget."""
    return forms.DecimalField(
        label=label,
        min_value=min_value,
        decimal_places=4,
        max_digits=max_digits,
        required=required,
        widget=amount_widget(
            small=small,
            extra_classes=extra_classes,
            placeholder=placeholder,
        ),
        **kwargs,
    )


def date_field(label=_("Date"), **kwargs) -> forms.DateField:
    """Date field with the standard HTML date picker styling."""
    return forms.DateField(
        label=label,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
        **kwargs,
    )


def optional_description_field(
    *,
    label=_("Description"),
    placeholder=_("Optional"),
    **kwargs,
) -> forms.CharField:
    """Optional single-line description field used on invoice item forms."""
    return forms.CharField(
        label=label,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": placeholder}
        ),
        **kwargs,
    )
