"""Authoritative operation-amount calculations from the transaction ledger.

For PURCHASE/SALE/EXPENSE operations, the effective obligation is the sum of
active obligation transactions belonging to the operation:

    issuance + adjustment increases - adjustment decreases

Payments/collections are settlement movements and are excluded. Reversal
mirrors are excluded; for an ``as_of`` date, originals reversed after the end
of that business day still count.
"""

from decimal import Decimal

from django.db.models import Case, F, Q, Sum, When
from django.utils.translation import gettext_lazy as _

from apps.app_base.dates import end_of_day
from apps.app_base.money import quantize_money
from apps.app_operation.models.operation_type import OperationType
from apps.app_transaction.transaction_type import TransactionType as T

INCREASE_TYPES_BY_OPERATION = {
    OperationType.PURCHASE: frozenset(
        {T.PURCHASE_ISSUANCE, T.PURCHASE_ADJUSTMENT_INCREASE}
    ),
    OperationType.SALE: frozenset({T.SALE_ISSUANCE, T.SALE_ADJUSTMENT_INCREASE}),
    OperationType.EXPENSE: frozenset(
        {T.EXPENSE_ISSUANCE, T.EXPENSE_ADJUSTMENT_INCREASE}
    ),
}

DECREASE_TYPES_BY_OPERATION = {
    OperationType.PURCHASE: frozenset({T.PURCHASE_ADJUSTMENT_DECREASE}),
    OperationType.SALE: frozenset({T.SALE_ADJUSTMENT_DECREASE}),
    OperationType.EXPENSE: frozenset({T.EXPENSE_ADJUSTMENT_DECREASE}),
}

ALL_OBLIGATION_TYPES = frozenset().union(
    *INCREASE_TYPES_BY_OPERATION.values(), *DECREASE_TYPES_BY_OPERATION.values()
)
ALL_DECREASE_TYPES = frozenset().union(*DECREASE_TYPES_BY_OPERATION.values())


def operation_effective_amount(operation, as_of=None):
    """Return the transaction-backed effective amount for *operation*."""
    from apps.app_transaction.models import Transaction

    if operation is None or not getattr(operation, "pk", None):
        return getattr(operation, "amount", Decimal("0.00"))
    op_type = getattr(operation, "operation_type", None)
    if op_type not in INCREASE_TYPES_BY_OPERATION:
        return getattr(operation, "amount", Decimal("0.00"))

    increase_types = INCREASE_TYPES_BY_OPERATION[op_type]
    decrease_types = DECREASE_TYPES_BY_OPERATION[op_type]
    types = increase_types | decrease_types

    if hasattr(operation, "_annotated_effective_amount"):
        return quantize_money(operation._annotated_effective_amount)

    qs = Transaction.objects.filter(
        operation_id=operation.pk,
        reversal_of__isnull=True,
        type__in=types,
    )
    if as_of is not None:
        boundary = end_of_day(as_of)
        qs = qs.filter(date__lte=boundary).filter(
            Q(reversed_by__isnull=True) | Q(reversed_by__date__gt=boundary)
        )
    else:
        qs = qs.filter(reversed_by__isnull=True)

    total = qs.aggregate(
        total=Sum(
            Case(
                When(type__in=decrease_types, then=-F("amount")),
                default=F("amount"),
            )
        )
    )["total"]
    return quantize_money(total) or Decimal("0.00")


def effective_amount_subquery():
    """Correlated subquery computing the annotated effective amount."""
    from django.db.models import DecimalField, OuterRef, Subquery

    from apps.app_transaction.models import Transaction

    inner = (
        Transaction.objects.filter(
            operation_id=OuterRef("pk"),
            reversal_of__isnull=True,
            reversed_by__isnull=True,
            type__in=ALL_OBLIGATION_TYPES,
        )
        .values("operation_id")
        .annotate(
            total=Sum(
                Case(
                    When(type__in=ALL_DECREASE_TYPES, then=-F("amount")),
                    default=F("amount"),
                )
            )
        )
        .values("total")[:1]
    )
    return Subquery(inner, output_field=DecimalField(max_digits=22, decimal_places=4))
