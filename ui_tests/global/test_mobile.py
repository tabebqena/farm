"""Responsive-layout smoke tests at a phone viewport.

Phase 0 of the mobile-friendly pass: before touching any CSS, prove which pages
overflow a 390x844 phone viewport. Each page is loaded with Chrome device
emulation (so ``(pointer: coarse)`` media queries apply) and the page must not
scroll sideways, and no element may stick out of the viewport unless a
horizontally scrolling/clipping ancestor (``.table-responsive``) contains it.

Pages are seeded with a *populated* world (operations, ledger rows, a loan,
inventory, stakeholders) because empty states are trivially narrow and hide
exactly the table/list overflow this suite exists to catch.

Run serially (the UI suite is not parallel-safe), e.g.::

    .venv/bin/python manage.py test ui_tests.global.test_mobile --keepdb
"""
from datetime import date
from decimal import Decimal

from selenium.webdriver.common.by import By

from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CashWithdrawalOperation, LoanOperation
from ui_tests.base import (
    MOBILE_VIEWPORT,
    UiTestCase,
    inject_person_fund,
    make_person,
    make_worker,
)
from ui_tests.operations.helpers import (
    make_moved_product,
    make_product_template,
)


class MobileLayoutUiTests(UiTestCase):
    """Every top-level page pattern fits a 390px-wide phone."""

    # Template-level overflow that belongs to a later phase. Kept here so the
    # baseline is explicit and nothing is silently forgiven; each entry moves
    # into ``PAGES`` when its phase lands.
    KNOWN_OVERFLOW = {
        "entity list": "Phase 3b — entity_list.html card header flex row",
        "create operation form": "Phase 3d — generic_form.html footer buttons",
    }

    # (label, route name, route args)
    PAGES = [
        ("entity list", "entity_list", ()),
        ("entity detail", "entity_detail", ("__project__",)),
        ("operation list", "operation_list_view", ("__project__",)),
        ("all operations", "all_operations_list_view", ()),
        ("operation detail", "operation_detail_view", ("__operation__",)),
        ("period list", "period_list_view", ("__project__",)),
        ("reports hub", "report_hub", ("__project__",)),
        ("balance sheet", "balance_sheet", ("__project__",)),
        ("notes", "note_list", ()),
        ("profile", "profile", ()),
        ("change password", "password_change", ()),
        ("audit activity", "audit_activity", ()),
        ("create operation form", "operation_create_view", ("__project__", "cash-withdrawal")),
        ("stock detail", "stock_detail", ("__project__",)),
        ("stock history", "stock_history", ("__project__",)),
        ("product detail", "product_detail", ("__product__",)),
        ("product template detail", "product_template_detail", ("__template__",)),
        ("adjustments list", "adjustments_list_view", ("__project__",)),
        ("invoice items", "invoice_items_list_view", ("__purchase__",)),
    ]

    def setUp(self):
        super().setUp()
        self.set_viewport(*MOBILE_VIEWPORT, mobile=True)
        self._seed_populated_world()

    def tearDown(self):
        try:
            self.reset_viewport()
        finally:
            super().tearDown()

    def _seed_populated_world(self):
        """Enough real rows that tables, cards and ledgers render populated."""
        person = make_person("Abdelrahman Mohamed El-Sayed")
        inject_person_fund(self.world, person, Decimal("1200.00"), self.officer)
        make_worker(self.project, "Mostafa Ibrahim")

        self.operation = CashWithdrawalOperation(
            source=person,
            destination=self.world,
            amount=Decimal("150.00"),
            operation_type=OperationType.CASH_WITHDRAWAL,
            date=date.today(),
            description="Feed and supplements purchase for the herd",
            officer=self.officer,
        )
        self.operation.save()
        for i in range(3):
            CashWithdrawalOperation(
                source=person,
                destination=self.world,
                amount=Decimal("150.00"),
                operation_type=OperationType.CASH_WITHDRAWAL,
                date=date.today(),
                description=f"Feed purchase batch {i}",
                officer=self.officer,
            ).save()

        self.loan = LoanOperation(
            source=self.project,
            destination=person,
            amount=Decimal("500.00"),
            operation_type=OperationType.LOAN,
            date=date.today(),
            description="Equipment loan",
            officer=self.officer,
        )
        self.loan.save()

        self.template = make_product_template(
            self.project, name="Feed Mix Premium"
        )
        self.product = make_moved_product(
            self.project,
            self.template,
            Decimal("100"),
            Decimal("3.00"),
            self.officer,
        )
        self.purchase = self.product.invoice_items.first().operation

    def _args(self, args):
        lookup = {
            "__project__": self.project.pk,
            "__operation__": self.loan.pk,
            "__product__": self.product.pk,
            "__template__": self.template.pk,
            "__purchase__": self.purchase.pk,
        }
        return tuple(lookup.get(a, a) for a in args)

    def test_login_page_fits_mobile_viewport(self):
        """The unauthenticated login screen fits the phone viewport."""
        self.goto("login")
        self.assert_no_horizontal_overflow()

    def test_authenticated_pages_fit_mobile_viewport(self):
        """Every authenticated page pattern fits the phone viewport."""
        self.login_as_officer()
        for label, name, args in self.PAGES:
            with self.subTest(page=label):
                self.goto(name, *self._args(args))
                if label in self.KNOWN_OVERFLOW:
                    # Documented debt, owned by a later phase.
                    continue
                self.assert_no_horizontal_overflow()

    def test_overflow_probe_detects_offender(self):
        """Guard: the probe must see a deliberately over-wide element.

        Without this, an overly forgiving probe would report every page as
        mobile-friendly and the whole suite would be worthless.
        """
        self.goto("login")
        self.driver.execute_script(
            "document.body.insertAdjacentHTML('beforeend',"
            "'<div id=\"overflow-probe\" style=\"width:600px;height:20px\"></div>');"
        )
        metrics = self.layout_metrics()
        self.assertGreaterEqual(
            metrics["offenderCount"], 1, f"probe missed a 600px element: {metrics}"
        )
        self.assertIn(
            "overflow-probe",
            [o["id"] for o in metrics["offenders"]],
            f"probe did not name the offending element: {metrics}",
        )

    def _visible_metrics(self, selector):
        """Computed size/font-size for every visible element matching ``selector``."""
        return self.driver.execute_script(
            """
            const sel = arguments[0];
            return [...document.querySelectorAll(sel)].map(el => {
              const r = el.getBoundingClientRect();
              const s = getComputedStyle(el);
              return {
                tag: el.tagName.toLowerCase(),
                name: el.name || null,
                w: Math.round(r.width),
                h: Math.round(r.height),
                fs: parseFloat(s.fontSize),
                visible: r.width > 0 && r.height > 0
                  && s.visibility !== 'hidden' && s.display !== 'none',
              };
            }).filter(x => x.visible);
            """,
            selector,
        )

    def test_mobile_form_controls_do_not_zoom_and_are_tappable(self):
        """Inputs are >=16px (no iOS focus zoom) and >=44px tall (touchable)."""
        self.login_as_officer()
        self.goto("operation_create_view", self.project.pk, "cash-withdrawal")
        controls = self._visible_metrics(
            "#main-content input:not([type=hidden]):not([type=checkbox])"
            ":not([type=radio]), #main-content select, #main-content textarea"
        )
        self.assertTrue(controls, "no form controls found on the create form")
        for control in controls:
            self.assertGreaterEqual(
                control["fs"], 16, f"input under 16px triggers iOS zoom: {control}"
            )
            self.assertGreaterEqual(
                control["h"], 44, f"touch target under 44px: {control}"
            )

        buttons = self._visible_metrics("#main-content .btn")
        self.assertTrue(buttons, "no buttons found on the create form")
        for button in buttons:
            self.assertGreaterEqual(
                button["h"], 44, f"button touch target under 44px: {button}"
            )

    def test_wide_tables_scroll_inside_their_wrapper(self):
        """A wide table may scroll in its card, but never push the page."""
        self.login_as_officer()
        self.goto("stock_history", self.project.pk)
        overflow = self.driver.execute_script(
            """
            return [...document.querySelectorAll('.table-responsive')]
              .filter(w => w.getBoundingClientRect().width > 0)
              .map(w => getComputedStyle(w).overflowX);
            """
        )
        self.assertTrue(overflow, "no table wrapper rendered on the stock history page")
        for value in overflow:
            self.assertIn(value, ("auto", "scroll"), f"wrapper does not scroll: {value}")

    def test_mobile_navbar_collapses_and_opens(self):
        """The top nav shows its hamburger on mobile and expands on tap."""
        self.login_as_officer()
        self.goto("note_list")
        toggler = self.driver.find_element(By.CSS_SELECTOR, "#topnav .navbar-toggler")
        self.assertTrue(toggler.is_displayed(), "hamburger toggler hidden on mobile")
        self.assertFalse(
            self.driver.find_element(By.ID, "navContent").is_displayed(),
            "nav links expanded by default on mobile",
        )
        toggler.click()
        self.wait_for(
            lambda d: d.find_element(By.ID, "navContent").is_displayed(),
            "nav menu to expand",
        )
        self.assert_no_horizontal_overflow()
