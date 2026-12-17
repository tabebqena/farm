"""Transaction views.

Provides an entity's payment-transaction list, its payables and receivables
lists (with running balances), transaction detail, and the view for reversing a
transaction.
"""

from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.navigation import set_entity_navigation
from apps.app_base.reversal import request_reversal, reversal_guard_error
from apps.app_entity.models import Entity
from apps.app_transaction.models import Transaction
from apps.app_transaction.running_balance import running_balance_rows
from apps.app_transaction.transaction_type import TransactionType
from farm.shortcuts import get_object_or_404, paginate


def _is_world_counterparty_payment(transaction) -> bool:
    """True for a payment transaction whose parent operation has the World as
    counterparty (a Purchase from the World).

    Such a payment is fully-settled at creation and must never be reversed on its
    own — reversing the whole operation reverses issuance + payment together.
    """
    operation = transaction.document
    if operation is None:
        return False
    return (
        transaction.type == TransactionType.PURCHASE_PAYMENT
        and getattr(operation, "counterparty_is_world", False)
    )


def _ultimate_obligation_keys(annotated_transactions):
    """Map each transaction pk to the key of its ultimate parent operation.

    Issuance/payment rows point straight at their operation, but adjustment
    and bad-debt write-off rows point at their own document (``Adjustment`` /
    ``ObligationSettlement``), which in turn points at the operation it
    adjusts/settles. Resolving through that indirection is what lets a
    "still unpaid" filter net an operation's issuance, adjustments, payments
    and write-offs into one remaining balance. Documents with no parent
    operation fall back to their own generic key (one obligation per row).
    """
    from apps.app_operation.models.operation import Operation

    wanted = {}
    for tx in annotated_transactions:
        wanted.setdefault(tx.content_type_id, set()).add(tx.object_id)

    resolved_operation_pk = {}
    for content_type_id, object_ids in wanted.items():
        content_type = ContentType.objects.filter(pk=content_type_id).first()
        model = content_type.model_class() if content_type else None
        if model is None:
            continue
        try:
            model._meta.get_field("operation")
            operation_field = "operation_id"
        except FieldDoesNotExist:
            operation_field = None
        is_operation_model = isinstance(model, type) and issubclass(
            model, Operation
        )
        if operation_field is None and not is_operation_model:
            continue
        manager = getattr(model, "all_objects", model.objects)
        rows = manager.filter(pk__in=object_ids).values_list(
            "pk", operation_field or "pk"
        )
        for doc_pk, operation_pk in rows:
            resolved_operation_pk[(content_type_id, doc_pk)] = operation_pk

    keys = {}
    for tx in annotated_transactions:
        document_key = (tx.content_type_id, tx.object_id)
        if document_key in resolved_operation_pk:
            keys[tx.pk] = ("operation", resolved_operation_pk[document_key])
        else:
            keys[tx.pk] = ("document", *document_key)
    return keys


def _build_obligation_transactions(
    entity,
    increase_source_types,
    decrease_source_types,
    increase_target_types,
    decrease_target_types,
    as_of=None,
):
    """
    Annotate the transactions that increase or decrease an entity's outstanding
    obligation (payables or receivables) and compute a running balance.

    Each returned transaction gets:
      - ``direction``: ``"increase"`` or ``"decrease"`` relative to the obligation
      - ``running_balance``: the cumulative obligation after this transaction
      - ``obligation_group_key``: key of the ultimate parent operation
      - ``obligation_remaining``: net remaining balance of that whole
        obligation (its increases minus its decreases across all its rows)
      - ``is_outstanding``: ``True`` when ``obligation_remaining`` is positive,
        i.e. the obligation is not yet fully paid/settled

    Returns a tuple ``(annotated_transactions, total_increase, total_decrease)``.

    ``as_of`` (default today) bounds the rows exactly like
    ``Entity.payables_at`` / ``receivables_at``: transactions dated after
    ``as_of`` are excluded, and originals reversed after ``as_of`` still
    count, so the totals reconcile with the model total at that date.
    """
    as_of = as_of or date.today()
    transactions = (
        Transaction.objects.filter(
            Q(source=entity, type__in=increase_source_types + decrease_source_types)
            | Q(
                target=entity,
                type__in=increase_target_types + decrease_target_types,
            ),
            deleted_at__isnull=True,
        )
        .select_related("source", "target", "officer")
        .order_by("date", "pk")
    )

    # Match Entity.payables_at()/receivables_at(): only transactions dated on
    # or before ``as_of``; exclude transactions already reversed as of that
    # date (or reversed after it — still counted at ``as_of``) and exclude
    # reversal (mirror) transactions — they are not obligations and their
    # swapped source/target role would otherwise be miscounted.
    transactions = transactions.filter(
        reversal_of__isnull=True,
        date__date__lte=as_of,
    ).filter(
        Q(reversed_by__isnull=True) | Q(reversed_by__date__date__gt=as_of)
    )

    def _classify(tx):
        """Classify a transaction as an increase or decrease for this entity."""
        if tx.source == entity and tx.type in increase_source_types:
            return "increase", tx.amount
        if tx.target == entity and tx.type in increase_target_types:
            return "increase", tx.amount
        return "decrease", -tx.amount

    rows, total_increase, total_decrease = running_balance_rows(
        transactions, _classify
    )
    annotated_transactions = []
    for tx, direction, _delta, balance in rows:
        tx.direction = direction
        tx.running_balance = balance
        annotated_transactions.append(tx)

    # Net each ultimate obligation (parent operation) so callers can filter
    # to obligations that are not yet fully paid/settled. Netting the same
    # reversal-filtered rows used for the running balance keeps the
    # outstanding groups summing exactly to total_increase - total_decrease.
    group_keys = _ultimate_obligation_keys(annotated_transactions)
    group_remaining = {}
    for tx in annotated_transactions:
        key = group_keys[tx.pk]
        tx.obligation_group_key = key
        signed = tx.amount if tx.direction == "increase" else -tx.amount
        group_remaining[key] = group_remaining.get(key, Decimal("0.00")) + signed
    for tx in annotated_transactions:
        tx.obligation_remaining = group_remaining[tx.obligation_group_key]
        tx.is_outstanding = tx.obligation_remaining > 0

    return annotated_transactions, total_increase, total_decrease


class EntityPaymentTransactionsView(View):
    """List all payment transactions related to an entity for balance tracking.

    Shows actual cash-flow (payment) transactions where the entity is either
    the source (outgoing) or the target (incoming). A running balance is
    computed for each row so the page can be used to track the fund balance
    over time. Issuance transactions are excluded because they do not affect
    the fund balance.
    """

    def get(self, request, *args, **kwargs):
        """Render the entity's payment transactions with a running balance."""
        entity_pk = kwargs["entity_pk"]
        logger.debug(
            f"Fetching entity transactions | entity_pk={entity_pk} | "
            f"user={request.user.username}"
        )
        entity = get_object_or_404(
            Entity,
            pk=entity_pk,
            error_message=_("Entity not found or has been deleted."),
        )
        logger.debug(
            f"Entity loaded | entity_id={entity.id} | entity_type={entity.entity_type} | "
            f"entity_name={entity.name}"
        )

        selected_type = request.GET.get("type", "").strip()
        transactions = (
            Transaction.objects.filter(
                Q(source=entity) | Q(target=entity),
                type__in=TransactionType.payment_types(),
                deleted_at__isnull=True,
            )
            .select_related("source", "target", "officer")
            .order_by("date", "pk")
        )
        if selected_type in TransactionType.values:
            transactions = transactions.filter(type=selected_type)
        # Optional inclusive date range (used by the Basic Numbers drill-down
        # cash links so the listed rows match the displayed cash total).
        # Unparseable bounds are ignored rather than failing the page.
        end_date = None
        for param, lookup in (("start", "date__date__gte"), ("end", "date__date__lte")):
            raw = request.GET.get(param, "").strip()
            if not raw:
                continue
            try:
                bound = date.fromisoformat(raw)
            except ValueError:
                continue
            transactions = transactions.filter(**{lookup: bound})
            if param == "end":
                end_date = bound

        # Annotate each transaction with its direction relative to this entity
        # and compute a running balance (incoming increases, outgoing decreases).
        rows, total_incoming, total_outgoing = running_balance_rows(
            transactions,
            lambda tx: (
                ("incoming", tx.amount)
                if tx.target == entity
                else ("outgoing", -tx.amount)
            ),
        )
        annotated_transactions = []
        for tx, direction, _delta, balance in rows:
            tx.direction = direction
            tx.running_balance = balance
            annotated_transactions.append(tx)

        logger.debug(
            f"Transactions loaded | count={len(annotated_transactions)} | "
            f"total_incoming={total_incoming} | total_outgoing={total_outgoing} | "
            f"running_balance={total_incoming - total_outgoing}"
        )

        # Paginate the annotated list (running balance is computed over ALL rows
        # first, so it remains correct across pages).
        page_obj, paginator = paginate(request, annotated_transactions)

        # Replace the ambiguous "Entity" navigation label with the entity's display name
        set_entity_navigation(request, entity)

        context = {
            "entity": entity,
            "transactions": page_obj.object_list,
            "page_obj": page_obj,
            "paginator": paginator,
            "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
            "total_incoming": total_incoming,
            "total_outgoing": total_outgoing,
            # With an explicit end date (e.g. a historical drill-down) the
            # balance card shows the balance as of that date, not today's.
            "current_balance": (
                entity.balance_at(end_date) if end_date is not None else entity.balance
            ),
            "balance_as_of": end_date,
            "selected_type": selected_type,
        }
        return render(
            request, "app_transaction/entity_payment_transactions.html", context
        )


class _ObligationListView(View):
    """Shared plumbing for the entity payables/receivables list pages."""

    kind: str
    template_name: str

    def _obligation_context(self):
        """
        Build and render the paginated context for an obligation page
        (``self.kind`` is either ``"payables"`` or ``"receivables"``).
        """
        request = self.request
        entity_pk = self.kwargs["entity_pk"]
        kind = self.kind
        logger.debug(
            f"Fetching entity {kind} | entity_pk={entity_pk} | user={request.user.username}"
        )
        entity = get_object_or_404(
            Entity,
            pk=entity_pk,
            error_message=_("Entity not found or has been deleted."),
        )
        logger.debug(
            f"Entity loaded | entity_id={entity.id} | entity_type={entity.entity_type} | "
            f"entity_name={entity.name}"
        )

        # Optional ?as_of=YYYY-MM-DD snapshot date (used by the Basic Numbers
        # drill-down for a past range end). Invalid or future dates fall back
        # to today rather than failing the page.
        as_of = date.today()
        raw_as_of = request.GET.get("as_of", "").strip()
        if raw_as_of:
            try:
                parsed_as_of = date.fromisoformat(raw_as_of)
            except ValueError:
                parsed_as_of = None
            if parsed_as_of is not None and parsed_as_of <= as_of:
                as_of = parsed_as_of

        T = TransactionType
        if kind == "payables":
            increase_source_types = [
                T.PURCHASE_ISSUANCE,
                T.PURCHASE_ADJUSTMENT_INCREASE,
                T.SALE_ISSUANCE,
                T.SALE_ADJUSTMENT_INCREASE,
                T.EXPENSE_ISSUANCE,
                T.EXPENSE_ADJUSTMENT_INCREASE,
                T.PROJECT_REFUND_ISSUANCE,
            ]
            decrease_source_types = [
                T.PURCHASE_PAYMENT,
                T.SALE_COLLECTION,
                T.EXPENSE_PAYMENT,
                T.WORKER_ADVANCE_REPAYMENT,
                T.LOAN_REPAYMENT,
                T.PROJECT_REFUND_PAYMENT,
            ]
            increase_target_types = [T.WORKER_ADVANCE_PAYMENT, T.LOAN_PAYMENT]
            decrease_target_types = [
                T.PURCHASE_ADJUSTMENT_DECREASE,
                T.SALE_ADJUSTMENT_DECREASE,
                T.EXPENSE_ADJUSTMENT_DECREASE,
                T.SALE_BAD_DEBT_WRITE_OFF,
                T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
                T.LOAN_BAD_DEBT_WRITE_OFF,
            ]
        else:  # receivables
            increase_source_types = [T.WORKER_ADVANCE_PAYMENT, T.LOAN_PAYMENT]
            decrease_source_types = [
                T.PURCHASE_ADJUSTMENT_DECREASE,
                T.SALE_ADJUSTMENT_DECREASE,
                T.EXPENSE_ADJUSTMENT_DECREASE,
                T.SALE_BAD_DEBT_WRITE_OFF,
                T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
                T.LOAN_BAD_DEBT_WRITE_OFF,
            ]
            increase_target_types = [
                T.PURCHASE_ISSUANCE,
                T.PURCHASE_ADJUSTMENT_INCREASE,
                T.SALE_ISSUANCE,
                T.SALE_ADJUSTMENT_INCREASE,
                T.EXPENSE_ISSUANCE,
                T.EXPENSE_ADJUSTMENT_INCREASE,
                T.PROJECT_REFUND_ISSUANCE,
            ]
            decrease_target_types = [
                T.PURCHASE_PAYMENT,
                T.SALE_COLLECTION,
                T.EXPENSE_PAYMENT,
                T.WORKER_ADVANCE_REPAYMENT,
                T.LOAN_REPAYMENT,
                T.PROJECT_REFUND_PAYMENT,
            ]

        annotated_transactions, total_increase, total_decrease = (
            _build_obligation_transactions(
                entity,
                increase_source_types,
                decrease_source_types,
                increase_target_types,
                decrease_target_types,
                as_of=as_of,
            )
        )

        logger.debug(
            f"{kind} transactions loaded | count={len(annotated_transactions)} | "
            f"total_increase={total_increase} | total_decrease={total_decrease} | "
            f"running_balance={total_increase - total_decrease}"
        )

        # "All | Still unpaid" tabs: ?view=outstanding keeps only the rows
        # belonging to obligations whose net remaining balance is positive.
        # Totals above are computed over ALL rows first, so the summary cards
        # stay identical on both tabs; only the listed rows change.
        obligation_view = request.GET.get("view", "all")
        if obligation_view not in ("all", "outstanding"):
            obligation_view = "all"
        outstanding_transactions = [
            tx for tx in annotated_transactions if tx.is_outstanding
        ]
        visible_transactions = (
            outstanding_transactions
            if obligation_view == "outstanding"
            else annotated_transactions
        )

        # Paginate the annotated list (running balance is computed over ALL rows
        # first, so it remains correct across pages).
        page_obj, paginator = paginate(request, visible_transactions)

        set_entity_navigation(request, entity)

        context = {
            "entity": entity,
            "transactions": page_obj.object_list,
            "page_obj": page_obj,
            "paginator": paginator,
            "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
            "total_increase": total_increase,
            "total_decrease": total_decrease,
            "current_obligation": total_increase - total_decrease,
            "obligation_as_of": as_of,
            "is_as_of_past": as_of < date.today(),
            "as_of_query": f"&as_of={as_of.isoformat()}" if as_of < date.today() else "",
            "obligation_view": obligation_view,
            "total_transactions_count": len(annotated_transactions),
            "outstanding_transactions_count": len(outstanding_transactions),
            "outstanding_obligations_count": len(
                {tx.obligation_group_key for tx in outstanding_transactions}
            ),
        }
        return render(request, self.template_name, context)

    def get(self, request, *args, **kwargs):
        """Render the payables/receivables page (delegates to the obligation builder)."""
        return self._obligation_context()


class EntityPayablesView(_ObligationListView):
    """List transactions that contribute to an entity's outstanding payables.

    Payables are the obligations the entity owes (issuance/adjustment records)
    reduced by the payments/collections that settle them. Each row is annotated
    with whether it increases or decreases payables, plus a running payable
    balance so the page can be used to track payables over time.
    """

    kind = "payables"
    template_name = "app_transaction/entity_payables.html"


class EntityReceivablesView(_ObligationListView):
    """List transactions that contribute to an entity's outstanding receivables.

    Receivables are the amounts owed to the entity (issuance/adjustment records)
    reduced by the collections/payments that settle them. Each row is annotated
    with whether it increases or decreases receivables, plus a running receivable
    balance so the page can be used to track receivables over time.
    """

    kind = "receivables"
    template_name = "app_transaction/entity_receivables.html"


class TransactionDetailView(View):
    """Display a single transaction's details.

    The transaction list links here instead of offering a one-click reverse
    button, so a reversal cannot be triggered accidentally from the list. The
    user opens this detail page and, when appropriate, reverses from here.
    """

    def get(self, request, *args, **kwargs):
        """Render a single transaction's detail page."""
        transaction_pk = kwargs["transaction_pk"]
        logger.debug(
            f"Fetching transaction details | transaction_pk={transaction_pk} | "
            f"user={request.user.username}"
        )
        transaction = get_object_or_404(
            Transaction,
            pk=transaction_pk,
            deleted_at__isnull=True,
            error_message=_("Transaction not found or has been deleted."),
        )
        logger.debug(
            f"Transaction loaded | transaction_pk={transaction.pk} | type={transaction.type} | "
            f"amount={float(transaction.amount)} | source={transaction.source} | "
            f"target={transaction.target} | is_reversed={transaction.is_reversed} | "
            f"is_reversal={transaction.is_reversal} | object_id={transaction.object_id}"
        )

        context = {
            "transaction": transaction,
            "can_reverse": (
                not transaction.is_reversed
                and not transaction.is_reversal
                and not _is_world_counterparty_payment(transaction)
            ),
            "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
        }
        return render(request, "app_transaction/transaction_detail.html", context)


class TransactionReverseView(View):
    """Reverse an individual financial transaction (critical audit operation).

    This operates at the Transaction level — unlike operation-level reversal
    which reverses the entire operation including all its transactions, this
    view reverses a single transaction by swapping its source and target
    (creating a mirror-image reversal transaction).
    """

    def get(self, request, *args, **kwargs):
        """Show the transaction reversal confirmation (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Reverse the transaction (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def _handle(self, request, *args, **kwargs):
        """Guard and perform (or confirm) a single transaction reversal."""
        pk = kwargs["pk"]
        logger.debug(
            f"Fetching transaction for reversal | transaction_pk={pk} | "
            f"user={request.user.username}"
        )
        transaction = Transaction.objects.filter(pk=pk).first()
        if not transaction:
            logger.error(f"Transaction not found | transaction_pk={pk}")
            messages.error(request, _("Transaction not found."))
            return redirect("home")

        logger.debug(
            f"Transaction loaded | transaction_pk={transaction.pk} | type={transaction.type} | "
            f"amount={float(transaction.amount)} | source={transaction.source} | "
            f"target={transaction.target} | is_reversed={transaction.is_reversed} | "
            f"is_reversal={transaction.is_reversal}"
        )

        # Safety checks for reversibility
        error_msg = reversal_guard_error(transaction, "transaction")
        if error_msg:
            if transaction.is_reversed:
                action = "reversal_attempt_already_reversed"
                details = {"reason": "already_reversed"}
            else:
                action = "reversal_attempt_on_reversal"
                details = {"reason": "is_itself_reversal"}
            logger.warning(f"{error_msg} | transaction_pk={transaction.pk}")
            audit_logger.info(
                f"{action} | Transaction:{transaction.pk} | "
                f"user={request.user.username} | {details}"
            )
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=transaction.object_id)

        # Block reversing transactions that belong to one-shot operations.
        # One-shot operations (e.g. CashInjection, Birth, CapitalGain/Loss, etc.)
        # handle all their transactions implicitly during operation-level reversal.
        # Allowing manual transaction reversal would break consistency for these.
        operation = transaction.document
        if operation and getattr(operation, "_is_one_shot_operation", False):
            error_msg = _(
                "This transaction belongs to a one-shot operation and cannot be "
                "reversed individually. Reverse the entire operation instead."
            )
            logger.warning(
                f"{error_msg} | transaction_pk={transaction.pk} | "
                f"operation_pk={operation.pk} | operation_type={operation.operation_type}"
            )
            audit_logger.info(
                f"reversal_attempt_on_one_shot_operation | Transaction:{transaction.pk} | "
                f"user={request.user.username} | reason=one_shot_operation | "
                f"operation_pk={operation.pk} | operation_type={operation.operation_type}"
            )
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=transaction.object_id)

        # A World-counterparty payment (Purchase from the World) must not be
        # reversed on its own — the user reverses the whole operation instead.
        if _is_world_counterparty_payment(transaction):
            error_msg = _(
                "This payment involves the World and cannot be reversed alone. "
                "Reverse the entire operation instead."
            )
            logger.warning(
                f"{error_msg} | transaction_pk={transaction.pk} | "
                f"operation_pk={getattr(operation, 'pk', None)}"
            )
            audit_logger.info(
                f"reversal_attempt_on_world_payment | Transaction:{transaction.pk} | "
                f"user={request.user.username} | reason=world_counterparty_payment | "
                f"operation_pk={getattr(operation, 'pk', None)}"
            )
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=transaction.object_id)

        if request.method == "POST":
            logger.debug(
                f"Processing transaction reversal | transaction_pk={transaction.pk} | "
                f"type={transaction.type} | officer={request.user.username}"
            )
            response = request_reversal(
                request,
                transaction,
                record_type="transaction",
                reverse_call=lambda officer, reason: transaction.reverse(
                    officer=officer, reason=reason
                ),
                audit_success=lambda request, obj, reason, reversal: (
                    f"transaction_reversed | Transaction:{obj.pk} | "
                    f"user={request.user.username} | reversal_pk={reversal.pk} | "
                    f"type={obj.type} | amount={float(obj.amount)} | "
                    f"reason={reason} | officer={request.user.username}"
                ),
                audit_failure=lambda request, obj, error, error_details: (
                    f"transaction_reversal_failed | Transaction:{obj.pk} | "
                    f"user={request.user.username} | error={error_details}"
                ),
                success_message=lambda request, obj, reason: (
                    _("Transaction #%(pk)s reversed successfully.")
                    % {"pk": obj.pk}
                ),
                error_message=lambda error: _("Reversal failed: %(error)s")
                % {"error": str(error)},
                redirect_to=lambda obj: redirect(
                    "operation_detail_view", pk=obj.object_id
                ),
                missing_reason_audit=lambda request, obj: (
                    f"reversal_attempt_no_reason | Transaction:{obj.pk} | "
                    f"user={request.user.username} | reason=missing_reversal_reason"
                ),
                error_details_extra=lambda obj: {"transaction_pk": obj.pk},
            )
            if response is not None:
                return response

        context = {
            "transaction": transaction,
            "today": timezone.now(),
        }
        return render(request, "app_transaction/reverse_form.html", context)
