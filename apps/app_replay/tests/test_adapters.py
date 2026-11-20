"""Tests for the view adapters (reference maps and session reconstruction)."""

from django.test import TestCase

from apps.app_audit.models import ActionTrace, SaveLog
from apps.app_entity.models import EntityType, Stakeholder
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)
from apps.app_inventory.models import ProductTemplate
from apps.app_inventory.tests.general import make_entity, make_person_entity
from apps.app_replay import adapters


class FieldMatchingTests(TestCase):
    def test_plain_patterns(self):
        self.assertTrue(adapters.field_matches("entities", "entities"))
        self.assertFalse(adapters.field_matches("entities", "entity"))

    def test_wildcard_patterns(self):
        self.assertTrue(adapters.field_matches("lines-*-category", "lines-0-category"))
        self.assertTrue(adapters.field_matches("lines-*-category", "lines-12-category"))
        self.assertFalse(adapters.field_matches("lines-*-category", "lines-12-amount"))
        self.assertFalse(adapters.field_matches("a-*-b", "a-b"))

    def test_payload_model_lookup(self):
        self.assertEqual(
            adapters.payload_model("expense_create_view", "lines-3-category"),
            "app_entity.financialcategory",
        )
        self.assertEqual(
            adapters.payload_model("expense_create_view", "lines-3-amount"), None
        )
        self.assertEqual(adapters.payload_model("unknown_view", "x"), None)


class _TraceFixture(TestCase):
    def setUp(self):
        self.trace = ActionTrace.objects.create(
            method="POST",
            path="/en/entities/project/setup/7/",
            action="project_setup",
            payload={},
        )

    def save(self, model, object_id, kind="create", **kwargs):
        return SaveLog.objects.create(
            trace=self.trace,
            app_label="app_entity",
            model=model,
            object_id=str(object_id),
            kind=kind,
            **kwargs,
        )


class ProjectSetupSessionTests(_TraceFixture):
    def test_reads_relations_and_stakeholders_from_the_journal(self):
        project = make_entity(EntityType.PROJECT, name="Setup")
        worker = make_person_entity(name="Worker")
        category = FinancialCategory.objects.create(name="Feed", aspect="EXPENSE")
        template = ProductTemplate.objects.create(name="Calf")
        project.product_templates.add(template)
        trace = ActionTrace.objects.create(
            action="project_setup", payload={}, method="POST"
        )
        self.trace = trace

        relation = FinancialCategoriesEntitiesRelations.objects.create(
            entity=project, category=category
        )
        Stakeholder.objects.create(parent=project, target=worker, role="worker")
        self.save("entity", project.pk, new_shape={"id": project.pk})
        self.save("financialcategoriesentitiesrelations", relation.pk)
        self.save(
            "stakeholder",
            1,
            new_shape={
                "role": "worker",
                "target": {"model": "app_entity.entity", "pk": worker.pk},
            },
        )

        session = adapters.build_session(self.trace)
        self.assertEqual(session["kind"], "project_setup")
        data = session["data"]
        self.assertEqual(data["info"]["name"], "Setup")
        self.assertEqual(data["categories"], [category.pk])
        self.assertEqual(data["templates"], [template.pk])
        self.assertEqual(data["workers"], [worker.pk])
        self.assertEqual(data["vendors"], [])
        self.assertEqual(data["shareholders"], [])

    def test_template_created_after_the_trace_is_excluded(self):
        project = make_entity(EntityType.PROJECT, name="Late")
        early = ProductTemplate.objects.create(name="Early")
        project.product_templates.add(early)
        trace = ActionTrace.objects.create(action="project_setup", payload={})
        SaveLog.objects.create(
            trace=trace,
            app_label="app_entity",
            model="entity",
            object_id=str(project.pk),
            kind="create",
            new_shape={"id": project.pk},
        )
        late = ProductTemplate.objects.create(name="Late")
        project.product_templates.add(late)
        templates = adapters.build_session(trace)["data"]["templates"]
        self.assertIn(early.pk, templates)
        self.assertNotIn(late.pk, templates)

    def test_missing_entity_create_row_is_an_error(self):
        with self.assertRaises(ValueError):
            adapters.build_session(self.trace)

    def test_entity_deleted_before_export_is_an_error(self):
        # A hard-deleted row (the grace-window undo) keeps its SaveLog but no
        # longer exists in any manager; point the log at a missing pk.
        self.save("entity", 999999)
        with self.assertRaises(ValueError):
            adapters.build_session(self.trace)


class InvoiceSessionTests(_TraceFixture):
    def setUp(self):
        super().setUp()
        self.save(
            "operation",
            42,
            new_shape={
                "source": {"model": "app_entity.entity", "pk": 7},
                "destination": {"model": "app_entity.entity", "pk": 9},
                "date": "2026-01-01",
                "description": "Invoice",
                "amount": "100.00",
            },
        )
        self.save(
            "invoiceitem",
            1,
            new_shape={
                "product_template": {"model": "app_inventory.producttemplate", "pk": 3},
                "description": "Calf",
                "quantity": "2",
                "unit_price": "50.00",
            },
        )
        self.save(
            "inventorymovementline",
            5,
            new_shape={
                "invoice_item": {"model": "app_inventory.invoiceitem", "pk": 1},
                "quantity": "2",
                "product": {"model": "app_inventory.product", "pk": 11},
            },
        )
        self.save(
            "transaction",
            6,
            new_shape={"amount": "20.00"},
            role="PAYMENT_TXN",
        )

    def test_purchase_session(self):
        self.trace.action = "purchase_submit"
        session = adapters.build_session(self.trace)
        self.assertEqual(session["kind"], "invoice_purchase")
        self.assertEqual(session["project"], 7)
        self.assertEqual(session["data"]["vendor_id"], 9)
        self.assertEqual(session["data"]["amount_paid"], "20.00")
        item = session["data"]["items"][0]
        self.assertEqual(item["product_template_id"], 3)
        self.assertEqual(item["received_qty"], "2")
        self.assertEqual(item["unique_id"], "")
        self.assertNotIn("product_id", item)

    def test_sale_session(self):
        self.trace.action = "sale_submit"
        session = adapters.build_session(self.trace)
        self.assertEqual(session["kind"], "invoice_sale")
        self.assertEqual(session["project"], 9)
        self.assertEqual(session["data"]["client_id"], 7)
        self.assertEqual(session["data"]["items"][0]["product_id"], 11)

    def test_missing_operation_is_an_error(self):
        self.trace.action = "sale_submit"
        self.trace.saves.filter(model="operation").delete()
        with self.assertRaises(ValueError):
            adapters.build_session(self.trace)

    def test_build_session_returns_none_for_unknown_views(self):
        self.trace.action = "person_create"
        self.assertIsNone(adapters.build_session(self.trace))


class RemapSessionTests(TestCase):
    def setUp(self):
        self.mapping = {
            "app_entity.entity": {7: 70, 9: 90, 3: 30},
            "app_entity.financialcategory": {2: 20},
            "app_inventory.producttemplate": {3: 30},
            "app_inventory.product": {11: 110},
        }

    def test_project_setup(self):
        session = {
            "kind": "project_setup",
            "data": {
                "info": {"name": "P"},
                "categories": [2],
                "templates": [3],
                "workers": [3],
                "vendors": [],
                "shareholders": [],
            },
        }
        key, data = adapters.remap_session(session, self.mapping)
        self.assertEqual(key, "project_setup_wizard")
        self.assertEqual(data["categories"], [20])
        self.assertEqual(data["templates"], [30])
        self.assertEqual(data["workers"], [30])

    def test_purchase(self):
        session = {
            "kind": "invoice_purchase",
            "project": 7,
            "data": {
                "date": "2026-01-01",
                "description": "",
                "total_amount": "100.00",
                "amount_paid": "10.00",
                "vendor_id": 9,
                "items": [
                    {
                        "idx": 0,
                        "product_template_id": 3,
                        "description": "d",
                        "quantity": "1",
                        "unit_price": "1",
                        "received_qty": "1",
                        "unique_id": "",
                    }
                ],
            },
        }
        key, data = adapters.remap_session(session, self.mapping)
        self.assertEqual(key, "purchase_wizard_70")
        self.assertEqual(data["vendor_id"], 90)
        self.assertEqual(data["items"][0]["product_template_id"], 30)

    def test_sale(self):
        session = {
            "kind": "invoice_sale",
            "project": 9,
            "data": {
                "date": "2026-01-01",
                "total_amount": "5",
                "client_id": 7,
                "items": [
                    {
                        "idx": 0,
                        "product_id": 11,
                        "description": "",
                        "quantity": "1",
                        "unit_price": "5",
                    }
                ],
            },
        }
        key, data = adapters.remap_session(session, self.mapping)
        self.assertEqual(key, "sale_wizard_90")
        self.assertEqual(data["client_id"], 70)
        self.assertEqual(data["items"][0]["product_id"], 110)

    def test_unmapped_reference_is_reported(self):
        session = {
            "kind": "invoice_purchase",
            "project": 999,
            "data": {"date": "2026-01-01", "total_amount": "1", "items": []},
        }
        with self.assertRaises(adapters.MissingReference):
            adapters.remap_session(session, self.mapping)

    def test_empty_reference_stays_empty(self):
        session = {
            "kind": "invoice_sale",
            "project": 9,
            "data": {
                "date": "2026-01-01",
                "total_amount": "1",
                "client_id": None,
                "items": [],
            },
        }
        _, data = adapters.remap_session(session, self.mapping)
        self.assertIsNone(data["client_id"])
