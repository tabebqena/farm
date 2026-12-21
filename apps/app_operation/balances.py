"""End-of-day cash balances for the entity operation list.

:func:`balances_by_date` answers, for each calendar day shown on an entity's
history page, "what was this entity's cash balance at the end of that day?".

The entity's fund balance is derived exclusively from payment-type
transactions (see ``Entity.balance_at``: incoming minus outgoing, reversed
and reversal rows included, soft-deleted rows excluded). The helper replays
those transactions in the ledger order the payment-transactions page uses —
``(date, pk)`` — accumulating a running balance, and reads the balance for
a day off the timeline just after that day's last payment transaction.
That is ``Entity.balance_at(day)`` semantics: every payment transaction
dated on or before the day counts, including manual payments recorded
later against earlier operations (they land on their own date), and
operations that moved no cash simply leave their day's balance unchanged.

The replay always covers the entity's full payment ledger, never just the
visible page or the active filters, so values stay correct under
pagination and filtering.
"""

from bisect import bisect_right
from decimal import Decimal

from django.db.models import Q

from apps.app_base.dates import as_business_date
from apps.app_base.money import quantize_money
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType


def balances_by_date(entity, dates):
    """Return ``{date: Decimal}`` end-of-day balances for *dates*.

    *dates* is any iterable of ``datetime.date`` values (typically the days
    present on the current list page); duplicates collapse in the result.
    """
    wanted_dates = set(dates)
    if not wanted_dates:
        return {}

    transactions = (
        Transaction.objects.filter(
            Q(source=entity) | Q(target=entity),
            type__in=TransactionType.payment_types(),
        )
        .order_by("date", "pk")
        .values("date", "amount", "source_id", "target_id")
    )

    running = Decimal("0.00")
    timeline_dates = []  # tx dates in ledger order, for the per-day lookup
    timeline_balances = []  # running balance after each tx, same order
    for tx in transactions.iterator():
        if tx["target_id"] == entity.pk:
            running += tx["amount"]
        if tx["source_id"] == entity.pk:
            running -= tx["amount"]
        timeline_dates.append(as_business_date(tx["date"]))
        timeline_balances.append(running)

    balances = {}
    for day in wanted_dates:
        index = bisect_right(timeline_dates, day)
        balances[day] = (
            quantize_money(timeline_balances[index - 1])
            if index
            else Decimal("0.0000")
        )
    return balances
