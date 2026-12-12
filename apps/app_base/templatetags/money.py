"""Reusable money-display template filters.

Single source of truth for rendering monetary amounts. Digits and separators
are locale-independent (Western digits, ``,`` grouping, ``.`` decimal) so the
output matches the ``amount-input`` fields (IMask, en-US) in both the English
and Arabic (RTL) layouts; only the currency symbol follows the active language
(``E£`` in English, ``ج.م`` in Arabic).

Amounts are stored with :data:`apps.app_base.money.MONEY_PLACES` decimals. They
render with a minimum of two and a maximum of four: whole cents stay readable
(``1,234.50``) while a sub-cent figure keeps every digit it was entered with
(``16.385``), so the displayed lines still add up to the displayed total.

Usage::

    {% load money %}
    {{ operation.amount|money }}            {# E£ 1,234.50 #}
    {{ operation.amount|money_plain }}      {# 1,234.50 #}
    {{ delta|money_signed }}                {# +E£ 5.00 / -E£ 5.00 #}
    {{ value|money:'€' }}                   {# explicit symbol override #}

``None``/blank/invalid values render as ``E£ 0.00`` and negatives as
``-E£ 1.00``.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django import template

from apps.app_base.money import MONEY_QUANTUM, display_currency_symbol

register = template.Library()


def _symbol(symbol=None):
    """Resolve the currency symbol: explicit non-empty arg > active language."""
    if symbol:
        return symbol
    return display_currency_symbol()


def _to_decimal(value):
    """Coerce ``value`` to a finite :class:`~decimal.Decimal` (0 on bad input)."""
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        result = value
    else:
        try:
            result = Decimal(str(value).strip())
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0")
    if not result.is_finite():
        return Decimal("0")
    return result


def _quantized(value):
    """*value* rounded half-up to the stored money quantum."""
    return _to_decimal(value).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _magnitude(number):
    """Format ``abs(number)`` with grouping, 2 decimals padded up to 4."""
    integer, _, fraction = format(abs(number), ",.4f").partition(".")
    return f"{integer}.{fraction.rstrip('0').ljust(2, '0')}"


def _sign_and_magnitude(value):
    """Return ``(negative, "1,234.56")`` for *value*."""
    number = _quantized(value)
    return number < 0, _magnitude(number)


@register.filter
def money(value, symbol=None):
    """Render ``value`` as ``$ 1,234.56`` (symbol + thousands grouping)."""
    negative, magnitude = _sign_and_magnitude(value)
    sign = "-" if negative else ""
    return f"{sign}{_symbol(symbol)} {magnitude}"


@register.filter
def money_plain(value, symbol=None):
    """Like :func:`money` but without the currency symbol."""
    negative, magnitude = _sign_and_magnitude(value)
    sign = "-" if negative else ""
    return f"{sign}{magnitude}"


@register.filter
def money_signed(value, symbol=None):
    """Render with an explicit leading sign: ``+$ 5.00`` / ``-$ 5.00``."""
    number = _quantized(value)
    sign = "-" if number < 0 else "+"
    return f"{sign}{_symbol(symbol)} {_magnitude(number)}"
