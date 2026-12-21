"""Shared filtering helpers for the operation list and its exports.

The entity-scoped operation history and the global "All Operations" list expose
the same filter form (date range + counterparty + amount + description
similarity + operation-type badges) and must behave identically. Keeping the
parsing and the queryset filtering here guarantees that the on-screen list and
the CSV/PDF exports never drift apart.

Filter semantics (kept from the original list view):

* ``types`` is a multi-value GET parameter. When it is absent *and* the form
  was not submitted (``types_filter`` is missing) every available type except
  :data:`DEFAULT_HIDDEN_TYPES` is selected — consumption is hidden by default
  but its badge stays selectable.
* ``show_reversed`` is a checkbox (``1`` when checked). By default only active
  rows — neither reversed originals nor reversal counter-documents — are
  listed; checking it includes them so their void status badges can be
  inspected.
* Once the form is submitted, exactly the submitted set is used: turning every
  badge off shows no operations instead of falling back to the default.
* ``counterparty`` is a single entity id. On the entity-scoped list it is the
  *other* side of the operation (the entity is already one side of every row);
  on the global list it is either side. An id that does not occur in the
  scoped queryset is ignored, like every other invalid filter value.
* ``amount_op`` + ``amount`` compare against the operation's *displayed*
  amount — the stored amount plus/minus its active adjustments, exactly the
  value the Amount column shows (see :meth:`Operation.effective_amount`).
  Both halves must be present and valid or the filter is ignored.
* ``description`` keeps rows whose free-text description is *similar* to the
  query (token-wise fuzzy match, see :func:`description_similarity`), so
  typos and spelling variants still find their rows.
* Unparseable dates and amounts are ignored rather than raising.
"""

import unicodedata
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import Coalesce, Round
from django.utils.dateparse import parse_date

from apps.app_base.money import MONEY_PLACES, quantize_money
from apps.app_base.reversal import active_records_q
from apps.app_operation.models.operation_type import OperationType

# Operation types hidden from the list while no type is explicitly selected in
# the badge filter. Consumption rows are high-volume feed/medicine write-offs
# and would otherwise drown the financial operations in the history. Their
# badge stays available (unselected by default), so clicking it brings them
# back, alone or with other types.
DEFAULT_HIDDEN_TYPES = (OperationType.CONSUMPTION,)

#: Amount comparison operators accepted by the ``amount_op`` parameter,
#: mapped to the symbol shown in the filter form and the export metadata.
AMOUNT_OPERATORS = {"gt": ">", "eq": "=", "lt": "<"}

#: The ORM lookup each ``amount_op`` code maps to (Django spells equality
#: ``exact``, not ``eq``).
AMOUNT_LOOKUPS = {"gt": "gt", "eq": "exact", "lt": "lt"}

#: Minimum :func:`description_similarity` score for a row to pass the
#: description filter. The score is the average, over the query's words, of
#: each word's best fuzzy match among the description's words, so 0.6 keeps
#: rows where every query word is at least roughly spelled right.
DESCRIPTION_SIMILARITY_THRESHOLD = 0.6

#: Arabic spelling variants folded together before comparing descriptions,
#: plus tatweel (kashida) removal: أ/إ/آ/ٱ all read as ا, ى as ي, ة as ه.
_ARABIC_VARIANT_TRANSLATION = {
    ord("أ"): "ا",
    ord("إ"): "ا",
    ord("آ"): "ا",
    ord("ٱ"): "ا",
    ord("ى"): "ي",
    ord("ة"): "ه",
    0x0640: None,
}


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


def _parse_amount_filter(request):
    """Resolve ``amount_op`` + ``amount`` to ``(operator, value, raw)``.

    Both halves must be submitted and valid: an unknown operator, an empty
    amount or an unparseable/non-finite number yields ``value=None`` (the
    filter is ignored) while the raw strings are kept for re-rendering the
    form, mirroring the date fields. Valid amounts are quantized to the
    stored money quantum so ``= 100`` matches an amount stored as ``100.0000``.
    """
    raw = request.GET.get("amount", "").strip()
    operator = request.GET.get("amount_op", "")
    if operator not in AMOUNT_OPERATORS:
        operator = ""
    amount = None
    if raw and operator:
        try:
            value = Decimal(raw)
            amount = quantize_money(value) if value.is_finite() else None
        except InvalidOperation:
            amount = None
    return operator, amount, raw


def _normalize_description_text(text):
    """Fold a description (or query) for similarity comparison.

    Case-folds, strips diacritics, folds Arabic letter variants (see
    :data:`_ARABIC_VARIANT_TRANSLATION`), turns punctuation into word
    separators and collapses whitespace.
    """
    folded = (text or "").casefold().translate(_ARABIC_VARIANT_TRANSLATION)
    kept = []
    for char in folded:
        category = unicodedata.category(char)
        if category == "Mn":  # combining marks: Arabic harakat, Latin accents
            continue
        kept.append(" " if category.startswith("P") else char)
    return " ".join("".join(kept).split())


def description_similarity(query, description):
    """Score how similar *description* is to *query*, from 0.0 to 1.0.

    An exact (normalized) phrase containment scores 1.0. Otherwise each
    query word is matched against its most similar description word —
    exact equality, a character-level fuzzy ratio, or a substring
    containment for words of 3+ characters — and the score is the average
    of those per-word best matches. Word order does not matter.
    """
    query_text = _normalize_description_text(query)
    description_text = _normalize_description_text(description)
    if not query_text or not description_text:
        return 0.0
    if query_text in description_text:
        return 1.0
    description_tokens = description_text.split()
    query_tokens = query_text.split()[:20]
    total = 0.0
    for query_token in query_tokens:
        best = 0.0
        for description_token in description_tokens:
            if query_token == description_token:
                best = 1.0
                break
            ratio = SequenceMatcher(None, query_token, description_token).ratio()
            if (
                len(query_token) >= 3
                and len(description_token) >= 3
                and (query_token in description_token or description_token in query_token)
            ):
                ratio = max(ratio, 0.8)
            if ratio > best:
                best = ratio
        total += best
    return total / len(query_tokens)


def _effective_amount_annotation():
    """SQL expression for the transaction-backed effective operation amount.

    Mirrors ``AdjustableMixin.effective_amount`` (the ledger obligation sum)
    for adjustable operations; non-adjustable operation types keep their
    stored amount. Only annotated when an amount filter is active.
    """
    from django.db.models import Case, When
    from django.db.models.functions import Coalesce as _Coalesce

    from apps.app_operation.models.operation_type import OperationType
    from apps.app_transaction.obligation import effective_amount_subquery

    adjustable = (
        OperationType.PURCHASE,
        OperationType.SALE,
        OperationType.EXPENSE,
    )
    return ExpressionWrapper(
        Round(
            Case(
                When(
                    operation_type__in=adjustable,
                    then=_Coalesce(
                        effective_amount_subquery(), Decimal("0"),
                    ),
                ),
                default=F("amount"),
                output_field=DecimalField(max_digits=22, decimal_places=MONEY_PLACES),
            ),
            MONEY_PLACES,
        ),
        output_field=DecimalField(max_digits=22, decimal_places=MONEY_PLACES),
    )


def parse_show_reversed(request):
    """Return whether the request asked to include reversed/reversal rows."""
    return request.GET.get("show_reversed", "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )


def scope_operations(request, queryset):
    """Return the rows visible by default for filter-choice derivation.

    Reversed/reversal rows are excluded unless the request opted in with
    ``show_reversed``, so type badges and counterparty choices only offer
    values that occur in the rows the page will actually list.
    """
    if parse_show_reversed(request):
        return queryset
    return queryset.filter(active_records_q())


def parse_filters(request, available_types, available_counterparties=None):
    """Read and validate date-range, type, status, counterparty and amount filters.

    Returns a dict with ``date_from`` / ``date_to`` as parsed dates (or
    ``None``), ``show_reversed`` (whether void rows are included), the
    effective ``types`` list, whether the type filter was explicitly provided
    (``types_provided``), the selected ``counterparty`` id (or ``None``) with
    its display ``counterparty_label``, the amount comparison (``amount_op`` /
    ``amount``, or ``""`` / ``None``), the raw ``description`` similarity
    query, and the raw strings used to re-render the form.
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
    amount_op, amount, amount_raw = _parse_amount_filter(request)
    return {
        "date_from": parse_date(request.GET.get("date_from", "")),
        "date_to": parse_date(request.GET.get("date_to", "")),
        "show_reversed": parse_show_reversed(request),
        "types": selected_types,
        "types_provided": explicit,
        "counterparty": counterparty_id,
        "counterparty_label": counterparty_label,
        "amount_op": amount_op,
        "amount": amount,
        "amount_raw": amount_raw,
        "description": request.GET.get("description", "").strip(),
        "date_from_raw": request.GET.get("date_from", ""),
        "date_to_raw": request.GET.get("date_to", ""),
    }


def apply_filters(queryset, filters):
    """Apply every parsed filter; newest rows first.

    SQL-backed filters (types, dates, counterparty, amount) run in the
    database. The amount comparison uses the adjustment-aware displayed
    amount (see :func:`_effective_amount_annotation`). Description
    similarity is fuzzy and has no portable SQL form, so it narrows the
    already-filtered candidates by primary key in Python — the result
    stays a queryset, preserving ordering, counting and proxy casting.
    """
    filtered = queryset.filter(operation_type__in=filters["types"])
    if not filters.get("show_reversed"):
        filtered = filtered.filter(active_records_q())
    from apps.app_base.dates import end_of_day, start_of_day

    if filters["date_from"]:
        filtered = filtered.filter(date__gte=start_of_day(filters["date_from"]))
    if filters["date_to"]:
        filtered = filtered.filter(date__lte=end_of_day(filters["date_to"]))
    counterparty_id = filters.get("counterparty")
    if counterparty_id:
        # Intersecting with the (possibly entity-scoped) base queryset makes
        # this read as "the other side" on an entity list and as "either
        # side" on the global list, with one code path for both.
        filtered = filtered.filter(
            Q(source_id=counterparty_id) | Q(destination_id=counterparty_id)
        )
    amount_op = filters.get("amount_op", "")
    amount = filters.get("amount")
    if amount is not None and amount_op in AMOUNT_OPERATORS:
        filtered = filtered.annotate(
            _filter_amount=_effective_amount_annotation()
        )
        lookup = AMOUNT_LOOKUPS[amount_op]
        filtered = filtered.filter(**{f"_filter_amount__{lookup}": amount})
    description_query = (filters.get("description") or "").strip()
    if description_query:
        matching_pks = [
            pk
            for pk, description in filtered.values_list("pk", "description")
            if description_similarity(description_query, description)
            >= DESCRIPTION_SIMILARITY_THRESHOLD
        ]
        filtered = filtered.filter(pk__in=matching_pks)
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

    A counterparty with live operations cannot have been hard-deleted (the
    delete guard blocks it), so every id here resolves in ``objects``.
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
            for counterparty in Entity.objects.filter(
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
