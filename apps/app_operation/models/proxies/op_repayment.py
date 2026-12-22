"""Repayment operation proxies for loans and worker advances.

Repayments are their own operations so they appear on their cash date in the
operation list and carry their own issuance + repayment transaction pair.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_operation.models.operation import OneShotTransactionMixin, Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_transaction.transaction_type import TransactionType


class _RepaymentOperationMixin:
    has_repayment = False
    has_category = False
    has_invoice = False
    is_partially_payable = False
    _source_role = "url"
    _dest_role = "post"

    @property
    def payment_source_fund(self):
        return self.source

    @property
    def payment_target_fund(self):
        return self.destination

    @property
    def _implicit_reversable_transaction_types(self):
        # Keep the repayment cash row individually reversible (legacy API);
        # the repayment operation itself reverses both issuance and payment.
        return [self._issuance_transaction_type]

    def _requires_transaction_reversal(self, all_txs):
        # Both rows belong to this repayment event and reverse with it.
        return False

    def clean(self):
        super().clean()
        if not self.parent_operation_id:
            raise ValidationError(
                _("A repayment operation must reference a parent operation.")
            )
        parent = self.parent_operation
        from apps.app_operation.models.operation import Operation

        Operation.objects.cast(parent)
        if (
            self.source_id != parent.payment_target_fund.pk
            or self.destination_id != parent.payment_source_fund.pk
        ):
            raise ValidationError(
                _(
                    "Repayment direction must be the reverse of the parent "
                    "operation's payment direction."
                )
            )


class LoanRepaymentOperation(
    _RepaymentOperationMixin, OneShotTransactionMixin, Operation
):
    """A loan repayment event (debtor -> creditor), linked to its loan."""

    _issuance_transaction_type = TransactionType.LOAN_REPAYMENT_ISSUANCE
    _payment_transaction_type = TransactionType.LOAN_REPAYMENT

    url_str = "loan-repayment"
    label = _("Loan Repayment")

    class Meta:
        proxy = True
        verbose_name = _("Loan Repayment")

    def clean(self):
        super().clean()
        if self.parent_operation.operation_type != OperationType.LOAN:
            raise ValidationError(
                _("A loan repayment must belong to a loan operation.")
            )


class WorkerAdvanceRepaymentOperation(
    _RepaymentOperationMixin, OneShotTransactionMixin, Operation
):
    """A worker-advance repayment event (worker -> project), linked to its advance."""

    _issuance_transaction_type = TransactionType.WORKER_ADVANCE_REPAYMENT_ISSUANCE
    _payment_transaction_type = TransactionType.WORKER_ADVANCE_REPAYMENT

    url_str = "worker-advance-repayment"
    label = _("Worker Advance Repayment")

    class Meta:
        proxy = True
        verbose_name = _("Worker Advance Repayment")

    def clean(self):
        super().clean()
        if self.parent_operation.operation_type != OperationType.WORKER_ADVANCE:
            raise ValidationError(
                _(
                    "A worker-advance repayment must belong to a worker advance "
                    "operation."
                )
            )
