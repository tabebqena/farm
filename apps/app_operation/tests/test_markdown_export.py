"""Unit tests for the entity operation Markdown export document."""

from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase, override_settings

from apps.app_operation.markdown_export import build_markdown_document

D = Decimal


def make_entity(name="Farm", pk=7):
    """Minimal entity stub accepted by the document builder."""
    return type("Entity", (), {"name": name, "pk": pk})()


def make_row(**overrides):
    """Build one export-row dict with sensible defaults."""
    row = {
        "operation_id": 11,
        "type_code": "CASH_INJECTION",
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


class MarkdownDocumentTest(SimpleTestCase):
    """The document is self-describing and safe for an LLM notebook."""

    @staticmethod
    def metadata():
        return [["Scope", "Farm"], ["Rows", "1"]]

    def document(self, rows=None, metadata=None, entity=None):
        return build_markdown_document(
            entity or make_entity(),
            self.metadata() if metadata is None else metadata,
            [make_row()] if rows is None else rows,
        )

    def test_title_and_scope(self):
        document = self.document()

        self.assertIn("# Operation History: Farm", document)
        self.assertIn("one entity — Farm (entity #7)", document)
        self.assertIn("This export contains 1 operation(s).", document)

    def test_reading_contract_forbids_inference(self):
        document = self.document()

        self.assertIn("## Read this first — rules for using this file", document)
        self.assertIn("Only this file is ground truth.", document)
        self.assertIn("This is an operation header log, not the full ledger.", document)
        self.assertIn("Do not derive a fund balance.", document)
        self.assertIn("This export does not contain that information", document)
        self.assertIn("Cite the row.", document)
        self.assertIn("## What this file cannot answer", document)

    def test_export_details_table_records_metadata(self):
        document = self.document(
            metadata=[["Scope", "Farm"], ["Date from", "2024-06-01"]]
        )

        self.assertIn("## Export details", document)
        self.assertIn("| Scope | Farm |", document)
        self.assertIn("| Date from | 2024-06-01 |", document)

    def test_operations_table_carries_ids_and_amounts(self):
        document = self.document()

        self.assertIn("## Operations", document)
        self.assertIn(
            "| Row | Operation ID | Date | Type | Type code | Direction | "
            "Source | Destination | Description | Status | Amount (E£) | "
            "Paid | Remaining |",
            document,
        )
        self.assertIn(
            "| 1 | 11 | 2024-06-10 | Cash Injection | CASH_INJECTION | IN | "
            "World | Farm | seed money | Settled | 100.0000 | 100.0000 | "
            "0.0000 |",
            document,
        )

    def test_missing_values_render_as_dash(self):
        document = self.document(
            rows=[
                make_row(
                    direction="",
                    direction_code="",
                    description=None,
                    paid=None,
                    remaining=None,
                    status="Reversed",
                )
            ]
        )
        row_line = next(
            line for line in document.splitlines() if line.startswith("| 1 |")
        )

        self.assertEqual(row_line.count("—"), 4)
        self.assertNotIn("| None |", row_line)

    def test_description_pipes_and_newlines_are_escaped(self):
        document = self.document(
            rows=[make_row(description="first | second\nthird")]
        )

        self.assertIn("first \\| second third", document)
        self.assertNotIn("first | second\nthird", document)

    def test_totals_explain_the_arithmetic(self):
        document = self.document(
            rows=[
                make_row(amount=D("100.00"), paid=D("100.00"), remaining=D("0.00")),
                make_row(
                    operation_id=12,
                    direction_code="out",
                    direction="OUT",
                    source="Farm",
                    destination="Vendor",
                    amount=D("40.00"),
                    paid=None,
                    remaining=None,
                ),
            ]
        )

        self.assertIn("| Total IN | 100.0000 |", document)
        self.assertIn("| Total OUT | 40.0000 |", document)
        self.assertIn("| Difference (IN − OUT) | 60.0000 |", document)
        self.assertIn("| Total settled (Paid) | 100.0000 |", document)
        self.assertIn("| Total outstanding (Remaining) | 0.0000 |", document)
        self.assertIn("it is not a fund balance", document)

    def test_empty_export_is_explicit(self):
        document = self.document(rows=[])

        self.assertIn("No operations match the recorded filters.", document)
        self.assertIn("No operation type occurs in this export.", document)
        self.assertIn("| Total IN | 0.0000 |", document)
        self.assertIn("This export contains 0 operation(s).", document)

    def test_type_reference_lists_only_present_types(self):
        document = self.document(
            rows=[
                make_row(),
                make_row(
                    operation_id=12,
                    type_code="MYSTERY",
                    type="Mystery",
                ),
            ]
        )

        self.assertIn("Cash enters from outside the business", document)
        self.assertIn("No description available.", document)
        self.assertNotIn("| SALE |", document)
        self.assertIn("Only operation types that occur in this export", document)

    def test_status_reference_defines_the_vocabulary(self):
        document = self.document()

        for status in (
            "Reversed",
            "Reversal",
            "Settled",
            "Fully Paid",
            "Partially Paid",
            "Unpaid",
            "Fully Repaid",
            "Partially Repaid",
            "Unrepaid",
        ):
            self.assertIn(f"| {status} |", document)
        self.assertIn("Original operation cancelled by a reversal", document)

    @override_settings(CURRENCY_SYMBOL="")
    def test_currency_falls_back_when_unconfigured(self):
        document = self.document()

        self.assertIn("Amount (currency)", document)

    def test_newest_first_order_is_stated(self):
        document = self.document()

        self.assertIn("Rows keep the list order: newest business date first.", document)
