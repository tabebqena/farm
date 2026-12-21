"""Operation list views.

:class:`OperationListView` renders the paginated, filterable list of operations
for an entity; :class:`AllOperationsListView` does the same for the whole
ledger. Filtering (date range + counterparty + amount + description
similarity + operation-type badges) lives in
:mod:`apps.app_operation.filtering` so the CSV/PDF exports answer exactly the
same query.
"""

from django.conf import settings
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Q
from django.shortcuts import render
from django.views import View

from apps.app_base.logging_utils import logger
from apps.app_base.navigation import set_entity_navigation
from apps.app_entity.models import Entity
from apps.app_base.dates import as_business_date
from apps.app_operation.balances import balances_by_date
from apps.app_operation.filtering import (
    apply_filters,
    available_counterparty_choices,
    available_type_choices,
    cast_operations,
    parse_filters,
    querystring_without_page,
)
from apps.app_operation.models.operation import Operation
from farm.shortcuts import get_object_or_404


class _OperationListMixin:
    """Shared date-group helpers for operation list views."""

    @staticmethod
    def _annotate_period_headers(operations):
        """Flag rows that begin a new year, month or day for separator rendering."""
        last_year = None
        last_month = None
        last_day = None
        for item in operations:
            op_date = as_business_date(item["operation"].date)
            if op_date.year != last_year:
                item["year_header"] = op_date.year
                last_year = op_date.year
                last_month = None
                last_day = None
            if last_month != (op_date.year, op_date.month):
                item["month_header"] = op_date.replace(day=1)
                last_month = (op_date.year, op_date.month)
                last_day = None
            if last_day != op_date:
                item["day_header"] = op_date
                last_day = op_date
        return operations


class OperationListView(_OperationListMixin, View):
    """List all operations involving a person."""

    def get(self, request, *args, **kwargs):
        """Render the operations involving an entity."""
        person_pk = kwargs["person_pk"]
        logger.debug(
            f"Fetching entity for operation listing | entity_pk={person_pk} | "
            f"user={request.user.username}"
        )
        entity_person = get_object_or_404(
            Entity,
            pk=person_pk,
            error_message="Entity not found or has been deleted."
        )
        logger.debug(
            f"Entity loaded | entity_id={entity_person.id} | entity_name={entity_person.name}"
        )

        logger.debug(f"Fetching operations involving entity | entity_id={entity_person.id}")
        entity_operations = Operation.objects.filter(
            Q(source=entity_person) | Q(destination=entity_person)
        )

        # Available operation types for the filter: the ones this entity actually
        # has, mapped to their human-readable labels, alphabetically sorted.
        available_types, operation_type_choices = available_type_choices(
            entity_operations
        )

        # Available counterparties: the other side of this entity's operations.
        counterparty_choices = available_counterparty_choices(
            entity_operations, entity=entity_person
        )

        filters = parse_filters(request, available_types, counterparty_choices)
        filtered_operations = apply_filters(entity_operations, filters)

        logger.debug(f"Operations query executed | count={filtered_operations.count()}")

        proxy_operations = cast_operations(filtered_operations)
        logger.debug(
            f"Operations loaded | count={len(proxy_operations)} | "
            f"entity_id={entity_person.id}"
        )

        # Precompute user-friendly settlement values for the list template.
        # The kind (one_shot / paid / repayed) and paid/remaining/percent are
        # computed by Operation.settlement_summary().
        operations = [
            {"operation": op, **op.settlement_summary()} for op in proxy_operations
        ]

        paginator = Paginator(operations, 25)
        page_number = request.GET.get('page', 1)
        try:
            page_obj = paginator.page(page_number)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        # Annotate rows with the period boundaries they start so the template
        # can render distinct year / month / day separators between groups.
        page_operations = self._annotate_period_headers(page_obj.object_list)

        # End-of-day cash balance for the gear menu's optional extra
        # (rendered hidden below each day's cards; the page script only
        # unhides it, nothing is persisted). Stamped on the last rendered
        # row of each day present on this page, so a day split across pages
        # shows its (identical) end-of-day balance on both pages. Priced
        # over the entity's full payment ledger, not this filtered page.
        if page_operations:
            day_balances = balances_by_date(
                entity_person,
                {as_business_date(item["operation"].date) for item in page_operations},
            )
            for index, item in enumerate(page_operations):
                item["day_balance"] = None
                next_item = (
                    page_operations[index + 1]
                    if index + 1 < len(page_operations)
                    else None
                )
                if next_item is None or next_item.get("day_header"):
                    item["day_balance"] = day_balances[
                        as_business_date(item["operation"].date)
                    ]

        # Preserve active filters across pagination links.
        querystring = querystring_without_page(request)

        # Replace the ambiguous "Entity" navigation label with the entity's display name
        set_entity_navigation(request, entity_person)

        context = {
            "entity_person": entity_person,
            "operations": page_operations,
            "page_obj": page_obj,
            "paginator": paginator,
            "balance": entity_person.balance,
            "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
            "operation_type_choices": operation_type_choices,
            "counterparty_choices": counterparty_choices,
            "filters": filters,
            "querystring": querystring,
        }
        return render(request, "app_operation/operation_list.html", context)


class AllOperationsListView(_OperationListMixin, View):
    """List every operation, regardless of the entities involved."""

    template_name = "app_operation/all_operations_list.html"

    def get(self, request, *args, **kwargs):
        """Render the paginated, filterable list of all operations."""
        logger.debug(f"Fetching all operations | user={request.user.username}")
        all_operations = Operation.objects.select_related(
            "source", "destination"
        )

        # Available operation types: the ones present in the ledger, mapped to
        # their human-readable labels, alphabetically sorted.
        available_types, operation_type_choices = available_type_choices(
            all_operations
        )

        # Available counterparties: every entity on either side of a row.
        counterparty_choices = available_counterparty_choices(all_operations)

        filters = parse_filters(request, available_types, counterparty_choices)
        filtered_operations = apply_filters(all_operations, filters)

        logger.debug(
            f"All-operations query executed | count={filtered_operations.count()}"
        )

        # Re-cast each row to its proxy subclass so per-type settlement and
        # display behaviour works outside an entity-scoped queryset.
        operations = [
            {"operation": op, **op.settlement_summary()}
            for op in cast_operations(filtered_operations)
        ]

        paginator = Paginator(operations, 25)
        page_number = request.GET.get("page", 1)
        try:
            page_obj = paginator.page(page_number)
        except PageNotAnInteger:
            page_obj = paginator.page(1)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)

        # Annotate rows with the period boundaries they start so the template
        # can render distinct year / month / day separators between groups.
        page_operations = self._annotate_period_headers(page_obj.object_list)

        # Preserve active filters across pagination links.
        querystring = querystring_without_page(request)

        context = {
            "operations": page_operations,
            "page_obj": page_obj,
            "paginator": paginator,
            "operation_type_choices": operation_type_choices,
            "counterparty_choices": counterparty_choices,
            "filters": filters,
            "querystring": querystring,
        }
        return render(request, self.template_name, context)
