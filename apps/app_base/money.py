"""Single source of truth for monetary and quantity precision.

Every amount and every quantity in the project is stored with
:data:`MONEY_PLACES` / :data:`QUANTITY_PLACES` decimal places. The same value is
often duplicated across tables (an operation amount equals its transaction
amount, an invoice line's unit price is copied onto the product, ...), so the
precision must never drift between them: a column with more or fewer decimals
than its twin silently rounds the copied value.

Rounding is half-up to the stored quantum (:data:`MONEY_QUANTUM`), which is
also the tolerance ``line_total()`` rounds to.

Invoice totals come from two independent sources — the paper document the
operator types in and the sum of the invoice lines — that cannot agree to the
last sub-unit because only the lines carry the full precision. The gap between
them is accepted up to :func:`invoice_tolerance` (five cents by default,
enough for roughly ten lines of half-up drift), never silently: the invoice
page shows it and the operation stores the declared figure.

Storage note: PostgreSQL keeps these columns as exact ``numeric(22,4)``. SQLite
has no decimal type; it stores them as floats (NUMERIC affinity) and Django's
reader rounds back to the column's scale, so single-column reads are exact for
values under ~10^11 but SQL-side aggregates arrive with float residue. Any
aggregate must therefore be passed through :func:`quantize_money` before it is
compared, displayed, or saved.
"""

from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.utils.translation import get_language

#: Decimal places used by every monetary column.
MONEY_PLACES = 4
#: Decimal places used by every decimal quantity column.
QUANTITY_PLACES = 4

#: Smallest representable monetary unit (``0.0001``).
MONEY_QUANTUM = Decimal(1).scaleb(-MONEY_PLACES)
#: Smallest representable quantity unit (``0.0001``).
QUANTITY_QUANTUM = Decimal(1).scaleb(-QUANTITY_PLACES)

#: Default accepted |declared total − line total| on an invoice.
DEFAULT_INVOICE_TOLERANCE = Decimal("0.05")


def quantize_money(value):
    """Round *value* half-up to the stored money quantum; ``None`` passes through."""
    if value is None:
        return None
    return Decimal(value).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def quantize_quantity(value):
    """Round *value* half-up to the stored quantity quantum; ``None`` passes through."""
    if value is None:
        return None
    return Decimal(value).quantize(QUANTITY_QUANTUM, rounding=ROUND_HALF_UP)


def invoice_tolerance():
    """Accepted difference between a declared invoice total and its line sum.

    Overridable per deployment through ``settings.INVOICE_ROUNDING_TOLERANCE``.
    """
    return getattr(
        settings, "INVOICE_ROUNDING_TOLERANCE", DEFAULT_INVOICE_TOLERANCE
    )


def display_currency_symbol():
    """Return the currency symbol for the active language.

    ``settings.CURRENCY_SYMBOLS`` maps language codes to symbols; the legacy
    single ``settings.CURRENCY_SYMBOL`` remains the fallback.
    """
    default = getattr(settings, "CURRENCY_SYMBOL", "E£") or "E£"
    symbols = getattr(settings, "CURRENCY_SYMBOLS", None) or {}
    return symbols.get(get_language(), default)
