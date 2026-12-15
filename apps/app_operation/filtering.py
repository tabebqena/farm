"""Shared filtering helpers for the operation list and its exports.

The entity-scoped operation history and the global "All Operations" list expose
the same filter form (date range + counterparty + operation-type badges) and
must behave identically. Keeping the parsing and the queryset filtering here
guarantees that the on-screen list and the CSV/PDF exports never drift apart.

Filter semantics (kept from the original list view):

* ``types`` is a multi-value GET parameter. When it is absent *and* the form
  was not submitted (``types_filter`` is missing) every available type except
  :data:`DEFAULT_HIDDEN_TYPES` is selected — consumption is hidden by default
  but its badge stays selectable.
* Once the form is submitted, exactly the submitted set is used: turning every
  badge off shows no operations instead of falling back to the default.
* ``counterparty`` is a single entity id. On the entity-scoped list it is the
  *other* side of the operation (the entity is already one side of every row);
  on the global list it is either side. An id that does not occur in the
  scoped queryset is ignored, like every other invalid filter value.
* Unparseable dates are ignored rather than raising.
"""

from django.db.models import Q
from django.utils.dateparse import parse_date

from apps.app_operation.models.operation_type import OperationType

# Operation types hidden from the list while no type is explicitly selected in
# the badge filter. Consumption rows are high-volume feed/medicine write-offs
# and would otherwise drown the financial operations in the history. Their
# badge stays available (unselected by default), so clicking it brings them
# back, alone or with other types.
DEFAULT_HIDDEN_TYPES = (OperationType.CONSUMPTION,)


def _parse_counterparty(request, available_counterparties):
    """Resolve the ``counterparty`` GET parameter to ``(id, label)``.

    Returns ``(None, "")`` when no counterparty was submitted, when the value
    is not an integer, or — when *available_counterparties* is given — when the
    id does not occur in the scoped queryset. Invalid values are ignored
    rather than raising, matching the date and type handling.
    """
    raw = request.GET.get("counterparty", "")
    if not raw:
        return None, ""
    try:
        counterparty_id = int(raw)
    except (TypeError, ValueError):
        return None, ""
    if available_counterparties is None:
        return counterparty_id, ""
    for choice in available_counterparties:
        if choice["id"] == counterparty_id:
            return counterparty_id, choice["label"]
    return None, ""


def parse_filters(request, available_types, available_counterparties=None):
    """Read and validate date-range, type and counterparty filters from GET.

    Returns a dict with ``date_from`` / ``date_to`` as parsed dates (or
    ``None``), the effective ``types`` list, whether the type filter was
    explicitly provided (``types_provided``), the selected ``counterparty``
    id (or ``None``) with its display ``counterparty_label``, and the raw
    date strings used to re-render the form.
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
    counterparty_id, counterparty_label = _parse_counterparty(
        request, available_counterparties
    )
    return {
        "date_from": parse_date(request.GET.get("date_from", "")),
        "date_to": parse_date(request.GET.get("date_to", "")),
        "types": selected_types,
        "types_provided": explicit,
        "counterparty": counterparty_id,
        "counterparty_label": counterparty_label,
        "date_from_raw": request.GET.get("date_from", ""),
        "date_to_raw": request.GET.get("date_to", ""),
    }


def apply_filters(queryset, filters):
    """Apply parsed type, date-range and counterparty filters; newest first."""
    filtered = queryset.filter(operation_type__in=filters["types"])
    if filters["date_from"]:
        filtered = filtered.filter(date__gte=filters["date_from"])
    if filters["date_to"]:
        filtered = filtered.filter(date__lte=filters["date_to"])
    counterparty_id = filters.get("counterparty")
    if counterparty_id:
        # Intersecting with the (possibly entity-scoped) base queryset makes
        # this read as "the other side" on an entity list and as "either
        # side" on the global list, with one code path for both.
        filtered = filtered.filter(
            Q(source_id=counterparty_id) | Q(destination_id=counterparty_id)
        )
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


def available_counterparty_choices(queryset, entity=None):
    """Return the counterparties present in *queryset* as sorted choices.

    A counterparty is any entity appearing as the source or destination of a
    row in *queryset*. When *entity* is given (the entity-scoped list), that
    entity itself is excluded: it is one side of every row already, so the
    remaining ids are exactly the "other sides" a user can filter by. The
    returned choices are ``{"id", "label"}`` dicts ordered by label.

    ``all_objects`` is used deliberately: a soft-deleted counterparty still
    owns live operations in the list, so it must stay selectable.
    """
    from apps.app_entity.models import Entity

    counterparty_ids = set(
        queryset.values_list("source_id", flat=True).distinct()
    ) | set(queryset.values_list("destination_id", flat=True).distinct())
    if entity is not None:
        counterparty_ids.discard(entity.pk)
    choices = sorted(
        (
            {"id": counterparty.pk, "label": str(counterparty)}
            for counterparty in Entity.all_objects.filter(
                pk__in=counterparty_ids
            )
        ),
        key=lambda choice: choice["label"].lower(),
    )
    return choices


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
