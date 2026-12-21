"""Computation helpers for the financial report pages.

These helpers compose the model-derived properties (``Entity.balance_at``,
``payables_at``, ``receivables_at``, ``profit_loss``) with targeted
``Transaction`` queries for line-item breakdowns. Every report is scoped by a
plain date range ``[start, end]`` (both bounds inclusive, ``None`` =
unbounded) rather than a persisted period row. They are read-only and must
be test-pinned. Formulas follow ``docs/specs/features/financial_reports.md`` §3.

The public builders cache their plain-data results per entity/range via
:mod:`apps.app_base.cache` (invalidated by any committed ledger write);
the ``_*_compute`` functions hold the actual queries. The one exception
is :func:`sold_animal_profitability`, whose rows embed live model
instances and therefore stay uncached.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Case, F, Sum, When
from django.utils.functional import Promise
from django.utils.translation import get_language, gettext_lazy as _

from apps.app_base.cache import get_or_set
from apps.app_base.money import quantize_money
from apps.app_base.dates import as_business_date, end_of_day, start_of_day
from apps.app_base.reversal import active_records_q
from apps.app_inventory.stock import (
    active_lines_queryset,
    inventory_value,
    portfolio_queryset,
    stock_value,
)
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType

# ---------------------------------------------------------------------------
# Type buckets (spec §3.3–§3.6)
# ---------------------------------------------------------------------------

_INCOME_TYPES = [
    TransactionType.SALE_ISSUANCE,
    TransactionType.CORRECTION_CREDIT_ISSUANCE,
    TransactionType.PURCHASE_ISSUANCE,  # project as vendor
    TransactionType.SALE_ADJUSTMENT_INCREASE,
    TransactionType.PURCHASE_ADJUSTMENT_INCREASE,
    TransactionType.STOCK_TRANSFER_ISSUANCE,
]
_INCOME_DECREASE_TYPES = [
    TransactionType.SALE_ADJUSTMENT_DECREASE,
    TransactionType.PURCHASE_ADJUSTMENT_DECREASE,
]
_COST_TYPES = [
    TransactionType.PURCHASE_ISSUANCE,
    TransactionType.EXPENSE_ISSUANCE,
    TransactionType.CORRECTION_DEBIT_ISSUANCE,
    TransactionType.SALE_ISSUANCE,  # project as client
    TransactionType.PURCHASE_ADJUSTMENT_INCREASE,
    TransactionType.SALE_ADJUSTMENT_INCREASE,
    TransactionType.EXPENSE_ADJUSTMENT_INCREASE,
    TransactionType.SALE_BAD_DEBT_WRITE_OFF,
    TransactionType.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
    TransactionType.LOAN_BAD_DEBT_WRITE_OFF,
    TransactionType.STOCK_TRANSFER_ISSUANCE,
]
_COST_DECREASE_TYPES = [
    TransactionType.PURCHASE_ADJUSTMENT_DECREASE,
    TransactionType.SALE_ADJUSTMENT_DECREASE,
    TransactionType.EXPENSE_ADJUSTMENT_DECREASE,
]

_OPERATING_TYPES = [
    TransactionType.PURCHASE_PAYMENT,
    TransactionType.SALE_COLLECTION,
    TransactionType.EXPENSE_PAYMENT,
]
_FINANCING_TYPES = [
    TransactionType.CASH_INJECTION_PAYMENT,
    TransactionType.CAPITAL_WITHDRAWAL_PAYMENT,
    TransactionType.PROJECT_FUNDING_PAYMENT,
    TransactionType.PROJECT_REFUND_PAYMENT,
    TransactionType.LOAN_PAYMENT,
    TransactionType.LOAN_REPAYMENT,
    TransactionType.WORKER_ADVANCE_PAYMENT,
    TransactionType.WORKER_ADVANCE_REPAYMENT,
    TransactionType.INTERNAL_TRANSFER_PAYMENT,
    TransactionType.CORRECTION_CREDIT_PAYMENT,
    TransactionType.CORRECTION_DEBIT_PAYMENT,
]
_INVESTING_TYPES = []

_CONTRIBUTION_TYPES = [
    TransactionType.CASH_INJECTION_PAYMENT,
    TransactionType.PROJECT_FUNDING_PAYMENT,
]
_WITHDRAWAL_TYPES = [
    TransactionType.CAPITAL_WITHDRAWAL_PAYMENT,
    TransactionType.PROJECT_REFUND_PAYMENT,
]


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------


def _signed_sum(qs):
    """Sum amounts, negating reversal rows (mirrors ``Entity.profit_loss``)."""
    return quantize_money(
        qs.aggregate(
            total=Sum(
                Case(
                    When(reversal_of__isnull=False, then=-F("amount")),
                    default=F("amount"),
                )
            )
        )["total"]
    ) or Decimal("0.00")


def _plain_sum(qs):
    """Sum amounts as recorded (reversals count with their own sign/direction)."""
    return (
        quantize_money(qs.aggregate(total=Sum("amount"))["total"]) or Decimal("0.00")
    )


def _range_filter(start=None, end=None):
    """Build the common transaction filter dict for a date range.

    ``start``/``end`` are inclusive dates; ``None`` leaves that side unbounded.
    """
    filters = {}
    if start is not None:
        filters["date__gte"] = start_of_day(start)
    if end is not None:
        filters["date__lte"] = end_of_day(end)
    return filters


def _range_key(bound):
    """Cache-key fragment for an optional inclusive date bound."""
    return bound.isoformat() if bound is not None else "open"


def _plain_key(key):
    return str(key) if isinstance(key, Promise) else key


def _plain(value):
    """Deep-convert lazy translations to plain ``str`` for cache storage.

    Cached statements outlive the request that built them, so lazy
    gettext proxies must be resolved while the request's language is
    active (the language is part of the cache key where this conversion
    is applied — see :func:`basic_numbers`).
    """
    if isinstance(value, dict):
        return {_plain_key(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, Promise):
        return str(value)
    return value


def _signed_by_type(entity, direction, types, tx_valid):
    """Reversal-aware per-type signed sums where *entity* is source/target.

    Originals are counted on the requested side only. A reversal row cancels
    its original and swaps source/target, so it is matched on the **opposite**
    side of the entity and subtracted — cancelling in the same bucket its
    original landed in, without double-counting dual-role types across the
    income/cost buckets (mirrors ``Entity._fund_transaction_sum``).
    """
    from django.db.models import Q

    original = Q(reversal_of__isnull=True)
    if direction == "target":
        original &= Q(target=entity)
        reversal_side = Q(source=entity)
    else:
        original &= Q(source=entity)
        reversal_side = Q(target=entity)
    reversal = Q(reversal_of__isnull=False) & reversal_side
    qs = Transaction.objects.filter(type__in=types, **tx_valid).filter(
        original | reversal
    )
    rows = qs.values("type").annotate(
        total=Sum(
            Case(
                When(reversal_of__isnull=False, then=-F("amount")),
                default=F("amount"),
            )
        )
    )
    return {row["type"]: row["total"] for row in rows if row["total"]}


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def income_statement(entity, start=None, end=None):
    """Line-item breakdown of ``Entity.profit_loss`` for ``[start, end]`` (R5).

    Cached per entity/range until the next ledger write (see
    :mod:`apps.app_base.cache`); the computation is
    :func:`_income_statement_compute`.
    """
    return get_or_set(
        "ledger",
        ("report", "income_statement", entity.pk, _range_key(start), _range_key(end)),
        lambda: _income_statement_compute(entity, start, end),
    )


def _income_statement_compute(entity, start=None, end=None):
    """Line-item breakdown of ``Entity.profit_loss`` for ``[start, end]`` (R5)."""
    fund = entity
    tx_valid = _range_filter(start, end)
    # Decrease adjustments are recorded against the operation direction
    # (see Entity._profit_loss_compute), so each decrease bucket is summed
    # on the opposite side from its increase bucket; the side disambiguates
    # the dual-role SALE/PURCHASE_ADJUSTMENT_DECREASE types by fund role.
    income_map = _signed_by_type(fund, "target", _INCOME_TYPES, tx_valid)
    income_decrease_map = _signed_by_type(
        fund, "source", _INCOME_DECREASE_TYPES, tx_valid
    )
    costs_map = _signed_by_type(fund, "source", _COST_TYPES, tx_valid)
    costs_decrease_map = _signed_by_type(
        fund, "target", _COST_DECREASE_TYPES, tx_valid
    )

    income = {t: income_map[t] for t in _INCOME_TYPES if income_map.get(t)}
    income_decrease = {
        t: income_decrease_map[t]
        for t in _INCOME_DECREASE_TYPES
        if income_decrease_map.get(t)
    }
    costs = {t: costs_map[t] for t in _COST_TYPES if costs_map.get(t)}
    costs_decrease = {
        t: costs_decrease_map[t]
        for t in _COST_DECREASE_TYPES
        if costs_decrease_map.get(t)
    }

    income_total = sum(
        income_map.get(t, Decimal("0.00")) for t in _INCOME_TYPES
    ) - sum(
        income_decrease_map.get(t, Decimal("0.00")) for t in _INCOME_DECREASE_TYPES
    )
    costs_total = sum(
        costs_map.get(t, Decimal("0.00")) for t in _COST_TYPES
    ) - sum(
        costs_decrease_map.get(t, Decimal("0.00")) for t in _COST_DECREASE_TYPES
    )

    return {
        "income": income,
        "income_decrease": income_decrease,
        "costs": costs,
        "costs_decrease": costs_decrease,
        "income_total": income_total,
        "costs_total": costs_total,
        "net": income_total - costs_total,
    }


def current_result(entity, start=None, end=None):
    """Stock-inclusive P&L for ``[start, end]``, cached (see ``current_result`` compute)."""
    return get_or_set(
        "ledger",
        ("report", "current_result", entity.pk, _range_key(start), _range_key(end)),
        lambda: _current_result_compute(entity, start, end),
    )


def _current_result_compute(entity, start=None, end=None):
    """Profit/loss for ``[start, end]`` including the change in unsold stock value.

    The income statement is realized-only (a purchased animal is a cost today,
    while its value sits in inventory). This composes the two so a stock-heavy
    project does not look loss-making just because its animals are still on
    hand::

        current result = realized P&L + (inventory_end - inventory_start)

    ``inventory_start`` is the day before ``start`` so the opening position
    is exclusive; with no ``start`` (all time) the opening stock is zero.
    """
    realized = income_statement(entity, start, end)["net"]
    inventory_start = (
        inventory_value(entity, start - timedelta(days=1))
        if start is not None
        else Decimal("0.00")
    )
    inventory_end = inventory_value(entity, end or date.today())
    inventory_change = inventory_end - inventory_start
    return {
        "realized": realized,
        "inventory_start": inventory_start,
        "inventory_start_date": start - timedelta(days=1) if start is not None else None,
        "inventory_end": inventory_end,
        "inventory_end_date": end or date.today(),
        "inventory_change": inventory_change,
        "total": realized + inventory_change,
    }


def lifetime_result(entity):
    """Lifetime P&L including current stock, cached until the next ledger write."""
    return get_or_set(
        "ledger",
        ("report", "lifetime_result", entity.pk),
        lambda: _lifetime_result_compute(entity),
    )


def _lifetime_result_compute(entity):
    """Profit/loss since the entity started, including current stock.

    ``realized P&L (all time) + (today's inventory - opening inventory)``. This
    is the "how is the project doing overall" figure for a herd that is rarely
    fully sold.
    """
    if not entity.is_project:
        return None
    floor = entity.entry_floor
    opening = (
        inventory_value(entity, floor - timedelta(days=1))
        if floor is not None
        else Decimal("0.00")
    )
    inventory_end = inventory_value(entity, date.today())
    realized = entity.profit_loss()
    return {
        "realized": realized,
        "inventory_start": opening,
        "opening_date": floor - timedelta(days=1) if floor is not None else None,
        "inventory_end": inventory_end,
        "inventory_change": inventory_end - opening,
        "total": realized + inventory_end - opening,
    }


# ---------------------------------------------------------------------------
# Sold-animal profitability (R13)
# ---------------------------------------------------------------------------


def _movement_scope_filter(start=None, end=None):
    """Date filter for ``InventoryMovementLine`` rows in ``[start, end]``.

    Mirrors :func:`_range_filter`: both bounds inclusive; ``None`` = unbounded.
    """
    filters = {}
    if start is not None:
        filters["date__gte"] = start_of_day(start)
    if end is not None:
        filters["date__lte"] = end_of_day(end)
    return filters


def _animal_scope_lines(entity):
    """Active animal movement lines owned by *entity* (reversal-aware)."""
    return active_lines_queryset().filter(
        product__entity=entity,
        product__product_template__nature="ANIMAL",
    )


def _animal_population(entity, start=None, end=None):
    """Number of animal heads present during ``[start, end]`` (unbounded = all time).

    An animal is present when its first active inbound movement is inside the
    scope (or before it, for animals carried in) and it was not disposed of
    before the scope started. Usually one ``Product`` is one head; the
    product's ``quantity`` is summed so grouped rows stay correct.
    """
    from apps.app_operation.models.operation_type import OperationType

    first_in = {}
    last_out = {}
    quantity = {}
    for line in _animal_scope_lines(entity):
        pid = line.product_id
        quantity[pid] = Decimal(line.product.quantity)
        op_type = line.operation.operation_type
        is_inbound = op_type in (OperationType.PURCHASE, OperationType.BIRTH)
        is_outbound = op_type in (OperationType.DEATH, OperationType.CONSUMPTION)
        if op_type == OperationType.SALE:
            # Buyer receipt (internal sale) is inbound; seller dispatch is out.
            if line.product.entity_id == line.operation.source_id:
                is_inbound = True
            else:
                is_outbound = True
        if op_type == OperationType.STOCK_TRANSFER:
            # Destination receipt is inbound; source dispatch is out.
            if line.product.entity_id == line.operation.destination_id:
                is_inbound = True
            else:
                is_outbound = True
        if is_inbound:
            first_in[pid] = min(first_in.get(pid, as_business_date(line.date)), as_business_date(line.date))
        if is_outbound:
            last_out[pid] = max(last_out.get(pid, as_business_date(line.date)), as_business_date(line.date))

    population = Decimal("0.00")
    for pid, acquired in first_in.items():
        if end is not None and acquired > end:
            continue
        disposed = last_out.get(pid)
        if disposed is not None and start is not None and disposed < start:
            continue
        population += quantity.get(pid, Decimal("0.00"))
    return population


def _consumption_total(entity, start=None, end=None):
    """Cost of products consumed by *entity* in ``[start, end]``.

    Consumption is a stock event (no ``Transaction`` rows), so the value is the
    active ``CONSUMPTION`` movement quantity × the carried unit cost.
    """
    from apps.app_operation.models.operation_type import OperationType

    lines = active_lines_queryset().filter(
        operation__operation_type=OperationType.CONSUMPTION,
        operation__source=entity,
        product__entity=entity,
        **_movement_scope_filter(start, end),
    )
    return sum(
        (line.quantity * line.product.unit_price for line in lines),
        Decimal("0.00"),
    )


def _expense_total(entity, start=None, end=None):
    """Reversal-aware expense cost booked against *entity* in ``[start, end]``.

    The decrease bucket is summed on the target side: expense decreases are
    recorded reversed (source=world, target=project), like every reduction
    adjustment (see ``Entity._profit_loss_compute``).
    """
    tx_valid = _range_filter(start, end)
    amounts = _signed_by_type(
        entity,
        "source",
        [
            TransactionType.EXPENSE_ISSUANCE,
            TransactionType.EXPENSE_ADJUSTMENT_INCREASE,
        ],
        tx_valid,
    )
    decreases = _signed_by_type(
        entity,
        "target",
        [TransactionType.EXPENSE_ADJUSTMENT_DECREASE],
        tx_valid,
    )
    return (
        amounts.get(TransactionType.EXPENSE_ISSUANCE, Decimal("0.00"))
        + amounts.get(TransactionType.EXPENSE_ADJUSTMENT_INCREASE, Decimal("0.00"))
        - decreases.get(TransactionType.EXPENSE_ADJUSTMENT_DECREASE, Decimal("0.00"))
    )


def _sold_animal_rows(entity, start=None, end=None):
    """Active animal sale lines for *entity* as the seller, in ``[start, end]``."""
    from apps.app_operation.models.operation_type import OperationType

    lines = (
        active_lines_queryset()
        .filter(
            operation__operation_type=OperationType.SALE,
            operation__destination=entity,
            product__entity=entity,
            product__product_template__nature="ANIMAL",
            **_movement_scope_filter(start, end),
        )
        .select_related("invoice_item", "product__product_template")
    )
    rows = []
    for line in lines:
        item = line.invoice_item
        unit_revenue = item.effective_unit_price if item is not None else Decimal("0.00")
        revenue = unit_revenue * line.quantity
        cost = line.product.unit_price * line.quantity
        rows.append(
            {
                "sale": line.operation,
                "date": line.date,
                "product": line.product,
                "tag": line.product.unique_id or f"#{line.product.pk}",
                "template": line.product.product_template.name,
                "heads": line.quantity,
                "revenue": revenue,
                "cost": cost,
                "primary": revenue - cost,
            }
        )
    rows.sort(key=lambda row: (row["date"], row["sale"].pk, row["tag"]))
    return rows


# NOTE: deliberately uncached — its rows embed live Operation/Product
# instances for template rendering, and cached values must stay plain
# picklable data (see apps.app_base.cache).
def sold_animal_profitability(entity, start=None, end=None):
    """Profitability of animals sold in ``[start, end]`` (unbounded = all time) (R13).

    The project's consumed products and in-range expenses are pooled and split
    equally across every animal present in the scope; each sold animal carries
    that share against its own sale revenue and purchase cost::

        pool       = consumption cost + expense cost
        rate       = pool / animal population
        adjusted   = sale revenue - animal purchase cost - (rate × heads sold)

    Consumption is a stock event and purchases/expenses are already in the
    ledger, so this is an allocation view, not a restatement of ``profit_loss``.
    """
    consumption = _consumption_total(entity, start, end)
    expenses = _expense_total(entity, start, end)
    pool = consumption + expenses

    population = _animal_population(entity, start, end)
    rate = pool / population if population > 0 else Decimal("0.00")

    rows = _sold_animal_rows(entity, start, end)
    sales = {}
    totals = {
        "revenue": Decimal("0.00"),
        "cost": Decimal("0.00"),
        "primary": Decimal("0.00"),
        "allocated": Decimal("0.00"),
        "adjusted": Decimal("0.00"),
        "heads": Decimal("0.00"),
    }
    for row in rows:
        allocated = rate * row["heads"]
        row["allocated"] = allocated
        row["adjusted"] = row["primary"] - allocated
        for key in ("revenue", "cost", "primary", "allocated", "adjusted", "heads"):
            totals[key] += row[key]

        sale = sales.get(row["sale"].pk)
        if sale is None:
            sale = sales[row["sale"].pk] = {
                "sale": row["sale"],
                "date": row["date"],
                "heads": Decimal("0.00"),
                "revenue": Decimal("0.00"),
                "cost": Decimal("0.00"),
                "primary": Decimal("0.00"),
                "allocated": Decimal("0.00"),
                "adjusted": Decimal("0.00"),
            }
        for key in ("heads", "revenue", "cost", "primary", "allocated", "adjusted"):
            sale[key] += row[key]

    sales_list = sorted(sales.values(), key=lambda sale: (sale["date"], sale["sale"].pk))
    return {
        "consumption": consumption,
        "expenses": expenses,
        "pool": pool,
        "population": population,
        "sold_heads": totals["heads"],
        "retained_heads": population - totals["heads"],
        "rate": rate,
        "sold_share": totals["allocated"],
        "retained_share": pool - totals["allocated"],
        "revenue": totals["revenue"],
        "cost": totals["cost"],
        "primary": totals["primary"],
        "adjusted": totals["adjusted"],
        "animals": rows,
        "sales": sales_list,
        "has_population": population > 0,
    }


def balance_sheet(entity, as_of=None):
    """Balance sheet as of ``as_of`` (default today), cached until the next write."""
    as_of = as_of or date.today()
    return get_or_set(
        "ledger",
        ("report", "balance_sheet", entity.pk, _range_key(as_of)),
        lambda: _balance_sheet_compute(entity, as_of),
    )


def _balance_sheet_compute(entity, as_of=None):
    """Intended full balance sheet as of ``as_of`` (default today) (R6)."""
    as_of = as_of or date.today()
    cash = entity.balance_at(as_of)
    receivables = entity.receivables_at(as_of)
    inventory = inventory_value(entity, as_of)
    payables = entity.payables_at(as_of)
    assets = cash + receivables + inventory
    liabilities = payables
    return {
        "as_of": as_of,
        "cash": cash,
        "receivables": receivables,
        "inventory": inventory,
        "assets": assets,
        "payables": payables,
        "liabilities": liabilities,
        "equity": assets - liabilities,
    }


def cash_flow(entity, start=None, end=None):
    """Cash-flow statement for ``[start, end]``, cached until the next ledger write."""
    return get_or_set(
        "ledger",
        ("report", "cash_flow", entity.pk, _range_key(start), _range_key(end)),
        lambda: _cash_flow_compute(entity, start, end),
    )


def _cash_flow_compute(entity, start=None, end=None):
    """Cash-flow statement for ``[start, end]`` with operating/financing split (R7)."""
    tx_valid = _range_filter(start, end)

    def category(types):
        incoming = _plain_sum(
            Transaction.objects.filter(target=entity, type__in=types, **tx_valid)
        )
        outgoing = _plain_sum(
            Transaction.objects.filter(source=entity, type__in=types, **tx_valid)
        )
        return {"in": incoming, "out": outgoing, "net": incoming - outgoing}

    opening = (
        entity.balance_at(start - timedelta(days=1))
        if start is not None
        else Decimal("0.00")
    )
    closing = entity.balance_at(end or date.today())
    return {
        "opening": opening,
        "operating": category(_OPERATING_TYPES),
        "financing": category(_FINANCING_TYPES),
        "investing": category(_INVESTING_TYPES),
        "net_change": closing - opening,
        "closing": closing,
    }


def _opening_equity(entity, start=None):
    """Opening equity: cash + inventory + receivables - payables at start - 1 day.

    The day-before is used so opening is a true opening position. With no
    ``start`` (all time) the opening position is zero.
    """
    if start is None:
        return Decimal("0.00")
    day_before = start - timedelta(days=1)
    previous_balance = entity.balance_at(day_before)
    if entity.is_project:
        return (
            previous_balance
            + inventory_value(entity, day_before)
            + entity.receivables_at(day_before)
            - entity.payables_at(day_before)
        )
    return previous_balance


def equity(entity, start=None, end=None):
    """Statement of changes in equity for ``[start, end]``, cached until the next write."""
    return get_or_set(
        "ledger",
        ("report", "equity", entity.pk, _range_key(start), _range_key(end)),
        lambda: _equity_compute(entity, start, end),
    )


def _equity_compute(entity, start=None, end=None):
    """Statement of changes in equity for ``[start, end]`` (R8)."""
    tx_valid = _range_filter(start, end)
    opening = _opening_equity(entity, start)

    if entity.is_project:
        contributed = _plain_sum(
            Transaction.objects.filter(
                target=entity, type__in=_FINANCING_TYPES, **tx_valid
            )
        ) - _plain_sum(
            Transaction.objects.filter(
                source=entity, type__in=_FINANCING_TYPES, **tx_valid
            )
        )
        retained = income_statement(entity, start, end)["net"]
        closing = balance_sheet(entity, end)["equity"]
        return {
            "is_project": True,
            "opening": opening,
            "contributed_capital": contributed,
            "retained_earnings": retained,
            "other_changes": closing - opening - contributed - retained,
            "closing": closing,
        }

    contributions = _plain_sum(
        Transaction.objects.filter(
            target=entity, type__in=_CONTRIBUTION_TYPES, **tx_valid
        )
    )
    withdrawals = _plain_sum(
        Transaction.objects.filter(
            source=entity, type__in=_WITHDRAWAL_TYPES, **tx_valid
        )
    )
    closing = entity.balance_at(end or date.today())
    return {
        "is_project": False,
        "opening": opening,
        "contributions": contributions,
        "withdrawals": withdrawals,
        "other_changes": closing - opening - contributions + withdrawals,
        "closing": closing,
    }


# ---------------------------------------------------------------------------
# Basic numbers (R14): plain-language building blocks, bottom-up
# ---------------------------------------------------------------------------
#
# Seven simple totals for one project, designed to be read without accounting
# knowledge and to feed the statements above later:
#
# * ``sales`` / ``purchases`` / ``expenses`` are *flows* in ``[start, end]`` on
#   the accrual (issuance) basis, shown as gross + adjustment increases -
#   adjustment decreases = net, with a companion cash line (what was actually
#   received / paid in the same range). Adjustment-decrease rows are recorded
#   against the operation direction (the counterparty pays), so their sums are
#   taken from the opposite side of the entity.
# * ``consumption`` is an informational *flow* in ``[start, end]``: the value
#   of stock consumed in the period at carried cost. It is deliberately NOT
#   part of ``expenses`` (consumption is a stock event with no ledger rows);
#   the template shows it separately so it cannot be mistaken for an expense.
# * ``inventory`` / ``payables`` / ``receivables`` / ``cash`` are *balances*
#   as of ``end`` (else today); ``start`` does not affect them. The payables /
#   receivables totals are ``Entity.payables_at`` / ``receivables_at`` and the
#   components below partition exactly the same increase/decrease buckets, so
#   they always reconcile to those totals.


def _money(value):
    return quantize_money(value) or Decimal("0.00")


def _signed_type(entity, direction, tx_type, tx_valid):
    """Reversal-aware signed sum for one type on one side of *entity*."""
    return _money(
        _signed_by_type(entity, direction, [tx_type], tx_valid).get(
            tx_type, Decimal("0.00")
        )
    )


def _cash_net(entity, tx_type, tx_valid, *, incoming):
    """Net cash moved by one payment type in *entity*'s favour (or against it).

    Reversal rows carry their own (swapped) direction, so netting the two
    plain side sums gives the true cash effect in the range.
    """
    received = _plain_sum(
        Transaction.objects.filter(target=entity, type=tx_type, **tx_valid)
    )
    paid = _plain_sum(
        Transaction.objects.filter(source=entity, type=tx_type, **tx_valid)
    )
    return received - paid if incoming else paid - received


def _accrual_flow(entity, tx_valid, *, gross, gross_direction, increase,
                  increase_direction, decrease, decrease_direction, cash_type,
                  cash_incoming, cash_key):
    """One accrual flow with its adjustment split and companion cash line."""
    gross_amount = _signed_type(entity, gross_direction, gross, tx_valid)
    increase_amount = _signed_type(entity, increase_direction, increase, tx_valid)
    decrease_amount = _signed_type(entity, decrease_direction, decrease, tx_valid)
    return {
        "gross": gross_amount,
        "adjustment_increase": increase_amount,
        "adjustment_decrease": decrease_amount,
        "net": gross_amount + increase_amount - decrease_amount,
        cash_key: _cash_net(entity, cash_type, tx_valid, incoming=cash_incoming),
    }


def _purchases_by_nature(entity, start, end):
    """Invoice-item purchase totals in range, grouped by product nature.

    Supplementary breakdown only: the headline purchases total comes from the
    transaction ledger, so financial adjustments dated in the range (which
    are not allocated to items) can make the two differ slightly.
    """
    from apps.app_inventory.models import InvoiceItem, ProductTemplate
    from apps.app_operation.models.operation_type import OperationType

    items = (
        InvoiceItem.objects.filter(
            operation__operation_type=OperationType.PURCHASE,
            operation__source=entity,
        )
        .filter(active_records_q(prefix="operation__"))
        .select_related("product_template")
        .order_by("pk")
    )
    if start is not None:
        items = items.filter(operation__date__gte=start_of_day(start))
    if end is not None:
        items = items.filter(operation__date__lte=end_of_day(end))
    labels = dict(ProductTemplate.Nature.choices)
    grouped = {}
    for item in items:
        nature = item.product_template.nature
        row = grouped.setdefault(
            nature,
            {
                "nature": nature,
                "label": labels.get(nature, nature),
                "value": Decimal("0.00"),
            },
        )
        row["value"] += _money(item.effective_amount)
    return [grouped[nature] for nature in sorted(grouped)]


def _expenses_by_category(entity, start, end):
    """Expense-line totals in range, grouped by financial category."""
    from django.db.models import Prefetch

    from apps.app_adjustment.models import ExpenseLineAdjustment
    from apps.app_operation.models.expense_line import ExpenseLine
    from apps.app_operation.models.operation_type import OperationType

    lines = (
        ExpenseLine.objects.filter(
            operation__operation_type=OperationType.EXPENSE,
            operation__source=entity,
        )
        .filter(active_records_q(prefix="operation__"))
        .select_related("category")
        .prefetch_related(
            Prefetch(
                "line_adjustments",
                queryset=ExpenseLineAdjustment.objects.select_related(
                    "reversed_by", "reversal_of"
                ).order_by("-pk"),
                to_attr="line_adjustment_history",
            )
        )
        .order_by("pk")
    )
    if start is not None:
        lines = lines.filter(operation__date__gte=start_of_day(start))
    if end is not None:
        lines = lines.filter(operation__date__lte=end_of_day(end))
    grouped = {}
    for line in lines:
        amount = line.effective_amount
        if amount == 0:
            continue
        row = grouped.setdefault(
            line.category_id,
            {"label": line.category.name, "value": Decimal("0.00")},
        )
        row["value"] += _money(amount)
    return sorted(grouped.values(), key=lambda row: row["value"], reverse=True)


def _inventory_by_nature(entity, as_of):
    """On-hand inventory value as of *as_of*, grouped by product nature."""
    from apps.app_inventory.models import ProductTemplate

    labels = dict(ProductTemplate.Nature.choices)
    grouped = {}
    for product in portfolio_queryset(entity, as_of=as_of):
        nature = product.product_template.nature
        row = grouped.setdefault(
            nature,
            {
                "nature": nature,
                "label": labels.get(nature, nature),
                "quantity": Decimal("0"),
                "value": Decimal("0.00"),
            },
        )
        row["quantity"] += product.stock_quantity
        row["value"] += _money(stock_value(product))
    return [grouped[nature] for nature in sorted(grouped)]


def _obligation_component(entity, as_of, *, inc_source=(), dec_source=(),
                          inc_target=(), dec_target=()):
    """One payables/receivables component, using the model's as-of buckets.

    Mirrors ``Entity.payables_at`` / ``receivables_at`` exactly (same
    reversal-aware sums), partitioned by economic counterpart, so the
    components always add up to the model total.
    """
    total = Decimal("0.00")
    for direction, types, sign in (
        ("outgoing", inc_source, 1),
        ("outgoing", dec_source, -1),
        ("incoming", inc_target, 1),
        ("incoming", dec_target, -1),
    ):
        if types:
            total += sign * _money(
                entity._tx_sum_excluding_reversed(direction, list(types), as_of)
            )
    return _money(total)


_T = TransactionType
_PAYABLE_COMPONENTS = [
    (
        "suppliers",
        _("Suppliers"),
        dict(
            inc_source=(_T.PURCHASE_ISSUANCE, _T.PURCHASE_ADJUSTMENT_INCREASE),
            dec_source=(_T.PURCHASE_PAYMENT,),
            dec_target=(_T.PURCHASE_ADJUSTMENT_DECREASE,),
        ),
    ),
    (
        "expenses_due",
        _("Expenses due"),
        dict(
            inc_source=(_T.EXPENSE_ISSUANCE, _T.EXPENSE_ADJUSTMENT_INCREASE),
            dec_source=(_T.EXPENSE_PAYMENT,),
            dec_target=(_T.EXPENSE_ADJUSTMENT_DECREASE,),
        ),
    ),
    (
        "clients_as_sellers",
        _("Purchases from clients"),
        dict(
            inc_source=(_T.SALE_ISSUANCE, _T.SALE_ADJUSTMENT_INCREASE),
            dec_source=(_T.SALE_COLLECTION,),
            dec_target=(_T.SALE_ADJUSTMENT_DECREASE, _T.SALE_BAD_DEBT_WRITE_OFF),
        ),
    ),
    (
        "loans_received",
        _("Loans received"),
        dict(
            inc_target=(_T.LOAN_PAYMENT,),
            dec_source=(_T.LOAN_REPAYMENT,),
            dec_target=(_T.LOAN_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    (
        "worker_advances_received",
        _("Worker advances received"),
        dict(
            inc_target=(_T.WORKER_ADVANCE_PAYMENT,),
            dec_source=(_T.WORKER_ADVANCE_REPAYMENT,),
            dec_target=(_T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    (
        "project_refunds_due",
        _("Project refunds due"),
        dict(
            inc_source=(_T.PROJECT_REFUND_ISSUANCE,),
            dec_source=(_T.PROJECT_REFUND_PAYMENT,),
        ),
    ),
    (
        "stock_received",
        _("Stock transfers received"),
        dict(inc_source=(_T.STOCK_TRANSFER_ISSUANCE,)),
    ),
]

_RECEIVABLE_COMPONENTS = [
    (
        "clients",
        _("Clients"),
        dict(
            inc_target=(_T.SALE_ISSUANCE, _T.SALE_ADJUSTMENT_INCREASE),
            dec_target=(_T.SALE_COLLECTION,),
            dec_source=(_T.SALE_ADJUSTMENT_DECREASE, _T.SALE_BAD_DEBT_WRITE_OFF),
        ),
    ),
    (
        "vendors",
        _("Vendors"),
        dict(
            inc_target=(_T.PURCHASE_ISSUANCE, _T.PURCHASE_ADJUSTMENT_INCREASE),
            dec_target=(_T.PURCHASE_PAYMENT,),
            dec_source=(_T.PURCHASE_ADJUSTMENT_DECREASE,),
        ),
    ),
    (
        "other",
        _("Other receivables"),
        dict(
            inc_target=(
                _T.EXPENSE_ISSUANCE,
                _T.EXPENSE_ADJUSTMENT_INCREASE,
                _T.PROJECT_REFUND_ISSUANCE,
            ),
            dec_target=(_T.EXPENSE_PAYMENT, _T.PROJECT_REFUND_PAYMENT),
            dec_source=(_T.EXPENSE_ADJUSTMENT_DECREASE,),
        ),
    ),
    (
        "loans_given",
        _("Loans given"),
        dict(
            inc_source=(_T.LOAN_PAYMENT,),
            dec_target=(_T.LOAN_REPAYMENT,),
            dec_source=(_T.LOAN_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    (
        "worker_advances_given",
        _("Worker advances given"),
        dict(
            inc_source=(_T.WORKER_ADVANCE_PAYMENT,),
            dec_target=(_T.WORKER_ADVANCE_REPAYMENT,),
            dec_source=(_T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,),
        ),
    ),
    (
        "stock_delivered",
        _("Stock transfers delivered"),
        dict(inc_target=(_T.STOCK_TRANSFER_ISSUANCE,)),
    ),
]


def _obligation_components(entity, as_of, spec):
    components = []
    for key, label, buckets in spec:
        amount = _obligation_component(entity, as_of, **buckets)
        if amount:
            components.append({"key": key, "label": label, "amount": amount})
    return components


def basic_numbers(entity, start=None, end=None):
    """The seven basic project totals for ``[start, end]`` (R14), cached.

    The cached dict holds plain (non-lazy) strings resolved in the active
    language, so the language is part of the cache key.
    """
    return get_or_set(
        "ledger",
        (
            "report",
            "basic_numbers",
            entity.pk,
            _range_key(start),
            _range_key(end),
            get_language(),
        ),
        lambda: _plain(_basic_numbers_compute(entity, start, end)),
    )


def _basic_numbers_compute(entity, start=None, end=None):
    """The seven basic project totals for ``[start, end]`` (R14).

    Flows (sales / purchases / expenses) are accrual-based in the range with
    a companion cash line; balances (inventory / payables / receivables /
    cash) are as of ``end`` (else today). See the section header above.
    """
    tx_valid = _range_filter(start, end)
    as_of = end or date.today()

    sales = _accrual_flow(
        entity,
        tx_valid,
        gross=_T.SALE_ISSUANCE,
        gross_direction="target",
        increase=_T.SALE_ADJUSTMENT_INCREASE,
        increase_direction="target",
        decrease=_T.SALE_ADJUSTMENT_DECREASE,
        decrease_direction="source",
        cash_type=_T.SALE_COLLECTION,
        cash_incoming=True,
        cash_key="cash_received",
    )
    purchases = _accrual_flow(
        entity,
        tx_valid,
        gross=_T.PURCHASE_ISSUANCE,
        gross_direction="source",
        increase=_T.PURCHASE_ADJUSTMENT_INCREASE,
        increase_direction="source",
        decrease=_T.PURCHASE_ADJUSTMENT_DECREASE,
        decrease_direction="target",
        cash_type=_T.PURCHASE_PAYMENT,
        cash_incoming=False,
        cash_key="cash_paid",
    )
    purchases["by_nature"] = _purchases_by_nature(entity, start, end)
    purchases["by_nature_total"] = _money(
        sum((row["value"] for row in purchases["by_nature"]), Decimal("0.00"))
    )
    expenses = _accrual_flow(
        entity,
        tx_valid,
        gross=_T.EXPENSE_ISSUANCE,
        gross_direction="source",
        increase=_T.EXPENSE_ADJUSTMENT_INCREASE,
        increase_direction="source",
        decrease=_T.EXPENSE_ADJUSTMENT_DECREASE,
        decrease_direction="target",
        cash_type=_T.EXPENSE_PAYMENT,
        cash_incoming=False,
        cash_key="cash_paid",
    )
    expenses["by_category"] = _expenses_by_category(entity, start, end)
    expenses["by_category_total"] = _money(
        sum((row["value"] for row in expenses["by_category"]), Decimal("0.00"))
    )
    # Informational only — consumption has no ledger rows, so it is kept out
    # of the expenses flow above (same computation as the R13 pool component).
    consumption = _money(_consumption_total(entity, start, end))

    return {
        "sales": sales,
        "purchases": purchases,
        "expenses": expenses,
        "consumption": consumption,
        "inventory": {
            "total": _money(inventory_value(entity, as_of)),
            "by_nature": _inventory_by_nature(entity, as_of),
        },
        "payables": {
            "total": _money(entity.payables_at(as_of)),
            "components": _obligation_components(
                entity, as_of, _PAYABLE_COMPONENTS
            ),
        },
        "receivables": {
            "total": _money(entity.receivables_at(as_of)),
            "components": _obligation_components(
                entity, as_of, _RECEIVABLE_COMPONENTS
            ),
        },
        "cash": _money(entity.balance_at(as_of)),
        "as_of": as_of,
    }
