"""Shared invoice arithmetic.

A line amount is ``quantity × unit_price`` and is rounded half-up to the stored
money quantum (:data:`MONEY_QUANTUM`, four decimals) *before* line amounts are
summed. This matches how invoices are printed and how the ``money`` template
filter renders amounts, so a many-line invoice cannot accumulate sub-unit
fractions and drift away from its declared total.

The invoice tolerance lives in :func:`apps.app_base.money.invoice_tolerance` so
the wizard gate and the model-level integrity check can never disagree.
"""

from decimal import Decimal, ROUND_HALF_UP

from apps.app_base.money import MONEY_QUANTUM

#: Backwards-compatible alias for the money quantum (``0.0001``).
CENTS = MONEY_QUANTUM


def line_total(quantity, unit_price) -> Decimal:
    """Return ``quantity × unit_price`` rounded half-up to the money quantum."""
    return (Decimal(str(quantity)) * Decimal(str(unit_price))).quantize(
        MONEY_QUANTUM, rounding=ROUND_HALF_UP
    )
