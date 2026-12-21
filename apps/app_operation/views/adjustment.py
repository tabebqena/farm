"""Adjustment views.

Provides views to record accounting adjustments and invoice-item adjustments on
operations, and to reverse an existing adjustment (accounting or item-level).
"""

from decimal import Decimal
import re

from django import forms
from django.contrib import messages
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views import View

from apps.app_adjustment.forms import AccountingAdjustmentForm
from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    InvoiceItemAdjustment,
    PriceAdjustment,
)
from apps.app_adjustment.services import (
    apply_line_changes,
    record_price_adjustment,
)
from apps.app_inventory.stock import active_lines_for_item
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.money import quantize_quantity
from apps.app_base.reversal import request_reversal, reversal_guard_error
from apps.app_operation.models import Operation


def _build_adjustment_type_data():
    """Build a JSON-safe mapping of adjustment type values to their metadata."""
    return {
        t.value: {
            "label": str(t.label),
            "is_reduction": AdjustmentType.is_reduction(t.value),
        }
        for t in AdjustmentType
        if not AdjustmentType.is_item_correction(t.value)
    }


def parse_item_changes(post, items):
    """
    Parse the per-item ``item_<pk>_new_quantity`` / ``item_<pk>_new_unit_price``
    POST fields into a list of changed-item dicts.

    Each returned dict has ``item``, ``new_quantity`` and ``new_unit_price``
    (either may be ``None`` when only the other field changed). Raises
    ``ValueError`` with a translated message on the first invalid value.
    """
    changed_items_data = []
    for item in items:
        new_qty_str = post.get(f"item_{item.pk}_new_quantity", "").strip()
        new_price_str = post.get(f"item_{item.pk}_new_unit_price", "").strip()

        new_qty = None
        new_price = None

        if new_qty_str:
            try:
                new_qty = Decimal(new_qty_str)
            except Exception:
                raise ValueError(
                    _("Invalid quantity for {}.").format(item.product_template.name)
                )

        if new_price_str:
            try:
                new_price = Decimal(new_price_str)
            except Exception:
                raise ValueError(
                    _("Invalid price for {}.").format(item.product_template.name)
                )

        if new_qty is not None or new_price is not None:
            changed_items_data.append(
                {
                    "item": item,
                    "new_quantity": new_qty,
                    "new_unit_price": new_price,
                }
            )
    return changed_items_data


def parse_new_items(post, product_templates):
    """Parse ``new_<idx>_*`` POST fields into new-item addition dicts."""
    by_id = {str(template.pk): template for template in product_templates}
    indices = set()
    for key in post.keys():
        match = re.match(
            r"^new_(\d+)_(product_template|description|new_quantity|new_unit_price)$",
            key,
        )
        if match:
            indices.add(int(match.group(1)))

    new_items_data = []
    for idx in sorted(indices):
        template_id = post.get(f"new_{idx}_product_template", "").strip()
        description = post.get(f"new_{idx}_description", "").strip()
        qty_str = post.get(f"new_{idx}_new_quantity", "").strip()
        price_str = post.get(f"new_{idx}_new_unit_price", "").strip()
        if not any((template_id, description, qty_str, price_str)):
            continue
        template = by_id.get(template_id)
        if template is None:
            raise ValueError(_("Please select a valid product template for the new item."))
        if not qty_str or not price_str:
            raise ValueError(
                _("A new item requires both quantity and unit price.")
            )
        try:
            new_qty = Decimal(qty_str)
        except Exception:
            raise ValueError(
                _("Invalid quantity for {}.").format(template.name)
            )
        try:
            new_price = Decimal(price_str)
        except Exception:
            raise ValueError(
                _("Invalid price for {}.").format(template.name)
            )
        new_items_data.append(
            {
                "product_template": template,
                "description": description,
                "new_quantity": new_qty,
                "new_unit_price": new_price,
            }
        )
    return new_items_data


class RecordAccountingAdjustmentView(View):
    """Record a simple accounting adjustment on a PURCHASE, SALE, or EXPENSE operation."""

    def _setup(self, pk):
        """Load + guard the operation. Returns ``(operation, response)``."""
        operation = get_object_or_404(Operation, pk=pk)
        # Cast so proxy attributes are resolved from the concrete operation type.
        operation = Operation.objects.cast(operation)

        # Guards: operation type and reversal status
        if not operation.is_adjustable:
            messages.warning(
                self.request, _("This operation type does not support adjustments.")
            )
            return None, redirect("operation_detail_view", pk=pk)

        # A purchase from the World is a fully-settled one-off — not adjustable.
        if getattr(operation, "counterparty_is_world", False):
            messages.warning(
                self.request,
                _("A purchase from the World cannot be adjusted."),
            )
            return None, redirect("operation_detail_view", pk=pk)

        if operation.is_reversed or operation.is_reversal:
            messages.warning(
                self.request,
                _("Cannot adjust a reversed or reversal operation."),
            )
            return None, redirect("operation_detail_view", pk=pk)

        return operation, None

    def _adjustment_context(self, form, operation):
        """Shared record-adjustment context (type metadata + prior net)."""
        return {
            "form": form,
            "operation": operation,
            "adjustment_type_data": _build_adjustment_type_data(),
            "prior_adjustments_net": str(operation.effective_amount - operation.amount),
        }

    def _render_adjustment(self, request, form, operation):
        """Render the accounting-adjustment form with the shared context."""
        return render(
            request,
            "app_adjustment/record_adjustment.html",
            self._adjustment_context(form, operation),
        )

    def _create_adjustment(self, operation, form, request):
        """``Adjustment`` build + ``full_clean`` + ``save`` (entry-date
        floor/lock is enforced by ``Adjustment.clean``).

        Raises on any validation failure — the caller presents the error.
        """
        record_price_adjustment(
            operation,
            kind=form.cleaned_data["type"],
            amount=form.cleaned_data["amount"],
            reason=form.cleaned_data.get("reason", ""),
            date=form.cleaned_data["date"],
            officer=request.user,
        )

    def get(self, request, *args, **kwargs):
        """Render the accounting-adjustment form for an operation."""
        pk = kwargs["pk"]
        operation, response = self._setup(pk)
        if response is not None:
            return response
        assert operation is not None

        form = AccountingAdjustmentForm(
            initial={"date": timezone.now().date()},
            operation_type=operation.operation_type,
        )
        return self._render_adjustment(request, form, operation)

    def post(self, request, *args, **kwargs):
        """Create the accounting adjustment from a valid form submission."""
        pk = kwargs["pk"]
        operation, response = self._setup(pk)
        if response is not None:
            return response
        assert operation is not None

        form = AccountingAdjustmentForm(
            request.POST, operation_type=operation.operation_type
        )

        if not form.is_valid():
            messages.error(request, _("Please correct the errors below."))
            return self._render_adjustment(request, form, operation)

        try:
            self._create_adjustment(operation, form, request)
        except Exception as e:
            messages.error(request, _("Error: {}").format(str(e)))
            form = AccountingAdjustmentForm(
                request.POST, operation_type=operation.operation_type
            )
            return self._render_adjustment(request, form, operation)

        amount = form.cleaned_data["amount"]
        messages.success(
            request,
            _("Adjustment of ${} recorded successfully.").format(amount),
        )
        return redirect("operation_detail_view", pk=pk)


class RecordItemAdjustmentView(View):
    """Record an invoice item adjustment (by modifying item qty/price) on PURCHASE or SALE."""

    def _setup(self, pk):
        """Load + guard the operation. Returns ``(operation, items, templates, response)``."""
        from apps.app_inventory.models import ProductTemplate

        operation = get_object_or_404(Operation, pk=pk)
        operation = operation.cast()

        # Guards: operation type, is_items_adjustable, and reversal status
        if not operation.is_items_adjustable:
            messages.warning(
                self.request,
                _(
                    "Invoice item adjustments are only allowed on Purchase or Sale operations with invoice items."
                ),
            )
            return None, None, None, redirect("operation_detail_view", pk=pk)

        if operation.is_reversed or operation.is_reversal:
            messages.warning(
                self.request,
                _("Cannot adjust a reversed or reversal operation."),
            )
            return None, None, None, redirect("operation_detail_view", pk=pk)

        # A purchase from the World is a fully-settled one-off — no item edits.
        if getattr(operation, "counterparty_is_world", False):
            messages.warning(
                self.request,
                _("A purchase from the World cannot be adjusted."),
            )
            return None, None, None, redirect("operation_detail_view", pk=pk)

        items = list(operation.items.all())
        for item in items:
            # Spec VA3: expose the already-moved quantity so the form can floor
            # the New Qty input and show it to the officer.
            item.moved_qty = quantize_quantity(
                active_lines_for_item(item).aggregate(total=Sum("quantity"))["total"]
            ) or Decimal("0")

        product_templates = [
            template
            for template in ProductTemplate.objects.all().order_by("name")
            if template.accepts_operation(operation.operation_type)
        ]

        return operation, items, product_templates, None

    def _item_adjustment_context(self, operation, items, product_templates):
        """Build the shared item-adjustment template context."""
        return {
            "operation": operation,
            "items": items,
            "product_templates": product_templates,
            "today": timezone.now().date(),
        }

    def _render_item_adjustment(
        self, request, operation, items, product_templates
    ):
        """Render the item-adjustment form with the shared context."""
        return render(
            request,
            "app_adjustment/record_item_adjustment.html",
            self._item_adjustment_context(operation, items, product_templates),
        )

    def _validate_item_adjustment_post(
        self, request, operation, items, product_templates
    ):
        """Parse + validate the item-adjustment POST.

        Returns ``(date, reason, changed_items_data, new_items_data)`` on
        success, or a rendered error response when validation fails.
        """
        date = request.POST.get("date")
        reason = request.POST.get("reason", "")

        # Validate date
        try:
            from django.forms.fields import DateField as DjangoDateField

            date_field = DjangoDateField()
            date = date_field.clean(date)
        except forms.ValidationError as e:
            messages.error(request, _("Invalid date: {}").format(str(e)))
            return self._render_item_adjustment(
                request, operation, items, product_templates
            )

        # Parse the per-item changes and new-item rows from the POST fields
        try:
            changed_items_data = parse_item_changes(request.POST, items)
            new_items_data = parse_new_items(request.POST, product_templates)
        except ValueError as e:
            messages.error(request, str(e))
            return self._render_item_adjustment(
                request, operation, items, product_templates
            )

        # Validate at least one item changed or was added
        if not changed_items_data and not new_items_data:
            messages.error(request, _("No items were modified."))
            return self._render_item_adjustment(
                request, operation, items, product_templates
            )

        return date, reason, changed_items_data, new_items_data

    def get(self, request, *args, **kwargs):
        """Render the item-adjustment form."""
        pk = kwargs["pk"]
        operation, items, product_templates, response = self._setup(pk)
        if response is not None:
            return response
        assert operation is not None
        assert items is not None
        return self._render_item_adjustment(
            request, operation, items, product_templates
        )

    def post(self, request, *args, **kwargs):
        """Create invoice item adjustments/additions from the submitted form."""
        pk = kwargs["pk"]
        operation, items, product_templates, response = self._setup(pk)
        if response is not None:
            return response
        assert operation is not None
        assert items is not None

        # POST: parse per-item changes and new items, then apply atomically
        validation = self._validate_item_adjustment_post(
            request, operation, items, product_templates
        )
        if not isinstance(validation, tuple):
            return validation
        date, reason, changed_items_data, new_items_data = validation

        try:
            # One row (and one accounting Adjustment) per changed/added item
            # lives on the model; the view only parses the request and feeds
            # the uniform line-change service.
            changes = [
                {
                    "action": "edit",
                    "line": changed["item"],
                    "new_quantity": changed.get("new_quantity"),
                    "new_unit_price": changed.get("new_unit_price"),
                }
                for changed in changed_items_data
            ]
            changes.extend(
                {
                    "action": "add",
                    "product_template": added.get("product_template"),
                    "description": added.get("description"),
                    "new_quantity": added.get("new_quantity"),
                    "new_unit_price": added.get("new_unit_price"),
                }
                for added in new_items_data
            )
            rows = apply_line_changes(
                operation,
                changes,
                reason=reason,
                date=date,
                officer=request.user,
            )

            messages.success(
                request,
                _("Item adjustments recorded: %(count)s.") % {"count": len(rows)},
            )
            return redirect("operation_detail_view", pk=pk)

        except Exception as e:
            messages.error(request, _("Error: {}").format(str(e)))
            return self._render_item_adjustment(
                request, operation, items, product_templates
            )


class ReverseAdjustmentView(View):
    """Reverse an accounting adjustment."""

    def get(self, request, *args, **kwargs):
        """Show the adjustment reversal confirmation (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Reverse the adjustment (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def _handle(self, request, *args, **kwargs):
        """Guard and perform (or confirm) an adjustment reversal."""
        adjustment_id = kwargs["adjustment_id"]
        adjustment = get_object_or_404(Adjustment, pk=adjustment_id)
        operation = adjustment.operation

        logger.debug(
            f"Fetching adjustment for reversal | adjustment_pk={adjustment_id} | "
            f"operation_pk={operation.pk} | user={request.user.username}"
        )
        logger.debug(
            f"Adjustment loaded | adjustment_id={adjustment.pk} | type={adjustment.type} | "
            f"amount={float(adjustment.amount)}"
        )

        # Safety checks
        error_msg = reversal_guard_error(adjustment, "adjustment")
        if error_msg:
            logger.warning(f"{error_msg} | adjustment_id={adjustment.pk}")
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        if operation.is_reversed or operation.is_reversal:
            error_msg = _(
                "Cannot reverse an adjustment on a reversed or reversal operation."
            )
            logger.warning(f"{error_msg} | operation_id={operation.pk}")
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        officer = request.user

        if request.method == "POST":
            logger.debug(
                f"Processing adjustment reversal | adjustment_id={adjustment.pk} | "
                f"officer={officer.username}"
            )
            response = request_reversal(
                request,
                adjustment,
                record_type="adjustment",
                reverse_call=lambda officer, reason: adjustment.reverse(
                    officer=officer,
                    date=timezone.now().date(),
                    reason=reason,
                ),
                audit_success=lambda request, obj, reason, reversal: (
                    f"adjustment_reversed | Adjustment:{obj.pk} | "
                    f"user={request.user.username} | type={obj.type} | "
                    f"amount={float(obj.amount)} | reason={reason} | "
                    f"officer={request.user.username}"
                ),
                audit_failure=lambda request, obj, error, error_details: (
                    f"adjustment_reversal_failed | Adjustment:{obj.pk} | "
                    f"user={request.user.username} | error={error_details}"
                ),
                success_message=lambda request, obj, reason: (
                    _(
                        "Adjustment and its linked line adjustment reversed successfully."
                    )
                    if obj.line_adjustment is not None
                    else _("Adjustment reversed successfully.")
                ),
                error_message=lambda error: _("Reversal failed: {}").format(str(error)),
                redirect_to=lambda obj: redirect(
                    "operation_detail_view", pk=obj.operation_id
                ),
                error_details_extra=lambda obj: {"adjustment_id": obj.pk},
            )
            if response is not None:
                return response

        context = {
            "adjustment": adjustment,
            "operation": operation,
        }
        return render(request, "app_adjustment/reverse_adjustment.html", context)


class ReverseItemAdjustmentView(View):
    """Reverse an invoice item adjustment."""

    def get(self, request, *args, **kwargs):
        """Show the item-adjustment reversal confirmation (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Reverse the item adjustment (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def _handle(self, request, *args, **kwargs):
        """Guard and perform (or confirm) an item-adjustment reversal."""
        item_adjustment_id = kwargs["item_adjustment_id"]
        item_adjustment = get_object_or_404(InvoiceItemAdjustment, pk=item_adjustment_id)
        operation = item_adjustment.operation

        logger.debug(
            f"Fetching item adjustment for reversal | item_adjustment_pk={item_adjustment_id} | "
            f"operation_pk={operation.pk} | user={request.user.username}"
        )
        logger.debug(
            f"Item adjustment loaded | item_adjustment_id={item_adjustment.pk} | "
            f"type={item_adjustment.type}"
        )

        # Safety checks
        error_msg = reversal_guard_error(item_adjustment, "item_adjustment")
        if error_msg:
            logger.warning(f"{error_msg} | item_adjustment_id={item_adjustment.pk}")
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        if operation.is_reversed or operation.is_reversal:
            error_msg = _(
                "Cannot reverse an item adjustment on a reversed or reversal operation."
            )
            logger.warning(f"{error_msg} | operation_id={operation.pk}")
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        officer = request.user

        if request.method == "POST":
            logger.debug(
                f"Processing item adjustment reversal | "
                f"item_adjustment_id={item_adjustment.pk} | officer={officer.username}"
            )
            response = request_reversal(
                request,
                item_adjustment,
                record_type="item_adjustment",
                reverse_call=lambda officer, reason: item_adjustment.reverse(
                    officer=officer,
                    date=timezone.now().date(),
                    reason=reason,
                ),
                audit_success=lambda request, obj, reason, reversal: (
                    f"item_adjustment_reversed | InvoiceItemAdjustment:{obj.pk} | "
                    f"user={request.user.username} | type={obj.type} | "
                    f"reason={reason} | officer={request.user.username}"
                ),
                audit_failure=lambda request, obj, error, error_details: (
                    f"item_adjustment_reversal_failed | "
                    f"InvoiceItemAdjustment:{obj.pk} | "
                    f"user={request.user.username} | error={error_details}"
                ),
                success_message=lambda request, obj, reason: _(
                    "Item adjustment reversed successfully."
                ),
                error_message=lambda error: _("Reversal failed: {}").format(str(error)),
                redirect_to=lambda obj: redirect(
                    "operation_detail_view", pk=obj.operation_id
                ),
                error_details_extra=lambda obj: {"item_adjustment_id": obj.pk},
            )
            if response is not None:
                return response

        context = {
            "item_adjustment": item_adjustment,
            "operation": operation,
        }
        return render(request, "app_adjustment/reverse_item_adjustment.html", context)


class _ReverseAuditAdjustmentView(View):
    """Reverse an active expense-line or price adjustment audit row."""

    model = None
    url_kwarg = None
    context_key = "item_adjustment"

    def get(self, request, *args, **kwargs):
        return self._handle(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self._handle(request, *args, **kwargs)

    def _handle(self, request, *args, **kwargs):
        row = get_object_or_404(self.model, pk=kwargs[self.url_kwarg])
        operation = row.operation
        error_msg = reversal_guard_error(row, "adjustment")
        if error_msg:
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)
        if operation.is_reversed or operation.is_reversal:
            messages.warning(
                request,
                _("Cannot reverse an adjustment on a reversed or reversal operation."),
            )
            return redirect("operation_detail_view", pk=operation.pk)
        if request.method == "POST":
            response = request_reversal(
                request,
                row,
                record_type="adjustment",
                reverse_call=lambda officer, reason: row.reverse(
                    officer=officer,
                    date=timezone.now(),
                    reason=reason,
                ),
                audit_success=lambda request, obj, reason, reversal: (
                    f"adjustment_reversed | {obj.__class__.__name__}:{obj.pk} | "
                    f"user={request.user.username} | reason={reason}"
                ),
                audit_failure=lambda request, obj, error, error_details: (
                    f"adjustment_reversal_failed | {obj.__class__.__name__}:{obj.pk} | "
                    f"user={request.user.username} | error={error_details}"
                ),
                success_message=lambda request, obj, reason: _(
                    "Adjustment reversed successfully."
                ),
                error_message=lambda error: _("Reversal failed: {}").format(str(error)),
                redirect_to=lambda obj: redirect(
                    "operation_detail_view", pk=obj.operation_id
                ),
            )
            if response is not None:
                return response
        return render(
            request,
            "app_adjustment/reverse_item_adjustment.html",
            {self.context_key: row, "operation": operation},
        )


class ReverseExpenseLineAdjustmentView(_ReverseAuditAdjustmentView):
    from apps.app_adjustment.models import ExpenseLineAdjustment as _M

    model = _M
    url_kwarg = "expense_line_adjustment_id"


class ReversePriceAdjustmentView(_ReverseAuditAdjustmentView):
    from apps.app_adjustment.models import PriceAdjustment as _M

    model = _M
    url_kwarg = "price_adjustment_id"
