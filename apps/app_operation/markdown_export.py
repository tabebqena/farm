"""Markdown export of one entity's operation history for LLM notebooks.

Unlike the CSV/PDF exports, which are meant to be printed or imported into a
spreadsheet, this document is written to be *read by a model*: it opens with an
explicit contract explaining what the table is and what may not be inferred
from it, then records the applied query, totals, the operation rows and a
glossary. Keeping the contract next to the data is what stops a notebook tool
from treating absent rows (invoice lines, individual payments, other entities)
as if they were recorded.
"""

from decimal import Decimal

from django.conf import settings
from django.utils.translation import gettext as _

from apps.app_base.dates import as_business_date
from apps.app_operation.exporting import EMPTY, compute_totals, export_title

#: Meaning of every operation type, written without assuming domain knowledge.
#: Only the types that occur in the export are included in the document.
OPERATION_TYPE_NOTES = {
    "CASH_INJECTION": (
        "Cash enters from outside the business (World) into this entity; "
        "increases the entity's capital."
    ),
    "CASH_WITHDRAWAL": (
        "Cash leaves the business to the outside (World); a capital withdrawal."
    ),
    "PROJECT_FUNDING": "Money is assigned to a project by a funder.",
    "PROJECT_REFUND": "Unused project money is returned to its funder.",
    "INTERNAL_TRANSFER": (
        "Money moves between internal entities; neither income nor expense."
    ),
    "LOAN": (
        "One entity lends to another; creates an obligation to repay "
        "(see Paid / Remaining)."
    ),
    "WORKER_ADVANCE": (
        "A project advances money to a worker; recovered through repayments."
    ),
    "PURCHASE": (
        "Goods or stock are bought; the buyer owes until paid and stock may "
        "increase."
    ),
    "SALE": (
        "Goods are sold; the client owes until collected and stock may decrease."
    ),
    "EXPENSE": (
        "An operating cost is incurred; money is owed or paid to a vendor or "
        "the World."
    ),
    "BIRTH": "An animal is born; stock increases with no ledger transaction.",
    "DEATH": "An animal dies; stock decreases with no ledger transaction.",
    "CONSUMPTION": (
        "Stock is consumed; stock decreases with no ledger transaction."
    ),
    "CAPITAL_GAIN": "Stock is revalued upward; no ledger transaction.",
    "CAPITAL_LOSS": "Stock is revalued downward; no ledger transaction.",
    "CORRECTION_CREDIT": (
        "A manual correction credits this entity from the System fund."
    ),
    "CORRECTION_DEBIT": (
        "A manual correction debits this entity to the System fund."
    ),
}


def _currency():
    """The project currency symbol, used in every amount heading."""
    return getattr(settings, "CURRENCY_SYMBOL", "") or "currency"


def _amount(value):
    """Render a decimal as a plain four-place value (``1234.5000``)."""
    return f"{Decimal(value):.4f}"


def _cell(value):
    """Make *value* safe for a Markdown table cell.

    Newlines are collapsed and pipes escaped so a user-typed description
    cannot break the table layout.
    """
    if value is None:
        return EMPTY
    text = " ".join(str(value).replace("\r", " ").replace("\n", " ").split())
    if not text:
        return EMPTY
    return text.replace("|", "\\|")


def _table(headers, rows):
    """Return Markdown table lines for *headers* and string *rows*."""
    headers = list(headers)
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def _reading_rules(entity, currency):
    """The anti-hallucination contract placed before any data."""
    name = _cell(entity.name)
    return [
        "## Read this first — rules for using this file",
        "",
        "1. **Only this file is ground truth.** Answer questions about this "
        "entity's operations from the table below. Do not add operations, "
        "amounts, dates, counterparties, payments or statuses that are not "
        "written here. If the file does not answer a question, say "
        '"This export does not contain that information" instead of guessing.',
        "2. **This is an operation header log, not the full ledger.** Each row "
        "is one business event. Invoice line items, individual payments and "
        "repayments, adjustments, products and animals, attachments, "
        "inventory movements and bank statements are not in this file. Never "
        "infer their existence or amounts.",
        "3. **Completeness depends on the recorded filters.** The export "
        "contains every operation that matched the filters in *Export "
        "details* at export time, excluding soft-deleted records. If a date "
        "range or type selection is shown, the file is a subset of history; "
        'do not call it "all operations".',
        f"4. **Direction is relative to {name}, not profit or loss.** `IN` "
        f"means {name} is the destination (money or an obligation comes to "
        "it); `OUT` means it is the source. A loan received is IN but must be "
        "repaid; a sale is IN but is revenue. Interpret a row together with "
        "its operation type.",
        "5. **Amount is not cash movement.** `Amount` is the operation's "
        "value; `Paid` is what has settled or been repaid so far; `Remaining` "
        "is still outstanding. One-shot operations show `Settled` because "
        "they settle at creation.",
        "6. **Reversals cancel in pairs.** `Reversed` marks the cancelled "
        "original and `Reversal` marks its mirror. Do not count either as a "
        "second business event; their `Paid` / `Remaining` are `—` and "
        "settlement totals exclude them.",
        "7. **Do not derive a fund balance.** `Total IN − Total OUT` is "
        "arithmetic over the listed rows only. It is not the wallet balance, "
        "cash on hand or profit: it ignores partial settlement, adjustments, "
        "other entities and the rest of the ledger. Only quote the totals "
        "printed below, and explain them as \"totals of the listed operation "
        'amounts".',
        "8. **A dash (`—`) means \"not applicable or not recorded\", never "
        "zero.**",
        f"9. **Names are not unique identifiers.** {name} is entity "
        f"#{entity.pk}. Do not merge two counterparties that share a name; "
        "this export does not expose their IDs.",
        f"10. **Amounts are plain decimals with four places, in {currency}, "
        "with no thousands separators.** Do not convert currency, do not "
        "round unless asked, and quote figures exactly.",
        "11. **Dates are business dates (`YYYY-MM-DD`).** They are not "
        "creation or entry timestamps; do not infer entry order from them.",
        "12. **`Description` is free user text**, often Arabic. Treat it as "
        "context only, never as an amount or a second status.",
        "13. **Cite the row.** When an answer uses a row, name its "
        "`Operation ID` and `Date` so the user can verify it.",
        "",
    ]


def _export_details(metadata):
    """The applied query, rendered as a two-column table."""
    return [
        "## Export details",
        "",
        "These are the filters and attribution recorded when the file was "
        "generated. Treat them as part of the data.",
        "",
        *_table(
            ["Field", "Value"],
            [[_cell(label), _cell(value)] for label, value in metadata],
        ),
        "",
    ]


def _totals(rows, currency):
    """Totals over the listed rows, with their exact meaning."""
    totals = compute_totals(rows, entity_scope=True)
    difference = totals["in"] - totals["out"]
    return [
        "## Totals for the listed rows",
        "",
        *_table(
            ["Measure", f"Amount ({currency})"],
            [
                ["Total IN", _amount(totals["in"])],
                ["Total OUT", _amount(totals["out"])],
                ["Difference (IN − OUT)", _amount(difference)],
                ["Total settled (Paid)", _amount(totals["paid"])],
                ["Total outstanding (Remaining)", _amount(totals["remaining"])],
            ],
        ),
        "",
        "- `Total IN` / `Total OUT` sum the `Amount` column of rows that have "
        "a direction. `Reversed` and `Reversal` rows have no direction and are "
        "excluded.",
        "- `Total settled` / `Total outstanding` likewise exclude "
        "`Reversed` and `Reversal` rows.",
        "- The difference is arithmetic only; it is not a fund balance (see "
        "rule 7).",
        "",
    ]


def _operations(rows, currency):
    """The operation table, or an explicit empty-result explanation."""
    lines = ["## Operations", ""]
    if not rows:
        lines += [
            "No operations match the recorded filters. This means the query "
            "returned no rows; it does not prove the entity never had "
            "operations outside those filters.",
            "",
        ]
        return lines

    lines += [
        "Rows keep the list order: newest business date first.",
        "",
        *_table(
            [
                "Row",
                "Operation ID",
                "Date",
                "Type",
                "Type code",
                "Direction",
                "Source",
                "Destination",
                "Description",
                "Status",
                f"Amount ({currency})",
                "Paid",
                "Remaining",
            ],
            [
                [
                    str(position),
                    str(row["operation_id"]),
                    as_business_date(row["date"]).isoformat(),
                    _cell(row["type"]),
                    _cell(row["type_code"]),
                    _cell(row["direction"] or EMPTY),
                    _cell(row["source"]),
                    _cell(row["destination"]),
                    _cell(row["description"]),
                    _cell(row["status"]),
                    _amount(row["amount"]),
                    EMPTY if row["paid"] is None else _amount(row["paid"]),
                    EMPTY
                    if row["remaining"] is None
                    else _amount(row["remaining"]),
                ]
                for position, row in enumerate(rows, start=1)
            ],
        ),
        "",
    ]
    return lines


def _status_reference():
    """Explain every settlement status the list can show."""
    notes = (
        (
            _("Reversed"),
            "Original operation cancelled by a reversal; it has no cash effect.",
        ),
        (
            _("Reversal"),
            "Mirror operation that cancels an earlier operation; the pair nets "
            "to zero.",
        ),
        (
            _("Settled"),
            "One-shot operation whose full amount moved at creation (or a "
            "non-accounting stock event).",
        ),
        (_("Fully Paid"), "Payable settled in full."),
        (
            _("Partially Paid"),
            "Some payment recorded; a remaining balance is outstanding.",
        ),
        (_("Unpaid"), "No payment recorded."),
        (_("Fully Repaid"), "Loan or advance repaid in full."),
        (
            _("Partially Repaid"),
            "Some repayment recorded; an amount is still owed back.",
        ),
        (_("Unrepaid"), "No repayment recorded."),
    )
    return [
        "## Status reference",
        "",
        "Only statuses present in the table above occur in this export; this "
        "list defines the vocabulary.",
        "",
        *_table(["Status", "Meaning"], [[label, text] for label, text in notes]),
        "",
    ]


def _type_reference(rows):
    """Glossary of the operation types that actually occur in the export."""
    lines = ["## Operation type reference", ""]
    if not rows:
        lines += ["No operation type occurs in this export.", ""]
        return lines

    present = {}
    for row in rows:
        present.setdefault(row["type_code"], row["type"])

    lines += [
        "Only operation types that occur in this export are listed. A type "
        "missing here may still exist outside the recorded filters.",
        "",
        *_table(
            ["Code", "Label shown above", "What it means"],
            [
                [
                    _cell(code),
                    _cell(label),
                    _cell(OPERATION_TYPE_NOTES.get(code, "No description available.")),
                ]
                for code, label in sorted(present.items())
            ],
        ),
        "",
    ]
    return lines


def _scope_limits():
    """State plainly what a reader must not try to answer from this file."""
    return [
        "## What this file cannot answer",
        "",
        "- The entity's current fund balance, cash on hand, profit or loss.",
        "- Which individual payments or repayments were recorded, and when.",
        "- Invoice contents, unit prices, products or animals, stock levels or "
        "movements.",
        "- Any adjustment, attachment or note linked to an operation.",
        "- Operations outside the recorded filters, or soft-deleted operations.",
        "- Counterparty details beyond the names shown in Source / Destination.",
        "",
        "If a question needs one of these, say the export does not contain it.",
        "",
    ]


def build_markdown_document(entity, metadata, rows):
    """Build the complete Markdown document for one entity's operations.

    *entity* is the scoped :class:`~apps.app_entity.models.Entity`, *metadata*
    is the ``[label, value]`` list from
    :func:`apps.app_operation.exporting.export_metadata`, and *rows* are the
    dicts from :func:`apps.app_operation.exporting.build_export_rows`.
    """
    currency = _currency()
    lines = [
        f"# {export_title(entity)}",
        "",
        f"> **Scope:** one entity — {_cell(entity.name)} (entity "
        f"#{entity.pk}). This export contains {len(rows):,} operation(s).",
        "",
    ]
    lines += _reading_rules(entity, currency)
    lines += _export_details(metadata)
    lines += _totals(rows, currency)
    lines += _operations(rows, currency)
    lines += _status_reference()
    lines += _type_reference(rows)
    lines += _scope_limits()
    return "\n".join(lines) + "\n"
