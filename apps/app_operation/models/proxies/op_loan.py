"""Loan-operation proxy.

:class:`LoanOperation` records a loan extended between entities and tracks the
outstanding balance through repayments via the repayable-transaction mixin.
"""

from typing import List

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_base.reversal import active_records_q
from apps.app_entity.models import EntityType
from apps.app_operation.models.operation import Operation, RepayableTransactionMixin
from apps.app_settlement.mixins import RepayableWrittenOffMixin
from apps.app_transaction.transaction_type import TransactionType


class LoanOperation(RepayableWrittenOffMixin, RepayableTransactionMixin, Operation):
    """Concrete operation proxy for a loan.

    Records an amount lent by one entity to another and tracks the outstanding
    balance through repayments (the loan itself is not paid in a single shot).
    """

    _issuance_transaction_type = TransactionType.LOAN_ISSUANCE
    _payment_transaction_type = TransactionType.LOAN_PAYMENT
    _repayment_transaction_type = TransactionType.LOAN_REPAYMENT
    is_repayable = True

    url_str = "loan"
    label = _("Debt Issuance")
    _source_role = "url"
    _dest_role = "post"
    can_pay = True
    # Balance check required: the creditor fund is the real payer. Issuance can succeed
    # with insufficient balance; each individual disbursement is guarded at payment time.
    check_balance_on_payment = True
    is_partially_payable = True
    has_category = False
    _is_one_shot_operation = False
    has_repayment = True
    repayment_label = _("Loan Recovery")
    max_payment_transaction_count = -1

    class Meta:
        proxy = True
        verbose_name = _("Loan")

    @property
    def payment_source_fund(self):
        """The creditor fund disbursing the loan."""
        return self.source  # creditor disburses

    @property
    def payment_target_fund(self):
        """The debtor fund receiving the loan."""
        return self.destination  # debtor receives

    @property
    def creditor(self):
        """The entity lending the money."""
        return self.source

    @property
    def debtor(self):
        """The entity borrowing the money."""
        return self.destination

    def clean_source(self):
        """Require the loan source (creditor) to be a Person or Project."""
        if not (self.source.is_person or self.source.is_project):
            raise ValidationError(
                _("Loan source (creditor) must be a Person or Project entity.")
            )

    def clean_destination(self):
        """Require the loan destination (debtor) to be a Person or Project."""
        if not (self.destination.is_person or self.destination.is_project):
            raise ValidationError(
                _("Loan destination (debtor) must be a Person or Project entity.")
            )

    def clean(self):
        """Require the creditor and debtor to be distinct entities."""
        # Enforce that creditor and debtor are distinct entities.
        if (
            self.source_id is not None
            and self.destination_id is not None
            and self.source_id == self.destination_id
        ):
            raise ValidationError(
                _(
                    "Loan source (creditor) and destination (debtor) "
                    "must be different entities."
                )
            )
        return super().clean()

    @property
    def _reversable_transaction_types(self) -> List[TransactionType]:
        """Issuance + payment transactions must be reversed with the loan."""
        # Loans must have repayments manually cleared before reversal is allowed.
        return [TransactionType.LOAN_ISSUANCE, TransactionType.LOAN_PAYMENT]

    @classmethod
    def get_related_entities(cls, url_entity, config):
        """Projects/people (other than the URL entity) that may borrow or lend."""
        from django.db.models import Q
        from apps.app_entity.models import Entity

        return (
            Entity.objects.filter(
                entity_type__in=[EntityType.PROJECT, EntityType.PERSON]
            )
            .exclude(pk=url_entity.pk)
            .all()
        )

    @property
    def _implicit_reversable_transaction_types(self) -> List[TransactionType]:
        """Only the issuance reverses implicitly; payments/repayments clear manually."""
        # Only the issuance is implicitly reversed; payments & repayments must be cleared manually.
        return [TransactionType.LOAN_ISSUANCE]

    def _requires_transaction_reversal(self, all_txs) -> bool:
        """Block reversal while active loan repayments still exist."""
        if super()._requires_transaction_reversal(all_txs):
            return True
        repayments = all_txs.filter(
            type=TransactionType.LOAN_REPAYMENT,
        ).filter(active_records_q())
        return repayments.exists()
