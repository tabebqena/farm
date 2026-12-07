"""Shared filtering helpers for the operation list and its exports.

The entity-scoped operation history and the global "All Operations" list expose
the same filter form (date range + operation-type badges) and must behave
identically. Keeping the parsing and the queryset filtering here guarantees
that the on-screen list and the CSV/PDF exports never drift apart.

Filter semantics (kept from the original list view):

* ``types`` is a multi-value GET parameter. When it is absent *and* the form
  was not submitted (``types_filter`` is missing) every available type except
  :data:`DEFAULT_HIDDEN_TYPES` is selected — consumption is hidden by default
  but its badge stays selectable.
* Once the form is submitted, exactly the submitted set is used: turning every
  badge off shows no operations instead of falling back to the default.
* Unparseable dates are ignored rather than raising.
"""

from django.utils.dateparse import parse_date

from apps.app_operation.models.operation_type import OperationType

# Operation types hidden from the list while no type is explicitly selected in
# the badge filter. Consumption rows are high-volume feed/medicine write-offs
# and would otherwise drown the financial operations in the history. Their
# badge stays available (unselected by default), so clicking it brings them
# back, alone or with other types.
DEFAULT_HIDDEN_TYPES = (OperationType.CONSUMPTION,)


def parse_filters(request, available_types):
    """Read and validate date-range and operation-type filters from GET.

    Returns a dict with ``date_from`` / ``date_to`` as parsed dates (or
    ``None``), the effective ``types`` list, whether the type filter was
    explicitly provided (``types_provided``) and the raw date strings used to
    re-render the form.
    """
    valid_types = set(OperationType.values)
    requested_types = [
        value for value in request.GET.getlist("types") if value in valid_types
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


def apply_filters(queryset, filters):
    """Apply parsed operation-type and date-range filters; newest rows first."""
    filtered = queryset.filter(operation_type__in=filters["types"])
    if filters["date_from"]:
        filtered = filtered.filter(date__gte=filters["date_from"])
    if filters["date_to"]:
        filtered = filtered.filter(date__lte=filters["date_to"])
    return filtered.order_by("-date", "-created_at")


def available_type_choices(queryset):
    """Return the operation types present in *queryset* as sorted choices.

    Returns ``(available_types, choices)`` where ``choices`` is a list of
    ``{"value", "label"}`` dicts ordered by label. The type labels come from
    :class:`~apps.app_operation.models.operation_type.OperationType`.
    """
    type_labels = dict(OperationType.choices)
    available_types = set(
        queryset.values_list("operation_type", flat=True).distinct()
    )
    choices = sorted(
        (
            {"value": value, "label": type_labels.get(value, value)}
            for value in available_types
        ),
        key=lambda choice: choice["label"],
    )
    return available_types, choices


def cast_operations(queryset):
    """Return *queryset* as a list of operation proxy instances.

    Proxy casting gives each row its type-specific behaviour (settlement
    summaries, display helpers) without the per-row queries the list views
    used to issue.
    """
    return list(queryset.cast())


def querystring_without_page(request):
    """Return the current GET parameters minus pagination, as a querystring."""
    query_params = request.GET.copy()
    query_params.pop("page", None)
    return query_params.urlencode()
