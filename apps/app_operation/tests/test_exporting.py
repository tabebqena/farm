"""Unit tests for the operation export builders.

These cover the format-agnostic rows, totals and metadata shared by the CSV
and PDF exports; the end-to-end views are covered in
``tests/views/test_views_operation_export.py``.
"""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.test import RequestFactory, SimpleTestCase

from apps.app_base.templatetags.money import money
from apps.app_operation.exporting import (
    EMPTY,
    build_export_rows,
    compute_totals,
    export_cells,
    export_columns,
    export_filename,
    export_metadata,
    export_title,
    footer_cells,
    pdf_cells,
    pdf_footer,
    status_label,
)

D = Decimal


def make_item(kind, paid="0.00", fully_settled=False, reversed_=False, reversal=False):
    """Build a settlement item stub (as produced by the operation list)."""
    return {
        "operation": SimpleNamespace(
            is_reversed=reversed_, is_reversal=reversal
        ),
        "kind": kind,
        "paid": D(paid),
        "fully_settled": fully_settled,
    }


def make_row(**overrides):
    """Build an export row stub."""
    row = {
        "date": date(2024, 6, 10),
        "type": "Cash Injection",
        "direction_code": "in",
        "direction": "IN",
        "source": "World",
        "destination": "Farm",
        "description": "seed money",
        "status": "Settled",
        "amount": D("100.00"),
        "paid": D("100.00"),
        "remaining": D("0.00"),
    }
    row.update(overrides)
    return row


class StatusLabelTest(SimpleTestCase):
    """The export status wording must match the operation list badges."""

    def test_reversed(self):
        self.assertEqual(
            status_label(make_item("one_shot", reversed_=True)), "Reversed"
        )

    def test_reversal(self):
        self.assertEqual(
            status_label(make_item("one_shot", reversal=True)), "Reversal"
        )

    def test_fully_repaid(self):
        self.assertEqual(
            status_label(make_item("repayed", "100.00", fully_settled=True)),
            "Fully Repaid",
        )

    def test_one_shot_is_settled(self):
        self.assertEqual(
            status_label(make_item("one_shot", "100.00", fully_settled=True)),
            "Settled",
        )

    def test_fully_paid(self):
        self.assertEqual(
            status_label(make_item("paid", "100.00", fully_settled=True)),
            "Fully Paid",
        )

    def test_partially_repaid(self):
        self.assertEqual(
            status_label(make_item("repayed", "20.00")), "Partially Repaid"
        )

    def test_partially_paid(self):
        self.assertEqual(
            status_label(make_item("paid", "20.00")), "Partially Paid"
        )

    def test_unrepaid(self):
        self.assertEqual(status_label(make_item("repayed")), "Unrepaid")

    def test_unpaid(self):
        self.assertEqual(status_label(make_item("paid")), "Unpaid")


class BuildRowsTest(SimpleTestCase):
    """Rows carry raw values plus direction and status labels."""

    def test_entity_scope_direction_and_void_values(self):
        def operation(direction, void=False):
            return SimpleNamespace(
                pk=11,
                operation_type="CASH_INJECTION",
                date=date(2024, 6, 10),
                description="",
                source=SimpleNamespace(name="Source"),
                destination=SimpleNamespace(name="Destination"),
                destination_id=direction,
                is_reversed=void,
                is_reversal=False,
                get_operation_type_display=lambda: "Cash Injection",
                settlement_summary=lambda: {
                    "kind": "one_shot",
                    "paid": D("10.00"),
                    "remaining": D("0.00"),
                    "total": D("10.00"),
                    "fully_settled": True,
                    "percent": 100,
                },
            )

        entity = SimpleNamespace(pk=1)
        rows = build_export_rows(
            [operation(1), operation(2), operation(1, void=True)], entity
        )

        self.assertEqual([row["direction"] for row in rows], ["IN", "OUT", ""])
        self.assertEqual(rows[0]["direction_code"], "in")
        self.assertEqual(rows[1]["direction_code"], "out")
        self.assertIsNone(rows[2]["paid"])
        self.assertIsNone(rows[2]["remaining"])
        self.assertEqual(rows[0]["source"], "Source")
        self.assertEqual(rows[0]["status"], "Settled")
        self.assertEqual(rows[0]["operation_id"], 11)
        self.assertEqual(rows[0]["type_code"], "CASH_INJECTION")


class TotalsTest(SimpleTestCase):
    """Totals split amounts by direction and exclude void settlement values."""

    def rows(self):
        return [
            make_row(direction_code="in", amount=D("100.00")),
            make_row(
                direction_code="out",
                amount=D("40.00"),
                paid=None,
                remaining=None,
            ),
        ]

    def test_entity_totals(self):
        totals = compute_totals(self.rows(), entity_scope=True)
        self.assertEqual(totals["in"], D("100.00"))
        self.assertEqual(totals["out"], D("40.00"))
        self.assertEqual(totals["amount"], D("140.00"))
        self.assertEqual(totals["paid"], D("100.00"))
        self.assertEqual(totals["remaining"], D("0.00"))

    def test_global_totals_ignore_direction(self):
        totals = compute_totals(self.rows(), entity_scope=False)
        self.assertEqual(totals["in"], D("0.00"))
        self.assertEqual(totals["amount"], D("140.00"))


class ColumnsAndCellsTest(SimpleTestCase):
    """CSV and PDF cells stay aligned with the translated headers."""

    def test_entity_columns_include_direction(self):
        columns = export_columns(entity_scope=True)
        self.assertEqual(len(columns), 10)
        self.assertEqual(columns[2], "Direction")
        self.assertEqual(columns[-1], "Remaining")

    def test_global_columns_skip_direction(self):
        columns = export_columns(entity_scope=False)
        self.assertEqual(len(columns), 9)
        self.assertNotIn("Direction", columns)

    def test_csv_cells_are_plain_decimals(self):
        cells = export_cells(make_row(), entity_scope=True)
        self.assertEqual(cells[0], "2024-06-10")
        self.assertEqual(cells[2], "IN")
        self.assertEqual(cells[7], "100.0000")
        self.assertEqual(cells[8], "100.0000")

    def test_cells_render_missing_values_as_empty(self):
        cells = export_cells(
            make_row(paid=None, remaining=None, direction=""),
            entity_scope=True,
        )
        self.assertEqual(cells[2], EMPTY)
        self.assertEqual(cells[8], "")
        self.assertEqual(cells[9], "")

    def test_pdf_cells_use_currency(self):
        cells = pdf_cells(make_row(), entity_scope=True)
        self.assertEqual(cells[7], money(D("100.00")))
        self.assertEqual(pdf_cells(make_row(paid=None), True)[8], EMPTY)

    def test_entity_footer(self):
        footer = footer_cells(self.two_rows(), entity_scope=True)
        self.assertEqual(len(footer), 3)
        self.assertEqual(footer[0][6], "Total IN")
        self.assertEqual(footer[0][7], "100.0000")
        self.assertEqual(footer[1][6], "Total OUT")
        self.assertEqual(footer[1][7], "40.0000")
        self.assertEqual(footer[2][8], "100.0000")
        self.assertEqual(footer[2][9], "0.0000")

    def test_global_footer(self):
        footer = footer_cells(self.two_rows(), entity_scope=False)
        self.assertEqual(len(footer), 2)
        self.assertEqual(footer[0][5], "Total amount")
        self.assertEqual(footer[0][6], "140.0000")
        self.assertEqual(footer[1][7], "100.0000")

    def test_pdf_footer_uses_currency(self):
        footer = pdf_footer(self.two_rows(), entity_scope=False)
        self.assertEqual(footer[0][6], money(D("140.00")))

    @staticmethod
    def two_rows():
        return [
            make_row(direction_code="in", amount=D("100.00")),
            make_row(
                direction_code="out",
                amount=D("40.00"),
                paid=None,
                remaining=None,
            ),
        ]


class MetadataTest(SimpleTestCase):
    """The export records the applied query, scope and attribution."""

    @staticmethod
    def request_with(query=""):
        request = RequestFactory().get(f"/export/{query}")
        request.user = SimpleNamespace(get_username=lambda: "officer")
        return request

    @staticmethod
    def filters(**overrides):
        filters = {
            "date_from": None,
            "date_to": None,
            "types": [],
            "types_provided": False,
            "counterparty": None,
            "counterparty_label": "",
            "amount_op": "",
            "amount": None,
            "amount_raw": "",
            "description": "",
            "date_from_raw": "",
            "date_to_raw": "",
        }
        filters.update(overrides)
        return filters

    def test_metadata_records_query(self):
        request = self.request_with("?date_from=2024-01-01&types=LOAN")
        metadata = export_metadata(
            request,
            self.filters(types=["LOAN"], date_from_raw="2024-01-01"),
            "Farm",
            3,
        )
        values = dict(metadata)
        self.assertEqual(values["Scope"], "Farm")
        self.assertEqual(values["Date from"], "2024-01-01")
        self.assertEqual(values["Date to"], EMPTY)
        self.assertEqual(values["Operation types"], "Loan")
        self.assertIn("date_from=2024-01-01", values["Query"])
        self.assertEqual(values["Rows"], "3")
        self.assertEqual(values["Generated by"], "officer")
        self.assertTrue(values["Generated at"])

    def test_metadata_records_counterparty(self):
        metadata = export_metadata(
            self.request_with("?counterparty=5"),
            self.filters(counterparty=5, counterparty_label="Vendor X"),
            "Farm",
            1,
        )
        values = dict(metadata)
        self.assertEqual(values["Counterparty"], "Vendor X")

    def test_metadata_records_amount_and_description(self):
        metadata = export_metadata(
            self.request_with("?amount_op=gt&amount=100&description=feed"),
            self.filters(
                amount_op="gt", amount=D("100"), description="feed"
            ),
            "Farm",
            2,
        )
        values = dict(metadata)
        self.assertEqual(values["Amount"], "> 100.0000")
        self.assertEqual(values["Description"], "feed")

    def test_metadata_with_no_selection(self):
        metadata = export_metadata(
            self.request_with(), self.filters(), "All operations", 0
        )
        values = dict(metadata)
        self.assertEqual(values["Operation types"], EMPTY)
        self.assertEqual(values["Counterparty"], EMPTY)
        self.assertEqual(values["Amount"], EMPTY)
        self.assertEqual(values["Description"], EMPTY)
        self.assertEqual(values["Query"], EMPTY)

    def test_title(self):
        self.assertEqual(export_title(None), "All Operations")
        entity = SimpleNamespace(name="Farm")
        self.assertIn("Farm", export_title(entity))

    def test_filename_scope(self):
        entity = SimpleNamespace(pk=7)
        self.assertRegex(
            export_filename(entity, "csv"),
            r"^operations_entity_7_\d{8}_\d{4}\.csv$",
        )
        self.assertRegex(
            export_filename(None, "pdf"),
            r"^operations_all_\d{8}_\d{4}\.pdf$",
        )
