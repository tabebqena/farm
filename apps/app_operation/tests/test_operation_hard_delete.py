"""Grace-window hard delete for :class:`Operation`.

``Operation.hard_delete()`` physically removes a fresh operation together with
its creation-batch dependents (ledger transactions, invoice items, inventory
movement lines). It is the one documented exception to the soft-delete-only
policy: only the creating officer, only within ``OPERATION_DELETE_GRACE_HOURS``
of creation, and only while no later activity exists.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import QuerySet as DjangoQuerySet
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentType,
)
from apps.app_base.batch import Origin
from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    InvoiceItem,
    Product,
    ProductCapitalValuation,
    ProductTemplate,
)
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    CorrectionOperation,
    PurchaseOperation,
)
from apps.app_operation.tests.base import make_officer
from apps.app_transaction.models import Transaction

TODAY = date.today()


class OperationHardDeleteTests(TestCase):
    """Model-level guards and successful hard deletes."""

    def setUp(self):
        self.officer = make_officer(username="officer_hd")
        self.system = Entity.create(EntityType.SYSTEM)
        self.world = Entity.create(EntityType.WORLD)
        self.project = Entity.create(EntityType.PROJECT, name="HD Project")

    def _correction(self, amount=Decimal("100.00")):
        op = CorrectionOperation(
            source=self.system,
            destination=self.project,
            amount=amount,
            operation_type=OperationType.CORRECTION_CREDIT,
            date=TODAY,
            description="correction",
            officer=self.officer,
        )
        op.save()
        return op

    def _expire(self, op):
        """Rewrite ``created_at`` so the delete window has closed."""
        old = timezone.now() - timedelta(hours=25)
        DjangoQuerySet.update(
            Operation.objects.filter(pk=op.pk), created_at=old
        )
        op.refresh_from_db()

    # --- success path ---

    def test_creating_officer_hard_deletes_operation_and_transactions(self):
        balance_before = self.project.balance
        op = self._correction()
        self.assertEqual(op.get_all_transactions().count(), 2)

        op_pk = op.pk  # Collector nulls op.pk on delete
        result = op.hard_delete(officer=self.officer, reason="wrong amount")

        self.assertTrue(result)
        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        self.assertEqual(
            Transaction.objects.filter(
                content_type__model="operation", object_id=op_pk
            ).count(),
            0,
        )
        self.assertEqual(self.project.balance, balance_before)

    # --- window / officer / reversal guards ---

    def test_window_expiry_blocks_delete(self):
        op = self._correction()
        self._expire(op)
        with self.assertRaisesMessage(
            ValidationError, "hard-delete window"
        ):
            op.hard_delete(officer=self.officer)

    def test_non_creating_officer_is_blocked(self):
        op = self._correction()
        other = make_officer(username="officer_hd_other")
        with self.assertRaisesMessage(
            ValidationError, "officer who created the operation"
        ):
            op.hard_delete(officer=other)

    def test_reversed_operation_is_blocked(self):
        op = self._correction()
        op.reverse(officer=self.officer)
        with self.assertRaisesMessage(ValidationError, "reversed"):
            op.hard_delete(officer=self.officer)

    def test_reversal_operation_is_blocked(self):
        op = self._correction()
        reversal = op.reverse(officer=self.officer)
        with self.assertRaisesMessage(ValidationError, "reversal"):
            reversal.hard_delete(officer=self.officer)

    # --- later-activity guards ---

    def _purchase(self):
        vendor = Entity.create(
            EntityType.PERSON, name="HD Vendor", is_vendor=True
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
            amount=Decimal("100.00"),
            operation_type=OperationType.PURCHASE,
            date=TODAY,
            description="purchase",
            officer=self.officer,
        )
        op.save()
        return op

    def _world_purchase(self, amount=Decimal("100.00"), received_qty="0"):
        """A World purchase, fully paid at creation through the wizard factory."""
        self._correction(amount=Decimal("500.00"))
        template = ProductTemplate.objects.create(
            name="HD World Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
        )
        template.entities.add(self.project)
        session = {
            "date": TODAY.isoformat(),
            "vendor_id": self.world.pk,
            "description": "world purchase",
            "total_amount": str(amount),
            "amount_paid": str(amount),
            "items": [
                {
                    "product_template_id": template.pk,
                    "quantity": "5.00",
                    "unit_price": "20.00",
                    "received_qty": received_qty,
                    "description": "",
                    "unique_id": "",
                }
            ],
        }
        return PurchaseOperation.create_from_session(
            project=self.project, session_data=session, officer=self.officer
        )

    def test_adjustment_blocks_delete(self):
        op = self._purchase()
        Adjustment(
            operation=op,
            type=AdjustmentType.PURCHASE_GENERAL_REDUCTION,
            amount=Decimal("1.00"),
            reason="r",
            date=TODAY,
            officer=self.officer,
        ).save()
        with self.assertRaisesMessage(ValidationError, "adjustments"):
            op.hard_delete(officer=self.officer)

    def test_item_adjustment_blocks_delete(self):
        op = self._purchase()
        template = ProductTemplate.objects.create(
            name="Delete Guard Cow",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        item = InvoiceItem.objects.create(
            operation=op,
            product_template=template,
            quantity=Decimal("1"),
            unit_price=Decimal("10.00"),
        )
        InvoiceItemAdjustment(
            operation=op,
            invoice_item=item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            new_unit_price=Decimal("11.00"),
            date=TODAY,
            officer=self.officer,
        ).save()
        with self.assertRaisesMessage(ValidationError, "item adjustments"):
            op.hard_delete(officer=self.officer)

    def test_payment_activity_blocks_delete(self):
        self._correction(amount=Decimal("500.00"))  # fund the project
        op = self._purchase()
        op.create_payment_transaction(
            amount=Decimal("10.00"), officer=self.officer, date=TODAY
        )
        with self.assertRaisesMessage(ValidationError, "payment activity"):
            op.hard_delete(officer=self.officer)

    def test_capital_valuation_blocks_delete(self):
        op = CapitalValuationOperation(
            source=self.system,
            destination=self.project,
            amount=Decimal("50.00"),
            operation_type=OperationType.CAPITAL_GAIN,
            date=TODAY,
            description="gain",
            officer=self.officer,
        )
        op.save()
        template = ProductTemplate.objects.create(
            name="HD Calf",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        product = Product.objects.create(
            product_template=template,
            unit_price=Decimal("100.00"),
            quantity=1,
            entity=self.project,
        )
        ProductCapitalValuation(
            operation=op,
            product=product,
            amount=Decimal("50.00"),
            date=TODAY,
            officer=self.officer,
        ).save()
        with self.assertRaisesMessage(ValidationError, "capital valuations"):
            op.hard_delete(officer=self.officer)

    # --- creation-batch dependents are removed with the operation ---

    def test_invoice_items_and_movement_lines_are_deleted(self):
        op = self._purchase()
        template = ProductTemplate.objects.create(
            name="HD Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
        )
        item = InvoiceItem(
            operation=op,
            product_template=template,
            quantity=Decimal("5.00"),
            unit_price=Decimal("20.00"),
        )
        item.save()
        line = InventoryMovementLine(
            operation=op,
            invoice_item=item,
            product=None,
            quantity=Decimal("2.00"),
            date=TODAY,
        )
        line.save()
        op_pk, item_pk, line_pk = op.pk, item.pk, line.pk

        op.hard_delete(officer=self.officer)

        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        self.assertFalse(InvoiceItem.objects.filter(pk=item_pk).exists())
        self.assertFalse(
            InventoryMovementLine.objects.filter(pk=line_pk).exists()
        )

    def test_world_purchase_creation_payment_does_not_block_delete(self):
        """A fully-paid World purchase can be undone with its creation payment.

        The payment is part of the creation batch (``origin=AUTO``) and cannot
        be reversed on its own, so it must be removed together with the
        operation instead of being treated as later payment activity.
        """
        op = self._world_purchase()
        op_pk = op.pk
        payment = op.payment_transactions.get()
        payment_pk = payment.pk
        self.assertEqual(payment.origin, Origin.AUTO)
        self.assertTrue(op.is_fully_settled)

        op.hard_delete(officer=self.officer, reason="wrong world purchase")

        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        self.assertFalse(Transaction.objects.filter(pk=payment_pk).exists())

    def test_world_purchase_with_received_stock_can_be_deleted(self):
        """Received movement lines are removed with the paid World purchase."""
        op = self._world_purchase(received_qty="5")
        op_pk = op.pk
        self.assertEqual(op.movement_lines.count(), 1)

        op.hard_delete(officer=self.officer, reason="wrong world purchase")

        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        self.assertFalse(
            InventoryMovementLine.objects.filter(operation_id=op_pk).exists()
        )

    # --- UI helper ---

    def test_can_be_hard_deleted_by(self):
        op = self._correction()
        other = make_officer(username="officer_hd_ui")
        self.assertTrue(op.can_be_hard_deleted_by(self.officer))
        self.assertFalse(op.can_be_hard_deleted_by(other))
        self._expire(op)
        self.assertFalse(op.can_be_hard_deleted_by(self.officer))


class OperationHardDeleteViewTests(TestCase):
    """POST flow of the hard-delete endpoint."""

    def setUp(self):
        self.client = Client()
        self.officer = make_officer(username="officer_hd_view")
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = Entity.create(EntityType.PROJECT, name="HD View Project")
        self.vendor = Entity.create(
            EntityType.PERSON, name="HD View Vendor", is_vendor=True
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            role=StakeholderRole.VENDOR,
            active=True,
        )
        self.operation = PurchaseOperation(
            source=self.project,
            destination=self.vendor,
            amount=Decimal("100.00"),
            operation_type=OperationType.PURCHASE,
            date=TODAY,
            description="purchase",
            officer=self.officer,
        )
        self.operation.save()
        self.url = reverse(
            "operation_hard_delete_view", kwargs={"pk": self.operation.pk}
        )

    def test_creating_officer_can_delete_via_view(self):
        self.client.login(username="officer_hd_view", password="testpass")
        response = self.client.post(self.url, {"reason": "typo"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse("entity_detail", kwargs={"pk": self.project.pk}),
        )
        self.assertFalse(
            Operation.objects.filter(pk=self.operation.pk).exists()
        )

    def test_other_officer_is_rejected_with_error(self):
        make_officer(username="officer_hd_view_other")
        self.client.login(username="officer_hd_view_other", password="testpass")
        response = self.client.post(self.url, {"reason": "typo"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse("operation_detail_view", kwargs={"pk": self.operation.pk}),
        )
        self.assertTrue(Operation.objects.filter(pk=self.operation.pk).exists())

    def test_expired_window_is_rejected_with_error(self):
        old = timezone.now() - timedelta(hours=25)
        DjangoQuerySet.update(
            Operation.objects.filter(pk=self.operation.pk), created_at=old
        )
        self.client.login(username="officer_hd_view", password="testpass")
        response = self.client.post(self.url, {"reason": "typo"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Operation.objects.filter(pk=self.operation.pk).exists())
