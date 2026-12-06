"""Operation list view.

:class:`OperationListView` renders the paginated, filterable list of operations
for an entity.
"""

from django.conf import settings
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Q
from django.shortcuts import render
from django.utils.dateparse import parse_date
from django.views import View

from apps.app_base.logging_utils import logger
from apps.app_base.navigation import set_entity_navigation
from farm.shortcuts import get_object_or_404
from apps.app_entity.models import Entity
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PROXY_MAP

# Operation types hidden from the list while no type is explicitly selected in
# the badge filter. Consumption rows are high-volume feed/medicine write-offs
# and would otherwise drown the financial operations in the history. Their
# badge stays available (unselected by default), so clicking it brings them
# back, alone or with other types.
DEFAULT_HIDDEN_TYPES = (OperationType.CONSUMPTION,)


class _OperationListMixin:
    """Shared filtering and date-group helpers for operation list views."""

    @staticmethod
    def _parse_filters(request, available_types):
        """Read and validate date-range and operation-type filters from GET.

        The type filter is a badge row: when nothing has been submitted every
        available type except :data:`DEFAULT_HIDDEN_TYPES` is selected, which
        hides consumption operations by default while keeping the badge
        available. Once the form is applied (``types_filter=1``) or an explicit
        ``types`` list is present, exactly the submitted set is used — so
        turning every badge off shows no operations instead of falling back to
        the default.
        """
        valid_types = set(OperationType.values)
        requested_types = [
            value
            for value in request.GET.getlist("types")
            if value in valid_types
        ]
        explicit = bool(requested_types) or request.GET.get("types_filter") == "1"
        selected_types = (
            requested_types
            if explicit
            else sorted(set(available_types) - set(DEFAULT_HIDDEN_TYPES))
        )
        return {
            "date_from": parse_date(request.GET.get("date_from", "")),
            "date_to": parse_date(request.GET.get("date_to", "")),
            "types": selected_types,
            "types_provided": explicit,
            "date_from_raw": request.GET.get("date_from", ""),
            "date_to_raw": request.GET.get("date_to", ""),
        }

    @staticmethod
    def _annotate_period_headers(operations):
        """Flag rows that begin a new year, month or day for separator rendering."""
        last_year = None
        last_month = None
        last_day = None
        for item in operations:
            op_date = item["operation"].date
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
        type_labels = dict(OperationType.choices)
        available_types = set(
            entity_operations.values_list("operation_type", flat=True).distinct()
        )
        operation_type_choices = sorted(
            (
                {"value": value, "label": type_labels.get(value, value)}
                for value in available_types
            ),
            key=lambda choice: choice["label"],
        )

        filters = self._parse_filters(request, available_types)
        filtered_operations = entity_operations.filter(
            operation_type__in=filters["types"]
        )
        if filters["date_from"]:
            filtered_operations = filtered_operations.filter(
                date__gte=filters["date_from"]
            )
        if filters["date_to"]:
            filtered_operations = filtered_operations.filter(
                date__lte=filters["date_to"]
            )

        all_operations = filtered_operations.order_by("-date", "-created_at")
        logger.debug(f"Operations query executed | count={all_operations.count()}")

        proxy_operations = [
            PROXY_MAP.get(op.operation_type, Operation).objects.get(pk=op.pk)
            for op in all_operations
        ]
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

        # Preserve active filters across pagination links.
        query_params = request.GET.copy()
        query_params.pop("page", None)
        querystring = query_params.urlencode()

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
        type_labels = dict(OperationType.choices)
        available_types = set(
            all_operations.values_list("operation_type", flat=True).distinct()
        )
        operation_type_choices = sorted(
            (
                {"value": value, "label": type_labels.get(value, value)}
                for value in available_types
            ),
            key=lambda choice: choice["label"],
        )

        filters = self._parse_filters(request, available_types)
        filtered_operations = all_operations.filter(
            operation_type__in=filters["types"]
        )
        if filters["date_from"]:
            filtered_operations = filtered_operations.filter(
                date__gte=filters["date_from"]
            )
        if filters["date_to"]:
            filtered_operations = filtered_operations.filter(
                date__lte=filters["date_to"]
            )

        ordered_operations = filtered_operations.order_by("-date", "-created_at")
        logger.debug(
            f"All-operations query executed | count={ordered_operations.count()}"
        )

        # Re-cast each row to its proxy subclass so per-type settlement and
        # display behaviour works outside an entity-scoped queryset.
        operations = [
            {"operation": op, **op.settlement_summary()}
            for op in ordered_operations.cast()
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
        query_params = request.GET.copy()
        query_params.pop("page", None)
        querystring = query_params.urlencode()

        context = {
            "operations": page_operations,
            "page_obj": page_obj,
            "paginator": paginator,
            "operation_type_choices": operation_type_choices,
            "filters": filters,
            "querystring": querystring,
        }
        return render(request, self.template_name, context)
