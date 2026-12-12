"""Death-operation proxy.

:class:`DeathOperation` records the death of an individual animal; as a stock
event it also drives the corresponding inventory movement.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_operation.models.operation import Operation, StockEventMixin


class DeathOperation(StockEventMixin, Operation):
    """
    Records a livestock death event.

    A death removes an existing Animal/Batch from active inventory with no cash
    flow — the project's asset value is written off to the system entity.
    The invoice item links to the existing Animal/Batch (same as CAPITAL_LOSS),
    but signals to the save handler that the asset should be marked as deceased
    rather than merely devalued.
    """

    url_str = "death"
    label = _("Death")
    _source_role = "url"
    _dest_role = "system"

    class Meta:
        proxy = True
        verbose_name = _("Death")

    def clean_source(self):
        """Require the death source to be a Project entity."""
        if not self.source.is_project:
            raise ValidationError(_("Death source must be a Project entity."))

    def clean_destination(self):
        """Require the death destination to be the System entity."""
        if not self.destination.is_system:
            raise ValidationError(_("Death destination must be the System entity."))
