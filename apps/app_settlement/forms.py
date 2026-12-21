"""Forms for recording bad-debt write-offs.

:class:`SettlementForm` captures the amount, date and mandatory reason of an
obligation settlement. The parent operation (and therefore the write-off kind
and direction) is supplied by the view.
"""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.app_base.form_fields import amount_field, date_field
from apps.app_base.form_logging import LoggingFormMixin


class SettlementForm(LoggingFormMixin, forms.Form):
    """Amount / reason / date form for a bad-debt write-off."""

    amount = amount_field(_("Amount"), min_value=Decimal("0.01"), placeholder=True)

    reason = forms.CharField(
        label=_("Reason"),
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": _(
                    "Why is this amount uncollectible? "
                    "(e.g. worker left, client defaulted, debtor insolvent)"
                ),
            }
        ),
    )

    date = date_field()
