"""Computation helpers for the financial report pages.

These helpers compose the model-derived properties (``Entity.balance_at``,
``payables_at``, ``receivables_at``, ``profit_loss``) with targeted
``Transaction`` queries for line-item breakdowns. Every report is scoped by a
plain date range ``[start, end]`` (both bounds inclusive, ``None`` =
unbounded) rather than a persisted period row. They are read-only and must
be test-pinned. Formulas follow ``docs/specs/features/financial_reports.md`` §3.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Case, F, Sum, When

from apps.app_base.money import quantize_money
from apps.app_inventory.stock import active_lines_queryset, inventory_value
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
    filters = {"deleted_at__isnull": True}
    if start is not None:
        filters["date__date__gte"] = start
    if end is not None:
        filters["date__date__lte"] = end
    return filters


def _signed_by_type(entity, direction, types, tx_valid):
    """Reversal-aware per-type signed sums where *entity* is source/target.

    Originals are counted on the requested side only. A reversal row cancels
    its original and swaps source/target, so it is matched on **either** side
    of the entity and subtracted (mirrors ``Entity._fund_transaction_sum``).
    """
    from django.db.models import Q

    original = Q(reversal_of__isnull=True)
    if direction == "target":
        original &= Q(target=entity)
    else:
        original &= Q(source=entity)
    reversal = Q(reversal_of__isnull=False) & (
        Q(source=entity) | Q(target=entity)
    )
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
    """Line-item breakdown of ``Entity.profit_loss`` for ``[start, end]`` (R5)."""
    fund = entity
    tx_valid = _range_filter(start, end)
    income_map = _signed_by_type(
        fund, "target", _INCOME_TYPES + _INCOME_DECREASE_TYPES, tx_valid
    )
    costs_map = _signed_by_type(
        fund, "source", _COST_TYPES + _COST_DECREASE_TYPES, tx_valid
    )

    income = {t: income_map[t] for t in _INCOME_TYPES if income_map.get(t)}
    income_decrease = {
        t: income_map[t] for t in _INCOME_DECREASE_TYPES if income_map.get(t)
    }
    costs = {t: costs_map[t] for t in _COST_TYPES if costs_map.get(t)}
    costs_decrease = {
        t: costs_map[t] for t in _COST_DECREASE_TYPES if costs_map.get(t)
    }

    income_total = sum(
        income_map.get(t, Decimal("0.00")) for t in _INCOME_TYPES
    ) - sum(income_map.get(t, Decimal("0.00")) for t in _INCOME_DECREASE_TYPES)
    costs_total = sum(
        costs_map.get(t, Decimal("0.00")) for t in _COST_TYPES
    ) - sum(costs_map.get(t, Decimal("0.00")) for t in _COST_DECREASE_TYPES)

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
        "inventory_end": inventory_end,
        "inventory_change": inventory_change,
        "total": realized + inventory_change,
    }


def lifetime_result(entity):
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
        filters["date__gte"] = start
    if end is not None:
        filters["date__lte"] = end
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
            first_in[pid] = min(first_in.get(pid, line.date), line.date)
        if is_outbound:
            last_out[pid] = max(last_out.get(pid, line.date), line.date)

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
    """Reversal-aware expense cost booked against *entity* in ``[start, end]``."""
    tx_valid = _range_filter(start, end)
    types = [
        TransactionType.EXPENSE_ISSUANCE,
        TransactionType.EXPENSE_ADJUSTMENT_INCREASE,
        TransactionType.EXPENSE_ADJUSTMENT_DECREASE,
    ]
    amounts = _signed_by_type(entity, "source", types, tx_valid)
    return (
        amounts.get(TransactionType.EXPENSE_ISSUANCE, Decimal("0.00"))
        + amounts.get(TransactionType.EXPENSE_ADJUSTMENT_INCREASE, Decimal("0.00"))
        - amounts.get(TransactionType.EXPENSE_ADJUSTMENT_DECREASE, Decimal("0.00"))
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
        unit_revenue = item.adjusted_unit_price if item is not None else Decimal("0.00")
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
    """Intended full balance sheet as of ``as_of`` (default today) (R6)."""
    as_of = as_of or date.today()
    cash = entity.balance_at(as_of)
    receivables = entity.receivables_at(as_of)
    inventory = inventory_value(entity, as_of)
    payables = entity.payables_at(as_of)
    assets = cash + receivables + inventory
    liabilities = payables
    return {
        "cash": cash,
        "receivables": receivables,
        "inventory": inventory,
        "assets": assets,
        "payables": payables,
        "liabilities": liabilities,
        "equity": assets - liabilities,
    }


def cash_flow(entity, start=None, end=None):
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
