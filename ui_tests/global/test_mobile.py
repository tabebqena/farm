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
import base64
import os
import re
from datetime import date
from decimal import Decimal

from selenium.webdriver.common.by import By

from django.urls import reverse

from apps.app_audit.models import ActionTrace, SaveKind, SaveLog, TraceStatus
from apps.app_entity.models.category import FinancialCategoriesEntitiesRelations
from apps.app_note.models import Note, NoteScope, NoteVisibility
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.period import FinancialPeriod
from apps.app_operation.models.proxies import CashWithdrawalOperation, LoanOperation
from apps.app_operation.tests.base import make_worker_advance
from apps.app_transaction.models import Transaction
from ui_tests.base import (
    MOBILE_VIEWPORT,
    SCREENSHOTS_DIR,
    UiTestCase,
    inject_person_fund,
    make_person,
    make_worker,
)
from ui_tests.operations.helpers import (
    make_category,
    make_client,
    make_moved_product,
    make_product_template,
    make_vendor,
)

# Manual-review screenshot capture: set FARM_UI_CAPTURE_ALL=1 and run this
# module; every screen is shot at desktop and mobile (plus Arabic mobile)
# into test_screenshots/review/ (gitignored).
REVIEW_DIR = SCREENSHOTS_DIR / "review"


def capture_all_enabled():
    return bool(os.environ.get("FARM_UI_CAPTURE_ALL"))


def slugify(label):
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def save_review_shot(driver, kind, label):
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    path = REVIEW_DIR / f"{kind}_{slugify(label)}.png"
    # Full-page capture: Page.captureScreenshot beyond the viewport, so
    # long pages are reviewed whole instead of only their first screen.
    try:
        result = driver.execute_cdp_cmd(
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": True},
        )
        path.write_bytes(base64.b64decode(result["data"]))
    except Exception:
        driver.save_screenshot(str(path))


class MobileLayoutUiTests(UiTestCase):
    """Every top-level page pattern fits a 390px-wide phone."""

    # Template-level overflow that belongs to a later phase. Kept here so the
    # baseline is explicit and nothing is silently forgiven; each entry moves
    # into ``PAGES`` when its phase lands.
    KNOWN_OVERFLOW = {}

    # (label, route name, route args)
    PAGES = [
        ("entity list", "entity_list", ()),
        ("entity detail", "entity_detail", ("__project__",)),
        ("add note form", "note_create", ()),
        ("profile edit", "profile_edit", ()),
        ("operation list", "operation_list_view", ("__project__",)),
        ("all operations", "all_operations_list_view", ()),
        ("operation detail", "operation_detail_view", ("__operation__",)),
        ("payment transactions", "entity_payment_transactions_list", ("__project__",)),
        ("payables", "entity_payables_list", ("__project__",)),
        ("receivables", "entity_receivables_list", ("__project__",)),
        ("transaction detail", "transaction_detail", ("__transaction__",)),
        ("period list", "period_list_view", ("__project__",)),
        ("period detail", "period_detail_view", ("__period__",)),
        ("period ledger", "period_ledger_view", ("__period__",)),
        ("reports hub", "report_hub", ("__project__",)),
        ("balance sheet", "balance_sheet", ("__project__",)),
        ("notes", "note_list", ()),
        ("profile", "profile", ()),
        ("change password", "password_change", ()),
        ("audit activity", "audit_activity", ()),
        ("audit trace", "audit_trace_detail", ("__trace__",)),
        (
            "audit record history",
            "audit_record_history",
            ("app_entity", "entity", "__project_str__"),
        ),
        ("create operation form", "operation_create_view", ("__project__", "cash-withdrawal")),
        ("expense create form", "expense_create_view", ("__project__",)),
        ("birth form", "birth_create_view", ("__project__",)),
        ("purchase detail", "operation_detail_view", ("__purchase_detail__",)),
        ("stock detail", "stock_detail", ("__project__",)),
        ("stock history", "stock_history", ("__project__",)),
        ("product detail", "product_detail", ("__product__",)),
        ("product template detail", "product_template_detail", ("__template__",)),
        ("product templates list", "entity_product_templates_list", ("__project__",)),
        ("adjustments list", "adjustments_list_view", ("__project__",)),
        ("invoice items", "invoice_items_list_view", ("__purchase__",)),
        (
            "category relation detail",
            "category_relation_detail_view",
            ("__category_relation__",),
        ),
        # --- Phase 3d simple forms ---
        ("person create form", "person_create", ()),
        ("project edit form", "project_edit", ("__project__",)),
        ("contact form", "add_contact_info", ("__project__",)),
        ("stakeholder form", "add_worker", ("__project__",)),
        ("category relation edit form", "category_relation_edit_view", ("__category_relation__",)),
        ("category bulk assign form", "category_bulk_assign_view", ("__project__",)),
        ("product template form", "create_product_template", ()),
        ("product templates setup", "entity_product_templates_setup", ("__project__",)),
        ("generic edit form", "operation_update_view", ("__operation__",)),
        ("reverse operation form", "operation_reverse_view", ("__operation__",)),
        ("reverse transaction form", "transaction_reverse_view", ("__transaction__",)),
        ("add payment form", "record_transaction_payment", ("__operation__",)),
        ("add repayment form", "record_transaction_repayment", ("__operation__",)),
        ("record adjustment form", "record_accounting_adjustment", ("__purchase__",)),
        ("record item adjustment form", "record_item_adjustment", ("__purchase__",)),
        ("evaluation form", "evaluation_create_view", ("__project__", "__product__")),
        ("period close form", "period_close_view", ("__period__",)),
        ("movement form", "create_purchase_movement", ("__purchase__",)),
        ("deferred movement form", "register_deferred_movements", ("__purchase__",)),
        ("record settlement form", "record_settlement", ("__advance__",)),
        ("project setup step 1", "project_create", ()),
        ("admin index", "admin:index", ()),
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
        worker = make_worker(self.project, "Mostafa Ibrahim")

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

        # A worker advance is a write-off-eligible receivable (settlement form).
        self.worker_advance = make_worker_advance(
            self.project, worker, self.officer, Decimal("100.00")
        )

        Note.objects.create(
            title="Feed delivery follow-up",
            body="The feed supplier promised delivery before the weekend. " * 8,
            scope=NoteScope.APP,
            visibility=NoteVisibility.VISIBLE,
            author=self.officer,
        )

        self.period = FinancialPeriod.objects.filter(entity=self.project).first()
        if self.period is None:
            self.period = FinancialPeriod(
                entity=self.project, start_date=date(2026, 1, 1)
            )
            self.period.save()

        self.trace = ActionTrace.objects.create(
            actor=self.officer,
            method="POST",
            path="/en/entities/",
            action="Created entity",
            status=TraceStatus.SUCCESS,
            payload={"name": self.project.name, "amount": "150.00"},
        )
        SaveLog.objects.create(
            trace=self.trace,
            actor=self.officer,
            app_label="app_entity",
            model="entity",
            object_id=str(self.project.pk),
            object_repr=self.project.name,
            kind=SaveKind.CREATE,
            new_shape={"name": self.project.name},
        )

        self.transaction = Transaction.objects.first()

        category = make_category(self.project, "Feed")
        self.category_relation = FinancialCategoriesEntitiesRelations.objects.get(
            entity=self.project, category=category
        )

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
            "__purchase_detail__": self.purchase.pk,
            "__period__": self.period.pk,
            "__trace__": self.trace.pk,
            "__transaction__": self.transaction.pk,
            "__category_relation__": self.category_relation.pk,
            "__advance__": self.worker_advance.pk,
            "__project_str__": str(self.project.pk),
        }
        return tuple(lookup.get(a, a) for a in args)

    def test_login_page_fits_mobile_viewport(self):
        """The unauthenticated login screen fits the phone viewport."""
        self.goto("login")
        self.assert_no_horizontal_overflow()

    def test_capture_all_screens(self):
        """Shoot every PAGES screen at desktop and mobile for manual review.

        Gated by FARM_UI_CAPTURE_ALL=1 so normal runs stay fast. Files land
        in test_screenshots/review/ as desktop_<slug>.png / mobile_<slug>.png.
        """
        if not capture_all_enabled():
            self.skipTest("set FARM_UI_CAPTURE_ALL=1 to capture review screenshots")
        # Login first, unauthenticated: an authenticated visit to /login/
        # redirects to the entity list, which is not the login screen.
        self.goto("login")
        save_review_shot(self.driver, "mobile", "login")
        self.reset_viewport()
        self.goto("login")
        save_review_shot(self.driver, "desktop", "login")
        self.login_as_officer()
        pages = list(self.PAGES)
        for kind in ("desktop", "mobile"):
            if kind == "desktop":
                self.reset_viewport()
            else:
                self.set_viewport(*MOBILE_VIEWPORT, mobile=True)
            for label, name, args in pages:
                with self.subTest(kind=kind, page=label):
                    resolved = self._args(args)
                    self.goto(name, *resolved)
                    # Settle before shooting: after a viewport switch the
                    # first paint can lag the navigation (frames of the
                    # login page bleeding into later shots).
                    self.wait_for(
                        lambda d: d.execute_script(
                            "return document.readyState"
                        )
                        == "complete",
                        "page load to complete",
                    )
                    if label != "login" and "/login" in self.driver.current_url:
                        # Session dropped during the long loop; re-login and
                        # retry this screen once.
                        self.login_as_officer()
                        self.goto(name, *resolved)
                        self.wait_for(
                            lambda d: d.execute_script(
                                "return document.readyState"
                            )
                            == "complete",
                            "page load to complete after re-login",
                        )
                    save_review_shot(self.driver, kind, label)

    def test_authenticated_pages_fit_mobile_viewport(self):
        """Every authenticated page pattern fits the phone viewport."""
        self.login_as_officer()
        for label, name, args in self.PAGES:
            with self.subTest(page=label):
                resolved = self._args(args)
                self.goto(name, *resolved)
                # A redirect or a 500 would also "fit" the viewport; make sure
                # the page under test is actually the one rendered.
                self.assertIn(
                    reverse(name, args=resolved),
                    self.driver.current_url,
                    f"{label} redirected away from its route",
                )
                body = self.driver.find_element(By.TAG_NAME, "body").text
                self.assertNotIn("Traceback", body, f"{label} rendered an error page")
                self.assertNotIn("Server Error", body, f"{label} rendered a 500 page")
                if os.environ.get("FARM_UI_CAPTURE_MOBILE"):
                    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
                    self.driver.save_screenshot(
                        str(SCREENSHOTS_DIR / f"mobile_{slug}.png")
                    )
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

    def test_no_html_tables_remain(self):
        """App pages render lists/cards, not <table> elements (PDF excluded)."""
        self.login_as_officer()
        for label, name, args in self.PAGES:
            with self.subTest(page=label):
                self.goto(name, *self._args(args))
                count = self.driver.execute_script(
                    "return document.querySelectorAll('table').length"
                )
                self.assertEqual(count, 0, f"{label} still renders a <table>")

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

    # ------------------------------------------------------------------
    # Phase 4: touch interactions driven on the phone viewport
    # ------------------------------------------------------------------

    def test_expense_formset_add_row_on_mobile(self):
        """Cloning an expense line row works with touch-sized controls."""
        self.login_as_officer()
        self.goto("expense_create_view", self.project.pk)
        before = len(self.driver.find_elements(By.CSS_SELECTOR, ".line-row"))
        self.assertGreaterEqual(before, 1)
        self.driver.find_element(By.ID, "add-line-row").click()
        self.wait_for(
            lambda d: len(d.find_elements(By.CSS_SELECTOR, ".line-row")) == before + 1,
            "expense line row to be cloned",
        )
        self.assert_no_horizontal_overflow()

    def test_invoice_formset_add_row_on_mobile(self):
        """Cloning an invoice item row works on the consumption form."""
        self.login_as_officer()
        self.goto("operation_create_view", self.project.pk, "consumption")
        before = len(self.driver.find_elements(By.CSS_SELECTOR, ".item-row"))
        self.assertGreaterEqual(before, 1)
        self.driver.find_element(By.ID, "add-item-row").click()
        self.wait_for(
            lambda d: len(d.find_elements(By.CSS_SELECTOR, ".item-row")) == before + 1,
            "invoice item row to be cloned",
        )
        self.assert_no_horizontal_overflow()

    def test_amount_stepper_on_mobile(self):
        """The + stepper raises the amount by one step on touch."""
        self.login_as_officer()
        self.goto("operation_create_view", self.project.pk, "cash-withdrawal")
        hidden = self.driver.find_element(By.NAME, "amount")
        before = Decimal(hidden.get_attribute("value") or "0")
        self.driver.find_element(
            By.CSS_SELECTOR, ".amount-input-group .amount-btn-plus"
        ).click()
        self.wait_for(
            lambda d: Decimal(
                d.find_element(By.NAME, "amount").get_attribute("value") or "0"
            )
            > before,
            "amount to increase after tapping +",
        )

    def test_searchable_select_tap_on_mobile(self):
        """Typing filters the category dropdown and tapping selects it."""
        self.login_as_officer()
        self.goto("expense_create_view", self.project.pk)
        text_input = self.driver.find_element(
            By.CSS_SELECTOR, ".searchable-select-input"
        )
        self.driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'});"
            "arguments[0].focus(); arguments[0].click();",
            text_input,
        )
        text_input.send_keys("Fee")
        self.wait_for(
            lambda d: bool(
                d.find_elements(By.CSS_SELECTOR, ".searchable-select-option")
            ),
            "filtered options to appear",
        )
        option = self.driver.find_element(
            By.CSS_SELECTOR, ".searchable-select-option"
        )
        self.driver.execute_script("arguments[0].click()", option)
        self.wait_for(
            lambda d: bool(
                d.execute_script(
                    "return document.querySelector("
                    "'select[data-searchable]').value"
                )
            ),
            "native select to hold a value after tapping an option",
        )

    def test_note_collapse_on_mobile(self):
        """'Show more' expands the remainder of a truncated note."""
        self.login_as_officer()
        self.goto("note_list")
        toggle = self.driver.find_element(By.CSS_SELECTOR, ".note-toggle")
        target_id = toggle.get_attribute("href").split("#")[-1]
        toggle.click()
        self.wait_for(
            lambda d: "show"
            in (
                d.find_element(By.ID, target_id).get_attribute("class") or ""
            ).split(),
            "note remainder to expand",
        )

    # ------------------------------------------------------------------
    # Phase 6: narrowest viewport, error page, print
    # ------------------------------------------------------------------

    def test_pages_fit_320px_viewport(self):
        """Key pages also fit a 320px-wide phone.

        Admin is skipped here: the test harness does not serve Django
        admin's static CSS, so its unstyled layout overflows spuriously
        (it passes at 390px and is styled correctly in deployment).
        """
        self.login_as_officer()
        self.set_viewport(320, 700, mobile=True)
        for label, name, args in self.PAGES:
            if label == "admin index":
                continue
            with self.subTest(page=label):
                self.goto(name, *self._args(args))
                self.assert_no_horizontal_overflow()

    def test_404_page_fits_mobile_viewport(self):
        """The custom 404 page fits the phone viewport."""
        self.login_as_officer()
        self.driver.get(self.live_server_url + "/en/entities/99999999/")
        self.assert_no_horizontal_overflow()

    def test_report_print_media_matches_screen(self):
        """Print emulation hides the nav and keeps the report grid."""
        self.login_as_officer()
        self.goto("balance_sheet", self.project.pk)
        self.driver.execute_cdp_cmd(
            "Emulation.setEmulatedMedia", {"media": "print"}
        )
        try:
            topnav_display = self.driver.execute_script(
                "return getComputedStyle(document.getElementById('topnav')).display"
            )
            self.assertEqual(topnav_display, "none")
            self.assertTrue(
                self.driver.find_element(
                    By.CSS_SELECTOR, ".report-list"
                ).is_displayed()
            )
            if os.environ.get("FARM_UI_CAPTURE_MOBILE"):
                self.driver.save_screenshot(
                    str(SCREENSHOTS_DIR / "mobile_print_balance.png")
                )
        finally:
            self.driver.execute_cdp_cmd(
                "Emulation.setEmulatedMedia", {"media": ""}
            )


class MobilePaginationUiTests(UiTestCase):
    """The shared pagination partial on a phone, with enough rows to page."""

    # app_operation.views.list paginates operations in batches of 25.
    PAGE_SIZE = 25

    def setUp(self):
        super().setUp()
        self.set_viewport(*MOBILE_VIEWPORT, mobile=True)
        self.person = make_person("Pagination Person")
        inject_person_fund(self.world, self.person, Decimal("2000.00"), self.officer)
        for i in range(self.PAGE_SIZE + 5):
            CashWithdrawalOperation(
                source=self.person,
                destination=self.world,
                amount=Decimal("10.00"),
                operation_type=OperationType.CASH_WITHDRAWAL,
                date=date.today(),
                description=f"Ledger row {i}",
                officer=self.officer,
            ).save()

    def tearDown(self):
        try:
            self.reset_viewport()
        finally:
            super().tearDown()

    def _page_items(self):
        return self.driver.execute_script(
            """
            return [...document.querySelectorAll('.pagination .page-item')]
              .filter(li => li.querySelector('.page-link'))
              .map(li => ({
                text: li.textContent.trim(),
                display: getComputedStyle(li).display,
                active: li.classList.contains('active'),
                href: li.querySelector('a')
                  ? li.querySelector('a').getAttribute('href')
                  : null,
              }));
            """
        )

    def test_pagination_fits_and_preserves_filters(self):
        """Page 2 fits, keeps filters in its links and hides first/last."""
        self.login_as_officer()
        self.driver.get(
            self.absurl("operation_list_view", self.person.pk)
            + "?date_from=2000-01-01&page=2"
        )
        self.assert_no_horizontal_overflow()

        items = self._page_items()
        self.assertTrue(items, "pagination did not render on the operation list")

        # First/last controls are hidden on a phone; previous/next stay.
        self.assertTrue(
            any(item["display"] == "none" for item in items),
            f"first/last controls not hidden on mobile: {items}",
        )

        links = [item for item in items if item["href"]]
        self.assertTrue(links, f"pagination has no links: {items}")
        for link in links:
            self.assertIn("date_from=2000-01-01", link["href"], link)
        self.assertTrue(
            any("page=1" in (item["href"] or "") for item in items),
            f"previous-page link missing: {items}",
        )
        self.assertTrue(
            any(item["active"] for item in items),
            f"current page not marked: {items}",
        )


class MobileWizardUiTests(UiTestCase):
    """Sale/purchase wizard steps fit a phone, checked at every step."""

    def setUp(self):
        super().setUp()
        self.set_viewport(*MOBILE_VIEWPORT, mobile=True)
        self.vendor = make_vendor(self.project, name="Wizard Vendor")
        self.client = make_client(self.project, name="Wizard Client")
        self.template = make_product_template(
            self.project, name="Wizard Feed", default_unit="Kg"
        )
        self.product = make_moved_product(
            self.project, self.template, Decimal("100"), Decimal("3.00"),
            self.officer, vendor=self.vendor,
        )

    def tearDown(self):
        try:
            self.reset_viewport()
        finally:
            super().tearDown()

    def _capture(self, label):
        if os.environ.get("FARM_UI_CAPTURE_MOBILE"):
            slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
            self.driver.save_screenshot(
                str(SCREENSHOTS_DIR / f"mobile_{slug}.png")
            )
        if capture_all_enabled():
            save_review_shot(self.driver, getattr(self, "_capture_kind", "mobile"), label)
        if capture_all_enabled():
            save_review_shot(self.driver, getattr(self, "_capture_kind", "mobile"), label)

    def _apply_viewport(self, kind):
        self._capture_kind = kind
        if kind == "desktop":
            self.reset_viewport()
        else:
            self.set_viewport(*MOBILE_VIEWPORT, mobile=True)

    def _drive_purchase_wizard(self):
        self.login_as_officer()
        self.goto("purchase_wizard_step1", self.project.pk)
        self._capture("purchase wizard step 1")
        self.assert_no_horizontal_overflow()
        self.select("vendor", self.vendor.pk)
        self.fill("description", "Mobile purchase")
        self.click_wizard_next()
        self.wait_for_url_contains("/2/")
        self._capture("purchase wizard step 2")
        self.assert_no_horizontal_overflow()
        self.fill_amount(Decimal("300.00"), "total_amount")
        self.click_wizard_next()
        self.wait_for_url_contains("/3/")
        self._capture("purchase wizard step 3")
        self.assert_no_horizontal_overflow()
        self.fill_amount(Decimal("100.00"), "amount_paid")
        self.click_wizard_next()
        self.wait_for_url_contains("invoice")
        self._capture("purchase invoice")
        self.assert_no_horizontal_overflow()
        self.goto("purchase_select_template", self.project.pk)
        self._capture("purchase select template")
        self.assert_no_horizontal_overflow()
        self.goto_query("purchase_add_item", self.project.pk, template_id=self.template.pk)
        self._capture("purchase add item")
        self.assert_no_horizontal_overflow()

    def test_purchase_wizard_steps_fit_mobile_viewport(self):
        """Purchase: steps 1-3, invoice, template picker and add-item fit."""
        self._apply_viewport("mobile")
        self._drive_purchase_wizard()

    def test_purchase_wizard_desktop_capture(self):
        """Desktop review screenshots of every purchase wizard screen."""
        if not capture_all_enabled():
            self.skipTest("set FARM_UI_CAPTURE_ALL=1 to capture review screenshots")
        self._apply_viewport("desktop")
        self._drive_purchase_wizard()

    def _drive_sale_wizard(self):
        self.login_as_officer()
        self.goto("sale_wizard_step1", self.project.pk)
        self._capture("sale wizard step 1")
        self.assert_no_horizontal_overflow()
        self.select("client", self.client.pk)
        self.fill("description", "Mobile sale")
        self.click_wizard_next()
        self.wait_for_url_contains("/2/")
        self._capture("sale wizard step 2")
        self.assert_no_horizontal_overflow()
        self.fill_amount(Decimal("500.00"), "total_amount")
        self.click_wizard_next()
        self.wait_for_url_contains("/3/")
        self._capture("sale wizard step 3")
        self.assert_no_horizontal_overflow()
        self.fill_amount(Decimal("200.00"), "amount_paid")
        self.click_wizard_next()
        self.wait_for_url_contains("invoice")
        self._capture("sale invoice")
        self.assert_no_horizontal_overflow()
        self.goto("sale_select_product", self.project.pk)
        self._capture("sale select product")
        self.assert_no_horizontal_overflow()
        self.goto_query("sale_add_item", self.project.pk, product_id=self.product.pk)
        self._capture("sale add item")
        self.assert_no_horizontal_overflow()

    def test_sale_wizard_steps_fit_mobile_viewport(self):
        """Sale: steps 1-3, invoice, product picker and add-item fit."""
        self._apply_viewport("mobile")
        self._drive_sale_wizard()

    def test_sale_wizard_desktop_capture(self):
        """Desktop review screenshots of every sale wizard screen."""
        if not capture_all_enabled():
            self.skipTest("set FARM_UI_CAPTURE_ALL=1 to capture review screenshots")
        self._apply_viewport("desktop")
        self._drive_sale_wizard()


class MobileProjectSetupUiTests(UiTestCase):
    """Project-setup wizard steps 1-7 fit a phone, driven via Continue."""

    # Empty now that the indicator hides its labels below `sm` (Phase 3d fix).
    KNOWN_OVERFLOW_STEPS = set()

    def setUp(self):
        super().setUp()
        self.set_viewport(*MOBILE_VIEWPORT, mobile=True)

    def tearDown(self):
        try:
            self.reset_viewport()
        finally:
            super().tearDown()

    def _capture(self, label):
        if os.environ.get("FARM_UI_CAPTURE_MOBILE"):
            slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
            self.driver.save_screenshot(
                str(SCREENSHOTS_DIR / f"mobile_{slug}.png")
            )
        if capture_all_enabled():
            save_review_shot(self.driver, getattr(self, "_capture_kind", "mobile"), label)

    def _apply_viewport(self, kind):
        self._capture_kind = kind
        if kind == "desktop":
            self.reset_viewport()
        else:
            self.set_viewport(*MOBILE_VIEWPORT, mobile=True)

    def _assert_step_fits(self, step):
        if step in self.KNOWN_OVERFLOW_STEPS:
            # Still measure, so the debt stays visible in failure artifacts.
            self.layout_metrics()
            return
        self.assert_no_horizontal_overflow()

    def _drive_setup(self):
        self.login_as_officer()
        self.goto("project_create")
        self._capture("project setup step 1")
        self._assert_step_fits(1)
        self.fill("name", "Mobile Probe Farm")
        self.fill_date("start_date", date.today().isoformat())
        self.click_wizard_next()
        for step in range(2, 8):
            self.wait_for_url_contains(f"/setup/{step}/")
            self._capture(f"project setup step {step}")
            self._assert_step_fits(step)
            if step < 7:
                self.click_wizard_next()

    def test_project_setup_steps_fit_mobile_viewport(self):
        """Every setup step fits; step 1 is filled, the rest are continued.

        The Skip button is not used: its JS creates a token-less form and
        403s (pre-existing bug, unrelated to layout).
        """
        self._apply_viewport("mobile")
        self._drive_setup()

    def test_project_setup_desktop_capture(self):
        """Desktop review screenshots of every project-setup step."""
        if not capture_all_enabled():
            self.skipTest("set FARM_UI_CAPTURE_ALL=1 to capture review screenshots")
        self._apply_viewport("desktop")
        self._drive_setup()


class MobileRtlUiTests(UiTestCase):
    """Key pages fit a phone in Arabic (RTL), where labels run longer."""

    PAGES = [
        ("entity list", "entity_list", ()),
        ("entity detail", "entity_detail", ("__project__",)),
        ("operation list", "operation_list_view", ("__project__",)),
        ("payables", "entity_payables_list", ("__project__",)),
        ("balance sheet", "balance_sheet", ("__project__",)),
        ("income statement", "income_statement", ("__project__",)),
        ("create operation form", "operation_create_view", ("__project__", "cash-withdrawal")),
        ("notes", "note_list", ()),
    ]

    def setUp(self):
        super().setUp()
        self.set_viewport(*MOBILE_VIEWPORT, mobile=True)

    def tearDown(self):
        try:
            self.reset_viewport()
        finally:
            super().tearDown()

    def _ar_url(self, name, args):
        resolved = tuple(
            self.project.pk if a == "__project__" else a for a in args
        )
        path = reverse(name, args=resolved)
        self.assertTrue(path.startswith("/en/"), path)
        return self.live_server_url + "/ar" + path[3:]

    def test_arabic_pages_fit_mobile_viewport(self):
        """Arabic pages are RTL and fit the phone viewport."""
        self.login_as_officer()
        for label, name, args in self.PAGES:
            with self.subTest(page=label):
                self.driver.get(self._ar_url(name, args))
                direction = self.driver.execute_script(
                    "return document.documentElement.dir"
                )
                self.assertEqual(direction, "rtl", f"{label} is not RTL")
                if os.environ.get("FARM_UI_CAPTURE_MOBILE"):
                    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
                    self.driver.save_screenshot(
                        str(SCREENSHOTS_DIR / f"mobile_ar_{slug}.png")
                    )
                if capture_all_enabled():
                    save_review_shot(self.driver, "ar", label)
                self.assert_no_horizontal_overflow()
