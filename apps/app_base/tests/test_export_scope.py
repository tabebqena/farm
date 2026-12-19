"""Tests for entity-scoped Markdown exports (``--entity-id``)."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.app_base.entity_scope import EntityScopeError, build_entity_scope
from apps.app_base.management.commands.export_markdown import (
    build_markdown_document,
)
from apps.app_entity.models import (
    ContactInfo,
    Entity,
    EntityType,
    Stakeholder,
    StakeholderRole,
)
from apps.app_inventory.models import Product, ProductTemplate
from apps.app_note.models import Note
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import ProjectFundingOperation

User = get_user_model()


class ExportEntityScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.officer = User.objects.create_user(
            username="scope_officer", password="x", is_staff=True
        )
        cls.other_officer = User.objects.create_user(
            username="other_scope_officer", password="x", is_staff=True
        )
        cls.person = Entity.create(
            EntityType.PERSON, name="Scope Funder", is_shareholder=True
        )
        cls.other_person = Entity.create(
            EntityType.PERSON, name="Other Funder", is_shareholder=True
        )
        cls.project = Entity.create(
            EntityType.PROJECT,
            name="مشروع النور",
            is_internal=True,
            is_vendor=True,
            is_client=True,
        )
        cls.other_project = Entity.create(
            EntityType.PROJECT,
            name="مشروع صابر منتهي 2026",
            is_internal=True,
            is_vendor=True,
            is_client=True,
        )

        cls.stakeholder = Stakeholder.objects.create(
            parent=cls.project,
            target=cls.person,
            role=StakeholderRole.SHAREHOLDER,
        )
        Stakeholder.objects.create(
            parent=cls.other_project,
            target=cls.other_person,
            role=StakeholderRole.SHAREHOLDER,
        )

        # One valid one-shot operation per project (creates transactions).
        cls.operation = ProjectFundingOperation(
            source=cls.person,
            destination=cls.project,
            amount=Decimal("1000.00"),
            operation_type=OperationType.PROJECT_FUNDING,
            date=date.today(),
            description="ANCHOR_OP_MARKER",
            officer=cls.officer,
        )
        cls.operation.save()
        cls.other_operation = ProjectFundingOperation(
            source=cls.other_person,
            destination=cls.other_project,
            amount=Decimal("500.00"),
            operation_type=OperationType.PROJECT_FUNDING,
            date=date.today(),
            description="OTHER_PROJECT_OP_MARKER",
            officer=cls.other_officer,
        )
        cls.other_operation.save()

        ContactInfo.objects.create(
            entity=cls.project,
            contact_type="email",
            value="anchor@example.test",
            label="work",
        )
        ContactInfo.objects.create(
            entity=cls.other_project,
            contact_type="email",
            value="OTHER_PROJECT_CONTACT@example.test",
            label="work",
        )
        cls.note = Note.objects.create(
            title="ANCHOR_NOTE_TITLE",
            body="ANCHOR_NOTE_BODY",
            scope="project",
            project=cls.project,
            author=cls.officer,
            visibility="visible",
        )
        Note.objects.create(
            title="OTHER_PROJECT_NOTE_TITLE",
            body="OTHER_PROJECT_NOTE_BODY",
            scope="project",
            project=cls.other_project,
            author=cls.officer,
            visibility="visible",
        )

        cls.template = ProductTemplate.objects.create(
            name="Scope Template",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        cls.template.entities.add(cls.project, cls.other_project)
        Product.objects.create(
            product_template=cls.template,
            entity=cls.project,
            origin_operation=cls.operation,
            unit_price=Decimal("100.00"),
            quantity=1,
            unique_id="ANCHOR_PRODUCT_MARKER",
        )
        Product.objects.create(
            product_template=cls.template,
            entity=cls.other_project,
            origin_operation=cls.other_operation,
            unit_price=Decimal("50.00"),
            quantity=1,
            unique_id="OTHER_PRODUCT_MARKER",
        )

    # -- scope graph ---------------------------------------------------- #
    def test_scope_includes_anchor_graph_and_excludes_other_project(self):
        scope = build_entity_scope(self.project.pk)
        self.assertIn(self.project.pk, scope.ids_for("app_entity.Entity"))
        self.assertNotIn(
            self.other_project.pk, scope.ids_for("app_entity.Entity")
        )
        self.assertIn(
            self.operation.pk, scope.ids_for("app_operation.Operation")
        )
        self.assertNotIn(
            self.other_operation.pk, scope.ids_for("app_operation.Operation")
        )
        self.assertIn(
            self.operation.pk, scope.ids_for("app_operation.Operation")
        )
        self.assertTrue(scope.ids_for("app_transaction.Transaction"))
        self.assertIn(self.note.pk, scope.ids_for("app_note.Note"))

    def test_scope_accepts_non_project_entities(self):
        scope = build_entity_scope(self.person.pk)
        self.assertIn(self.person.pk, scope.ids_for("app_entity.Entity"))
        self.assertIn(
            self.operation.pk, scope.ids_for("app_operation.Operation")
        )
        self.assertNotIn(
            self.other_operation.pk, scope.ids_for("app_operation.Operation")
        )

    def test_scope_rejects_invalid_or_missing_entity(self):
        for bad in (0, -1, 99999999, "abc"):
            with self.assertRaises(EntityScopeError):
                build_entity_scope(bad)

    # -- rendered document --------------------------------------------- #
    def test_scoped_document_has_scope_header_and_no_other_project_data(self):
        document = build_markdown_document(entity_id=self.project.pk)

        self.assertIn("# Farm Financial Database — Entity Export", document)
        self.assertIn("## Scope of this export", document)
        self.assertIn(f"**Entity:** مشروع النور (#{self.project.pk})", document)
        self.assertIn("ANCHOR_OP_MARKER", document)
        self.assertIn("ANCHOR_NOTE_BODY", document)
        self.assertIn("anchor@example.test", document)
        self.assertIn("ANCHOR_PRODUCT_MARKER", document)
        self.assertIn("Scope Template", document)

        # Nothing from the other project leaks, including the template's
        # M2M entity list and the other product/contact/note/operation.
        self.assertNotIn("مشروع صابر منتهي 2026", document)
        self.assertNotIn("OTHER_PROJECT_OP_MARKER", document)
        self.assertNotIn("OTHER_PROJECT_NOTE_BODY", document)
        self.assertNotIn("OTHER_PROJECT_CONTACT@example.test", document)
        self.assertNotIn("OTHER_PRODUCT_MARKER", document)
        self.assertNotIn("Other Funder", document)

    def test_scoped_export_has_no_snapshot_and_has_calculation_rules(self):
        document = build_markdown_document(entity_id=self.project.pk)

        self.assertNotIn("## Financial snapshot", document)
        self.assertNotIn("| fund balance (E£) |", document)
        self.assertIn("### How to calculate the key figures", document)
        self.assertIn("There is no precomputed balance", document)
        self.assertIn(
            f"This export is scoped to {self.project.name} (#{self.project.pk})",
            document,
        )
        self.assertNotIn("مشروع صابر منتهي 2026", document)

    def test_scoped_export_works_for_a_person_entity(self):
        document = build_markdown_document(entity_id=self.person.pk)

        self.assertIn(f"**Entity:** Scope Funder (#{self.person.pk})", document)
        self.assertIn("ANCHOR_OP_MARKER", document)
        self.assertIn("مشروع النور", document)  # counterparty context
        self.assertNotIn("مشروع صابر منتهي 2026", document)
        self.assertNotIn("OTHER_PROJECT_OP_MARKER", document)

    def test_cli_entity_id_and_invalid_entity_error(self):
        document = build_markdown_document(entity_id=self.project.pk)
        self.assertIn("ANCHOR_OP_MARKER", document)

        with self.assertRaises(CommandError):
            call_command("export_markdown", "--entity-id", "99999999")

    def test_unscoped_export_is_still_available_without_entity_id(self):
        document = build_markdown_document()
        self.assertIn("# Farm Financial Database — Complete Data Export", document)
        self.assertIn("OTHER_PROJECT_OP_MARKER", document)
        self.assertIn("ANCHOR_OP_MARKER", document)
