"""Report views.

Provides the report hub and the financial-statement views — income statement
(P&L), balance sheet, cash-flow statement and statement of changes in equity —
scoped to an entity and a date range (``?start=YYYY-MM-DD&end=YYYY-MM-DD``,
both inclusive; absent bounds mean all time). Statement data is built in
:mod:`apps.app_report.reporting`.
"""

from datetime import date, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import logger
from apps.app_base.navigation import set_entity_navigation
from apps.app_entity.models import Entity
from farm.shortcuts import get_object_or_404

from . import reporting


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
        context["statement"] = reporting.income_statement(entity, start, end)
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
        return render(request, self.template_name, context)


class CashFlowView(_ReportBaseView):
    """Cash Flow Statement for an entity over the selected range."""

    template_name = "app_report/cash_flow.html"

    def get(self, request, *args, **kwargs):
        """Render the cash-flow statement."""
        entity, start, end = self._resolve(kwargs["entity_pk"])
        context = self._base_context(entity, start, end)
        context["statement"] = reporting.cash_flow(entity, start, end)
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
