"""View tests for recording and reversing bad-debt write-offs."""

from datetime import date
from decimal import Decimal

from django.urls import reverse

from apps.app_entity.models import Entity, EntityType, StakeholderRole
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation, SaleOperation
from apps.app_operation.tests.base import (
    BaseOperationTestCase,
    make_stakeholder,
    make_worker,
    make_worker_advance,
)
from apps.app_settlement.models import ObligationSettlement, SettlementKind
from apps.app_settlement.tests.test_settlement_creation import make_disbursed_loan


class SettlementViewTest(BaseOperationTestCase):
    """End-to-end: the write-off form, its creation and its reversal."""

    def setUp(self):
        super().setUp()
        self.debtor = Entity.create(
            EntityType.PERSON, name="Defaulting Client", is_client=True
        )
        make_stakeholder(self.project, self.debtor, role=StakeholderRole.CLIENT)
        self.sale = SaleOperation(
            source=self.debtor,
            destination=self.project,
            amount=Decimal("1000.00"),
            operation_type=OperationType.SALE,
            date=date.today(),
            description="Credit sale",
            officer=self.officer,
        )
        self.sale.save()
        self.client.force_login(self.officer)

    def _url(self):
        return reverse("record_settlement", kwargs={"pk": self.sale.pk})

    def test_form_renders_for_a_sale(self):
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Write off")

    def test_post_creates_the_write_off(self):
        response = self.client.post(
            self._url(),
            {
                "amount": "600.00",
                "reason": "Client defaulted",
                "date": date.today().isoformat(),
            },
        )
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": self.sale.pk}),
        )
        settlement = ObligationSettlement.objects.get(operation=self.sale)
        self.assertEqual(settlement.amount, Decimal("600.0000"))
        self.assertEqual(settlement.reason, "Client defaulted")

    def test_post_above_remaining_is_rejected(self):
        response = self.client.post(
            self._url(),
            {
                "amount": "1000.01",
                "reason": "Too much",
                "date": date.today().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            ObligationSettlement.objects.filter(operation=self.sale).exists()
        )

    def test_post_requires_a_reason(self):
        response = self.client.post(
            self._url(),
            {
                "amount": "100.00",
                "reason": "",
                "date": date.today().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            ObligationSettlement.objects.filter(operation=self.sale).exists()
        )

    def test_unsupported_operation_redirects(self):
        vendor = Entity.create(EntityType.PERSON, name="Vendor", is_vendor=True)
        make_stakeholder(self.project, vendor, role=StakeholderRole.VENDOR)
        purchase = PurchaseOperation(
            source=self.project,
            destination=vendor,
            amount=Decimal("100.00"),
            operation_type=OperationType.PURCHASE,
            date=date.today(),
            description="Purchase",
            officer=self.officer,
        )
        purchase.save()

        response = self.client.get(
            reverse("record_settlement", kwargs={"pk": purchase.pk})
        )
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": purchase.pk}),
        )

    def test_worker_advance_write_off_page_renders(self):
        worker = make_worker(self.project, "Ali Worker")
        advance = make_worker_advance(
            self.project, worker, self.officer, Decimal("500.00")
        )
        response = self.client.get(
            reverse("record_settlement", kwargs={"pk": advance.pk})
        )
        self.assertEqual(response.status_code, 200)

    def test_loan_write_off_page_renders_and_post_creates(self):
        debtor = Entity.create(EntityType.PERSON, name="Debtor Person")
        loan = make_disbursed_loan(
            self.project, debtor, self.officer, Decimal("1000.00")
        )
        url = reverse("record_settlement", kwargs={"pk": loan.pk})

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            url,
            {
                "amount": "800.00",
                "reason": "Debtor defaulted",
                "date": date.today().isoformat(),
            },
        )
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": loan.pk}),
        )
        settlement = ObligationSettlement.objects.get(operation=loan)
        self.assertEqual(settlement.kind, SettlementKind.LOAN_BAD_DEBT_WRITE_OFF)
        self.assertEqual(settlement.amount, Decimal("800.0000"))

        loan.refresh_from_db()
        self.assertEqual(loan.amount_remaining_to_repay, Decimal("200.00"))

    def test_reverse_view_reverses_the_write_off(self):
        settlement = ObligationSettlement(
            operation=self.sale,
            kind=SettlementKind.SALE_BAD_DEBT_WRITE_OFF,
            amount=Decimal("600.00"),
            reason="Client defaulted",
            date=date.today(),
            officer=self.officer,
        )
        settlement.save()

        response = self.client.post(
            reverse("reverse_settlement", kwargs={"settlement_id": settlement.pk}),
            {"reversal_reason": "Debt recovered"},
        )
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": self.sale.pk}),
        )
        settlement.refresh_from_db()
        self.assertTrue(settlement.is_reversed)

    def test_detail_page_shows_the_write_off_section(self):
        response = self.client.get(
            reverse("operation_detail_view", kwargs={"pk": self.sale.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bad-debt write-offs")
