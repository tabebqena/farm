"""Uniform service entry point for line-level adjustments.

Purchase/Sale invoice items and Expense lines keep separate concrete tables
and validation, but callers use one uniform change shape through
:func:`apply_line_changes`, which dispatches to the matching line-adjustment
document.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_adjustment.models import (
    ExpenseLineAdjustment,
    InvoiceItemAdjustment,
)
from apps.app_operation.models.operation_type import OperationType


def _existing_line(change):
    """Return the existing line referenced by a uniform change dict."""
    for key in ("line", "item", "invoice_item", "expense_line"):
        line = change.get(key)
        if line is not None:
            return line
    return None


def _normalize_expense_changes(changes):
    normalized = []
    for change in changes:
        action = change.get("action")
        if action == "add":
            amount = change.get("amount")
            if amount is None:
                quantity = change.get("new_quantity")
                price = change.get("new_unit_price")
                if quantity is not None and price is not None:
                    amount = Decimal(str(quantity)) * Decimal(str(price))
            normalized.append(
                {
                    "action": "add",
                    "description": change.get("description"),
                    "category": change.get("category"),
                    "amount": amount,
                }
            )
        elif action == "edit":
            amount = change.get("amount")
            if amount is None:
                amount = change.get("new_unit_price")
            normalized.append(
                {
                    "action": "edit",
                    "expense_line": _existing_line(change),
                    "amount": amount,
                }
            )
        elif action == "remove":
            normalized.append(
                {
                    "action": "remove",
                    "expense_line": _existing_line(change),
                }
            )
        else:
            normalized.append(change)
    return normalized


def _normalize_invoice_changes(changes):
    changed_items_data = []
    new_items_data = []
    for change in changes:
        action = change.get("action")
        if action == "edit":
            changed_items_data.append(
                {
                    "item": _existing_line(change),
                    "new_quantity": change.get("new_quantity"),
                    "new_unit_price": change.get("new_unit_price"),
                }
            )
        elif action == "remove":
            changed_items_data.append(
                {
                    "item": _existing_line(change),
                    "new_quantity": Decimal("0"),
                    "new_unit_price": None,
                }
            )
        elif action == "add":
            new_items_data.append(
                {
                    "product_template": change.get("product_template"),
                    "description": change.get("description"),
                    "new_quantity": change.get("new_quantity"),
                    "new_unit_price": change.get("new_unit_price"),
                }
            )
        else:
            raise ValidationError(
                _("Unknown line change action: %(action)s.")
                % {"action": action}
            )
    return changed_items_data, new_items_data


def apply_line_changes(operation, changes, *, officer, reason="", date=None):
    """Apply one or more uniform line-level changes atomically.

    Every entry in *changes* is a dict with an ``action`` and the fields for
    that action:

    - ``{"action": "add", ...}`` — add a product line (``product_template``,
      optional ``description``, ``new_quantity``, ``new_unit_price``) or an
      expense line (``description``, ``category``, ``amount`` or
      ``new_quantity``/``new_unit_price``).
    - ``{"action": "edit", "line": line, ...}`` — edit an existing product line
      (``new_quantity`` and/or ``new_unit_price``) or expense line
      (``amount`` or ``new_unit_price``).
    - ``{"action": "remove", "line": line}`` — financially remove/zero the
      line (no row is deleted).

    Returns the created line-adjustment rows.
    """
    changes = list(changes or [])
    if operation.operation_type == OperationType.EXPENSE:
        return ExpenseLineAdjustment.apply_changes(
            operation,
            _normalize_expense_changes(changes),
            officer=officer,
            reason=reason,
            date=date,
        )
    if operation.operation_type in (OperationType.PURCHASE, OperationType.SALE):
        changed_items_data, new_items_data = _normalize_invoice_changes(changes)
        return InvoiceItemAdjustment.apply_changes(
            operation,
            changed_items_data,
            new_items_data=new_items_data,
            reason=reason,
            date=date,
            officer=officer,
        )
    raise ValidationError(
        _("Line adjustments are only allowed on Purchase, Sale, or Expense operations.")
    )
