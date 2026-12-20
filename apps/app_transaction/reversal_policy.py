"""Single source of truth for individual transaction reversal decisions.

A transaction can be reversed in two different ways:

* individually, through :meth:`Transaction.reverse`, which is governed by this
  module;
* as part of reversing its owning document, through
  :meth:`ReversableModel.reverse`, which deliberately bypasses this policy.

Classification is by transaction type first. That keeps child-document
transactions blocked even when they later point directly at their parent
operation instead of at the adjustment or settlement document.
"""

from dataclasses import dataclass

from django.utils.translation import gettext as _

from apps.app_base.reversal import reversal_guard_error
from apps.app_transaction.transaction_type import TransactionType

_T = TransactionType

#: Transactions owned by an adjustment document. They are reversed by
#: reversing the adjustment (and, later, by its parent operation cascade).
ADJUSTMENT_OWNED_TYPES = frozenset(
    {
        _T.PURCHASE_ADJUSTMENT_INCREASE,
        _T.PURCHASE_ADJUSTMENT_DECREASE,
        _T.SALE_ADJUSTMENT_INCREASE,
        _T.SALE_ADJUSTMENT_DECREASE,
        _T.EXPENSE_ADJUSTMENT_INCREASE,
        _T.EXPENSE_ADJUSTMENT_DECREASE,
    }
)

#: Transactions owned by a bad-debt write-off / settlement document.
WRITE_OFF_OWNED_TYPES = frozenset(
    {
        _T.SALE_BAD_DEBT_WRITE_OFF,
        _T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
        _T.LOAN_BAD_DEBT_WRITE_OFF,
    }
)

#: Operation issuance types. The parent operation's dynamic
#: ``_implicit_reversable_transaction_types`` is checked too, covering all
#: one-shot payments and the World purchase payment override.
OPERATION_ISSUANCE_TYPES = frozenset(
    {
        _T.PURCHASE_ISSUANCE,
        _T.SALE_ISSUANCE,
        _T.EXPENSE_ISSUANCE,
        _T.WORKER_ADVANCE_ISSUANCE,
        _T.CASH_INJECTION_ISSUANCE,
        _T.CAPITAL_WITHDRAWAL_ISSUANCE,
        _T.PROJECT_FUNDING_ISSUANCE,
        _T.PROJECT_REFUND_ISSUANCE,
        _T.LOAN_ISSUANCE,
        _T.STOCK_TRANSFER_ISSUANCE,
        _T.CORRECTION_CREDIT_ISSUANCE,
        _T.CORRECTION_DEBIT_ISSUANCE,
        _T.INTERNAL_TRANSFER_ISSUANCE,
    }
)

#: Later user activity that must remain individually reversible so the parent
#: operation can eventually be reversed. World purchase payments are caught by
#: the creation-event rule before this allowlist is consulted.
INDIVIDUALLY_REVERSIBLE_TYPES = frozenset(
    {
        _T.PURCHASE_PAYMENT,
        _T.SALE_COLLECTION,
        _T.EXPENSE_PAYMENT,
        _T.LOAN_PAYMENT,
        _T.LOAN_REPAYMENT,
        _T.WORKER_ADVANCE_REPAYMENT,
    }
)


@dataclass(frozen=True)
class ReversalBlock:
    """Why a transaction cannot be reversed individually."""

    code: str
    message: str


def _as_operation_proxy(operation):
    """Cast a base ``Operation`` row to its proxy subclass.

    Generic foreign keys load the concrete ``Operation`` model, which does not
    carry proxy-specific reversal overrides such as one-shot payments or the
    World-purchase payment override.
    """
    if operation is None or not hasattr(operation, "operation_type"):
        return operation

    from apps.app_operation.models.proxies import PROXY_MAP

    proxy_cls = PROXY_MAP.get(operation.operation_type)
    if proxy_cls is not None and not isinstance(operation, proxy_cls):
        operation.__class__ = proxy_cls
    return operation


def _parent_operation(transaction):
    """Resolve the operation owning *transaction*, or None when there is none."""
    document = transaction.document
    if document is None:
        return None

    from apps.app_operation.models.operation import Operation

    if isinstance(document, Operation):
        return _as_operation_proxy(document)
    return _as_operation_proxy(getattr(document, "operation", None))


def transaction_reversal_block(transaction) -> ReversalBlock | None:
    """Return why *transaction* cannot be reversed individually, else None."""
    guard_message = reversal_guard_error(transaction, "transaction")
    if guard_message:
        if transaction.is_reversed:
            return ReversalBlock("already_reversed", guard_message)
        return ReversalBlock("is_reversal", guard_message)

    tx_type = transaction.type
    if tx_type in ADJUSTMENT_OWNED_TYPES:
        return ReversalBlock(
            "adjustment_owned",
            _(
                "This transaction belongs to an adjustment and cannot be "
                "reversed individually. Reverse the adjustment (or its parent "
                "operation) instead."
            ),
        )
    if tx_type in WRITE_OFF_OWNED_TYPES:
        return ReversalBlock(
            "write_off_owned",
            _(
                "This transaction belongs to a bad-debt write-off and cannot "
                "be reversed individually. Reverse the write-off instead."
            ),
        )

    operation = _parent_operation(transaction)
    if operation is not None:
        implicit_types = getattr(
            operation, "_implicit_reversable_transaction_types", ()
        )
        is_creation_event = (
            tx_type in implicit_types or tx_type in OPERATION_ISSUANCE_TYPES
        )
        if is_creation_event:
            if getattr(operation, "is_reversed", False):
                return None
            return ReversalBlock(
                "operation_creation_locked",
                _(
                    "This transaction was created with its operation and "
                    "cannot be reversed individually. Reverse the entire "
                    "operation instead."
                ),
            )

    if tx_type in INDIVIDUALLY_REVERSIBLE_TYPES:
        return None

    return ReversalBlock(
        "not_individually_reversible",
        _("This transaction cannot be reversed individually."),
    )


def is_individually_reversible(transaction) -> bool:
    """Thin boolean wrapper around :func:`transaction_reversal_block`."""
    return transaction_reversal_block(transaction) is None
