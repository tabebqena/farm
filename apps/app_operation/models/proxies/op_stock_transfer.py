"""Stock-transfer operation proxy.

:class:`StockTransferOperation` moves an existing product (or a quantity of a
commodity) from one project to another. It is a stock event plus a **non-cash**
issuance: the receiving project records the cost and an inter-project payable,
the giving project records an income/credit and an inter-project receivable.
No cash, payment, collection or external funding is created.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_base.mixins import LinkedIssuanceTransactionMixin
from apps.app_operation.models.operation import Operation, StockEventMixin
from apps.app_transaction.transaction_type import TransactionType


class StockTransferOperation(
    LinkedIssuanceTransactionMixin, StockEventMixin, Operation
):
    """Transfer stock from the URL project (source) to a selected project.

    The URL entity is the **source** (the project giving the stock); the
    selected secondary entity is the **destination** (the project receiving it).
    The non-cash ``STOCK_TRANSFER_ISSUANCE`` runs destination -> source, so the
    destination carries the cost/payable and the source the income/receivable.
    """

    url_str = "stock-transfer"
    label = _("Stock Transfer")
    _source_role = "url"
    _dest_role = "post"
    theme_color = "secondary"
    theme_icon = "bi-arrow-left-right"

    # Non-cash issuance: destination owes the source; no payment/collection.
    _issuance_transaction_type = TransactionType.STOCK_TRANSFER_ISSUANCE
    has_invoice = True
    creates_assets = False  # the formset selects an existing source product
    can_pay = False
    is_partially_payable = False
    max_payment_transaction_count = 0
    has_category = False
    has_repayment = False
    is_adjustable = False

    class Meta:
        proxy = True
        verbose_name = _("Stock Transfer")

    @property
    def payment_source_fund(self):
        """The receiver (destination) is the payer of the intercompany balance."""
        return self.destination

    @property
    def payment_target_fund(self):
        """The giver (source) is the payee / receivable holder."""
        return self.source

    def clean(self):
        """Require a destination before the fund mixins validate it."""
        if self.destination_id is None:
            raise ValidationError(_("Stock Transfer destination is required."))
        return super().clean()

    def clean_source(self):
        """Require the transfer source to be a Project entity."""
        if not self.source.is_project:
            raise ValidationError(_("Stock Transfer source must be a Project entity."))

    def clean_destination(self):
        """Require an internal Project destination different from the source."""
        if self.destination_id is None:
            return
        if not self.destination.is_project:
            raise ValidationError(
                _("Stock Transfer destination must be a Project entity.")
            )
        if not self.destination.is_internal:
            raise ValidationError(
                _("Stock Transfer destination must be an internal project.")
            )
        if self.source_id == self.destination_id:
            raise ValidationError(
                _("Stock Transfer source and destination projects must differ.")
            )

    @classmethod
    def get_related_entities(cls, url_entity, config):
        """Active internal projects available as transfer destinations."""
        from apps.app_entity.models import Entity, EntityType

        return (
            Entity.objects.filter(
                entity_type=EntityType.PROJECT,
                is_internal=True,
                active=True,
            )
            .exclude(pk=url_entity.pk)
            .order_by("name")
        )
