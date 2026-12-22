"""Report views.

Provides the report hub and the financial-statement views — income statement
(P&L), biological & valuation changes, balance sheet, cash-flow statement and
statement of changes in equity — scoped to an entity and a date range
(``?start=YYYY-MM-DD&end=YYYY-MM-DD``, both inclusive; absent bounds mean all
time). Statement data is built in :mod:`apps.app_report.reporting`.
"""

from datetime import date, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import logger
from apps.app_base.navigation import set_entity_navigation
from apps.app_entity.models import Entity
from apps.app_transaction.transaction_type import (
    TransactionType,
    _TX_OPERATION_MAP,
)
from farm.shortcuts import get_object_or_404

from . import reporting


def _operations_url(entity, operation_types, start=None, end=None):
    """Operation-list drill-down filtered by operation types + range.

    The list view accepts repeated ``types`` plus ``date_from``/``date_to``
    bounds (same preset pattern as the Basic Numbers links).
    """
    params = {}
    if operation_types:
        params["types"] = [getattr(t, "value", t) for t in operation_types]
    if start is not None:
        params["date_from"] = start.isoformat()
    if end is not None:
        params["date_to"] = end.isoformat()
    base = reverse("operation_list_view", kwargs={"person_pk": entity.pk})
    return f"{base}?{urlencode(params, doseq=True)}" if params else base


class _ReportBaseView(LoginRequiredMixin, View):
    """Shared plumbing for report views (login + entity/range resolution)."""

    template_name: str

    def _resolve_range(self):
        """Parse the ``?start=``/``?end=`` bounds (inclusive dates).

        Returns ``(start, end)``; each is ``None`` when absent (unbounded).
        Unparseable or inverted ranges fall back to all-time with an error
        message, so old links never hard-fail.
        """
        raw_start = self.request.GET.get("start", "")
        raw_end = self.request.GET.get("end", "")
        try:
            start = date.fromisoformat(raw_start) if raw_start else None
            end = date.fromisoformat(raw_end) if raw_end else None
        except ValueError:
            messages.error(
                self.request, _("Invalid date range; showing all time instead.")
            )
            return None, None
        if start is not None and end is not None and end < start:
            messages.error(
                self.request,
                _("End date is before start date; showing all time instead."),
            )
            return None, None
        return start, end

    def _resolve(self, entity_pk):
        """Load the entity and the selected date range."""
        logger.debug(f"Resolving report scope | entity_pk={entity_pk}")
        entity = get_object_or_404(
            Entity,
            pk=entity_pk,
            error_message=_("Entity not found or has been deleted."),
        )
        start, end = self._resolve_range()
        return entity, start, end

    def _base_context(self, entity, start, end):
        """Build the shared report template context."""
        set_entity_navigation(self.request, entity)
        today = date.today()
        year_start = date(today.year, 1, 1)
        last_12_start = today - timedelta(days=365)
        presets = [
            ("all", _("All time"), ""),
            (
                "year",
                _("This year"),
                urlencode({"start": year_start.isoformat(), "end": today.isoformat()}),
            ),
            (
                "last12",
                _("Last 12 months"),
                urlencode(
                    {"start": last_12_start.isoformat(), "end": today.isoformat()}
                ),
            ),
        ]

        def _qs(s, e):
            params = {}
            if s is not None:
                params["start"] = s.isoformat()
            if e is not None:
                params["end"] = e.isoformat()
            return urlencode(params)

        if start is None and end is None:
            active_preset = "all"
        elif (start, end) == (year_start, today):
            active_preset = "year"
        elif (start, end) == (last_12_start, today):
            active_preset = "last12"
        else:
            active_preset = "custom"
        return {
            "entity": entity,
            "start_date": start,
            "end_date": end,
            "range_query": _qs(start, end),
            "presets": presets,
            "active_preset": active_preset,
            "today": today,
            "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
        }

    def get(self, request, *args, **kwargs):
        """Render the report page for the selected entity/range."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        context = self._base_context(entity, start, end)
        return render(request, self.template_name, context)


class ReportsHubView(_ReportBaseView):
    """Financial Reports hub for an entity."""

    template_name = "app_report/report_hub.html"


class BasicNumbersView(_ReportBaseView):
    """Basic project numbers (R14): plain totals with drill-down links."""

    template_name = "app_report/basic_numbers.html"

    def get(self, request, *args, **kwargs):
        """Render the basic numbers (project entities only)."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        if not entity.is_project:
            raise PermissionDenied(
                _("Basic Numbers is only available for project entities.")
            )
        context = self._base_context(entity, start, end)
        context["statement"] = reporting.basic_numbers(entity, start, end)
        context["links"] = self._drill_down_links(entity, start, end)
        return render(request, self.template_name, context)

    @staticmethod
    def _drill_down_links(entity, start, end):
        """Preset-filter drill-down URLs matching the page's own range.

        Operations links use the operation list's existing ``types`` +
        ``date_from``/``date_to`` filters; cash links use the payment
        transactions page's ``type`` + ``start``/``end`` filters.
        """

        def operations_url(operation_type):
            params = {"types": operation_type}
            if start is not None:
                params["date_from"] = start.isoformat()
            if end is not None:
                params["date_to"] = end.isoformat()
            base = reverse(
                "operation_list_view", kwargs={"person_pk": entity.pk}
            )
            return f"{base}?{urlencode(params)}"

        def cash_url(tx_type=None):
            params = {}
            if tx_type is not None:
                params["type"] = tx_type
            if start is not None:
                params["start"] = start.isoformat()
            if end is not None:
                params["end"] = end.isoformat()
            base = reverse(
                "entity_payment_transactions_list", args=[entity.pk]
            )
            return f"{base}?{urlencode(params)}" if params else base

        def as_of_url(name):
            """Balance drill-down honoring the card's as-of date.

            The balance cards are as of ``end`` (else today); a past ``end``
            is passed as ``?as_of=`` so the destination page shows the same
            date's snapshot instead of silently switching to today.
            """
            base = reverse(name, args=[entity.pk])
            if end is not None and end < date.today():
                return f"{base}?as_of={end.isoformat()}"
            return base

        def consumption_url():
            params = {"direction": "out", "op_type": "CONSUMPTION"}
            if start is not None:
                params["from"] = start.isoformat()
            if end is not None:
                params["to"] = end.isoformat()
            base = reverse("stock_history", args=[entity.pk])
            return f"{base}?{urlencode(params)}"

        return {
            "sales_operations": operations_url("SALE"),
            "purchases_operations": operations_url("PURCHASE"),
            "expenses_operations": operations_url("EXPENSE"),
            "sales_cash": cash_url("SALE_COLLECTION"),
            "purchases_cash": cash_url("PURCHASE_PAYMENT"),
            "expenses_cash": cash_url("EXPENSE_PAYMENT"),
            "consumption": consumption_url(),
            "inventory": as_of_url("stock_detail"),
            "payables": as_of_url("entity_payables_list"),
            "receivables": as_of_url("entity_receivables_list"),
            "cash": cash_url(),
        }


class IncomeStatementView(_ReportBaseView):
    """Income Statement (P&L) for a project over the selected range."""

    template_name = "app_report/income_statement.html"

    def get(self, request, *args, **kwargs):
        """Render the income statement (project entities only)."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        if not entity.is_project:
            raise PermissionDenied(
                _("The Income Statement is only available for project entities.")
            )
        context = self._base_context(entity, start, end)
        statement = reporting.income_statement(entity, start, end)
        context["statement"] = statement
        for context_key, segment in (
            ("revenue_rows", "revenue"),
            ("revenue_decrease_rows", "revenue_decrease"),
            ("expense_rows", "operating_expenses"),
            ("expense_decrease_rows", "operating_expenses_decrease"),
            ("other_income_rows", "other_income"),
            ("other_expense_rows", "other_expense"),
        ):
            context[context_key] = self._rows(entity, statement[segment], start, end)
        context["consumption_url"] = _operations_url(
            entity, ["CONSUMPTION"], start, end
        )
        return render(request, self.template_name, context)

    @staticmethod
    def _rows(entity, amounts, start, end):
        """Display rows (human label + operation drill-down) for one bucket.

        The builder stays keyed by transaction type (other callers pin that
        shape); the view resolves the human-readable type label and maps the
        transaction type to its operation types for the drill-down link.
        """
        rows = []
        for code, amount in amounts.items():
            tx_type = TransactionType(code)
            rows.append(
                {
                    "label": tx_type.label,
                    "amount": amount,
                    "url": _operations_url(
                        entity, _TX_OPERATION_MAP.get(tx_type, ()), start, end
                    ),
                }
            )
        return rows


class BiologicalChangesView(_ReportBaseView):
    """Births, deaths, consumption and capital-valuation changes (R15)."""

    template_name = "app_report/biological_changes.html"

    def get(self, request, *args, **kwargs):
        """Render the biological & valuation changes report (project only)."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        if not entity.is_project:
            raise PermissionDenied(
                _(
                    "Biological & valuation changes are only available for "
                    "project entities."
                )
            )
        context = self._base_context(entity, start, end)
        context["statement"] = reporting.biological_changes(entity, start, end)
        context["births_url"] = _operations_url(entity, ["BIRTH"], start, end)
        context["deaths_url"] = _operations_url(entity, ["DEATH"], start, end)
        context["valuations_url"] = _operations_url(
            entity, ["CAPITAL_GAIN", "CAPITAL_LOSS"], start, end
        )
        return render(request, self.template_name, context)


class CurrentResultView(_ReportBaseView):
    """Stock-inclusive current profit/loss for a project over the selected range."""

    template_name = "app_report/current_result.html"

    def get(self, request, *args, **kwargs):
        """Render the current profit/loss (realized result + unsold stock)."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        if not entity.is_project:
            raise PermissionDenied(
                _(
                    "The Current Profit & Loss report is only available for "
                    "project entities."
                )
            )
        context = self._base_context(entity, start, end)
        context["current"] = reporting.current_result(entity, start, end)
        context["lifetime"] = reporting.lifetime_result(entity)
        return render(request, self.template_name, context)


class SoldAnimalProfitabilityView(_ReportBaseView):
    """Profitability of animals sold in the selected range (or all time)."""

    template_name = "app_report/sold_animal_profitability.html"

    def get(self, request, *args, **kwargs):
        """Render the sold-animal profitability report (project entities only)."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        if not entity.is_project:
            raise PermissionDenied(
                _(
                    "Sold-animal profitability is only available for project "
                    "entities."
                )
            )

        context = self._base_context(entity, start, end)
        context["scope_is_all"] = start is None and end is None
        context["statement"] = reporting.sold_animal_profitability(entity, start, end)
        context["expenses_url"] = _operations_url(entity, ["EXPENSE"], start, end)
        consumption_params = {"direction": "out", "op_type": "CONSUMPTION"}
        if start is not None:
            consumption_params["from"] = start.isoformat()
        if end is not None:
            consumption_params["to"] = end.isoformat()
        history_base = reverse("stock_history", args=[entity.pk])
        context["consumption_url"] = (
            f"{history_base}?{urlencode(consumption_params)}"
        )
        return render(request, self.template_name, context)


class BalanceSheetView(_ReportBaseView):
    """Balance Sheet for a project as of the range end (default today)."""

    template_name = "app_report/balance_sheet.html"

    def get(self, request, *args, **kwargs):
        """Render the balance sheet (project entities only)."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        if not entity.is_project:
            raise PermissionDenied(
                _("The Balance Sheet is only available for project entities.")
            )
        context = self._base_context(entity, start, end)
        context["statement"] = reporting.balance_sheet(entity, end)
        context["links"] = self._drill_down_links(entity, end)
        return render(request, self.template_name, context)

    @staticmethod
    def _drill_down_links(entity, end):
        """Balance drill-downs honoring the sheet's as-of date (= ``end``).

        Same pattern as Basic Numbers: a past ``end`` is passed as
        ``?as_of=`` (payables/receivables/stock support the snapshot) and
        ``?end=`` for the payment page, whose balance card then shows the
        balance as of that date instead of today's.
        """

        def as_of_url(name):
            base = reverse(name, args=[entity.pk])
            if end is not None and end < date.today():
                return f"{base}?as_of={end.isoformat()}"
            return base

        payment_base = reverse("entity_payment_transactions_list", args=[entity.pk])
        return {
            "cash": (
                f"{payment_base}?end={end.isoformat()}"
                if end is not None
                else payment_base
            ),
            "receivables": as_of_url("entity_receivables_list"),
            "inventory": as_of_url("stock_detail"),
            "payables": as_of_url("entity_payables_list"),
        }


class CashFlowView(_ReportBaseView):
    """Cash Flow Statement for an entity over the selected range."""

    template_name = "app_report/cash_flow.html"

    def get(self, request, *args, **kwargs):
        """Render the cash-flow statement."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        context = self._base_context(entity, start, end)
        context["statement"] = reporting.cash_flow(entity, start, end)
        # Beginning cash is the balance at ``start - 1``; the payment page
        # shows that figure on its balance card when passed ``?end=``.
        payment_base = reverse("entity_payment_transactions_list", args=[entity.pk])
        context["beginning_url"] = (
            f"{payment_base}?end={(start - timedelta(days=1)).isoformat()}"
            if start is not None
            else payment_base
        )
        context["ending_url"] = (
            f"{payment_base}?end={end.isoformat()}" if end is not None else payment_base
        )
        return render(request, self.template_name, context)


class EquityStatementView(_ReportBaseView):
    """Statement of Changes in Equity for an entity over the selected range."""

    template_name = "app_report/equity_statement.html"

    def get(self, request, *args, **kwargs):
        """Render the statement of changes in equity."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        context = self._base_context(entity, start, end)
        context["statement"] = reporting.equity(entity, start, end)
        return render(request, self.template_name, context)
