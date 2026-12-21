"""Uniform service entry point for operation adjustments.

All adjustment mutations flow through this module:

* line-level item/expense changes build single-active baseline snapshots
  (auto-reversing the previous active row), and
* a single immutable accounting ``Adjustment`` header per operation is
  refreshed by reverse-and-replace.

Transactions — not the header amount — are authoritative for money: the
header merely owns the operation's active adjustment transaction.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    ExpenseLineAdjustment,
    ExpenseLineAdjustmentKind,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentKind,
    InvoiceItemAdjustmentType,
    PriceAdjustment,
)
from apps.app_base.money import quantize_money
from apps.app_operation.models.operation_type import OperationType

SUPERSEDE_REASON = _("Superseded by a newer adjustment.")


def _existing_line(change):
    """Return the existing line referenced by a uniform change dict."""
    for key in ("line", "item", "invoice_item", "expense_line"):
        line = change.get(key)
        if line is not None:
            return line
    return None


def _resolve_date(value):
    """Normalize an entry datetime value (None → current UTC instant)."""
    if value is None:
        return timezone.now()
    if isinstance(value, (list, tuple)):
        raise ValidationError(_("Invalid date."))
    return value


def _signed_delta(value):
    return quantize_money(Decimal(str(value)))


def _lock_operation(operation):
    """Lock and re-read the operation row inside the current transaction."""
    model = operation.__class__
    return model.objects.select_for_update().get(pk=operation.pk)


def _active_item_row(item):
    return item.item_adjustments.filter(is_active=True).select_related(
        "invoice_item"
    ).first()


def _active_expense_row(line):
    return line.line_adjustments.filter(is_active=True).first()


def _active_price_row(operation):
    return operation.price_adjustments.filter(is_active=True).first()


def _reverse_row_only(row, *, officer, date, reason, mirror_reason=None):
    """Reverse a model row through the generic reverser and mark it inactive."""
    from apps.app_base.models import ReversableModel

    if mirror_reason is not None:
        row._mirror_reason = mirror_reason
    mirror = ReversableModel.reverse(
        row, officer=officer, date=date, reason=reason or ""
    )
    if row.is_active:
        row.is_active = False
        row.save(update_fields=["is_active"])
    return mirror


def _item_baseline(item):
    if item.has_addition_rows:
        return Decimal("0"), Decimal("0")
    return item.quantity, item.unit_price


def _item_current(item, active):
    if active is not None:
        return active.new_quantity, active.new_unit_price
    return _item_baseline(item)


def _item_sync_cost(item):
    """Push a purchase item's current effective price onto linked products."""
    if item.operation.operation_type != OperationType.PURCHASE:
        return
    effective_price = item.adjusted_unit_price
    if effective_price <= 0:
        return
    for product in item.products.all():
        if product.unit_price != effective_price:
            product.unit_price = effective_price
            product.save()


def _header_type(operation, net):
    return AdjustmentType.header_type_for(operation.operation_type, net > 0)


def _reverse_active_header(operation, *, officer, date, reason):
    old_header = operation.adjustments.filter(is_active=True).first()
    if old_header is not None:
        old_header.reverse(
            officer=officer,
            date=date,
            reason=reason or _("Superseded by a newer adjustment."),
            _internal=True,
        )
    return old_header


def _refresh_header(operation, *, officer, date, reason=""):
    """Reverse-and-replace the operation's single active Adjustment header.

    The net is the sum of active baseline-relative audit deltas. Transactions
    issued by the header stay authoritative for all money calculations.
    """
    net = Decimal("0")
    for row in operation.item_adjustments.filter(is_active=True).select_related(
        "invoice_item"
    ):
        net += row.value_delta
    for row in operation.expense_line_adjustments.filter(is_active=True):
        net += row.delta
    for row in operation.price_adjustments.filter(is_active=True):
        net += row.delta
    net = quantize_money(net)

    _reverse_active_header(operation, officer=officer, date=date, reason=reason)
    if net == 0:
        return None

    header_type = _header_type(operation, net)
    header = Adjustment(
        operation=operation,
        type=header_type,
        amount=quantize_money(abs(net)),
        reason=reason or "",
        date=date,
        officer=officer,
        is_active=True,
    )
    header.full_clean()
    header.save()
    return header


def _item_delta(row):
    return row.value_delta


# ---------------------------------------------------------------------------
# Item changes
# ---------------------------------------------------------------------------


def apply_item_changes(
    operation,
    changed_items_data,
    new_items_data=None,
    *,
    officer,
    reason="",
    date=None,
):
    """Apply item edits/additions atomically with single-active snapshots."""
    changes = list(changed_items_data or [])
    additions = list(new_items_data or [])
    if not changes and not additions:
        raise ValidationError(_("At least one item change is required."))
    if officer is None:
        raise ValidationError(_("An officer is required."))
    date = _resolve_date(date)

    InvoiceItemAdjustment._validate_operation(operation)
    if operation.operation_type == OperationType.PURCHASE:
        inc_type = InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE
        dec_type = InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE
    else:
        inc_type = InvoiceItemAdjustmentType.SALE_ITEM_INCREASE
        dec_type = InvoiceItemAdjustmentType.SALE_ITEM_DECREASE

    with db_transaction.atomic():
        operation = _lock_operation(operation)
        InvoiceItemAdjustment._validate_operation(operation)
        batch_number = InvoiceItemAdjustment.next_batch_number(operation)
        rows = []
        affected_items = {}

        from apps.app_inventory.models import InvoiceItem

        for changed in changes:
            item = changed.get("item") or changed.get("invoice_item")
            if item is None:
                raise ValidationError(_("An invoice item is required."))
            if item.operation_id != operation.pk:
                raise ValidationError(
                    _("The invoice item does not belong to the adjustment's operation.")
                )
            item = InvoiceItem.objects.select_for_update().get(pk=item.pk)
            active = _active_item_row(item)
            current_q, current_p = _item_current(item, active)
            if item.has_addition_rows and active is None:
                raise ValidationError(_("Cannot adjust a void added item."))

            supplied_q = changed.get("new_quantity")
            supplied_p = changed.get("new_unit_price")
            if supplied_q is None and supplied_p is None:
                raise ValidationError(
                    _("At least one of new_quantity or new_unit_price must be set.")
                )
            target_q = current_q if supplied_q is None else Decimal(str(supplied_q))
            target_p = current_p if supplied_p is None else Decimal(str(supplied_p))

            baseline_q, baseline_p = _item_baseline(item)
            is_baseline_reset = (
                (item.has_addition_rows and target_q == 0)
                or (
                    not item.has_addition_rows
                    and target_q == baseline_q
                    and target_p == baseline_p
                )
            )
            if target_q == current_q and target_p == current_p:
                raise ValidationError(_("Net adjustment is zero — nothing to record."))

            if is_baseline_reset:
                if active is not None:
                    _reverse_row_only(
                        active,
                        officer=officer,
                        date=date,
                        reason=SUPERSEDE_REASON,
                        mirror_reason=SUPERSEDE_REASON,
                    )
                    affected_items[item.pk] = item
                continue

            if active is not None:
                _reverse_row_only(
                    active,
                    officer=officer,
                    date=date,
                    reason=SUPERSEDE_REASON,
                    mirror_reason=SUPERSEDE_REASON,
                )

            delta = quantize_money(
                target_q * target_p - baseline_q * baseline_p
            )
            if delta == 0:
                raise ValidationError(_("Net adjustment is zero — nothing to record."))
            row = InvoiceItemAdjustment(
                operation=operation,
                invoice_item=item,
                kind=(
                    InvoiceItemAdjustmentKind.ADDED
                    if item.has_addition_rows
                    else InvoiceItemAdjustmentKind.EDITED
                ),
                type=inc_type if delta > 0 else dec_type,
                new_quantity=target_q,
                new_unit_price=target_p,
                reason=reason,
                date=date,
                officer=officer,
                batch_number=batch_number,
                is_active=True,
            )
            row.save()
            rows.append(row)
            affected_items[item.pk] = item

        for added in additions:
            template = added.get("product_template")
            new_qty = added.get("new_quantity")
            new_price = added.get("new_unit_price")
            if template is None:
                raise ValidationError(_("A product template is required."))
            if (
                new_qty is None
                or new_price is None
                or Decimal(str(new_qty)) <= 0
                or Decimal(str(new_price)) <= 0
            ):
                raise ValidationError(
                    _("An added item requires positive quantity and unit price.")
                )
            new_qty = Decimal(str(new_qty))
            new_price = Decimal(str(new_price))
            item = InvoiceItem(
                operation=operation,
                product_template=template,
                description=(added.get("description") or "").strip(),
                quantity=new_qty,
                unit_price=new_price,
                origin=__import__(
                    "apps.app_base.batch", fromlist=["Origin"]
                ).Origin.MANUAL,
            )
            item.save()
            row = InvoiceItemAdjustment(
                operation=operation,
                invoice_item=item,
                kind=InvoiceItemAdjustmentKind.ADDED,
                type=inc_type,
                new_quantity=new_qty,
                new_unit_price=new_price,
                reason=reason,
                date=date,
                officer=officer,
                batch_number=batch_number,
                is_active=True,
            )
            row.save()
            rows.append(row)
            affected_items[item.pk] = item

        _refresh_header(operation, officer=officer, date=date, reason=reason)
        for item in affected_items.values():
            item = InvoiceItem.objects.get(pk=item.pk)
            _item_sync_cost(item)
        return rows


# ---------------------------------------------------------------------------
# Expense changes
# ---------------------------------------------------------------------------


def _clean_positive_amount(amount):
    try:
        value = quantize_money(Decimal(str(amount)))
    except Exception:
        raise ValidationError(
            _("Amount should be positive, got %(amount)s") % {"amount": amount}
        )
    if value is None or value <= 0:
        raise ValidationError(
            _("Amount should be positive, got %(amount)s") % {"amount": amount}
        )
    return value


def _expense_baseline(line):
    from apps.app_adjustment.models import ExpenseLineAdjustmentKind as K

    if line.line_adjustments.filter(kind=K.ADDED).exists():
        return Decimal("0")
    return line.amount


def apply_expense_changes(operation, changes, *, officer, reason="", date=None):
    """Apply expense add/edit/remove changes with single-active snapshots."""
    from apps.app_entity.models.category import FinancialCategory
    from apps.app_operation.models.expense_line import ExpenseLine

    changes = list(changes or [])
    if not changes:
        raise ValidationError(_("At least one expense line change is required."))
    if officer is None:
        raise ValidationError(_("An officer is required."))
    date = _resolve_date(date)
    ExpenseLineAdjustment._validate_operation(operation)

    with db_transaction.atomic():
        operation = _lock_operation(operation)
        ExpenseLineAdjustment._validate_operation(operation)
        batch_number = ExpenseLineAdjustment.next_batch_number(operation)
        rows = []

        for change in changes:
            action = change.get("action")
            if action == "add":
                description = (change.get("description") or "").strip()
                category = change.get("category")
                if not description:
                    raise ValidationError(_("Expense line description is required."))
                if category is None:
                    raise ValidationError(_("Expense line category is required."))
                linked = FinancialCategory.objects.filter(
                    pk=category.pk,
                    entities_relations__entity=operation.source,
                    entities_relations__is_active=True,
                ).exists()
                if not linked:
                    raise ValidationError(
                        _("Select a category linked to the expense project.")
                    )
                amount = _clean_positive_amount(change.get("amount"))
                line = ExpenseLine(
                    operation=operation,
                    description=description,
                    category=category,
                    amount=amount,
                    batch_number=ExpenseLine.next_batch_number(operation),
                    origin=__import__(
                        "apps.app_base.batch", fromlist=["Origin"]
                    ).Origin.MANUAL,
                )
                line.save()
                row = ExpenseLineAdjustment(
                    operation=operation,
                    expense_line=line,
                    kind=ExpenseLineAdjustmentKind.ADDED,
                    previous_amount=Decimal("0"),
                    new_amount=amount,
                    delta=amount,
                    reason=reason,
                    date=date,
                    officer=officer,
                    batch_number=batch_number,
                    is_active=True,
                )
                row.save()
                rows.append(row)
                continue

            line = change.get("expense_line") or change.get("line")
            if line is None:
                raise ValidationError(_("The expense line does not belong to this operation."))
            line = ExpenseLine.objects.select_for_update().get(pk=line.pk)
            if line.operation_id != operation.pk:
                raise ValidationError(
                    _("The expense line does not belong to this operation.")
                )
            active = _active_expense_row(line)
            baseline = _expense_baseline(line)
            current = line.effective_amount

            if action == "edit":
                if current <= 0:
                    raise ValidationError(
                        _("Cannot change the amount of a removed expense line.")
                    )
                new_amount = _clean_positive_amount(change.get("amount"))
                if new_amount == current:
                    raise ValidationError(
                        _("The new amount must differ from the current amount.")
                    )
                if new_amount == baseline:
                    if active is not None:
                        _reverse_row_only(
                            active,
                            officer=officer,
                            date=date,
                            reason=SUPERSEDE_REASON,
                            mirror_reason=SUPERSEDE_REASON,
                        )
                    continue
                if active is not None:
                    _reverse_row_only(
                        active,
                        officer=officer,
                        date=date,
                        reason=SUPERSEDE_REASON,
                        mirror_reason=SUPERSEDE_REASON,
                    )
                is_added_line = baseline == 0
                if is_added_line:
                    kind = ExpenseLineAdjustmentKind.ADDED
                    previous = Decimal("0")
                    delta = new_amount
                else:
                    kind = ExpenseLineAdjustmentKind.EDITED
                    previous = baseline
                    delta = quantize_money(new_amount - baseline)
                row = ExpenseLineAdjustment(
                    operation=operation,
                    expense_line=line,
                    kind=kind,
                    previous_amount=previous,
                    new_amount=new_amount,
                    delta=delta,
                    reason=reason,
                    date=date,
                    officer=officer,
                    batch_number=batch_number,
                    is_active=True,
                )
                row.save()
                rows.append(row)
            elif action == "remove":
                if current <= 0:
                    raise ValidationError(_("The expense line is already removed."))
                if baseline == 0:
                    if active is not None:
                        _reverse_row_only(
                            active,
                            officer=officer,
                            date=date,
                            reason=SUPERSEDE_REASON,
                            mirror_reason=SUPERSEDE_REASON,
                        )
                    continue
                if active is not None:
                    _reverse_row_only(
                        active,
                        officer=officer,
                        date=date,
                        reason=SUPERSEDE_REASON,
                        mirror_reason=SUPERSEDE_REASON,
                    )
                row = ExpenseLineAdjustment(
                    operation=operation,
                    expense_line=line,
                    kind=ExpenseLineAdjustmentKind.REMOVED,
                    previous_amount=baseline,
                    new_amount=Decimal("0"),
                    delta=quantize_money(-baseline),
                    reason=reason,
                    date=date,
                    officer=officer,
                    batch_number=batch_number,
                    is_active=True,
                )
                row.save()
                rows.append(row)
            else:
                raise ValidationError(
                    _("Unknown expense line change action: %(action)s.")
                    % {"action": action}
                )

        _refresh_header(operation, officer=officer, date=date, reason=reason)
        return rows


# ---------------------------------------------------------------------------
# Price adjustment
# ---------------------------------------------------------------------------


def record_price_adjustment(
    operation,
    *,
    kind,
    officer,
    amount=None,
    signed_amount=None,
    reason="",
    date=None,
):
    """Record a signed price adjustment, superseding the active one."""
    if officer is None:
        raise ValidationError(_("An officer is required."))
    date = _resolve_date(date)
    if operation.operation_type not in (
        OperationType.PURCHASE,
        OperationType.SALE,
        OperationType.EXPENSE,
    ):
        raise ValidationError(_("This operation cannot be adjusted."))

    with db_transaction.atomic():
        operation = _lock_operation(operation)
        if operation.is_reversed or operation.is_reversal:
            raise ValidationError(
                _("Cannot adjust a reversed or reversal operation.")
            )
        if (
            operation.operation_type == OperationType.PURCHASE
            and operation.destination.is_world
        ):
            raise ValidationError(_("A purchase from the World cannot be adjusted."))
        if signed_amount is not None:
            delta = _signed_delta(signed_amount)
        else:
            if amount is None:
                raise ValidationError(_("An amount is required."))
            magnitude = _clean_positive_amount(amount)
            delta = (
                -magnitude
                if AdjustmentType.is_reduction(kind)
                else magnitude
            )
        if delta == 0:
            raise ValidationError(_("Net adjustment is zero — nothing to record."))

        active = _active_price_row(operation)
        current = active.new_amount if active is not None else Decimal("0")
        target = quantize_money(current + delta)
        if target == current:
            raise ValidationError(_("Net adjustment is zero — nothing to record."))

        if active is not None:
            _reverse_row_only(
                active,
                officer=officer,
                date=date,
                reason=SUPERSEDE_REASON,
                mirror_reason=SUPERSEDE_REASON,
            )
        row = None
        if target != 0:
            row = PriceAdjustment(
                operation=operation,
                kind=kind,
                previous_amount=Decimal("0"),
                new_amount=target,
                delta=target,
                reason=reason,
                date=date,
                officer=officer,
                batch_number=PriceAdjustment.next_batch_number(operation),
                is_active=True,
            )
            row.save()
        _refresh_header(operation, officer=officer, date=date, reason=reason)
        return row


# ---------------------------------------------------------------------------
# Reversal
# ---------------------------------------------------------------------------


def reverse_audit_row(row, *, officer, date=None, reason=""):
    """Reverse one active audit row and refresh the operation header."""
    if officer is None:
        raise ValidationError(_("An officer is required."))
    date = _resolve_date(date)
    with db_transaction.atomic():
        operation = _lock_operation(row.operation)
        # Reload row state under lock.
        row = row.__class__.objects.select_related("operation").get(pk=row.pk)
        if not row.is_reversal and not row.is_reversed:
            guard = getattr(row, "_validate_reversal_guards", None)
            if guard is not None:
                guard()
        mirror = _reverse_row_only(
            row,
            officer=officer,
            date=date,
            reason=reason or "",
            mirror_reason=reason or row.reason,
        )
        after = getattr(row, "_after_reverse", None)
        if after is not None:
            after()
        _refresh_header(operation, officer=officer, date=date, reason=reason or "")
        if isinstance(row, InvoiceItemAdjustment):
            item = row.invoice_item.__class__.objects.get(pk=row.invoice_item_id)
            _item_sync_cost(item)
        return mirror


# ---------------------------------------------------------------------------
# Uniform line-change entry point
# ---------------------------------------------------------------------------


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
    """Apply one or more uniform line-level changes atomically."""
    changes = list(changes or [])
    if operation.operation_type == OperationType.EXPENSE:
        return apply_expense_changes(
            operation,
            _normalize_expense_changes(changes),
            officer=officer,
            reason=reason,
            date=date,
        )
    if operation.operation_type in (OperationType.PURCHASE, OperationType.SALE):
        changed_items_data, new_items_data = _normalize_invoice_changes(changes)
        return apply_item_changes(
            operation,
            changed_items_data,
            new_items_data,
            officer=officer,
            reason=reason,
            date=date,
        )
    raise ValidationError(
        _("Line adjustments are only allowed on Purchase, Sale, or Expense operations.")
    )
