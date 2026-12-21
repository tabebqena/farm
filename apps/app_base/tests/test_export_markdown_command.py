"""Tests for ``manage.py export_markdown``.

The command is the NotebookLLM bridge: it must produce one readable Markdown
document with a section per app/model, resolve foreign keys, hide credentials,
and honour the audit/soft-delete/limit switches.
"""

import sys
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import OperationalError
from django.test import TestCase

from apps.app_base.management.commands.export_markdown import Command
from apps.app_entity.models import ContactInfo, Entity

User = get_user_model()


class ExportMarkdownCommandTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.officer = User.objects.create_user(username="tester", password="secret")
        cls.worker = Entity.create(
            "person", name="Test Worker", is_internal=True, is_worker=True
        )
        cls.project = Entity.create(
            "project", name="Test Project", is_internal=True, is_vendor=True
        )
        # A contact row gives the export an FK reference to render as
        # "Test Worker (#id)" (the entity table itself shows the plain name).
        ContactInfo.objects.create(
            entity=cls.worker,
            contact_type="email",
            value="worker@example.test",
            label="work",
        )

    def export(self, **options) -> str:
        """Run the command into a temporary file and return its contents."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.md"
            call_command("export_markdown", "--output", str(path), **options)
            return path.read_text(encoding="utf-8")

    # -- document shape -------------------------------------------------- #
    def test_document_has_header_overview_and_app_sections(self):
        document = self.export()

        self.assertIn("# Farm Financial Database — Complete Data Export", document)
        self.assertIn("## Data at a glance", document)
        self.assertNotIn("## Financial snapshot", document)
        self.assertIn("## app_entity — App_Entity", document)
        self.assertIn("### app_entity.Entity — entities", document)
        self.assertIn("## Appendix: choice codes and labels", document)

    def test_no_precomputed_snapshot_and_calculation_instructions_present(self):
        document = self.export()

        self.assertNotIn("## Financial snapshot", document)
        self.assertNotIn("| fund balance (E£) |", document)
        self.assertIn("### How to calculate the key figures", document)
        self.assertIn("There is no precomputed balance", document)
        self.assertIn("Fund balance of entity E", document)
        self.assertIn("Payables of entity E", document)
        self.assertIn("Receivables of entity E", document)
        self.assertIn("Project profit / loss", document)

    def test_data_model_section_explains_relationships_and_creation(self):
        """The doc must state the schema instead of leaving it to inference."""
        document = self.export()

        self.assertIn("## How the data fits together", document)
        self.assertIn(
            "[How the data fits together](#how-the-data-fits-together)", document
        )
        self.assertIn("### Entity types, roles, System and World", document)
        self.assertIn("### Issuance vs payment transactions", document)
        self.assertIn("### Transaction types and their usage", document)
        self.assertIn("### How a row is created", document)
        self.assertIn("### Relationship map", document)
        self.assertIn("### What each operation type writes", document)
        self.assertIn("### How to calculate the key figures", document)
        self.assertIn("### Rules for interpreting this data", document)
        self.assertIn("## Reversal policy", document)
        self.assertIn("## Adjustment mechanics", document)
        self.assertIn("one active accounting `Adjustment` header per operation", document)
        self.assertIn("PriceAdjustment", document)
        self.assertIn("- **Export mode:** Complete", document)
        # Entity types vs roles, virtual entities, issuance/payment, examples.
        self.assertIn("Entity types are `project`, `person`, `system` and `world`", document)
        self.assertIn("**System entity (`entity_type = system`)**", document)
        self.assertIn("**World entity (`entity_type = world`)**", document)
        self.assertIn("Issuance / adjustment (non-cash)", document)
        self.assertIn("Payment / settlement (cash)", document)
        self.assertIn("PURCHASE_ISSUANCE", document)
        self.assertIn("SALE_COLLECTION", document)
        self.assertIn("SALE_BAD_DEBT_WRITE_OFF", document)
        self.assertIn("STOCK_TRANSFER_ISSUANCE", document)
        # The stock-event exception is the highest-risk hallucination.
        self.assertIn("| `CONSUMPTION` | project → System | none |", document)
        self.assertIn("intentionally write **no ledger", document)

    def test_rows_render_foreign_keys_and_currency(self):
        document = self.export()

        # FK references render as "Test Worker (#id)".
        self.assertIn(f"Test Worker (#{self.worker.pk})", document)
        self.assertIn("E£", document)

    def test_credentials_are_never_exported(self):
        document = self.export()

        self.assertNotIn("pbkdf2_", document)
        self.assertIn("hash hidden", document)

    def test_audit_and_system_apps_are_excluded_by_default(self):
        document = self.export()

        self.assertNotIn("## app_audit", document)
        self.assertNotIn("## auth —", document)
        self.assertNotIn("## sessions —", document)
        self.assertIn("The audit trail (`ActionTrace`, `SaveLog`) is excluded", document)

    def test_include_audit_and_system_switches(self):
        with_audit = self.export(include_audit=True)
        self.assertIn("## app_audit — App_Audit", with_audit)
        self.assertIn("### app_audit.SaveLog", with_audit)

        with_system = self.export(include_system=True)
        self.assertIn("## auth — Authentication and Authorization", with_system)

    # -- filters --------------------------------------------------------- #
    def test_hard_deleted_rows_are_gone_from_export(self):
        """There is no --include-deleted: deleted rows simply do not exist."""
        self.worker.delete()  # guarded hard delete

        default = self.export()
        entity_section = default.split("### app_entity.Entity")[1].split("###")[0]
        self.assertNotIn("Test Worker", entity_section)
        self.assertNotIn("| deleted_at |", default)
        self.assertNotIn("include-deleted", default)

    def test_max_rows_caps_each_table(self):
        document = self.export(max_rows=1)

        self.assertIn("Showing the first 1 of 2 live rows.", document)
        # Only the first entity (ordered by pk) appears.
        self.assertIn(f"Test Worker (#{self.worker.pk})", document)
        self.assertNotIn("Test Project", document.split("### app_entity.Entity")[1].split("###")[0])

    def test_max_text_truncates_long_cells(self):
        long_text = "x" * 200
        self.project.description = long_text
        self.project.save()

        document = self.export(max_text=20)

        self.assertNotIn(long_text, document)
        self.assertIn("…", document)

    # -- failure handling ------------------------------------------------ #
    def test_missing_table_is_reported_not_raised(self):
        with mock.patch.object(
            Command, "model_queryset", side_effect=OperationalError("no such table")
        ):
            document = self.export()

        self.assertIn("Table could not be read (OperationalError: no such table)", document)
        self.assertIn("manage.py migrate", document)

    # -- output destinations --------------------------------------------- #
    def test_stdout_writes_the_document_to_stdout(self):
        # Exercises the CLI form (``manage.py export_markdown --stdout``)
        # via a patched sys.stdout. Regression: the flag's dest used to be
        # the default ``stdout``, colliding with BaseCommand's reserved
        # stealth option — on the CLI path execute() wrapped the bool
        # ``True`` and ``self.stdout.write`` died with AttributeError.
        # (``call_command(..., stdout=buffer)`` cannot be used here: with a
        # ``--stdout`` option string present, call_command maps the
        # ``stdout`` kwarg onto the flag's dest instead of the stream.)
        buffer = StringIO()

        with mock.patch.object(sys, "stdout", buffer):
            call_command("export_markdown", "--stdout")

        self.assertIn("# Farm Financial Database", buffer.getvalue())

    def test_output_option_creates_parent_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "dir" / "export.md"

            call_command("export_markdown", "--output", str(path))

            self.assertTrue(path.is_file())
            self.assertIn("# Farm Financial Database", path.read_text(encoding="utf-8"))
