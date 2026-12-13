from datetime import date, datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.utils import timezone
from django.urls import reverse

from apps.app_adjustment.models import Adjustment, AdjustmentType
from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import InventoryMovementLine
from apps.app_inventory.tests.general import (
    make_entity,
    make_invoice_item,
    make_operation,
    make_product,
    make_product_template,
    make_project_entity,
    make_user,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CorrectionOperation,
    PurchaseOperation,
    WorkerAdvanceOperation,
)

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
LOCKED_DAY = TODAY - timedelta(days=2)  # on/before locked_through, after start
START = TODAY - timedelta(days=30)


class DownstreamEntryDateGuardTest(TestCase):
    """
    Payments, repayments, movements and adjustments dated on/before a party
    entity's ``locked_through`` date (or before its start date) must be
    rejected by the model-layer entry-date guard.
    """

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_cp", is_staff=True)
        self.world = Entity.create(EntityType.WORLD)
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = make_project_entity("ClosedGuard Farm")
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.worker = Entity.create(EntityType.PERSON, name="Worker", is_worker=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.worker,
            active=True,
            role=StakeholderRole.WORKER,
        )
        self.template = make_product_template("Calves")

        # Backdate every party's start so LOCKED_DAY is after the floor but
        # inside the lock zone, and lock the project's books through yesterday
        # (TODAY stays writable).
        past_start = timezone.make_aware(datetime.combine(START, datetime.min.time()))
        for entity in (self.project, self.vendor, self.worker):
            entity.start_date = past_start
            entity.save()
        self.project.locked_through = YESTERDAY
        self.project.save()

    def _fund_project(self, amount=Decimal("1000.00")):
        """Give the project balance via a system → project Correction Credit."""
        cc = CorrectionOperation(
            source=self.system,
            destination=self.project,
            amount=amount,
            date=TODAY,
            officer=self.officer,
            operation_type=OperationType.CORRECTION_CREDIT,
        )
        cc.save()

    # ------------------------------------------------------------------
    # Helper
    # ------------------------------------------------------------------

    def test_helper_detects_locked_and_floor(self):
        project = self.project
        # Inside the locked zone (including the lock date itself).
        with self.assertRaises(ValidationError):
            project.validate_writable_date(LOCKED_DAY)
        with self.assertRaises(ValidationError):
            project.validate_writable_date(YESTERDAY)
        # Today is after the lock and allowed.
        project.validate_writable_date(TODAY)
        # Before the entity start (floor) is rejected.
        with self.assertRaises(ValidationError):
            project.validate_writable_date(START - timedelta(days=1))
        # No date is a no-op, and virtual entities are exempt.
        project.validate_writable_date(None)
        self.world.validate_writable_date(START - timedelta(days=365))

    # ------------------------------------------------------------------
    # Payment / repayment
    # ------------------------------------------------------------------

    def test_payment_rejected_in_locked_zone(self):
        op = make_operation(
            source=self.project,
            destination=self.vendor,
            officer=self.officer,
            proxy_class=PurchaseOperation,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("500.00"),
        )
        with self.assertRaises(ValidationError):
            op.create_payment_transaction(
                amount=Decimal("10.00"), officer=self.officer, date=LOCKED_DAY
            )

    def test_repayment_rejected_in_locked_zone(self):
        self._fund_project()
        op = make_operation(
            source=self.project,
            destination=self.worker,
            officer=self.officer,
            proxy_class=WorkerAdvanceOperation,
            operation_type=OperationType.WORKER_ADVANCE,
            amount=Decimal("100.00"),
        )
        with self.assertRaises(ValidationError):
            op.create_repayment_transaction(
                amount=Decimal("10.00"), officer=self.officer, date=LOCKED_DAY
            )

    # ------------------------------------------------------------------
    # Movement (view)
    # ------------------------------------------------------------------

    def test_movement_rejected_in_locked_zone(self):
        op = make_operation(
            source=self.project,
            destination=self.vendor,
            officer=self.officer,
            proxy_class=PurchaseOperation,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("500.00"),
        )
        item = make_invoice_item(op, self.template, quantity=Decimal("5.00"))
        product = make_product(self.template, entity=self.project)
        item.products.add(product)

        self.client.login(username="officer_cp", password="testpass")
        url = reverse("create_purchase_movement", kwargs={"operation_pk": op.pk})
        self.client.post(
            url,
            {
                "date": LOCKED_DAY.isoformat(),
                "notes": "",
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-invoice_item": item.pk,
                "lines-0-quantity": "5.00",
            },
        )
        self.assertFalse(
            InventoryMovementLine.objects.filter(operation=op).exists(),
            "No movement line should be created in the locked zone",
        )

    # ------------------------------------------------------------------
    # Adjustment (view)
    # ------------------------------------------------------------------

    def test_adjustment_rejected_in_locked_zone(self):
        op = make_operation(
            source=self.project,
            destination=self.vendor,
            officer=self.officer,
            proxy_class=PurchaseOperation,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("500.00"),
        )
        url = reverse("record_accounting_adjustment", kwargs={"pk": op.pk})
        self.client.post(
            url,
            {
                "type": AdjustmentType.PURCHASE_DISCOUNT,
                "amount": "10.00",
                "reason": "test",
                "date": LOCKED_DAY.isoformat(),
            },
        )
        self.assertFalse(
            Adjustment.objects.filter(operation=op).exists(),
            "No adjustment should be created in the locked zone",
        )
