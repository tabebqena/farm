from datetime import date, datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_entity.models.category import FinancialCategory
from apps.app_inventory.models import InventoryMovementLine, ProductTemplate
from apps.app_inventory.tests.general import (
    make_commodity_template,
    make_invoice_item,
    make_operation,
    make_product,
    make_product_template,
    make_person_entity,
    make_project_entity,
    make_user,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    BirthOperation,
    CapitalValuationOperation,
    ConsumptionOperation,
    DeathOperation,
    ExpenseOperation,
    PurchaseOperation,
    SaleOperation,
    StockTransferOperation,
)
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType

from . import reporting


class ReportBaseTestCase(TestCase):
    """Shared world: world / project / person / client / vendor + an officer."""

    @classmethod
    def setUpTestData(cls):
        cls.officer = make_user(username="report_officer", is_staff=True)
        cls.world = Entity.create(EntityType.WORLD)
        cls.project = make_project_entity("Farm Project")
        cls.person = make_person_entity("Ali Person")
        cls.client_entity = make_person_entity("Client Person", is_client=True)
        cls.vendor = make_person_entity("Vendor Person", is_vendor=True)

    def _tx(self, source, target, tx_type, amount, *, date=None, reversal_of=None):
        return Transaction.objects.create(
            source=source,
            target=target,
            type=tx_type,
            amount=Decimal(str(amount)),
            officer=self.officer,
            description="report test tx",
            date=date or timezone.now(),
            document=self.project,
            reversal_of=reversal_of,
        )


class IncomeStatementReportingTest(ReportBaseTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.system = Entity.create(EntityType.SYSTEM)
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )

    def _stock(self, qty=Decimal("1"), price=Decimal("100.00"), template=None):
        template = template or make_product_template()
        purchase = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=qty * price,
        )
        item = make_invoice_item(purchase, template, qty, price)
        product = make_product(
            template, unit_price=price, quantity=int(qty), entity=self.project
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _sale(self, product, qty, price):
        op = make_operation(
            self.client_entity,
            self.project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=qty * price,
        )
        item = make_invoice_item(op, product.product_template, qty, price)
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return op

    def _consume(self, product):
        op = make_operation(
            self.project,
            self.system,
            self.officer,
            ConsumptionOperation,
            OperationType.CONSUMPTION,
            amount=product.unit_price,
        )
        item = make_invoice_item(
            op, product.product_template, Decimal("1"), product.unit_price
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("1"),
            date=date.today(),
            officer=self.officer,
        )
        return op

    def test_multi_step_buckets(self):
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_ISSUANCE, "60.00")
        self._tx(self.project, self.world, TransactionType.EXPENSE_ISSUANCE, "20.00")
        self._tx(self.project, self.client_entity, TransactionType.SALE_BAD_DEBT_WRITE_OFF, "5.00")

        stmt = reporting.income_statement(self.project)
        self.assertEqual(stmt["revenue_total"], Decimal("100.00"))
        self.assertEqual(stmt["revenue"][TransactionType.SALE_ISSUANCE], Decimal("100.00"))
        # A stock purchase is inventory, not an expense; COGS is zero until sold.
        self.assertEqual(stmt["cogs"], Decimal("0.00"))
        self.assertEqual(stmt["gross_profit"], Decimal("100.00"))
        self.assertNotIn(TransactionType.PURCHASE_ISSUANCE, stmt["operating_expenses"])
        self.assertEqual(
            stmt["operating_expenses"][TransactionType.EXPENSE_ISSUANCE],
            Decimal("20.00"),
        )
        self.assertEqual(
            stmt["operating_expenses"][TransactionType.SALE_BAD_DEBT_WRITE_OFF],
            Decimal("5.00"),
        )
        self.assertEqual(stmt["operating_expenses_total"], Decimal("25.00"))
        self.assertEqual(stmt["operating_profit"], Decimal("75.00"))
        self.assertEqual(stmt["net"], Decimal("75.00"))

    def test_purchase_becomes_cogs_only_when_sold(self):
        product = self._stock(price=Decimal("100.00"))
        before = reporting.income_statement(self.project)
        self.assertEqual(before["revenue_total"], Decimal("0.00"))
        self.assertEqual(before["cogs"], Decimal("0.00"))
        self.assertEqual(before["net"], Decimal("0.00"))

        self._sale(product, Decimal("1"), Decimal("300.00"))
        after = reporting.income_statement(self.project)
        self.assertEqual(after["revenue_total"], Decimal("300.00"))
        self.assertEqual(after["cogs"], Decimal("100.00"))
        self.assertEqual(after["gross_profit"], Decimal("200.00"))
        self.assertEqual(after["net"], Decimal("200.00"))

    def test_consumed_feed_is_operating_expense_at_consumption(self):
        template = make_commodity_template("Concentrated Feed")
        product = self._stock(price=Decimal("40.00"), template=template)
        before = reporting.income_statement(self.project)
        self.assertEqual(before["net"], Decimal("0.00"))
        self.assertEqual(before["consumption"], Decimal("0.00"))

        self._consume(product)
        after = reporting.income_statement(self.project)
        self.assertEqual(after["consumption"], Decimal("40.00"))
        self.assertEqual(after["operating_expenses_total"], Decimal("40.00"))
        self.assertEqual(after["operating_profit"], Decimal("-40.00"))
        self.assertEqual(after["net"], Decimal("-40.00"))
        # Current result stays equal to IS net + biological changes.
        current = reporting.current_result(self.project)
        self.assertEqual(current["total"], Decimal("-40.00"))
        self.assertEqual(reporting.biological_changes(self.project)["total"], Decimal("0.00"))

    def test_reversal_cancels_sale_revenue(self):
        original = self._tx(
            self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00"
        )
        self._tx(
            self.project,
            self.client_entity,
            TransactionType.SALE_ISSUANCE,
            "100.00",
            reversal_of=original,
        )
        stmt = reporting.income_statement(self.project)
        self.assertEqual(stmt["revenue_total"], Decimal("0.00"))
        self.assertEqual(stmt["net"], Decimal("0.00"))

    def test_decreases_recorded_against_operation_direction(self):
        """Decrease adjustments flow reversed (target pays source), as the
        system records them: sale returns project->client, purchase
        discounts vendor->project, expense rebates world->project."""
        # Sales: gross 100 + increase 10 - decrease 5 = 105 revenue.
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        self._tx(self.client_entity, self.project, TransactionType.SALE_ADJUSTMENT_INCREASE, "10.00")
        self._tx(self.project, self.client_entity, TransactionType.SALE_ADJUSTMENT_DECREASE, "5.00")
        # Purchases: buyer-side adjustments are inventory cost, not expense.
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_ISSUANCE, "60.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_ADJUSTMENT_INCREASE, "6.00")
        self._tx(self.vendor, self.project, TransactionType.PURCHASE_ADJUSTMENT_DECREASE, "4.00")
        # Expenses: gross 20 + increase 2 - decrease 3 = 19 expense.
        self._tx(self.project, self.world, TransactionType.EXPENSE_ISSUANCE, "20.00")
        self._tx(self.project, self.world, TransactionType.EXPENSE_ADJUSTMENT_INCREASE, "2.00")
        self._tx(self.world, self.project, TransactionType.EXPENSE_ADJUSTMENT_DECREASE, "3.00")

        stmt = reporting.income_statement(self.project)
        self.assertEqual(stmt["revenue_total"], Decimal("105.00"))
        self.assertEqual(
            stmt["revenue_decrease"][TransactionType.SALE_ADJUSTMENT_DECREASE],
            Decimal("5.00"),
        )
        self.assertEqual(stmt["operating_expenses_total"], Decimal("19.00"))
        self.assertEqual(
            stmt["operating_expenses_decrease"][TransactionType.EXPENSE_ADJUSTMENT_DECREASE],
            Decimal("3.00"),
        )
        self.assertEqual(stmt["net"], Decimal("86.00"))

    def test_reversed_decrease_cancels_in_its_bucket(self):
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        decrease = self._tx(
            self.project, self.client_entity,
            TransactionType.SALE_ADJUSTMENT_DECREASE, "30.00",
        )
        # Reversal rows swap source/target (mirror-image counter-entry).
        self._tx(
            self.client_entity, self.project,
            TransactionType.SALE_ADJUSTMENT_DECREASE, "30.00",
            reversal_of=decrease,
        )
        stmt = reporting.income_statement(self.project)
        self.assertEqual(stmt["revenue_total"], Decimal("100.00"))
        self.assertEqual(stmt["net"], Decimal("100.00"))

    def test_corrections_are_other_adjustments(self):
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        self._tx(self.system, self.project, TransactionType.CORRECTION_CREDIT_ISSUANCE, "10.00")
        self._tx(self.project, self.system, TransactionType.CORRECTION_DEBIT_ISSUANCE, "4.00")

        stmt = reporting.income_statement(self.project)
        self.assertEqual(stmt["revenue_total"], Decimal("100.00"))
        self.assertEqual(stmt["operating_profit"], Decimal("100.00"))
        self.assertEqual(
            stmt["other_income"][TransactionType.CORRECTION_CREDIT_ISSUANCE],
            Decimal("10.00"),
        )
        self.assertEqual(
            stmt["other_expense"][TransactionType.CORRECTION_DEBIT_ISSUANCE],
            Decimal("4.00"),
        )
        self.assertEqual(stmt["other_total"], Decimal("6.00"))
        self.assertEqual(stmt["net"], Decimal("106.00"))

    def test_internal_stock_transfer_is_memo_only(self):
        receiver = Entity.create(EntityType.PROJECT, name="Receiver Project", is_internal=True)
        template = make_commodity_template("Hay")
        product = make_product(template, unit_price=Decimal("10.00"), quantity=1, entity=self.project)
        purchase = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("10.00"),
        )
        purchase_item = make_invoice_item(purchase, template, Decimal("1"), Decimal("10.00"))
        product.invoice_items.add(purchase_item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=purchase_item,
            product=product,
            quantity=Decimal("1"),
            date=date.today(),
            officer=self.officer,
        )

        transfer = make_operation(
            self.project,
            receiver,
            self.officer,
            StockTransferOperation,
            OperationType.STOCK_TRANSFER,
            amount=Decimal("10.00"),
        )
        transfer_item = make_invoice_item(transfer, template, Decimal("1"), Decimal("10.00"))
        product.invoice_items.add(transfer_item)
        received_product = make_product(
            template, unit_price=Decimal("10.00"), quantity=1, entity=receiver
        )
        received_product.invoice_items.add(transfer_item)
        InventoryMovementLine.objects.create(
            operation=transfer,
            invoice_item=transfer_item,
            product=product,
            quantity=Decimal("1"),
            date=date.today(),
            officer=self.officer,
        )
        InventoryMovementLine.objects.create(
            operation=transfer,
            invoice_item=transfer_item,
            product=received_product,
            quantity=Decimal("1"),
            date=date.today(),
            officer=self.officer,
        )

        donor = reporting.income_statement(self.project)
        self.assertEqual(donor["revenue_total"], Decimal("0.00"))
        self.assertEqual(donor["net"], Decimal("0.00"))
        self.assertEqual(donor["transfers"]["sent"]["quantity"], Decimal("1"))
        self.assertEqual(donor["transfers"]["sent"]["value"], Decimal("10.00"))
        self.assertEqual(donor["transfers"]["received"]["quantity"], Decimal("0"))

        recipient = reporting.income_statement(receiver)
        self.assertEqual(recipient["revenue_total"], Decimal("0.00"))
        self.assertEqual(recipient["net"], Decimal("0.00"))
        self.assertEqual(recipient["transfers"]["received"]["quantity"], Decimal("1"))
        self.assertEqual(recipient["transfers"]["received"]["value"], Decimal("10.00"))
        self.assertEqual(recipient["transfers"]["sent"]["quantity"], Decimal("0"))

    def test_date_range_bounds_are_inclusive(self):
        """Transactions on the start/end dates count; outside them they do not."""
        past_start = timezone.make_aware(
            datetime.combine(date.today() - timedelta(days=30), datetime.min.time())
        )
        self.project.start_date = past_start
        self.project.save()
        self.client_entity.start_date = past_start
        self.client_entity.save()
        yesterday = timezone.now() - timedelta(days=1)
        self._tx(
            self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "70.00",
            date=yesterday,
        )

        from_today = reporting.income_statement(self.project, start=date.today())
        self.assertEqual(from_today["net"], Decimal("0.00"))
        through_yesterday = reporting.income_statement(
            self.project, end=date.today() - timedelta(days=1)
        )
        self.assertEqual(through_yesterday["net"], Decimal("70.00"))


class BalanceSheetReportingTest(ReportBaseTestCase):
    def test_reconciliation(self):
        self._tx(self.person, self.project, TransactionType.PROJECT_FUNDING_PAYMENT, "1000.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_ISSUANCE, "300.00")
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "200.00")

        stmt = reporting.balance_sheet(self.project)
        self.assertEqual(stmt["cash"], Decimal("1000.00"))
        self.assertEqual(stmt["receivables"], Decimal("200.00"))
        self.assertEqual(stmt["inventory"], Decimal("0.00"))
        self.assertEqual(stmt["payables"], Decimal("300.00"))
        self.assertEqual(stmt["assets"], Decimal("1200.00"))
        self.assertEqual(stmt["liabilities"], Decimal("300.00"))
        self.assertEqual(stmt["equity"], Decimal("900.00"))
        self.assertEqual(stmt["equity"], stmt["assets"] - stmt["liabilities"])

    def test_inventory_included_in_assets(self):
        template = make_product_template("Calves")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        op = make_operation(self.project, self.vendor, self.officer)
        item = make_invoice_item(op, template, Decimal("5"), Decimal("100"))
        product = make_product(template, unit_price=Decimal("100"), quantity=5, entity=self.project)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("5"),
            date=date.today(),
            officer=self.officer,
        )
        stmt = reporting.balance_sheet(self.project)
        self.assertEqual(stmt["inventory"], Decimal("500.00"))
        self.assertEqual(stmt["assets"], stmt["cash"] + stmt["receivables"] + stmt["inventory"])

    def test_balance_sheet_reports_its_as_of_date(self):
        self.assertEqual(reporting.balance_sheet(self.project)["as_of"], date.today())
        past = date.today() - timedelta(days=30)
        self.assertEqual(reporting.balance_sheet(self.project, past)["as_of"], past)


class CashFlowReportingTest(ReportBaseTestCase):
    def test_activity_split(self):
        self._tx(self.person, self.project, TransactionType.PROJECT_FUNDING_PAYMENT, "1000.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_PAYMENT, "300.00")

        stmt = reporting.cash_flow(self.project)
        self.assertEqual(stmt["opening"], Decimal("0.00"))
        self.assertEqual(stmt["operating"]["in"], Decimal("0.00"))
        self.assertEqual(stmt["operating"]["out"], Decimal("300.00"))
        self.assertEqual(stmt["operating"]["net"], Decimal("-300.00"))
        self.assertEqual(stmt["financing"]["in"], Decimal("1000.00"))
        self.assertEqual(stmt["financing"]["net"], Decimal("1000.00"))
        self.assertEqual(stmt["investing"]["net"], Decimal("0.00"))
        self.assertEqual(stmt["closing"], Decimal("700.00"))
        self.assertEqual(stmt["closing"], self.project.balance)


class EquityReportingTest(ReportBaseTestCase):
    def test_person_equity(self):
        self._tx(self.world, self.person, TransactionType.CASH_INJECTION_PAYMENT, "500.00")
        self._tx(self.person, self.world, TransactionType.CAPITAL_WITHDRAWAL_PAYMENT, "100.00")

        stmt = reporting.equity(self.person)
        self.assertFalse(stmt["is_project"])
        self.assertEqual(stmt["opening"], Decimal("0.00"))
        self.assertEqual(stmt["contributions"], Decimal("500.00"))
        self.assertEqual(stmt["withdrawals"], Decimal("100.00"))
        self.assertEqual(stmt["closing"], Decimal("400.00"))
        self.assertEqual(stmt["closing"], self.person.balance)

    def test_project_equity(self):
        self._tx(self.person, self.project, TransactionType.PROJECT_FUNDING_PAYMENT, "1000.00")
        self._tx(self.project, self.person, TransactionType.PROJECT_REFUND_ISSUANCE, "200.00")
        self._tx(self.project, self.person, TransactionType.PROJECT_REFUND_PAYMENT, "200.00")

        stmt = reporting.equity(self.project)
        self.assertTrue(stmt["is_project"])
        self.assertEqual(stmt["opening"], Decimal("0.00"))
        self.assertEqual(stmt["contributed_capital"], Decimal("800.00"))
        self.assertEqual(stmt["retained_earnings"], Decimal("0.00"))
        self.assertEqual(stmt["closing"], Decimal("800.00"))
        self.assertEqual(
            stmt["closing"],
            reporting.balance_sheet(self.project)["equity"],
        )


class ReportsHubViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)

    def test_project_hub_lists_all_statements(self):
        resp = self.client.get(reverse("report_hub", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Income Statement")
        self.assertContains(resp, "Biological & Valuation Changes")
        self.assertContains(resp, "Current Profit & Loss")
        self.assertContains(resp, "Balance Sheet")
        self.assertContains(resp, "Cash Flow")
        self.assertContains(resp, "Equity")

    def test_person_hub_lists_only_person_reports(self):
        resp = self.client.get(reverse("report_hub", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Cash Flow")
        self.assertNotContains(resp, "Income Statement")
        self.assertNotContains(resp, "Biological & Valuation Changes")
        self.assertNotContains(resp, "Current Profit & Loss")
        self.assertNotContains(resp, "Balance Sheet")

    def test_missing_entity_returns_404(self):
        resp = self.client.get(reverse("report_hub", args=[999999]))
        self.assertEqual(resp.status_code, 404)

    def test_unauthenticated_redirect(self):
        self.client.logout()
        resp = self.client.get(reverse("report_hub", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 302)


class IncomeStatementViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")

    def test_project_income_statement_renders(self):
        resp = self.client.get(reverse("income_statement", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["statement"]["net"], Decimal("100.00"))
        self.assertContains(resp, "Net Profit / (Loss)")
        self.assertContains(resp, "Gross Profit")
        self.assertContains(resp, "Operating Profit")
        self.assertContains(resp, "Cost of Goods Sold")
        # The stock-inclusive result lives in its own report.
        self.assertContains(resp, "Current Profit & Loss")
        self.assertContains(resp, "Biological & Valuation Changes")

    def test_person_income_statement_forbidden(self):
        resp = self.client.get(reverse("income_statement", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_range_scoping(self):
        resp = self.client.get(
            reverse("income_statement", args=[self.project.pk]),
            {"start": date.today().isoformat(), "end": date.today().isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["start_date"], date.today())
        self.assertEqual(resp.context["end_date"], date.today())

    def test_invalid_range_falls_back_to_all_time(self):
        resp = self.client.get(
            reverse("income_statement", args=[self.project.pk]),
            {"start": "not-a-date"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context["start_date"])

    def test_human_labels_and_drill_downs_apply_type_and_range(self):
        self._tx(self.project, self.world, TransactionType.EXPENSE_ISSUANCE, "20.00")
        start = date.today() - timedelta(days=30)
        end = date.today()
        resp = self.client.get(
            reverse("income_statement", args=[self.project.pk]),
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        # Human-readable type labels, not raw enum keys.
        self.assertContains(resp, "Sale — obligation")
        self.assertContains(resp, "Expense — obligation")
        self.assertNotContains(resp, "sale_issuance")
        # Accrual basis is stated on the total and in the footnote.
        self.assertContains(resp, "Net Profit / (Loss) (accrual)")
        self.assertContains(resp, "counted when they arise")
        # Each line links to the operations behind it, same type + range.
        self.assertContains(resp, "types=SALE")
        self.assertContains(resp, "types=EXPENSE")
        self.assertContains(resp, f"date_from={start.isoformat()}")
        self.assertContains(resp, f"date_to={end.isoformat()}")
        # Biological changes are linked, not covered by this statement.
        self.assertContains(resp, "not covered by this statement")
        self.assertContains(
            resp,
            reverse("biological_changes", args=[self.project.pk]),
        )

    def test_print_header_keeps_title_outside_no_print(self):
        resp = self.client.get(reverse("income_statement", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        # The identifying header (title/entity/period) prints; only the
        # controls carry no-print.
        self.assertNotContains(resp, "pb-3 border-bottom no-print")
        self.assertContains(resp, "align-items-center no-print")


class CurrentResultViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)

    def test_project_current_result_renders(self):
        resp = self.client.get(reverse("current_result", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Current Profit / (Loss) incl. unsold stock")
        self.assertContains(resp, "Since project start")
        self.assertEqual(resp.context["current"]["total"], Decimal("0.00"))

    def test_person_current_result_forbidden(self):
        resp = self.client.get(reverse("current_result", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_range_scoping(self):
        resp = self.client.get(
            reverse("current_result", args=[self.project.pk]),
            {"start": date.today().isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["start_date"], date.today())

    def test_inverted_range_falls_back_to_all_time(self):
        resp = self.client.get(
            reverse("current_result", args=[self.project.pk]),
            {
                "start": date.today().isoformat(),
                "end": (date.today() - timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context["start_date"])

    def test_range_shows_stock_bounds_with_as_of_links(self):
        start = date.today() - timedelta(days=60)
        end = date.today() - timedelta(days=30)
        resp = self.client.get(
            reverse("current_result", args=[self.project.pk]),
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.context["current"]["inventory_start_date"],
            start - timedelta(days=1),
        )
        self.assertEqual(resp.context["current"]["inventory_end_date"], end)
        self.assertContains(resp, "Stock value at the start of the range")
        self.assertContains(resp, "Stock value at the end of the range")
        self.assertContains(
            resp, f"as_of={(start - timedelta(days=1)).isoformat()}"
        )
        self.assertContains(resp, f"as_of={end.isoformat()}")
        # Lifetime card shows its opening stock and is explained as to-today.
        self.assertContains(resp, "Stock value at project start")
        self.assertContains(resp, "always runs to today")


class BalanceSheetViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)
        self._tx(self.person, self.project, TransactionType.PROJECT_FUNDING_PAYMENT, "1000.00")
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "200.00")

    def test_renders_and_reconciles(self):
        resp = self.client.get(reverse("balance_sheet", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        stmt = resp.context["statement"]
        self.assertEqual(stmt["equity"], stmt["assets"] - stmt["liabilities"])
        self.assertContains(resp, "Total Assets = Total Liabilities + Total Equity")

    def test_drill_down_links(self):
        resp = self.client.get(reverse("balance_sheet", args=[self.project.pk]))
        self.assertContains(resp, reverse("entity_payables_list", args=[self.project.pk]))
        self.assertContains(resp, reverse("entity_receivables_list", args=[self.project.pk]))
        self.assertContains(resp, reverse("entity_payment_transactions_list", args=[self.project.pk]))
        self.assertContains(resp, reverse("stock_detail", args=[self.project.pk]))

    def test_past_end_drill_downs_carry_as_of_date(self):
        end = date.today() - timedelta(days=30)
        resp = self.client.get(
            reverse("balance_sheet", args=[self.project.pk]),
            {
                "start": (end - timedelta(days=30)).isoformat(),
                "end": end.isoformat(),
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["statement"]["as_of"], end)
        links = resp.context["links"]
        for key in ("payables", "receivables", "inventory"):
            self.assertTrue(
                links[key].endswith(f"?as_of={end.isoformat()}"), links[key]
            )
        self.assertTrue(links["cash"].endswith(f"?end={end.isoformat()}"))
        self.assertContains(resp, f"Position as of {end.isoformat()}")
        self.assertContains(resp, "not market value")


class CashFlowViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)
        self._tx(self.person, self.project, TransactionType.PROJECT_FUNDING_PAYMENT, "1000.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_PAYMENT, "300.00")

    def test_cash_flow_renders(self):
        resp = self.client.get(reverse("cash_flow", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["statement"]["closing"], Decimal("700.00"))
        self.assertContains(resp, "Ending cash")

    def test_person_cash_flow_renders(self):
        resp = self.client.get(reverse("cash_flow", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_beginning_and_ending_links_respect_range(self):
        start = date.today() - timedelta(days=10)
        end = date.today() - timedelta(days=5)
        resp = self.client.get(
            reverse("cash_flow", args=[self.project.pk]),
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(
            resp.context["beginning_url"].endswith(
                f"?end={(start - timedelta(days=1)).isoformat()}"
            )
        )
        self.assertTrue(
            resp.context["ending_url"].endswith(f"?end={end.isoformat()}")
        )
        self.assertContains(resp, "Cash basis: only payment transactions")
        self.assertContains(resp, "currently $0")


class EquityStatementViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)
        self._tx(self.world, self.person, TransactionType.CASH_INJECTION_PAYMENT, "500.00")

    def test_person_equity_renders(self):
        resp = self.client.get(reverse("equity_statement", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["statement"]["closing"], Decimal("500.00"))
        self.assertContains(resp, "Equity at end of the selected range")

    def test_project_equity_renders(self):
        resp = self.client.get(reverse("equity_statement", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_project_equity_explains_other_changes_and_links(self):
        resp = self.client.get(reverse("equity_statement", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Other changes (balancing difference)")
        self.assertContains(resp, "not share capital")
        self.assertContains(resp, "(realized, income statement)")
        self.assertContains(
            resp, reverse("balance_sheet", args=[self.project.pk])
        )

    def test_person_equity_explains_other_changes_without_balance_sheet(self):
        resp = self.client.get(reverse("equity_statement", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "simply the fund balance")
        self.assertNotContains(
            resp, reverse("balance_sheet", args=[self.person.pk])
        )


class PaymentTransactionsTypeFilterTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_PAYMENT, "50.00")
        self._tx(self.project, self.world, TransactionType.EXPENSE_PAYMENT, "30.00")

    def test_type_filter_limits_rows(self):
        resp = self.client.get(
            reverse("entity_payment_transactions_list", args=[self.project.pk]),
            {"type": TransactionType.PURCHASE_PAYMENT},
        )
        self.assertEqual(resp.status_code, 200)
        txs = resp.context["transactions"]
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0].type, TransactionType.PURCHASE_PAYMENT)


class CurrentResultReportingTest(ReportBaseTestCase):
    """``current_result`` / ``lifetime_result`` — realized P&L plus stock."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.system = Entity.create(EntityType.SYSTEM)
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )

    def _stock(self, qty=Decimal("1"), price=Decimal("100.00"), template=None):
        template = template or make_product_template()
        purchase = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=qty * price,
        )
        item = make_invoice_item(purchase, template, qty, price)
        product = make_product(
            template, unit_price=price, quantity=int(qty), entity=self.project
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _gain(self, product, amount):
        op = make_operation(
            self.system,
            self.project,
            self.officer,
            CapitalValuationOperation,
            OperationType.CAPITAL_GAIN,
            amount=amount,
        )
        op.add_valuation(product=product, amount=amount, officer=self.officer)
        return op

    def _sale(self, product, qty, price):
        op = make_operation(
            self.client_entity,
            self.project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=qty * price,
        )
        item = make_invoice_item(op, product.product_template, qty, price)
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return op

    def test_purchase_is_neutral_before_sale(self):
        self._stock()
        current = reporting.current_result(self.project)
        self.assertEqual(current["net_income"], Decimal("0.00"))
        self.assertEqual(current["biological_changes"], Decimal("0.00"))
        self.assertEqual(current["inventory_change"], Decimal("100.00"))
        self.assertEqual(current["total"], Decimal("0.00"))

    def test_revaluation_is_unrealized_until_sold(self):
        product = self._stock()
        self._gain(product, Decimal("50.00"))
        current = reporting.current_result(self.project)
        self.assertEqual(current["net_income"], Decimal("0.00"))
        self.assertEqual(current["biological_changes"], Decimal("50.00"))
        self.assertEqual(current["inventory_change"], Decimal("150.00"))
        self.assertEqual(current["total"], Decimal("50.00"))

    def test_sale_realizes_margin_and_clears_stock(self):
        product = self._stock()
        self._gain(product, Decimal("50.00"))
        self._sale(product, Decimal("1"), Decimal("300.00"))

        current = reporting.current_result(self.project)
        self.assertEqual(current["net_income"], Decimal("200.00"))
        self.assertEqual(current["biological_changes"], Decimal("0.00"))
        self.assertEqual(current["inventory_change"], Decimal("0.00"))
        self.assertEqual(current["total"], Decimal("200.00"))

        lifetime = reporting.lifetime_result(self.project)
        self.assertEqual(lifetime["total"], Decimal("200.00"))

    def test_current_result_reconciles_with_income_statement_and_biological(self):
        product = self._stock()
        self._gain(product, Decimal("50.00"))
        self._sale(product, Decimal("1"), Decimal("300.00"))

        current = reporting.current_result(self.project)
        income = reporting.income_statement(self.project)
        biological = reporting.biological_changes(self.project)
        self.assertEqual(
            current["total"],
            income["net"] + biological["total"],
        )

    def test_person_has_no_current_result(self):
        self.assertIsNone(reporting.lifetime_result(self.person))

    def test_inventory_bound_dates_are_reported(self):
        start = date.today() - timedelta(days=10)
        end = date.today() - timedelta(days=5)
        current = reporting.current_result(self.project, start=start, end=end)
        self.assertEqual(
            current["inventory_start_date"], start - timedelta(days=1)
        )
        self.assertEqual(current["inventory_end_date"], end)
        all_time = reporting.current_result(self.project)
        self.assertIsNone(all_time["inventory_start_date"])
        self.assertEqual(all_time["inventory_end_date"], date.today())
        self.assertIsNotNone(reporting.lifetime_result(self.project)["opening_date"])


class BiologicalChangesReportingTest(ReportBaseTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.system = Entity.create(EntityType.SYSTEM)
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )

    def _stock(self, qty=Decimal("1"), price=Decimal("100.00"), template=None):
        template = template or make_product_template()
        purchase = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=qty * price,
        )
        item = make_invoice_item(purchase, template, qty, price)
        product = make_product(
            template, unit_price=price, quantity=int(qty), entity=self.project
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _birth(self, price=Decimal("80.00")):
        template = make_product_template()
        birth = make_operation(
            self.system,
            self.project,
            self.officer,
            BirthOperation,
            OperationType.BIRTH,
            amount=price,
        )
        item = make_invoice_item(birth, template, Decimal("1"), price)
        product = make_product(template, unit_price=price, quantity=1, entity=self.project)
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=birth,
            invoice_item=item,
            product=product,
            quantity=Decimal("1"),
            date=date.today(),
            officer=self.officer,
        )
        return birth, product

    def _terminal(self, product, proxy_class, op_type):
        op = make_operation(
            self.project,
            self.system,
            self.officer,
            proxy_class,
            op_type,
            amount=product.unit_price,
        )
        item = make_invoice_item(
            op, product.product_template, Decimal("1"), product.unit_price
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("1"),
            date=date.today(),
            officer=self.officer,
        )
        return op

    def _gain(self, product, amount):
        op = make_operation(
            self.system,
            self.project,
            self.officer,
            CapitalValuationOperation,
            OperationType.CAPITAL_GAIN,
            amount=amount,
        )
        op.add_valuation(product=product, amount=amount, officer=self.officer)
        return op

    def _sale(self, product, qty, price):
        op = make_operation(
            self.client_entity,
            self.project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=qty * price,
        )
        item = make_invoice_item(op, product.product_template, qty, price)
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return op

    def test_purchase_is_not_a_biological_change(self):
        self._stock()
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["total"], Decimal("0.00"))

    def test_birth_is_reported_and_not_income(self):
        self._birth(price=Decimal("80.00"))
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["births"]["quantity"], Decimal("1"))
        self.assertEqual(biological["births"]["value"], Decimal("80.00"))
        self.assertEqual(biological["births"]["effect"], Decimal("80.00"))
        self.assertEqual(biological["total"], Decimal("80.00"))
        self.assertEqual(reporting.income_statement(self.project)["net"], Decimal("0.00"))

    def test_death_is_reported_as_reduction(self):
        product = self._stock(price=Decimal("100.00"))
        self._terminal(product, DeathOperation, OperationType.DEATH)
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["deaths"]["quantity"], Decimal("1"))
        self.assertEqual(biological["deaths"]["value"], Decimal("100.00"))
        self.assertEqual(biological["deaths"]["effect"], Decimal("-100.00"))
        self.assertEqual(biological["total"], Decimal("-100.00"))

    def test_consumption_is_reported_in_income_statement_not_biological(self):
        template = make_commodity_template("Concentrated Feed")
        product = self._stock(price=Decimal("40.00"), template=template)
        self._terminal(product, ConsumptionOperation, OperationType.CONSUMPTION)
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["total"], Decimal("0.00"))
        income = reporting.income_statement(self.project)
        self.assertEqual(income["consumption"], Decimal("40.00"))
        self.assertEqual(income["net"], Decimal("-40.00"))

    def test_capital_valuation_change_is_reported(self):
        product = self._stock(price=Decimal("100.00"))
        self._gain(product, Decimal("50.00"))
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["capital_change"]["value"], Decimal("50.00"))
        self.assertEqual(biological["total"], Decimal("50.00"))

    def test_capital_valuation_is_released_on_sale(self):
        product = self._stock(price=Decimal("100.00"))
        self._gain(product, Decimal("50.00"))
        self._sale(product, Decimal("1"), Decimal("300.00"))
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["capital_change"]["value"], Decimal("0.00"))
        self.assertEqual(biological["total"], Decimal("0.00"))
        income = reporting.income_statement(self.project)
        self.assertEqual(income["net"], Decimal("200.00"))
        current = reporting.current_result(self.project)
        self.assertEqual(current["total"], Decimal("200.00"))

    def test_reversed_birth_cancels(self):
        birth, _product = self._birth(price=Decimal("80.00"))
        line = birth.movement_lines.get(reversal_of__isnull=True)
        line.reverse(self.officer, date=date.today())
        biological = reporting.biological_changes(self.project)
        self.assertEqual(biological["births"]["quantity"], Decimal("0"))
        self.assertEqual(biological["total"], Decimal("0.00"))


class BiologicalChangesViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)

    def test_project_biological_changes_renders(self):
        resp = self.client.get(reverse("biological_changes", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Biological & Valuation Changes")
        self.assertContains(resp, "Births")
        self.assertContains(resp, "Deaths")
        self.assertNotContains(resp, "Consumption")
        self.assertContains(resp, "Capital valuation change")
        self.assertContains(resp, "Not covered by the income statement")
        self.assertContains(resp, "not covered by the Income Statement")
        self.assertContains(resp, reverse("income_statement", args=[self.project.pk]))
        self.assertContains(resp, reverse("current_result", args=[self.project.pk]))

    def test_person_biological_changes_forbidden(self):
        resp = self.client.get(reverse("biological_changes", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_links_carry_type_and_range(self):
        start = date.today() - timedelta(days=30)
        end = date.today()
        resp = self.client.get(
            reverse("biological_changes", args=[self.project.pk]),
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "types=BIRTH")
        self.assertContains(resp, "types=DEATH")
        self.assertContains(resp, "types=CAPITAL_GAIN")
        self.assertContains(resp, f"date_from={start.isoformat()}")
        self.assertContains(resp, f"date_to={end.isoformat()}")


class SoldAnimalFixtureMixin:
    """Build four 100-cost animals, sell two at 300, consume 400, expense 200."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.system = Entity.create(EntityType.SYSTEM)
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        Stakeholder.objects.create(
            parent=cls.project,
            target=cls.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        cls.animal_template = make_product_template("Calves")
        cls.animals = []
        purchase = make_operation(
            cls.project,
            cls.vendor,
            cls.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("400.00"),
        )
        purchase_item = make_invoice_item(
            purchase, cls.animal_template, Decimal("4"), Decimal("100.00")
        )
        for _ in range(4):
            product = make_product(
                cls.animal_template,
                unit_price=Decimal("100.00"),
                quantity=1,
                entity=cls.project,
            )
            product.invoice_items.add(purchase_item)
            InventoryMovementLine.objects.create(
                operation=purchase,
                invoice_item=purchase_item,
                product=product,
                quantity=Decimal("1.00"),
                date=date.today(),
                officer=cls.officer,
            )
            cls.animals.append(product)

        cls.sale = make_operation(
            cls.client_entity,
            cls.project,
            cls.officer,
            SaleOperation,
            OperationType.SALE,
            amount=Decimal("600.00"),
        )
        cls.sale_lines = []
        cls.sale_items = []
        for product in cls.animals[:2]:
            sale_item = make_invoice_item(
                cls.sale, cls.animal_template, Decimal("1"), Decimal("300.00")
            )
            cls.sale_items.append(sale_item)
            product.invoice_items.add(sale_item)
            cls.sale_lines.append(
                InventoryMovementLine.objects.create(
                    operation=cls.sale,
                    invoice_item=sale_item,
                    product=product,
                    quantity=Decimal("1.00"),
                    date=date.today(),
                    officer=cls.officer,
                )
            )
        cls.sale_item = cls.sale_items[0]

        feed_template = ProductTemplate.objects.create(
            name="Feed",
            nature=ProductTemplate.Nature.FEED,
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
        )
        cls.feed = make_product(
            feed_template,
            unit_price=Decimal("1.00"),
            quantity=400,
            entity=cls.project,
        )
        feed_purchase = make_operation(
            cls.project,
            cls.vendor,
            cls.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("400.00"),
        )
        feed_purchase_item = make_invoice_item(
            feed_purchase, feed_template, Decimal("400"), Decimal("1.00")
        )
        cls.feed.invoice_items.add(feed_purchase_item)
        InventoryMovementLine.objects.create(
            operation=feed_purchase,
            invoice_item=feed_purchase_item,
            product=cls.feed,
            quantity=Decimal("400.00"),
            date=date.today(),
            officer=cls.officer,
        )
        cls.consumption = make_operation(
            cls.project,
            cls.system,
            cls.officer,
            ConsumptionOperation,
            OperationType.CONSUMPTION,
            amount=Decimal("400.00"),
        )
        cls.consumption_item = make_invoice_item(
            cls.consumption, feed_template, Decimal("400"), Decimal("1.00")
        )
        cls.feed.invoice_items.add(cls.consumption_item)
        cls.consumption_line = InventoryMovementLine.objects.create(
            operation=cls.consumption,
            invoice_item=cls.consumption_item,
            product=cls.feed,
            quantity=Decimal("400.00"),
            date=date.today(),
            officer=cls.officer,
        )


class SoldAnimalProfitabilityReportingTest(SoldAnimalFixtureMixin, ReportBaseTestCase):
    def _expense(self):
        return Transaction.objects.create(
            source=self.project,
            target=self.world,
            type=TransactionType.EXPENSE_ISSUANCE,
            amount=Decimal("200.00"),
            officer=self.officer,
            description="report test expense",
            date=timezone.now(),
            document=self.project,
        )

    def test_equal_share_includes_consumption_and_expenses(self):
        self._expense()
        stmt = reporting.sold_animal_profitability(self.project)

        self.assertEqual(stmt["consumption"], Decimal("400.00"))
        self.assertEqual(stmt["expenses"], Decimal("200.00"))
        self.assertEqual(stmt["pool"], Decimal("600.00"))
        self.assertEqual(stmt["population"], Decimal("4.00"))
        self.assertEqual(stmt["rate"], Decimal("150.00"))
        self.assertEqual(stmt["sold_heads"], Decimal("2.00"))
        self.assertEqual(stmt["sold_share"], Decimal("300.00"))
        self.assertEqual(stmt["retained_heads"], Decimal("2.00"))
        self.assertEqual(stmt["retained_share"], Decimal("300.00"))
        self.assertEqual(stmt["revenue"], Decimal("600.00"))
        self.assertEqual(stmt["cost"], Decimal("200.00"))
        self.assertEqual(stmt["primary"], Decimal("400.00"))
        self.assertEqual(stmt["adjusted"], Decimal("100.00"))
        self.assertEqual(len(stmt["sales"]), 1)
        self.assertEqual(len(stmt["animals"]), 2)

    def test_range_scope_excludes_data_outside_the_range(self):
        self._expense()
        stmt = reporting.sold_animal_profitability(
            self.project,
            start=date.today() - timedelta(days=10),
            end=date.today() - timedelta(days=1),
        )

        self.assertEqual(stmt["consumption"], Decimal("0.00"))
        self.assertEqual(stmt["expenses"], Decimal("0.00"))
        self.assertEqual(stmt["pool"], Decimal("0.00"))
        self.assertEqual(stmt["population"], Decimal("0.00"))
        self.assertEqual(stmt["sold_heads"], Decimal("0.00"))
        self.assertFalse(stmt["has_population"])

    def test_reversed_sale_line_is_excluded(self):
        self.sale_lines[0].reverse(officer=self.officer)
        stmt = reporting.sold_animal_profitability(self.project)

        self.assertEqual(stmt["sold_heads"], Decimal("1.00"))
        self.assertEqual(stmt["revenue"], Decimal("300.00"))

    def test_reversed_consumption_line_is_excluded(self):
        self.consumption_line.reverse(officer=self.officer)
        stmt = reporting.sold_animal_profitability(self.project)

        self.assertEqual(stmt["consumption"], Decimal("0.00"))

    def test_reversed_expense_is_excluded(self):
        original = self._expense()
        # Real reversal rows swap source/target (mirror-image counter-entry).
        Transaction.objects.create(
            source=self.world,
            target=self.project,
            type=TransactionType.EXPENSE_ISSUANCE,
            amount=Decimal("200.00"),
            officer=self.officer,
            description="report test expense reversal",
            date=timezone.now(),
            document=self.project,
            reversal_of=original,
        )
        stmt = reporting.sold_animal_profitability(self.project)

        self.assertEqual(stmt["expenses"], Decimal("0.00"))

    def test_expense_decrease_reduces_pool(self):
        """Expense decreases are recorded reversed (world -> project) and
        must reduce the pool, not be missed by a source-side sum."""
        self._expense()
        Transaction.objects.create(
            source=self.world,
            target=self.project,
            type=TransactionType.EXPENSE_ADJUSTMENT_DECREASE,
            amount=Decimal("50.00"),
            officer=self.officer,
            description="report test expense rebate",
            date=timezone.now(),
            document=self.project,
        )
        stmt = reporting.sold_animal_profitability(self.project)

        self.assertEqual(stmt["expenses"], Decimal("150.00"))
        self.assertEqual(stmt["pool"], Decimal("550.00"))

    def test_stock_transfer_receiver_counts_as_population(self):
        from apps.app_operation.models.proxies import StockTransferOperation

        receiver = Entity.create(
            EntityType.PROJECT, name="Transfer Receiver", is_internal=True
        )
        animal = self.animals[2]
        animal.unique_id = "TR-1"
        animal.save()

        StockTransferOperation.create(
            operation_type=OperationType.STOCK_TRANSFER,
            source=self.project,
            destination=receiver,
            amount=Decimal("100.00"),
            date=date.today(),
            description="Transfer animal",
            officer=self.officer,
            amount_paid=Decimal("0.00"),
            raw_post={
                "items-TOTAL_FORMS": "1",
                "items-INITIAL_FORMS": "0",
                "items-MIN_NUM_FORMS": "0",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-id": "",
                "items-0-quantity": "1",
                "items-0-unit_price": "100",
                "items-0-description": "",
                "items-0-selected_product": str(animal.pk),
                "items-0-destination_unique_id": "TR-1",
                "items-0-DELETE": "",
            },
            project=self.project,
        )

        stmt = reporting.sold_animal_profitability(receiver)
        self.assertEqual(stmt["population"], Decimal("1.00"))
        self.assertEqual(stmt["sold_heads"], Decimal("0.00"))
        self.assertEqual(stmt["retained_heads"], Decimal("1.00"))

    def test_internal_sale_buyer_receipt_counts_as_population(self):
        buyer = make_project_entity("Internal Buyer", is_client=True)
        seller = make_project_entity("Internal Seller")
        Stakeholder.objects.create(
            parent=seller,
            target=buyer,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        template = make_product_template("Buyer Calves")
        product = make_product(
            template, unit_price=Decimal("100.00"), quantity=1, entity=buyer
        )
        sale = make_operation(
            buyer,
            seller,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=Decimal("100.00"),
        )
        item = make_invoice_item(sale, template, Decimal("1"), Decimal("100.00"))
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=sale,
            invoice_item=item,
            product=product,
            quantity=Decimal("1.00"),
            date=date.today(),
            officer=self.officer,
        )

        stmt = reporting.sold_animal_profitability(buyer)
        self.assertEqual(stmt["population"], Decimal("1.00"))
        self.assertEqual(stmt["sold_heads"], Decimal("0.00"))

    def test_animal_disposed_before_scope_is_excluded_from_population(self):
        project = make_project_entity("Past Farm")
        past_start = timezone.make_aware(
            datetime.combine(date.today() - timedelta(days=30), datetime.min.time())
        )
        project.start_date = past_start
        project.save()
        for party in (self.vendor, self.client_entity):
            party.start_date = past_start
            party.save()
        Stakeholder.objects.create(
            parent=project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        Stakeholder.objects.create(
            parent=project,
            target=self.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        template = make_product_template("Past Calves")
        product = make_product(
            template, unit_price=Decimal("100.00"), quantity=1, entity=project
        )
        purchase = make_operation(
            project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("100.00"),
        )
        purchase_item = make_invoice_item(
            purchase, template, Decimal("1"), Decimal("100.00")
        )
        product.invoice_items.add(purchase_item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=purchase_item,
            product=product,
            quantity=Decimal("1.00"),
            date=date.today() - timedelta(days=1),
            officer=self.officer,
        )
        sale = make_operation(
            self.client_entity,
            project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=Decimal("100.00"),
        )
        sale_item = make_invoice_item(sale, template, Decimal("1"), Decimal("100.00"))
        product.invoice_items.add(sale_item)
        InventoryMovementLine.objects.create(
            operation=sale,
            invoice_item=sale_item,
            product=product,
            quantity=Decimal("1.00"),
            date=date.today() - timedelta(days=1),
            officer=self.officer,
        )

        stmt = reporting.sold_animal_profitability(project, start=date.today())
        self.assertEqual(stmt["population"], Decimal("0.00"))
        self.assertEqual(stmt["sold_heads"], Decimal("0.00"))

    def test_no_animals_does_not_divide_by_zero(self):
        self.animals = []
        # Rebuild a project with feed consumption but no animals.
        empty_project = make_project_entity("Empty Farm")
        Stakeholder.objects.create(
            parent=empty_project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        feed = make_product(
            self.feed.product_template,
            unit_price=Decimal("1.00"),
            quantity=100,
            entity=empty_project,
        )
        feed_purchase = make_operation(
            empty_project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("100.00"),
        )
        feed_purchase_item = make_invoice_item(
            feed_purchase, feed.product_template, Decimal("100"), Decimal("1.00")
        )
        feed.invoice_items.add(feed_purchase_item)
        InventoryMovementLine.objects.create(
            operation=feed_purchase,
            invoice_item=feed_purchase_item,
            product=feed,
            quantity=Decimal("100.00"),
            date=date.today(),
            officer=self.officer,
        )
        op = make_operation(
            empty_project,
            self.system,
            self.officer,
            ConsumptionOperation,
            OperationType.CONSUMPTION,
            amount=Decimal("100.00"),
        )
        item = make_invoice_item(op, feed.product_template, Decimal("100"), Decimal("1.00"))
        feed.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=feed,
            quantity=Decimal("100.00"),
            date=date.today(),
            officer=self.officer,
        )

        stmt = reporting.sold_animal_profitability(empty_project)
        self.assertEqual(stmt["population"], Decimal("0.00"))
        self.assertEqual(stmt["rate"], Decimal("0.00"))
        self.assertEqual(stmt["sold_share"], Decimal("0.00"))
        self.assertFalse(stmt["has_population"])


class SoldAnimalProfitabilityViewTest(SoldAnimalFixtureMixin, ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)
        Transaction.objects.create(
            source=self.project,
            target=self.world,
            type=TransactionType.EXPENSE_ISSUANCE,
            amount=Decimal("200.00"),
            officer=self.officer,
            description="report test expense",
            date=timezone.now(),
            document=self.project,
        )

    def test_project_report_renders(self):
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.project.pk])
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Sold-Animal Profitability")
        self.assertContains(resp, "Cost per animal")
        self.assertContains(resp, "All time")
        stmt = resp.context["statement"]
        self.assertEqual(stmt["sold_heads"], Decimal("2.00"))
        self.assertEqual(stmt["adjusted"], Decimal("100.00"))

    def test_default_scope_is_all_time(self):
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.project.pk]),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["scope_is_all"])

    def test_scope_range(self):
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.project.pk]),
            {"start": date.today().isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["scope_is_all"])
        self.assertEqual(resp.context["start_date"], date.today())

    def test_invalid_range_falls_back_to_all_time(self):
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.project.pk]),
            {"start": "bogus"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["scope_is_all"])

    def test_person_forbidden(self):
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.person.pk])
        )
        self.assertEqual(resp.status_code, 403)

    def test_hub_links_report(self):
        resp = self.client.get(reverse("report_hub", args=[self.project.pk]))
        self.assertContains(resp, "Sold-Animal Profitability")

    def test_unauthenticated_redirect(self):
        self.client.logout()
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.project.pk])
        )
        self.assertEqual(resp.status_code, 302)

    def test_cards_link_to_consumption_and_expenses_in_range(self):
        start = date.today() - timedelta(days=30)
        end = date.today()
        resp = self.client.get(
            reverse("sold_animal_profitability", args=[self.project.pk]),
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Cost per animal present in scope")
        self.assertContains(resp, "excludes capital revaluations")
        consumption_url = resp.context["consumption_url"]
        self.assertIn("direction=out", consumption_url)
        self.assertIn("op_type=CONSUMPTION", consumption_url)
        self.assertIn(f"from={start.isoformat()}", consumption_url)
        self.assertIn(f"to={end.isoformat()}", consumption_url)
        expenses_url = resp.context["expenses_url"]
        self.assertIn("types=EXPENSE", expenses_url)
        self.assertIn(f"date_from={start.isoformat()}", expenses_url)
        self.assertIn(f"date_to={end.isoformat()}", expenses_url)


class BasicNumbersReportingTest(ReportBaseTestCase):
    """``basic_numbers`` (R14): accrual flows + cash companions + balances."""

    def _seed_flows(self):
        self._tx(self.person, self.project, TransactionType.PROJECT_FUNDING_PAYMENT, "1000.00")
        # Sales: gross 100 + increase 10 - decrease 5; collected 70 in cash.
        # (Decrease adjustments flow against the operation direction.)
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        self._tx(self.client_entity, self.project, TransactionType.SALE_ADJUSTMENT_INCREASE, "10.00")
        self._tx(self.project, self.client_entity, TransactionType.SALE_ADJUSTMENT_DECREASE, "5.00")
        self._tx(self.client_entity, self.project, TransactionType.SALE_COLLECTION, "70.00")
        # Purchases: gross 60 + increase 6 - decrease 4; paid 50 in cash.
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_ISSUANCE, "60.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_ADJUSTMENT_INCREASE, "6.00")
        self._tx(self.vendor, self.project, TransactionType.PURCHASE_ADJUSTMENT_DECREASE, "4.00")
        self._tx(self.project, self.vendor, TransactionType.PURCHASE_PAYMENT, "50.00")
        # Expenses: gross 20 + increase 2 - decrease 3; paid 15 in cash.
        self._tx(self.project, self.world, TransactionType.EXPENSE_ISSUANCE, "20.00")
        self._tx(self.project, self.world, TransactionType.EXPENSE_ADJUSTMENT_INCREASE, "2.00")
        self._tx(self.world, self.project, TransactionType.EXPENSE_ADJUSTMENT_DECREASE, "3.00")
        self._tx(self.project, self.world, TransactionType.EXPENSE_PAYMENT, "15.00")

    def test_accrual_flows_with_adjustments_and_cash(self):
        self._seed_flows()
        stmt = reporting.basic_numbers(self.project)

        sales = stmt["sales"]
        self.assertEqual(sales["gross"], Decimal("100.00"))
        self.assertEqual(sales["adjustment_increase"], Decimal("10.00"))
        self.assertEqual(sales["adjustment_decrease"], Decimal("5.00"))
        self.assertEqual(sales["net"], Decimal("105.00"))
        self.assertEqual(sales["cash_received"], Decimal("70.00"))

        purchases = stmt["purchases"]
        self.assertEqual(purchases["gross"], Decimal("60.00"))
        self.assertEqual(purchases["adjustment_increase"], Decimal("6.00"))
        self.assertEqual(purchases["adjustment_decrease"], Decimal("4.00"))
        self.assertEqual(purchases["net"], Decimal("62.00"))
        self.assertEqual(purchases["cash_paid"], Decimal("50.00"))

        expenses = stmt["expenses"]
        self.assertEqual(expenses["gross"], Decimal("20.00"))
        self.assertEqual(expenses["adjustment_increase"], Decimal("2.00"))
        self.assertEqual(expenses["adjustment_decrease"], Decimal("3.00"))
        self.assertEqual(expenses["net"], Decimal("19.00"))
        self.assertEqual(expenses["cash_paid"], Decimal("15.00"))

        # 1000 funding + 70 collected - 50 purchase paid - 15 expense paid.
        self.assertEqual(stmt["cash"], Decimal("1005.00"))

    def test_cash_companions_net_reversal_rows(self):
        collection = self._tx(
            self.client_entity, self.project, TransactionType.SALE_COLLECTION, "70.00"
        )
        self._tx(
            self.project,
            self.client_entity,
            TransactionType.SALE_COLLECTION,
            "70.00",
            reversal_of=collection,
        )
        stmt = reporting.basic_numbers(self.project)
        self.assertEqual(stmt["sales"]["cash_received"], Decimal("0.00"))

    def test_flows_use_range_but_balances_use_end_date(self):
        past_start = timezone.make_aware(
            datetime.combine(date.today() - timedelta(days=30), datetime.min.time())
        )
        self.project.start_date = past_start
        self.project.save()
        self.client_entity.start_date = past_start
        self.client_entity.save()
        yesterday = timezone.now() - timedelta(days=1)
        self._tx(
            self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "70.00",
            date=yesterday,
        )
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "30.00")

        stmt = reporting.basic_numbers(self.project, start=date.today())
        self.assertEqual(stmt["sales"]["net"], Decimal("30.00"))
        # The receivable balance as of today includes yesterday's sale too.
        self.assertEqual(stmt["receivables"]["total"], Decimal("100.00"))

    def test_obligation_components_reconcile_to_model_totals(self):
        self._seed_flows()
        self._tx(self.person, self.project, TransactionType.LOAN_PAYMENT, "200.00")
        self._tx(self.project, self.person, TransactionType.LOAN_REPAYMENT, "50.00")
        self._tx(self.project, self.person, TransactionType.LOAN_PAYMENT, "80.00")
        self._tx(self.person, self.project, TransactionType.LOAN_REPAYMENT, "30.00")

        stmt = reporting.basic_numbers(self.project)
        as_of = date.today()
        self.assertEqual(
            stmt["payables"]["total"], self.project.payables_at(as_of)
        )
        self.assertEqual(
            sum(row["amount"] for row in stmt["payables"]["components"]),
            stmt["payables"]["total"],
        )
        self.assertEqual(
            stmt["receivables"]["total"], self.project.receivables_at(as_of)
        )
        self.assertEqual(
            sum(row["amount"] for row in stmt["receivables"]["components"]),
            stmt["receivables"]["total"],
        )
        payables_by_key = {
            row["key"]: row["amount"] for row in stmt["payables"]["components"]
        }
        self.assertEqual(payables_by_key["loans_received"], Decimal("150.00"))
        self.assertEqual(payables_by_key["suppliers"], Decimal("12.00"))
        receivables_by_key = {
            row["key"]: row["amount"] for row in stmt["receivables"]["components"]
        }
        self.assertEqual(receivables_by_key["loans_given"], Decimal("50.00"))
        self.assertEqual(receivables_by_key["clients"], Decimal("35.00"))

    def test_stock_transfer_obligation_components_reconcile_to_model_totals(self):
        receiver = make_project_entity("Stock Receiver Project")
        giver = make_project_entity("Stock Giver Project")
        # Project as giver (target): receivable. Project as receiver (source): payable.
        self._tx(
            receiver,
            self.project,
            TransactionType.STOCK_TRANSFER_ISSUANCE,
            "550.00",
        )
        self._tx(
            self.project,
            giver,
            TransactionType.STOCK_TRANSFER_ISSUANCE,
            "225.00",
        )

        stmt = reporting.basic_numbers(self.project)
        as_of = date.today()
        self.assertEqual(stmt["payables"]["total"], self.project.payables_at(as_of))
        self.assertEqual(
            sum(row["amount"] for row in stmt["payables"]["components"]),
            stmt["payables"]["total"],
        )
        self.assertEqual(stmt["receivables"]["total"], self.project.receivables_at(as_of))
        self.assertEqual(
            sum(row["amount"] for row in stmt["receivables"]["components"]),
            stmt["receivables"]["total"],
        )
        payables_by_key = {
            row["key"]: row["amount"] for row in stmt["payables"]["components"]
        }
        receivables_by_key = {
            row["key"]: row["amount"] for row in stmt["receivables"]["components"]
        }
        self.assertEqual(payables_by_key["stock_received"], Decimal("225.00"))
        self.assertEqual(receivables_by_key["stock_delivered"], Decimal("550.00"))

    def test_inventory_by_nature(self):
        template = make_product_template("Basic Calves")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        op = make_operation(self.project, self.vendor, self.officer)
        item = make_invoice_item(op, template, Decimal("5"), Decimal("100"))
        product = make_product(
            template, unit_price=Decimal("100"), quantity=5, entity=self.project
        )
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("5"),
            date=date.today(),
            officer=self.officer,
        )

        stmt = reporting.basic_numbers(self.project)
        self.assertEqual(stmt["inventory"]["total"], Decimal("500.00"))
        by_nature = stmt["inventory"]["by_nature"]
        self.assertEqual(len(by_nature), 1)
        self.assertEqual(by_nature[0]["nature"], ProductTemplate.Nature.ANIMAL)
        self.assertEqual(by_nature[0]["quantity"], Decimal("5.00"))
        self.assertEqual(by_nature[0]["value"], Decimal("500.00"))

    def test_purchases_by_nature_and_expenses_by_category(self):
        template = make_product_template("Basic Purchase Calves")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        purchase = make_operation(self.project, self.vendor, self.officer)
        make_invoice_item(purchase, template, Decimal("2"), Decimal("50.00"))

        from apps.app_operation.models.expense_line import ExpenseLine

        category = FinancialCategory.objects.create(
            name="Basic Vet Category", aspect="Medications"
        )
        expense_op = make_operation(
            self.project,
            self.world,
            self.officer,
            ExpenseOperation,
            OperationType.EXPENSE,
            amount=Decimal("20.00"),
        )
        ExpenseLine.objects.create(
            operation=expense_op,
            description="vet visit",
            category=category,
            amount=Decimal("20.00"),
        )

        stmt = reporting.basic_numbers(self.project)
        by_nature = stmt["purchases"]["by_nature"]
        self.assertEqual(len(by_nature), 1)
        self.assertEqual(by_nature[0]["nature"], ProductTemplate.Nature.ANIMAL)
        self.assertEqual(by_nature[0]["value"], Decimal("100.00"))
        self.assertEqual(stmt["purchases"]["by_nature_total"], Decimal("100.00"))
        by_category = stmt["expenses"]["by_category"]
        self.assertEqual(len(by_category), 1)
        self.assertEqual(by_category[0]["label"], "Basic Vet Category")
        self.assertEqual(by_category[0]["value"], Decimal("20.00"))
        self.assertEqual(stmt["expenses"]["by_category_total"], Decimal("20.00"))

    def _seed_consumption(self, line_date, quantity="40.00", unit_price=Decimal("2.50")):
        """Feed purchase + consumption lines for the project; return the line."""
        system = Entity.create(EntityType.SYSTEM)
        template = ProductTemplate.objects.create(
            name="Basic Feed",
            nature=ProductTemplate.Nature.FEED,
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
        )
        product = make_product(
            template, unit_price=unit_price, quantity=int(Decimal(quantity)),
            entity=self.project,
        )
        Stakeholder.objects.create(
            parent=self.project, target=self.vendor, active=True,
            role=StakeholderRole.VENDOR,
        )
        purchase = make_operation(
            self.project, self.vendor, self.officer,
            PurchaseOperation, OperationType.PURCHASE,
            amount=Decimal(quantity) * unit_price,
        )
        purchase_item = make_invoice_item(purchase, template, Decimal(quantity), unit_price)
        product.invoice_items.add(purchase_item)
        InventoryMovementLine.objects.create(
            operation=purchase, invoice_item=purchase_item, product=product,
            quantity=Decimal(quantity), date=line_date, officer=self.officer,
        )
        consumption_op = make_operation(
            self.project, system, self.officer,
            ConsumptionOperation, OperationType.CONSUMPTION,
            amount=Decimal(quantity) * unit_price,
        )
        consumption_item = make_invoice_item(
            consumption_op, template, Decimal(quantity), unit_price
        )
        product.invoice_items.add(consumption_item)
        return InventoryMovementLine.objects.create(
            operation=consumption_op, invoice_item=consumption_item, product=product,
            quantity=Decimal(quantity), date=line_date, officer=self.officer,
        )

    def test_consumption_reported_separately_from_expenses(self):
        self._seed_consumption(date.today())
        self._tx(self.project, self.world, TransactionType.EXPENSE_ISSUANCE, "20.00")

        stmt = reporting.basic_numbers(self.project)

        self.assertEqual(stmt["consumption"], Decimal("100.00"))
        # Consumption is informational: it must not inflate net expenses.
        self.assertEqual(stmt["expenses"]["net"], Decimal("20.00"))

    def test_consumption_respects_range_and_reversal(self):
        past_start = timezone.make_aware(
            datetime.combine(date.today() - timedelta(days=30), datetime.min.time())
        )
        self.project.start_date = past_start
        self.project.save()
        self.vendor.start_date = past_start
        self.vendor.save()
        yesterday = date.today() - timedelta(days=1)
        line = self._seed_consumption(yesterday)

        self.assertEqual(
            reporting.basic_numbers(self.project, start=date.today())["consumption"],
            Decimal("0.00"),
        )
        self.assertEqual(
            reporting.basic_numbers(self.project)["consumption"], Decimal("100.00")
        )

        line.reverse(officer=self.officer)
        self.assertEqual(
            reporting.basic_numbers(self.project)["consumption"], Decimal("0.00")
        )


class BasicNumbersViewTest(ReportBaseTestCase):
    def setUp(self):
        self.client.force_login(self.officer)

    def test_project_page_renders_with_guidance_and_links(self):
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        today = date.today().isoformat()
        resp = self.client.get(
            reverse("basic_numbers", args=[self.project.pk]),
            {"start": today, "end": today},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Basic Numbers")
        self.assertContains(resp, "How to read this page")
        self.assertContains(resp, "Total Sales")
        stmt = resp.context["statement"]
        self.assertEqual(stmt["sales"]["net"], Decimal("100.00"))
        links = resp.context["links"]
        self.assertIn("types=SALE", links["sales_operations"])
        self.assertIn(f"date_from={today}", links["sales_operations"])
        self.assertIn(f"date_to={today}", links["sales_operations"])
        self.assertIn("type=SALE_COLLECTION", links["sales_cash"])
        self.assertIn(f"start={today}", links["sales_cash"])

    def test_page_shows_consumption_not_profit_and_asof_drilldowns(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        resp = self.client.get(
            reverse("basic_numbers", args=[self.project.pk]), {"end": yesterday}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Stock Consumed")
        self.assertContains(resp, "not included in expenses above")
        self.assertContains(resp, "Net cash received during the period")
        self.assertContains(resp, "is not profit")
        self.assertContains(resp, f"Inventory as of {yesterday}")
        self.assertContains(resp, f"Total liabilities as of {yesterday}")
        self.assertContains(resp, f"Cash as of {yesterday}")
        self.assertContains(resp, reverse("current_result", args=[self.project.pk]))

        links = resp.context["links"]
        # Balance drill-downs honor the as-of date instead of jumping to today.
        self.assertIn(f"as_of={yesterday}", links["inventory"])
        self.assertIn(f"as_of={yesterday}", links["payables"])
        self.assertIn(f"as_of={yesterday}", links["receivables"])
        # The cash drill-down carries the period bounds.
        self.assertIn(f"end={yesterday}", links["cash"])
        # Consumption drills down to the stock history (outbound consumption).
        self.assertIn("op_type=CONSUMPTION", links["consumption"])
        self.assertIn(f"to={yesterday}", links["consumption"])

    def test_operations_link_applies_type_and_date_filters(self):
        today = date.today().isoformat()
        resp = self.client.get(
            reverse("basic_numbers", args=[self.project.pk]),
            {"start": today, "end": today},
        )
        url = resp.context["links"]["purchases_operations"]
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        make_operation(self.project, self.vendor, self.officer)
        make_operation(
            self.client_entity,
            self.project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
        )

        listing = self.client.get(url)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.context["filters"]["types"], ["PURCHASE"])
        listed_types = {
            item["operation"].operation_type
            for item in listing.context["operations"]
        }
        self.assertEqual(listed_types, {OperationType.PURCHASE})

    def test_cash_link_range_limits_payment_transactions(self):
        past_start = timezone.make_aware(
            datetime.combine(date.today() - timedelta(days=30), datetime.min.time())
        )
        self.project.start_date = past_start
        self.project.save()
        self.client_entity.start_date = past_start
        self.client_entity.save()
        self._tx(self.client_entity, self.project, TransactionType.SALE_COLLECTION, "70.00")
        self._tx(
            self.client_entity,
            self.project,
            TransactionType.SALE_COLLECTION,
            "30.00",
            date=timezone.now() - timedelta(days=1),
        )
        today = date.today().isoformat()
        resp = self.client.get(
            reverse("entity_payment_transactions_list", args=[self.project.pk]),
            {"type": "SALE_COLLECTION", "start": today, "end": today},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["total_incoming"], Decimal("70.00"))

    def test_person_forbidden(self):
        resp = self.client.get(reverse("basic_numbers", args=[self.person.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_hub_links_basic_numbers(self):
        resp = self.client.get(reverse("report_hub", args=[self.project.pk]))
        self.assertContains(resp, "Basic Numbers")

    def test_unauthenticated_redirect(self):
        self.client.logout()
        resp = self.client.get(reverse("basic_numbers", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 302)
