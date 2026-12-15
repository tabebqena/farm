"""Post-operation cash balances for the entity operation list.

:func:`balances_after_operations` answers, for each operation on an entity's
history page, "what was this entity's cash balance immediately after this
operation?".

The entity's fund balance is derived exclusively from payment-type
transactions (see ``Entity.balance_at``: incoming minus outgoing, reversed
and reversal rows included, soft-deleted rows excluded). The helper replays
those transactions in the ledger order the payment-transactions page uses —
``(date, pk)`` — accumulating a running balance, and then anchors each
operation at the last of its own *creation-batch* (``Origin.AUTO``) payment
transactions: the cash that moved when the operation was recorded. Later
manual payments against the same operation are separate cash events with
their own dates, so anchoring at the creation batch keeps the value stable
as repayments/payments arrive.

Operations that moved no cash at creation (non-cash stock events, unpaid
purchases/sales) have no anchor transaction; they fall back to the running
balance at the end of the operation's date, matching ``Entity.balance_at``
semantics for that day.
"""

from bisect import bisect_right
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from apps.app_base.batch import Origin
from apps.app_base.money import quantize_money
from apps.app_operation.models.operation import Operation
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType


def balances_after_operations(entity, operations):
    """Return ``{operation_pk: Decimal}`` balances after each operation.

    *operations* is the (already paginated) iterable of operations to price;
    the running balance itself is always replayed over the entity's full
    payment ledger, never just the visible page or the active filters, so
    the values stay correct under pagination and filtering.
    """
    operations = list(operations)
    if not operations:
        return {}

    operation_ct_id = ContentType.objects.get_for_model(Operation).pk
    wanted_ids = {op.pk for op in operations}

    transactions = (
        Transaction.objects.filter(
            Q(source=entity) | Q(target=entity),
            type__in=TransactionType.payment_types(),
        )
        .order_by("date", "pk")
        .values(
            "date",
            "amount",
            "source_id",
            "target_id",
            "origin",
            "content_type_id",
            "object_id",
        )
    )

    running = Decimal("0.00")
    timeline_dates = []  # tx dates in ledger order, for the fallback lookup
    timeline_balances = []  # running balance after each tx, same order
    after_creation_payment = {}
    for tx in transactions.iterator():
        if tx["target_id"] == entity.pk:
            running += tx["amount"]
        if tx["source_id"] == entity.pk:
            running -= tx["amount"]
        timeline_dates.append(tx["date"].date())
        timeline_balances.append(running)
        if (
            tx["content_type_id"] == operation_ct_id
            and tx["origin"] == Origin.AUTO
            and tx["object_id"] in wanted_ids
        ):
            # Ledger order: later writes overwrite, leaving the balance
            # after the operation's last creation payment transaction.
            after_creation_payment[tx["object_id"]] = running

    balances = {}
    for op in operations:
        if op.pk in after_creation_payment:
            balances[op.pk] = quantize_money(after_creation_payment[op.pk])
            continue
        index = bisect_right(timeline_dates, op.date)
        balances[op.pk] = (
            quantize_money(timeline_balances[index - 1])
            if index
            else Decimal("0.0000")
        )
    return balances
