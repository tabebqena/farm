"""Shared payable/receivable obligation buckets.

Single source of truth for which transaction types increase or decrease an
entity's payables / receivables, and how those buckets partition by economic
counterpart for financial reports.

Consumed by:

* :meth:`apps.app_entity.models.Entity.payables_at` / ``receivables_at``
* the entity payables / receivables list views
  (``apps.app_transaction.views._ObligationListView``)
* the financial-report obligation components
  (``apps.app_report.reporting.basic_numbers``)
"""

from dataclasses import dataclass

from apps.app_transaction.transaction_type import TransactionType as T


@dataclass(frozen=True)
class ObligationBuckets:
    """Transaction types that increase/decrease an obligation balance.

    ``increase_source`` / ``decrease_source`` match on the entity being the
    transaction's source (outgoing); ``increase_target`` / ``decrease_target``
    match on the entity being the target (incoming).
    """

    increase_source: tuple = ()
    decrease_source: tuple = ()
    increase_target: tuple = ()
    decrease_target: tuple = ()


@dataclass(frozen=True)
class ObligationComponent:
    """One counterpart grouping of an obligation balance."""

    key: str
    buckets: ObligationBuckets


# ---------------------------------------------------------------------------
# Payables: what the entity owes (entity is the debtor / payer)
# ---------------------------------------------------------------------------

PAYABLE_COMPONENTS = (
    ObligationComponent(
        "suppliers",
        ObligationBuckets(
            increase_source=(T.PURCHASE_ISSUANCE, T.PURCHASE_ADJUSTMENT_INCREASE),
            decrease_source=(T.PURCHASE_PAYMENT,),
            decrease_target=(T.PURCHASE_ADJUSTMENT_DECREASE,),
        ),
    ),
    ObligationComponent(
        "expenses_due",
        ObligationBuckets(
            increase_source=(T.EXPENSE_ISSUANCE, T.EXPENSE_ADJUSTMENT_INCREASE),
            decrease_source=(T.EXPENSE_PAYMENT,),
            decrease_target=(T.EXPENSE_ADJUSTMENT_DECREASE,),
        ),
    ),
    ObligationComponent(
        "clients_as_sellers",
        ObligationBuckets(
            increase_source=(T.SALE_ISSUANCE, T.SALE_ADJUSTMENT_INCREASE),
            decrease_source=(T.SALE_COLLECTION,),
            decrease_target=(
                T.SALE_ADJUSTMENT_DECREASE,
                T.SALE_BAD_DEBT_WRITE_OFF,
            ),
        ),
    ),
    ObligationComponent(
        "loans_received",
        ObligationBuckets(
            increase_target=(T.LOAN_PAYMENT,),
            decrease_source=(T.LOAN_REPAYMENT,),
            decrease_target=(T.LOAN_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    ObligationComponent(
        "worker_advances_received",
        ObligationBuckets(
            increase_target=(T.WORKER_ADVANCE_PAYMENT,),
            decrease_source=(T.WORKER_ADVANCE_REPAYMENT,),
            decrease_target=(T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    ObligationComponent(
        "project_refunds_due",
        ObligationBuckets(
            increase_source=(T.PROJECT_REFUND_ISSUANCE,),
            decrease_source=(T.PROJECT_REFUND_PAYMENT,),
        ),
    ),
    ObligationComponent(
        "stock_received",
        ObligationBuckets(
            increase_source=(T.STOCK_TRANSFER_ISSUANCE,),
        ),
    ),
)


# ---------------------------------------------------------------------------
# Receivables: what is owed to the entity (entity is the creditor / payee)
# ---------------------------------------------------------------------------

RECEIVABLE_COMPONENTS = (
    ObligationComponent(
        "clients",
        ObligationBuckets(
            increase_target=(T.SALE_ISSUANCE, T.SALE_ADJUSTMENT_INCREASE),
            decrease_target=(T.SALE_COLLECTION,),
            decrease_source=(
                T.SALE_ADJUSTMENT_DECREASE,
                T.SALE_BAD_DEBT_WRITE_OFF,
            ),
        ),
    ),
    ObligationComponent(
        "vendors",
        ObligationBuckets(
            increase_target=(T.PURCHASE_ISSUANCE, T.PURCHASE_ADJUSTMENT_INCREASE),
            decrease_target=(T.PURCHASE_PAYMENT,),
            decrease_source=(T.PURCHASE_ADJUSTMENT_DECREASE,),
        ),
    ),
    ObligationComponent(
        "other",
        ObligationBuckets(
            increase_target=(
                T.EXPENSE_ISSUANCE,
                T.EXPENSE_ADJUSTMENT_INCREASE,
                T.PROJECT_REFUND_ISSUANCE,
            ),
            decrease_target=(T.EXPENSE_PAYMENT, T.PROJECT_REFUND_PAYMENT),
            decrease_source=(T.EXPENSE_ADJUSTMENT_DECREASE,),
        ),
    ),
    ObligationComponent(
        "loans_given",
        ObligationBuckets(
            increase_source=(T.LOAN_PAYMENT,),
            decrease_target=(T.LOAN_REPAYMENT,),
            decrease_source=(T.LOAN_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    ObligationComponent(
        "worker_advances_given",
        ObligationBuckets(
            increase_source=(T.WORKER_ADVANCE_PAYMENT,),
            decrease_target=(T.WORKER_ADVANCE_REPAYMENT,),
            decrease_source=(T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    ObligationComponent(
        "stock_delivered",
        ObligationBuckets(
            increase_target=(T.STOCK_TRANSFER_ISSUANCE,),
        ),
    ),
)


def _combine(components) -> ObligationBuckets:
    """Flatten per-counterpart components into the aggregate balance buckets."""
    return ObligationBuckets(
        increase_source=tuple(
            t for c in components for t in c.buckets.increase_source
        ),
        decrease_source=tuple(
            t for c in components for t in c.buckets.decrease_source
        ),
        increase_target=tuple(
            t for c in components for t in c.buckets.increase_target
        ),
        decrease_target=tuple(
            t for c in components for t in c.buckets.decrease_target
        ),
    )


PAYABLES = _combine(PAYABLE_COMPONENTS)
RECEIVABLES = _combine(RECEIVABLE_COMPONENTS)

_BUCKETS_BY_KIND = {"payables": PAYABLES, "receivables": RECEIVABLES}


def buckets_for_kind(kind: str) -> ObligationBuckets:
    """Return the aggregate buckets for ``"payables"`` or ``"receivables"``."""
    try:
        return _BUCKETS_BY_KIND[kind]
    except KeyError:
        raise ValueError(f"Unknown obligation kind: {kind!r}") from None
