"""Row, metadata and total builders shared by the operation exports.

The exports present the *same* rows the operation lists render, with the
applied query recorded at the top of the file. Everything here is
format-agnostic: :mod:`apps.app_operation.views.export` turns these structures
into CSV rows, PDF table cells or a Markdown document, so every format stays in
lock-step.
"""

from decimal import Decimal

from django.utils import timezone
from django.utils.translation import gettext as _

from apps.app_base.dates import as_business_date
from apps.app_base.templatetags.money import money
from apps.app_operation.filtering import AMOUNT_OPERATORS
from apps.app_operation.models.operation_type import OperationType

#: Marker used where a filter has no value (no date bound, no type selected).
EMPTY = "—"


def _decimal(value):
    """Render a decimal for CSV: ungrouped ``1234.5000``, empty when missing.

    Four fixed decimal places so the export never rounds a stored amount.
    """
    if value is None:
        return ""
    return f"{Decimal(value):.4f}"


def _money(value):
    """Render a decimal for PDF: symbol + thousands grouping, ``—`` when missing."""
    if value is None:
        return EMPTY
    return money(value)


def _type_labels(values):
    """Map operation-type values to their display labels, preserving order."""
    labels = dict(OperationType.choices)
    return [str(labels.get(value, value)) for value in values]


def status_label(item):
    """Return the human-readable settlement status for a list row.

    *item* is the ``{"operation": op, **op.settlement_summary()}`` dict used by
    the operation list templates; the wording matches those templates exactly.
    """
    operation = item["operation"]
    if operation.is_reversed:
        return _("Reversed")
    if operation.is_reversal:
        return _("Reversal")
    if item["fully_settled"]:
        if item["kind"] == "repayed":
            return _("Fully Repaid")
        if item["kind"] == "one_shot":
            return _("Settled")
        return _("Fully Paid")
    if item["paid"]:
        if item["kind"] == "repayed":
            return _("Partially Repaid")
        return _("Partially Paid")
    if item["kind"] == "repayed":
        return _("Unrepaid")
    return _("Unpaid")


def _direction(item, entity):
    """Return ``(code, label)`` for the row's direction relative to *entity*.

    Reversed and reversal rows are neutral (no money movement), matching the
    list's grey badge. Entity-scoped exports only pass *entity*; the global
    export gets ``("", "")``.
    """
    operation = item["operation"]
    if operation.is_reversed or operation.is_reversal:
        return "", ""
    if entity is None:
        return "", ""
    if operation.destination_id == entity.pk:
        return "in", _("IN")
    return "out", _("OUT")


def build_export_rows(operations, entity=None):
    """Build export row dicts from proxy-cast *operations*.

    Each row carries raw values (decimals, dates) so callers can format them
    for CSV or PDF. ``paid`` and ``remaining`` are ``None`` for reversed and
    reversal rows — the lists render a dash for those.
    """
    rows = []
    for operation in operations:
        summary = operation.settlement_summary()
        item = {"operation": operation, **summary}
        code, label = _direction(item, entity)
        void = operation.is_reversed or operation.is_reversal
        rows.append(
            {
                "operation_id": operation.pk,
                "type_code": operation.operation_type,
                "date": operation.date,
                "type": operation.get_operation_type_display(),
                "direction_code": code,
                "direction": label,
                "source": operation.source.name,
                "destination": operation.destination.name,
                "description": operation.description or "",
                "status": status_label(item),
                "amount": summary["total"],
                "paid": None if void else summary["paid"],
                "remaining": None if void else summary["remaining"],
            }
        )
    return rows


def compute_totals(rows, entity_scope):
    """Sum the exported rows into per-direction and settlement totals."""
    totals = {
        "in": Decimal("0.00"),
        "out": Decimal("0.00"),
        "amount": Decimal("0.00"),
        "paid": Decimal("0.00"),
        "remaining": Decimal("0.00"),
    }
    for row in rows:
        amount = row["amount"] or Decimal("0.00")
        totals["amount"] += amount
        if entity_scope:
            if row["direction_code"] == "in":
                totals["in"] += amount
            elif row["direction_code"] == "out":
                totals["out"] += amount
        totals["paid"] += row["paid"] or Decimal("0.00")
        totals["remaining"] += row["remaining"] or Decimal("0.00")
    return totals


def export_columns(entity_scope):
    """Return the translated column headers for the export table."""
    columns = [_("Date"), _("Type")]
    if entity_scope:
        columns.append(_("Direction"))
    columns += [
        _("Source"),
        _("Destination"),
        _("Description"),
        _("Status"),
        _("Amount"),
        _("Paid"),
        _("Remaining"),
    ]
    return columns


def export_cells(row, entity_scope, value_formatter=_decimal):
    """Return one row's cells (CSV-friendly plain decimals by default)."""
    cells = [as_business_date(row["date"]).isoformat(), row["type"]]
    if entity_scope:
        cells.append(row["direction"] or EMPTY)
    cells += [
        row["source"],
        row["destination"],
        row["description"],
        row["status"],
        value_formatter(row["amount"]),
        value_formatter(row["paid"]),
        value_formatter(row["remaining"]),
    ]
    return cells


def footer_cells(rows, entity_scope, value_formatter=_decimal):
    """Return the totals rows, aligned with :func:`export_columns`.

    Entity-scoped exports split the amount into IN and OUT; the global export
    reports a single absolute total. Paid/remaining totals exclude void rows.
    """
    totals = compute_totals(rows, entity_scope)
    width = len(export_columns(entity_scope))
    status_index = 6 if entity_scope else 5
    amount_index = 7 if entity_scope else 6
    paid_index = 8 if entity_scope else 7
    remaining_index = 9 if entity_scope else 8

    def blank_row():
        return [""] * width

    if entity_scope:
        in_row = blank_row()
        in_row[status_index] = _("Total IN")
        in_row[amount_index] = value_formatter(totals["in"])
        out_row = blank_row()
        out_row[status_index] = _("Total OUT")
        out_row[amount_index] = value_formatter(totals["out"])
        amount_rows = [in_row, out_row]
    else:
        total_row = blank_row()
        total_row[status_index] = _("Total amount")
        total_row[amount_index] = value_formatter(totals["amount"])
        amount_rows = [total_row]

    settled_row = blank_row()
    settled_row[status_index] = _("Total settled")
    settled_row[paid_index] = value_formatter(totals["paid"])
    settled_row[remaining_index] = value_formatter(totals["remaining"])
    return amount_rows + [settled_row]


def export_metadata(request, filters, scope_label, row_count):
    """Return the ordered ``[label, value]`` pairs recording the query.

    These lines are written at the top of every export so the file explains
    itself: what was selected, which raw query produced it, and when/by whom.
    """
    types = _type_labels(filters["types"])
    generated_at = timezone.localtime(timezone.now()).strftime(
        "%Y-%m-%d %H:%M:%S %Z"
    )
    username = request.user.get_username() or EMPTY
    amount = filters.get("amount")
    amount_op = filters.get("amount_op", "")
    amount_text = (
        f"{AMOUNT_OPERATORS[amount_op]} {_decimal(amount)}"
        if amount is not None and amount_op in AMOUNT_OPERATORS
        else EMPTY
    )
    return [
        [_("Scope"), scope_label],
        [_("Date from"), filters["date_from_raw"] or EMPTY],
        [_("Date to"), filters["date_to_raw"] or EMPTY],
        [_("Operation types"), "; ".join(types) if types else EMPTY],
        [
            _("Show reversed/reversal"),
            _("Yes") if filters.get("show_reversed") else _("No"),
        ],
        [_("Counterparty"), filters.get("counterparty_label") or EMPTY],
        [_("Amount"), amount_text],
        [_("Description"), filters.get("description") or EMPTY],
        [_("Query"), request.GET.urlencode() or EMPTY],
        [_("Rows"), str(row_count)],
        [_("Generated at"), generated_at],
        [_("Generated by"), username],
    ]


def export_title(entity):
    """Return the export document title for an entity or the global list."""
    if entity is None:
        return _("All Operations")
    return _("Operation History: %(entity)s") % {"entity": entity.name}


def export_filename(entity, extension):
    """Return an ASCII-safe attachment filename stamped with the export time."""
    stamp = timezone.localtime(timezone.now()).strftime("%Y%m%d_%H%M")
    if entity is None:
        scope = "all"
    else:
        scope = f"entity_{entity.pk}"
    return f"operations_{scope}_{stamp}.{extension}"


def pdf_cells(row, entity_scope):
    """Format one body row for the PDF table (currency + grouping)."""
    return export_cells(row, entity_scope, value_formatter=_money)


def pdf_footer(rows, entity_scope):
    """Format the totals rows for the PDF table (currency + grouping)."""
    return footer_cells(rows, entity_scope, value_formatter=_money)
