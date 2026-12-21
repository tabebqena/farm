"""Models for the settlement (bad-debt write-off) app.

Defines :class:`SettlementKind` — the closed catalog of supported write-off
kinds — and :class:`ObligationSettlement`, the document that extinguishes a
collectible receivable that will never be collected.

Design notes
------------
A write-off is **not** an ``Adjustment``: an adjustment changes the declared /
effective amount of an operation, while a write-off settles an obligation that
already exists at its full declared amount. The settlement therefore creates a
single non-cash transaction from the creditor to the debtor, which the
obligation derivations subtract from *both* sides (receivable and payable)
without ever touching ``operation.amount`` or ``effective_amount``.

The document is immutable once saved and reversible through a
counter-transaction, mirroring the adjustment machinery.
"""

from typing import List

from django.conf import settings
from django.db import models
from apps.app_base.fields import BusinessDateTimeField
from django.forms import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.mixins import (
    AmountCleanMixin,
    ImmutableMixin,
    LinkedIssuanceTransactionMixin,
    OfficerMixin,
)
from apps.app_base.models import BaseModel, ReversableModel
from apps.app_base.money import MONEY_PLACES
from apps.app_operation.models.operation_type import OperationType
from apps.app_transaction.models import TransactionType


class SettlementKind(models.TextChoices):
    """Closed catalog of supported bad-debt write-off kinds.

    Only financial receivables are in scope. The stock-transfer settlement is
    deliberately deferred: it needs its own direction and P&L treatment and is
    not part of this scope.
    """

    SALE_BAD_DEBT_WRITE_OFF = (
        "SALE_BAD_DEBT",
        _("Sale: bad debt write-off"),
    )
    WORKER_ADVANCE_BAD_DEBT_WRITE_OFF = (
        "ADV_BAD_DEBT",
        _("Worker advance: bad debt write-off"),
    )
    LOAN_BAD_DEBT_WRITE_OFF = (
        "LOAN_BAD_DEBT",
        _("Loan: bad debt write-off"),
    )


#: The non-cash issuance transaction each kind writes.
_KIND_TRANSACTION_TYPES = {
    SettlementKind.SALE_BAD_DEBT_WRITE_OFF: (
        TransactionType.SALE_BAD_DEBT_WRITE_OFF
    ),
    SettlementKind.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF: (
        TransactionType.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF
    ),
    SettlementKind.LOAN_BAD_DEBT_WRITE_OFF: (
        TransactionType.LOAN_BAD_DEBT_WRITE_OFF
    ),
}

#: The parent operation type each kind may settle.
_KIND_OPERATION_TYPES = {
    SettlementKind.SALE_BAD_DEBT_WRITE_OFF: OperationType.SALE,
    SettlementKind.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF: OperationType.WORKER_ADVANCE,
    SettlementKind.LOAN_BAD_DEBT_WRITE_OFF: OperationType.LOAN,
}


def settlement_kind_for_operation(operation):
    """Return the write-off kind supported by *operation*, or ``None``."""
    for kind, operation_type in _KIND_OPERATION_TYPES.items():
        if operation.operation_type == operation_type:
            return kind
    return None


class ObligationSettlement(
    AmountCleanMixin,
    ImmutableMixin,
    OfficerMixin,
    LinkedIssuanceTransactionMixin,
    ReversableModel,
    BaseModel,
):
    """A bad-debt write-off against one operation's collectible obligation.

    The settlement writes exactly one non-cash transaction from the creditor
    to the debtor (client / worker / loan debtor), reducing the creditor's
    receivables and the debtor's payables by ``amount``. It never moves cash
    and never changes the operation's declared amount.
    """

    _immutable_fields = {
        "operation": {},
        "kind": {},
        "amount": {},
    }
    _amount_name = "amount"

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="settlements",
        verbose_name=_("operation"),
    )
    kind = models.CharField(
        _("kind"), max_length=20, choices=SettlementKind.choices
    )
    amount = models.DecimalField(
        _("amount"), max_digits=22, decimal_places=MONEY_PLACES
    )
    reason = models.TextField(_("reason"))
    date = BusinessDateTimeField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="obligation_settlements",
        verbose_name=_("officer"),
    )

    # ------------------------------------------------------------------
    # Operation / direction resolution
    # ------------------------------------------------------------------

    def _cast_operation(self):
        """Return the parent operation cast to its concrete proxy class."""
        op = self.operation
        from apps.app_operation.models.proxies import PROXY_MAP

        proxy_cls = PROXY_MAP.get(op.operation_type)
        if proxy_cls:
            op.__class__ = proxy_cls
        return op

    @property
    def is_sale_write_off(self) -> bool:
        """True for a sale bad-debt write-off."""
        return self.kind == SettlementKind.SALE_BAD_DEBT_WRITE_OFF

    @property
    def payment_source_fund(self):
        """The creditor fund that owned the receivable."""
        op = self._cast_operation()
        # Sale: source=client (debtor), destination=project (creditor).
        # Worker advance / loan: source=creditor, destination=debtor.
        return op.destination if self.is_sale_write_off else op.source

    @property
    def payment_target_fund(self):
        """The debtor fund whose obligation is extinguished."""
        op = self._cast_operation()
        return op.source if self.is_sale_write_off else op.destination

    @property
    def _issuance_transaction_type(self):
        """The non-cash write-off transaction type for this kind."""
        return _KIND_TRANSACTION_TYPES.get(self.kind)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _remaining_collectible(self):
        """Collectible remainder of the parent operation (net of prior write-offs)."""
        op = self._cast_operation()
        if self.is_sale_write_off:
            return op.amount_remaining_to_settle
        return op.amount_remaining_to_repay

    def clean(self):
        """Validate kind/operation match, the amount cap and entry-date floor/lock."""
        expected_type = _KIND_OPERATION_TYPES.get(self.kind)
        if expected_type is None:
            raise ValidationError(_("Unknown write-off kind."))
        if self.operation_id is None:
            raise ValidationError(
                _("A write-off must reference the operation it settles.")
            )

        op = self._cast_operation()
        if op.operation_type != expected_type:
            raise ValidationError(
                _(
                    "This write-off kind does not match the operation type "
                    "(%(operation_type)s)."
                )
                % {"operation_type": op.operation_type}
            )
        if op.is_reversed or op.is_reversal:
            raise ValidationError(
                _("Cannot write off a reversed or reversal operation.")
            )

        # Entry-date floor/lock for both parties (creation / date change).
        from apps.app_entity.models import validate_entry_dates

        _parties = (op.source, op.destination)
        if self._state.adding:
            validate_entry_dates(_parties, self.date)
        elif self.pk and self.date is not None:
            _original_date = (
                type(self).objects.only("date").get(pk=self.pk).date
            )
            if _original_date != self.date:
                validate_entry_dates(_parties, self.date, old_value=_original_date)

        # The cap applies to new documents only: a reversal counter-document
        # mirrors the original amount and must never be re-capped (the original
        # write-off still counts as active while the mirror is being created).
        if self.reversal_of_id is None:
            remaining = self._remaining_collectible()
            if self.amount > remaining:
                raise ValidationError(
                    _(
                        "The write-off amount (%(amount)s) exceeds the remaining "
                        "collectible amount (%(remaining)s)."
                    )
                    % {"amount": self.amount, "remaining": remaining}
                )

        return super().clean()

    # ------------------------------------------------------------------
    # Audit + reversal
    # ------------------------------------------------------------------

    def save(self, *args, **kwargs):
        """Save the write-off with audit logging."""
        is_new = self.pk is None
        action = "created" if is_new else "updated"
        result = super().save(*args, **kwargs)
        logger.debug(
            f"ObligationSettlement {action} | pk={self.pk} | "
            f"operation={self.operation_id} | kind={self.kind} | "
            f"amount={float(self.amount)}"
        )
        audit_logger.info(
            f"settlement_{action} | ObligationSettlement:{self.pk} | "
            f"user={self.officer} | operation={self.operation_id} | "
            f"kind={self.kind} | amount={float(self.amount)}"
        )
        return result

    @property
    def _reversable_transaction_types(self) -> List[TransactionType]:
        """The write-off transaction reverses with the document."""
        return [self._issuance_transaction_type]

    @property
    def _implicit_reversable_transaction_types(self) -> List[TransactionType]:
        """The write-off transaction reverses implicitly."""
        return [self._issuance_transaction_type]

    class Meta:
        verbose_name = _("bad-debt write-off")
        verbose_name_plural = _("bad-debt write-offs")
        ordering = ["-date", "-pk"]
