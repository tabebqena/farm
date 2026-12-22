"""Grace hard-delete plan: preview ≡ execution, product partition, audit rows.

Covers §5 plan behaviour: origin-product collection, later-activity vetoes
(medical records / capital valuations / offspring / outside movement lines),
referenced-product survival, attachments with file cleanup, confirm-page
eligibility, POST re-validation, and hard_delete SaveLog rows.
"""

from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from apps.app_animal.models import MedicalRecord
from apps.app_audit.models import DB_Event, DBEventAction
from apps.app_base.tests.general import make_officer
from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.models import (
    InvoiceItem,
    Product,
    ProductCapitalValuation,
    ProductTemplate,
)
from apps.app_operation.models.attachments import OperationAttachment
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    CorrectionOperation,
    PurchaseOperation,
)
from apps.app_entity.models import Stakeholder, StakeholderRole

TODAY = date.today()


class HardDeletePlanTests(TestCase):
    def setUp(self):
        self.officer = make_officer(username="plan_officer")
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = Entity.create(EntityType.PROJECT, name="Plan Project")
        self.template = ProductTemplate.objects.create(
            name="Plan Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
        )

    _vendor_seq = 0

    def _correction(self, amount=Decimal("100.00")):
        """A purchase operation (the only kind carrying animal invoice items)."""
        type(self)._vendor_seq += 1
        vendor = Entity.create(
            EntityType.PERSON,
            name=f"Plan Vendor {type(self)._vendor_seq}",
            is_vendor=True,
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=vendor,
            role=StakeholderRole.VENDOR,
            active=True,
        )
        op = PurchaseOperation(
            source=self.project,
            destination=vendor,
            amount=amount,
            operation_type=OperationType.PURCHASE,
            date=TODAY,
            description="purchase",
            officer=self.officer,
        )
        op.save()
        return op

    def _origin_product(self, op, tag="AN1"):
        item = InvoiceItem.objects.create(
            operation=op,
            product_template=self.template,
            quantity=Decimal("1.00"),
            unit_price=Decimal("10.00"),
        )
        products = InvoiceItem.create_products_for_item(
            item, self.project, 1, Decimal("10.00"), unique_id=tag
        )
        return products[0]

    def test_purchase_undo_collects_origin_products(self):
        op = self._correction()
        product = self._origin_product(op)
        self.assertEqual(product.origin_operation, op)
        product_pk = product.pk

        preview = op.hard_delete_preview(officer=self.officer)
        self.assertTrue(preview["eligible"])
        origin_batch = [b for b in preview["batches"] if b["label"] == "origin_products"][0]
        self.assertEqual(origin_batch["count"], 1)

        self.assertTrue(op.hard_delete(officer=self.officer))
        self.assertFalse(Product.objects.filter(pk=product_pk).exists())

    def test_referenced_foreign_product_survives(self):
        origin_op = self._correction()
        product = self._origin_product(origin_op, tag="AN9")
        product_pk = product.pk
        # A second operation merely references the animal (e.g. a sale).
        sale_op = self._correction()
        item = InvoiceItem.objects.create(
            operation=sale_op,
            product_template=self.template,
            quantity=Decimal("1.00"),
            unit_price=Decimal("10.00"),
        )
        item.products.add(product)

        preview = sale_op.hard_delete_preview(officer=self.officer)
        self.assertIn(str(product), preview["remain_products"])

        self.assertTrue(sale_op.hard_delete(officer=self.officer))
        self.assertTrue(Product.objects.filter(pk=product_pk).exists())

    def test_medical_record_vetoes_origin_undo(self):
        op = self._correction()
        product = self._origin_product(op)
        MedicalRecord.objects.create(
            product=product,
            record_type=MedicalRecord.RecordType.CHECKUP,
            status=MedicalRecord.HealthStatus.HEALTHY,
            officer=self.officer,
        )
        with self.assertRaises(ValidationError) as ctx:
            op.hard_delete(officer=self.officer)
        self.assertIn("later activity", str(ctx.exception))
        self.assertTrue(Operation.objects.filter(pk=op.pk).exists())

    def test_offspring_vetoes_origin_undo(self):
        op = self._correction()
        mother = self._origin_product(op, tag="MOM1")
        InvoiceItem.create_products_for_item(
            InvoiceItem.objects.create(
                operation=op,
                product_template=self.template,
                quantity=Decimal("1.00"),
                unit_price=Decimal("10.00"),
            ),
            self.project,
            1,
            Decimal("10.00"),
            unique_id="CALF1",
            mother=mother,
        )
        # The calf is also an origin product of op; the mother still has
        # offspring activity, so the whole Undo is vetoed.
        with self.assertRaises(ValidationError) as ctx:
            op.hard_delete(officer=self.officer)
        self.assertIn("later activity", str(ctx.exception))

    def test_capital_valuation_vetoes_origin_undo(self):
        op = self._correction()
        product = self._origin_product(op)
        gain_op = CapitalValuationOperation(
            source=self.system,
            destination=self.project,
            amount=Decimal("5.00"),
            operation_type=OperationType.CAPITAL_GAIN,
            date=TODAY,
            officer=self.officer,
        )
        gain_op.save()
        ProductCapitalValuation.objects.create(
            operation=gain_op,
            product=product,
            amount=Decimal("5.00"),
            valued_quantity=Decimal("1"),
            date=TODAY,
            officer=self.officer,
        )
        with self.assertRaises(ValidationError) as ctx:
            op.hard_delete(officer=self.officer)
        self.assertIn("later activity", str(ctx.exception))

    def test_attachment_collected_and_file_deleted_on_commit(self):
        op = self._correction()
        attachment = OperationAttachment.objects.create(
            operation=op, title="receipt", file="operation_files/2026/receipt.pdf"
        )
        attachment_pk, op_pk = attachment.pk, op.pk
        with (
            mock.patch.object(default_storage, "delete") as delete_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertTrue(op.hard_delete(officer=self.officer))
        self.assertFalse(OperationAttachment.objects.filter(pk=attachment_pk).exists())
        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        delete_mock.assert_called_once_with("operation_files/2026/receipt.pdf")

    def test_hard_delete_savelog_rows_written_for_every_batch_row(self):
        op = self._correction()
        product = self._origin_product(op)
        op_pk, product_pk = op.pk, product.pk
        tx_pks = list(op.get_all_transactions().values_list("pk", flat=True))

        self.assertTrue(op.hard_delete(officer=self.officer))

        logged = {
            (log.model, log.object_id)
            for log in DB_Event.objects.filter(action=DBEventAction.DELETE)
        }
        self.assertIn(("operation", str(op_pk)), logged)
        self.assertIn(("product", str(product_pk)), logged)
        for tx_pk in tx_pks:
            self.assertIn(("transaction", str(tx_pk)), logged)
        # Shell-style call through the model passes the officer as actor.
        op_log = DB_Event.objects.get(
            action=DBEventAction.DELETE, model="operation", object_id=str(op_pk)
        )
        self.assertEqual(op_log.actor, self.officer)

    def test_blocked_delete_writes_no_savelog(self):
        op = self._correction()
        self._origin_product(op)
        other = make_officer(username="plan_other")
        with self.assertRaises(ValidationError):
            op.hard_delete(officer=other)
        self.assertEqual(DB_Event.objects.filter(action=DBEventAction.DELETE).count(), 0)


class HardDeleteConfirmViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = make_officer(username="plan_view_officer")
        self.other = make_officer(username="plan_view_other")
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = Entity.create(EntityType.PROJECT, name="Plan View Project")
        self.op = CorrectionOperation(
            source=self.system,
            destination=self.project,
            amount=Decimal("100.00"),
            operation_type=OperationType.CORRECTION_CREDIT,
            date=TODAY,
            officer=self.officer,
        )
        self.op.save()
        self.url = reverse(
            "operation_hard_delete_view", kwargs={"pk": self.op.pk}
        )

    def test_confirm_get_lists_deletions_and_deletes_nothing(self):
        self.client.login(username="plan_view_officer", password="pass")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "transactions")
        self.assertTrue(Operation.objects.filter(pk=self.op.pk).exists())

    def test_confirm_get_rejects_non_creator_without_preview(self):
        self.client.login(username="plan_view_other", password="pass")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "officer who created")
        self.assertNotContains(response, "Delete permanently")

    def test_post_revalidates_after_get(self):
        """Activity between GET and POST (here: window expiry) blocks POST."""
        from django.db.models import QuerySet as DjangoQuerySet
        from django.utils import timezone
        from datetime import timedelta

        self.client.login(username="plan_view_officer", password="pass")
        response = self.client.get(self.url)
        self.assertContains(response, "Delete permanently")
        DjangoQuerySet.update(
            Operation.objects.filter(pk=self.op.pk),
            created_at=timezone.now() - timedelta(hours=25),
        )
        response = self.client.post(self.url, {"reason": "late"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Operation.objects.filter(pk=self.op.pk).exists())

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_undo_post_writes_trace_with_hard_delete_rows(self):
        self.client.login(username="plan_view_officer", password="pass")
        op_pk = self.op.pk
        response = self.client.post(self.url, {"reason": "typo"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        logs = DB_Event.objects.filter(
            action=DBEventAction.DELETE, model="operation", object_id=str(op_pk)
        )
        self.assertEqual(logs.count(), 1)
        self.assertEqual(logs.first().actor, self.officer)
        self.assertIsNotNone(logs.first().request_id)


class ReverseRelationCompletenessTests(TestCase):
    """Future relations must be classified or these tests fail loudly."""

    def test_operation_reverse_relations_are_all_classified(self):
        handled_batches = {
            "attachments", "expense_lines", "items", "origin_products",
            "movement_lines",
        }
        handled_vetoes = {
            "adjustments", "expense_line_adjustments", "item_adjustments",
            "price_adjustments", "transactions", "settlements",
            "capital_valuations", "reversed_by", "repayment_operations",
        }
        accessors = {
            f.get_accessor_name()
            for f in Operation._meta.get_fields()
            if getattr(f, "auto_created", False) and hasattr(f, "get_accessor_name")
        }
        self.assertEqual(accessors, handled_batches | handled_vetoes)

    def test_product_relations_are_all_in_later_activity_predicate(self):
        reverse_accessors = {
            f.get_accessor_name()
            for f in Product._meta.get_fields()
            if getattr(f, "auto_created", False)
            and hasattr(f, "get_accessor_name")
            and not getattr(f, "many_to_many", False)
        }
        self.assertEqual(
            reverse_accessors,
            {"offspring", "movement_lines", "capital_valuations", "medical_records"},
        )
        forward_m2m = {
            f.name for f in Product._meta.local_many_to_many
        }
        self.assertEqual(forward_m2m, {"invoice_items"})


class HardDeleteDispositionTests(TestCase):
    """Every concrete BaseModel has an explicit hard-delete disposition."""

    ALLOWED = {
        "app_entity.Entity",
        "app_entity.EntityFile",
        "app_entity.ContactInfo",
        "app_entity.Stakeholder",
        "app_entity.FinancialCategory",
        "app_entity.FinancialCategoriesEntitiesRelations",
        "app_inventory.ProductTemplate",
        "app_animal.MedicalRecord",
        "app_note.Note",
    }

    def test_allowed_set_is_exact(self):
        from django.apps import apps

        from apps.app_base.models import BaseModel

        allowed = {
            m._meta.label
            for m in apps.get_models(include_auto_created=False)
            if issubclass(m, BaseModel)
            and not m._meta.proxy
            and getattr(m, "_hard_delete_allowed", False)
        }
        self.assertEqual(allowed, self.ALLOWED)

    def test_restricted_models_raise_naming_correct_path(self):
        from apps.app_transaction.models import Transaction

        template = ProductTemplate.objects.create(
            name="Disposition Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
        )
        officer = make_officer(username="disp_officer")
        system = Entity.create(EntityType.SYSTEM)
        project = Entity.create(EntityType.PROJECT, name="Disp Project")
        op = CorrectionOperation(
            source=system, destination=project, amount=Decimal("1.00"),
            operation_type=OperationType.CORRECTION_CREDIT, officer=officer,
        )
        op.save()
        product = Product.objects.create(
            product_template=template, entity=project,
            unit_price=Decimal("1.00"), quantity=1,
        )
        cases = [
            (op, "hard_delete"),
            (product, "origin operation"),
            (officer, "deactivate"),
        ]
        for obj, needle in cases:
            with self.assertRaises(ValidationError) as ctx:
                obj.delete()
            self.assertIn(needle, str(ctx.exception))
        self.assertTrue(Operation.objects.filter(pk=op.pk).exists())
