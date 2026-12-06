"""Shared invoice arithmetic.

A line amount is ``quantity × unit_price`` and is rounded half-up to two
decimals *before* line amounts are summed. This matches how invoices are
printed and how the ``money`` template filter renders amounts, so a many-line
invoice cannot accumulate sub-cent fractions and drift away from its 2-decimal
declared total.
"""

from decimal import Decimal, ROUND_HALF_UP

#: Smallest monetary unit used throughout the operation/inventory ledger.
CENTS = Decimal("0.01")

#: Accepted difference between a declared total and the summed line amounts.
TOLERANCE = Decimal("0.01")


def line_total(quantity, unit_price) -> Decimal:
    """Return ``quantity × unit_price`` rounded half-up to 2 decimals."""
    return (Decimal(str(quantity)) * Decimal(str(unit_price))).quantize(
        CENTS, rounding=ROUND_HALF_UP
    )
