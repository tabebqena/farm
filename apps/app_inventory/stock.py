"""Stock queries — the single source of truth for "what's available" and
"inbound / outbound".

These are computed directly from ``InventoryMovementLine`` (the physical events)
plus ``InvoiceItem`` (contract obligations and capital value), with **no
separate ledger table**. This replaces the old ``ProductLedgerEntry`` queries.

Two access styles are provided:

- **Row functions** (``movement_state``, ``pending_items``, ...) — simple and
  exact, intended for single-object guards and small reads.
- **Queryset helpers** (``portfolio_queryset``, ``inventory_value``) — a fixed
  number of queries regardless of how many products/items an entity owns, for
  the stock pages and reports.
"""
from datetime import date as _today
from decimal import Decimal

from apps.app_base.dates import as_business_date, end_of_day
from apps.app_base.money import MONEY_PLACES, MONEY_QUANTUM, QUANTITY_PLACES
from apps.app_operation.models.operation_type import OperationType

_INBOUND_TYPES = (OperationType.PURCHASE, OperationType.BIRTH)
_OUTBOUND_TYPES = (OperationType.DEATH, OperationType.CONSUMPTION)

# Issued-quantity sign per operation type (for pending/obligation maths).
_ISSUE_SIGN = {
    OperationType.PURCHASE: Decimal("1"),
    OperationType.BIRTH: Decimal("1"),
    OperationType.SALE: Decimal("-1"),
    OperationType.DEATH: Decimal("-1"),
    OperationType.CONSUMPTION: Decimal("-1"),
}


def valuation_unit_cost(product) -> Decimal:
    """The carried unit cost used to value movements (purchase-price basis)."""
    return product.unit_price or Decimal("0.00")


def _active_lines_filter():
    """``Q`` matching movement lines that still count physically: not a
    reversal line itself, and not the original of a reversal line
    (``reversal_of`` is a ``OneToOneField``, so one original ↔ one reversal).

    Thin wrapper over :func:`apps.app_base.reversal.active_records_q` — the
    shared reversal-exclusion predicate for every reversable record.
    """
    from apps.app_base.reversal import active_records_q

    return active_records_q()


def active_lines_queryset(product=None, invoice_item=None, as_of=None):
    """Movement lines still physically active: not a reversal line, and not the
    original of a reversal line (i.e. not reversed), optionally filtered by
    *product* / *invoice_item* and up to *as_of*.

    Single source of truth for the reversal-exclusion semantics shared by
    ``active_movements()``, ``active_lines_for_item()``, ``pending_items()``
    and the movement-line over-delivery guard. Reversal exclusion is expressed
    as one join instead of a second "reversed originals" query.
    """
    from apps.app_inventory.models import InventoryMovementLine

    qs = InventoryMovementLine.objects.filter(_active_lines_filter()).select_related(
        "operation", "product"
    )
    if product is not None:
        qs = qs.filter(product=product)
    if invoice_item is not None:
        qs = qs.filter(invoice_item=invoice_item)
    if as_of is not None:
        qs = qs.filter(date__lte=end_of_day(as_of))
    return qs


def active_movements(product, as_of=None):
    """Movement lines still physically active: not a reversal line, and not the
    original of a reversal line (i.e. not reversed). Optionally up to *as_of*."""
    return list(
        active_lines_queryset(product=product, as_of=as_of).order_by(
            "date", "created_at"
        )
    )


def active_lines_for_item(item):
    """Movement lines still physically active for an invoice item: not a
    reversal line, and not the original of a reversal line (i.e. not
    reversed). Mirrors ``active_movements()`` but keyed on the invoice item."""
    return active_lines_queryset(invoice_item=item)


def movement_delta(line, product_entity_id) -> Decimal:
    """Direction-aware signed quantity of one movement line (mirrors the
    movement recording and the stock-detail classification).

    - PURCHASE/BIRTH → inbound (+)
    - DEATH/CONSUMPTION → outbound (−)
    - SALE → + for a buyer receipt (product owned by the SALE source), − for a
      seller dispatch
    """
    op_type = line.operation.operation_type
    if op_type in _INBOUND_TYPES:
        return line.quantity
    if op_type in _OUTBOUND_TYPES:
        return -line.quantity
    if op_type == OperationType.SALE:
        if product_entity_id == line.operation.source_id:
            return line.quantity
        return -line.quantity
    if op_type == OperationType.STOCK_TRANSFER:
        if product_entity_id == line.operation.destination_id:
            return line.quantity
        if product_entity_id == line.operation.source_id:
            return -line.quantity
        return Decimal("0")
    return Decimal("0")


def _movement_sign_case():
    """SQL ``CASE`` giving the signed quantity of a movement line for the
    product's owner (*not* the line's own entity) — the SQL twin of
    :func:`movement_delta`.

    ``operation.source`` is compared with the movement line's product entity,
    so a SALE counts + for an internal-client buyer receipt and − for the
    seller dispatch. A STOCK_TRANSFER counts + for the receiving destination
    and − for the giving source.
    """
    from django.db.models import Case, DecimalField, F, Q, Value, When

    received_on_sale = Q(
        operation__operation_type=OperationType.SALE,
        operation__source_id=F("product__entity_id"),
    )
    received_on_transfer = Q(
        operation__operation_type=OperationType.STOCK_TRANSFER,
        operation__destination_id=F("product__entity_id"),
    )
    return Case(
        When(operation__operation_type__in=_INBOUND_TYPES, then=F("quantity")),
        When(received_on_sale, then=F("quantity")),
        When(received_on_transfer, then=F("quantity")),
        When(
            operation__operation_type__in=_OUTBOUND_TYPES
            + (OperationType.SALE, OperationType.STOCK_TRANSFER),
            then=-F("quantity"),
        ),
        default=Value(Decimal("0.00")),
        output_field=DecimalField(max_digits=14, decimal_places=QUANTITY_PLACES),
    )


def movement_quantity(product, as_of=None) -> Decimal:
    """Net direction-aware movement quantity for *product* up to *as_of*."""
    return sum(
        (
            movement_delta(line, product.entity_id)
            for line in active_movements(product, as_of=as_of)
        ),
        Decimal("0"),
    )


def remaining_quantity(product, as_of=None) -> Decimal:
    """Quantity of *product* on hand as of *as_of*.

    Movement-based. A product with no active movement yet (obligated only)
    falls back to its nominal registered ``quantity`` so a pre-receipt
    valuation still counts.
    """
    lines = active_movements(product, as_of=as_of)
    if not lines:
        return Decimal(product.quantity)
    return sum(
        (movement_delta(line, product.entity_id) for line in lines), Decimal("0")
    )


def capital_delta(product, as_of=None) -> Decimal:
    """Value-only capital gain/loss from the linked capital valuations that are
    still active (not reversed — a reversed capital op cancels its effect) and
    dated on or before *as_of*.

    Each ``ProductCapitalValuation`` carries a signed amount (positive = gain,
    negative = loss) computed on ``valued_quantity``. Only the share still on
    hand counts: a sold individual contributes nothing, and a half-sold
    commodity batch contributes half of its mark. Rows whose operation has been
    reversed are excluded.
    """
    entries = list(
        product.capital_valuations.filter(
            operation__reversed_by__isnull=True
        ).select_related("operation")
    )
    if as_of is not None:
        entries = [
            entry
            for entry in entries
            if as_business_date(entry.date) <= as_business_date(as_of)
        ]
    if not entries:
        return Decimal("0.00")
    on_hand = remaining_quantity(product, as_of=as_of)
    if on_hand <= 0:
        return Decimal("0.00")
    total = Decimal("0.00")
    for entry in entries:
        valued = (
            entry.valued_quantity
            if entry.valued_quantity is not None
            else Decimal(product.quantity)
        )
        total += (
            entry.amount * min(on_hand / valued, Decimal("1"))
            if valued > 0
            else Decimal("0.00")
        )
    return total.quantize(MONEY_QUANTUM)


def movement_state(product, as_of=None) -> dict:
    """``{"quantity", "value"}`` physically present for *product* as of
    *as_of*. Quantity is the net direction-aware movement; value is that
    quantity at the carried cost plus any capital gain/loss dated up to
    *as_of*."""
    qty = movement_quantity(product, as_of=as_of)
    value = qty * valuation_unit_cost(product) + capital_delta(product, as_of=as_of)
    return {"quantity": qty, "value": value}


# ---------------------------------------------------------------------------
# Batched (queryset) stock reads — a fixed number of queries
# ---------------------------------------------------------------------------


def _movement_qty_subquery(as_of=None):
    """Scalar subquery: net direction-aware quantity per ``Product.pk``."""
    from django.db.models import OuterRef, Sum

    from apps.app_inventory.models import InventoryMovementLine

    qs = InventoryMovementLine.objects.filter(_active_lines_filter())
    if as_of is not None:
        qs = qs.filter(date__lte=end_of_day(as_of))
    return (
        qs.filter(product=OuterRef("pk"))
        .values("product")
        .annotate(total=Sum(_movement_sign_case()))
        .values("total")[:1]
    )


def _capital_subquery(as_of=None):
    """Scalar subquery: active capital gain/loss per ``Product.pk``, released
    proportionally as the valued quantity leaves stock.

    Mirrors :func:`capital_delta` in SQL: the remaining movement quantity (or
    the nominal ``quantity`` when the product has no movement yet) is divided by
    the valuation's ``valued_quantity``, capped at 1, and multiplies the signed
    amount.
    """
    from django.db.models import (
        DecimalField,
        ExpressionWrapper,
        F,
        FloatField,
        OuterRef,
        Subquery,
        Sum,
        Value,
    )
    from django.db.models.functions import Cast, Coalesce, Greatest, Least

    from apps.app_inventory.models import (
        InventoryMovementLine,
        ProductCapitalValuation,
    )

    qty_field = DecimalField(max_digits=14, decimal_places=QUANTITY_PLACES)
    money_field = DecimalField(max_digits=17, decimal_places=MONEY_PLACES)

    moved_qty = InventoryMovementLine.objects.filter(
        _active_lines_filter(),
        product=OuterRef("product"),
    )
    if as_of is not None:
        moved_qty = moved_qty.filter(date__lte=end_of_day(as_of))
    moved_qty = (
        moved_qty.values("product")
        .annotate(total=Sum(_movement_sign_case()))
        .values("total")[:1]
    )

    on_hand = Greatest(
        Coalesce(
            Subquery(moved_qty, output_field=qty_field),
            F("product__quantity"),
            output_field=qty_field,
        ),
        Value(Decimal("0.00"), output_field=qty_field),
        output_field=qty_field,
    )
    valued = Coalesce(
        F("valued_quantity"), F("product__quantity"), output_field=qty_field
    )
    # Cast to float before dividing: SQLite keeps DecimalField values as
    # integers when they are whole, so a plain ``5 / 10`` would truncate to 0.
    raw_share = ExpressionWrapper(
        Cast(on_hand, output_field=FloatField())
        / Cast(valued, output_field=FloatField()),
        output_field=FloatField(),
    )
    share = Least(
        Cast(raw_share, output_field=money_field),
        Value(Decimal("1.00"), output_field=money_field),
    )
    scaled = ExpressionWrapper(F("amount") * share, output_field=money_field)

    qs = ProductCapitalValuation.objects.filter(
        product=OuterRef("pk"),
        operation__reversed_by__isnull=True,
    )
    if as_of is not None:
        qs = qs.filter(date__lte=end_of_day(as_of))
    return qs.values("product").annotate(total=Sum(scaled)).values("total")[:1]


def _annotated_products(entity, as_of=None):
    """The entity's products annotated with movement quantity + capital as of
    *as_of* (one query; two correlated subqueries per row are resolved by the
    database, not the ORM)."""
    from django.db.models import DecimalField, Subquery, Value
    from django.db.models.functions import Coalesce

    from apps.app_inventory.models import Product

    qty_field = DecimalField(max_digits=14, decimal_places=QUANTITY_PLACES)
    money_field = DecimalField(max_digits=17, decimal_places=MONEY_PLACES)
    return (
        Product.objects.filter(entity=entity)
        .select_related("product_template")
        .annotate(
            stock_quantity=Coalesce(
                Subquery(
                    _movement_qty_subquery(as_of), output_field=qty_field
                ),
                Value(Decimal("0.00")),
                output_field=qty_field,
            ),
            stock_capital=Coalesce(
                Subquery(_capital_subquery(as_of), output_field=money_field),
                Value(Decimal("0.00")),
                output_field=money_field,
            ),
        )
    )


def portfolio_queryset(entity, as_of=None):
    """One row per physically present product (movement quantity > 0), as a
    queryset annotated with ``stock_quantity`` / ``stock_capital``.

    Use :func:`stock_value` to value a row. Mirrors :func:`portfolio` but costs
    a fixed number of queries instead of one per product, so views and reports
    can paginate it.
    """
    as_of = as_of or _today.today()
    return _annotated_products(entity, as_of=as_of).filter(stock_quantity__gt=0)


def stock_value(product) -> Decimal:
    """Movement-based book value of a row annotated by
    :func:`_annotated_products` (``stock_quantity`` / ``stock_capital``)."""
    return (
        product.stock_quantity * valuation_unit_cost(product)
        + product.stock_capital
    )


def portfolio(entity, as_of=None):
    """Per-product physical presence for *entity* — a list of dicts with
    ``product_id``, ``quantity`` (> 0) and ``value``."""
    return [
        {
            "product_id": product.pk,
            "quantity": product.stock_quantity,
            "value": stock_value(product),
        }
        for product in portfolio_queryset(entity, as_of=as_of)
    ]


def inventory_value(entity, as_of=None) -> Decimal:
    """Net book value of inventory for *entity* as of *as_of* (movement value +
    capital, summed across all the entity's products)."""
    as_of = as_of or _today.today()
    products = _annotated_products(entity, as_of=as_of)
    return sum((stock_value(product) for product in products), Decimal("0.00"))


# ---------------------------------------------------------------------------
# Contract obligations (pending inbound / outbound)
# ---------------------------------------------------------------------------


def _inventory_side_q(entity):
    """``Q`` matching the invoice items whose *inventory side* belongs to
    *entity*, i.e. the only rows that are a physical obligation for it:

    - PURCHASE: the buyer (source) is owed a receipt
    - BIRTH: the project (destination) is owed a receipt
    - SALE: the seller (destination) owes a dispatch
    - DEATH / CONSUMPTION: the project (source) owes a write-off

    The counterparty is deliberately excluded: an internal-client buyer sees
    neither a dispatch obligation nor a phantom outbound for the seller's sale.
    """
    from django.db.models import Q

    return (
        Q(operation__operation_type=OperationType.PURCHASE, operation__source=entity)
        | Q(
            operation__operation_type=OperationType.BIRTH,
            operation__destination=entity,
        )
        | Q(
            operation__operation_type=OperationType.SALE,
            operation__destination=entity,
        )
        | Q(operation__operation_type__in=_OUTBOUND_TYPES, operation__source=entity)
    )


def _moved_qty_subquery(entity=None, as_of=None):
    """Scalar subquery: net direction-aware moved quantity per invoice item,
    counted only for products owned by *entity* (the inventory side)."""
    from django.db.models import OuterRef, Sum

    from apps.app_inventory.models import InventoryMovementLine

    qs = InventoryMovementLine.objects.filter(_active_lines_filter())
    if as_of is not None:
        qs = qs.filter(date__lte=end_of_day(as_of))
    if entity is not None:
        qs = qs.filter(product__entity=entity)
    return (
        qs.filter(invoice_item=OuterRef("pk"))
        .values("invoice_item")
        .annotate(total=Sum(_movement_sign_case()))
        .values("total")[:1]
    )


def pending_items(entity=None, as_of=None):
    """InvoiceItems where the moved quantity differs from the issued
    (contracted) quantity on *entity*'s inventory side. Positive = inbound
    pending (purchase/birth), negative = outbound pending (sale/death/
    consumption).

    Returns a list of dicts with ``id``, ``quantity``, ``issued_qty``,
    ``moved_qty``, ``pending_qty``, ``product_template__name``,
    ``operation__id``, ``operation__date``, ``operation__operation_type``.

    One query: issued and moved quantities are annotated in SQL, so the cost
    does not grow with the number of items or movement lines.
    """
    from django.db.models import Case, DecimalField, Exists, F, OuterRef, Subquery, Value, When
    from django.db.models.functions import Coalesce

    from apps.app_adjustment.models import (
        InvoiceItemAdjustment,
        InvoiceItemAdjustmentKind,
    )
    from apps.app_inventory.models import InvoiceItem

    qty_field = DecimalField(max_digits=14, decimal_places=QUANTITY_PLACES)
    adjustment_filter = {
        "invoice_item": OuterRef("pk"),
        "is_active": True,
        "new_quantity__isnull": False,
    }
    if as_of is not None:
        adjustment_filter["date__lte"] = end_of_day(as_of)
        adjustment_filter.pop("reversed_by__isnull", None)
        adjustment_filter.pop("reversal_of__isnull", None)
        adjustment_filter["is_active"] = True
    latest_adjusted_quantity = Subquery(
        InvoiceItemAdjustment.objects.filter(**adjustment_filter)
        .order_by("-pk")
        .values("new_quantity")[:1],
        output_field=qty_field,
    )
    has_addition = Exists(
        InvoiceItemAdjustment.objects.filter(
            invoice_item=OuterRef("pk"),
            kind=InvoiceItemAdjustmentKind.ADDED,
        )
    )
    base_effective_quantity = Case(
        When(has_addition=True, then=Value(Decimal("0.00"))),
        default=F("quantity"),
        output_field=qty_field,
    )
    effective_quantity = Coalesce(
        latest_adjusted_quantity,
        base_effective_quantity,
        output_field=qty_field,
    )
    issued_qty = Case(
        When(
            operation__operation_type__in=_INBOUND_TYPES,
            then=F("annotated_effective_quantity"),
        ),
        default=-F("annotated_effective_quantity"),
        output_field=qty_field,
    )

    qs = (
        InvoiceItem.objects.filter(operation__operation_type__in=tuple(_ISSUE_SIGN))
        .select_related("operation", "product_template")
        .order_by("operation__date", "pk")
    )
    if entity is not None:
        qs = qs.filter(_inventory_side_q(entity))
    if as_of:
        qs = qs.filter(operation__date__lte=end_of_day(as_of))

    qs = (
        qs.annotate(has_addition=has_addition)
        .annotate(annotated_effective_quantity=effective_quantity)
        .annotate(
            issued_qty=issued_qty,
            moved_qty=Coalesce(
                Subquery(
                    _moved_qty_subquery(entity=entity, as_of=as_of),
                    output_field=qty_field,
                ),
                Value(Decimal("0.00")),
                output_field=qty_field,
            ),
        )
        .annotate(pending_qty=F("issued_qty") - F("moved_qty"))
        .exclude(pending_qty=Value(Decimal("0.00")))
    )

    return [
        {
            "id": item.pk,
            "quantity": item.quantity,
            "adjusted_quantity": item.annotated_effective_quantity,
            "issued_qty": item.issued_qty,
            "moved_qty": item.moved_qty,
            "pending_qty": item.pending_qty,
            "product_template__name": item.product_template.name,
            "operation__id": item.operation_id,
            "operation__date": item.operation.date,
            "operation__operation_type": item.operation.operation_type,
        }
        for item in qs
    ]


def obligated_outbound_qty(entity, as_of=None) -> Decimal:
    """Total quantity committed for outbound delivery but not yet physically
    delivered (the stock-detail warning)."""
    pending = pending_items(entity=entity, as_of=as_of)
    return sum(
        (abs(row["pending_qty"]) for row in pending if row["pending_qty"] < 0),
        Decimal("0.00"),
    )


# ---------------------------------------------------------------------------
# Direction classification (stock-history display/filters)
# ---------------------------------------------------------------------------

# Forward op types treated as inbound / outbound for the stock-history
# direction display and filters. SALE and STOCK_TRANSFER are bidirectional
# (their direction depends on product ownership), so they are handled
# explicitly below.
_HISTORY_INBOUND_TYPES = _INBOUND_TYPES


def _forward_is_in(line) -> bool:
    """Direction of a forward (non-reversal) line, ownership-aware."""
    op = line.operation
    op_type = op.operation_type
    if op_type in _INBOUND_TYPES:
        return True
    if op_type in (OperationType.DEATH, OperationType.CONSUMPTION):
        return False
    if op_type == OperationType.SALE:
        return line.product.entity_id == op.source_id
    if op_type == OperationType.STOCK_TRANSFER:
        return line.product.entity_id == op.destination_id
    return True


def line_direction(line):
    """
    Return ``"IN"`` or ``"OUT"`` for a movement line, reversal-aware.

    Forward direction is ownership-aware for SALE (buyer receipt vs seller
    dispatch) and STOCK_TRANSFER (destination receipt vs source dispatch).
    A reversal line has the opposite direction of the line it reverses.
    """
    if line.reversal_of_id is None:
        return "IN" if _forward_is_in(line) else "OUT"
    return "OUT" if _forward_is_in(line.reversal_of) else "IN"


def history_direction_q(direction):
    """
    Return the ``Q`` that filters an ``InventoryMovementLine`` queryset to the
    given *direction* ("in"/"out"), matching the ownership-aware direction used
    by :func:`line_direction` (including SALE and STOCK_TRANSFER reversals).
    """
    from django.db.models import F, Q

    if direction == "in":
        return (
            Q(
                operation__operation_type__in=_HISTORY_INBOUND_TYPES,
                reversal_of__isnull=True,
            )
            | Q(
                operation__operation_type=OperationType.SALE,
                reversal_of__isnull=True,
                product__entity=F("operation__source"),
            )
            | Q(
                operation__operation_type=OperationType.STOCK_TRANSFER,
                reversal_of__isnull=True,
                product__entity=F("operation__destination"),
            )
            | Q(
                reversal_of__operation__operation_type__in=(
                    OperationType.DEATH,
                    OperationType.CONSUMPTION,
                )
            )
            | Q(
                reversal_of__operation__operation_type=OperationType.SALE,
                reversal_of__product__entity=F("reversal_of__operation__destination"),
            )
            | Q(
                reversal_of__operation__operation_type=OperationType.STOCK_TRANSFER,
                reversal_of__product__entity=F("reversal_of__operation__source"),
            )
        )
    return (
        Q(
            operation__operation_type__in=(
                OperationType.DEATH,
                OperationType.CONSUMPTION,
            ),
            reversal_of__isnull=True,
        )
        | Q(
            operation__operation_type=OperationType.SALE,
            reversal_of__isnull=True,
            product__entity=F("operation__destination"),
        )
        | Q(
            operation__operation_type=OperationType.STOCK_TRANSFER,
            reversal_of__isnull=True,
            product__entity=F("operation__source"),
        )
        | Q(
            reversal_of__operation__operation_type__in=_INBOUND_TYPES,
        )
        | Q(
            reversal_of__operation__operation_type=OperationType.SALE,
            reversal_of__product__entity=F("reversal_of__operation__source"),
        )
        | Q(
            reversal_of__operation__operation_type=OperationType.STOCK_TRANSFER,
            reversal_of__product__entity=F("reversal_of__operation__destination"),
        )
    )
