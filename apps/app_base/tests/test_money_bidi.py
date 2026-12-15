"""Arabic (RTL) money-display guards.

Regression coverage for the reversed Arabic amounts in form summaries:

- ``.money`` / ``.amount-total`` must isolate their LTR embedding. With
  ``unicode-bidi: plaintext`` the paragraph direction is taken from the first
  strong character, so the Arabic currency symbol (``ج.م``) flipped the amount
  back to RTL and stranded its sign at the wrong end (``500.00 ج.م+``).
- The accounting-adjustment summary must read the effective amount from the
  locale-independent ``data-effective-amount`` attribute instead of parsing
  the rendered text, whose ``ج.م`` dots corrupted the value (``500.00`` read
  back as ``0.5``).
- Every live-summary element the ``FarmMoney`` JS writes into must carry the
  ``money`` class so the CSS above applies to it.
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


def _project_file(*parts):
    return (Path(settings.BASE_DIR).joinpath(*parts)).read_text(encoding="utf-8")


def _css_block(css, selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match is not None, f"{selector} rule not found in main.css"
    return match.group(1)


class MoneyBidiCssTests(SimpleTestCase):
    def setUp(self):
        self.css = _project_file("static", "css", "main.css")

    def test_money_class_isolates_ltr(self):
        block = _css_block(self.css, ".money")
        self.assertIn("direction: ltr", block)
        self.assertIn("unicode-bidi: isolate", block)
        self.assertNotIn("plaintext", block)

    def test_amount_total_class_isolates_ltr(self):
        block = _css_block(self.css, ".amount-total")
        self.assertIn("direction: ltr", block)
        self.assertIn("unicode-bidi: isolate", block)
        self.assertNotIn("plaintext", block)


class AdjustmentSummaryBidiTests(SimpleTestCase):
    def setUp(self):
        self.template = _project_file(
            "apps", "app_adjustment", "templates", "app_adjustment",
            "record_adjustment.html",
        )

    def test_effective_amount_comes_from_data_attribute(self):
        self.assertIn(
            'data-effective-amount="{{ operation.effective_amount|unlocalize }}"',
            self.template,
        )
        self.assertIn("dataset.effectiveAmount", self.template)

    def test_summary_spans_carry_money_class(self):
        self.assertIn('class="font-monospace money" id="sumEffective"', self.template)
        self.assertIn(
            'class="font-monospace fw-bold money" id="sumAdjustment"', self.template
        )
        self.assertIn('class="font-monospace fs-5 money" id="sumTotal"', self.template)
        self.assertIn('fs-5 money" id="effectiveAmount"', self.template)

    def test_js_class_rewrite_keeps_money_class(self):
        self.assertIn(
            "sumAdjustment.className = 'font-monospace fw-bold money '",
            self.template,
        )


class SimilarFormSummaryBidiTests(SimpleTestCase):
    """Live-summary spans in the sibling forms stay LTR-isolated money."""

    def test_item_adjustment_summary_spans(self):
        source = _project_file(
            "apps", "app_adjustment", "templates", "app_adjustment",
            "record_item_adjustment.html",
        )
        self.assertIn('class="fw-bold money new-total"', source)
        self.assertIn('class="fw-bold money delta"', source)
        self.assertIn('class="fw-bold fs-5 money" id="totalDelta"', source)

    def test_sale_add_item_summary_spans(self):
        source = _project_file(
            "apps", "app_operation", "templates", "app_operation",
            "sale_add_item.html",
        )
        self.assertIn('id="header-total-cost" class="money"', source)
        self.assertIn('id="line-profit-loss-per-unit" class="money"', source)
        self.assertIn('class="fs-5 money ', source)

    def test_evaluation_summary_spans(self):
        source = _project_file(
            "apps", "app_operation", "templates", "app_operation",
            "evaluation_form.html",
        )
        self.assertIn('class="fw-bold money" id="summary-unit-price"', source)
        self.assertIn('class="fw-bold money" id="summary-total-value"', source)
        self.assertIn('id="delta-amount" class="money"', source)

    def test_invoice_formset_row_total(self):
        source = _project_file(
            "apps", "app_operation", "templates", "app_operation", "snippets",
            "create-form", "invoice_formset.html",
        )
        self.assertIn(
            'class="row-total fw-bold text-muted small font-monospace money pt-1"',
            source,
        )

    def test_fund_balance_snippet(self):
        source = _project_file(
            "apps", "app_operation", "templates", "app_operation", "snippets",
            "create-form", "fund-balance.html",
        )
        self.assertIn('class="fw-bold fs-5 money"', source)

    def test_invoice_summary_rows(self):
        for name in ("purchase_invoice.html", "sale_invoice.html"):
            source = _project_file(
                "apps", "app_operation", "templates", "app_operation", name,
            )
            self.assertEqual(source.count('class="kv-value money"'), 3, name)
