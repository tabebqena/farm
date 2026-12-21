"""Transaction model.

Defines :class:`Transaction`, the immutable ledger record that moves money (or
creates an obligation) between a source and a target fund for a given
:class:`~apps.app_transaction.transaction_type.TransactionType`. It supports
generic linking back to the owning document (operation / adjustment), provides
factory creation helpers and can be reversed by an officer.
"""

import datetime
import typing
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db import transaction as db_transaction
from django.forms import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.batch import Origin
from apps.app_base.model_fields import batch_number_field, origin_model_field
from apps.app_base.fields import BusinessDateTimeField
from apps.app_base.mixins import AmountCleanMixin, ImmutableMixin
from apps.app_base.models import BaseModel
from apps.app_base.money import MONEY_PLACES
from apps.app_transaction.transaction_type import TransactionType

if typing.TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

    from apps.app_entity.models import Entity
# TODO use database level constrains for dataintegrity.
# TODO : "Financial Statement" method
# TODO: Integrity check method


class Transaction(AmountCleanMixin, ImmutableMixin, BaseModel):
    """A single ledger entry that moves money between two entity funds.

    ``source`` pays ``target`` an ``amount`` under a ``type`` on behalf of the
    owning ``document`` (an operation or adjustment). Transactions are immutable
    once saved and can only be undone by a linked reversal.
    """

    _immutable_fields = {
        "source": {},
        "target": {},
        "type": {},
        "amount": {},
        "officer": {},
        "reversal_of": {"ALLOW_SET": True},
    }
    date = BusinessDateTimeField(default=timezone.now)
    # source is the fund that gives the amount.
    source = models.ForeignKey(
        "app_entity.Entity",
        on_delete=models.PROTECT,
        related_name="transactions_outgoing",
        blank=False,
        null=False,
    )
    # target is the fund that receives the amount.
    target = models.ForeignKey(
        "app_entity.Entity",
        on_delete=models.PROTECT,
        related_name="transactions_incoming",
        blank=False,
        null=False,
    )
    type = models.CharField(
        max_length=50, null=False, blank=False, choices=TransactionType.choices
    )
    amount = models.DecimalField(max_digits=22, decimal_places=MONEY_PLACES)

    description = models.TextField(blank=False, null=False)
    note = models.TextField(blank=True)
    reversal_of = models.OneToOneField(
        "self",
        # PROTECT, not SET_NULL: delete() never hard-deletes or nulls, so a
        # transaction with a reversal is a protected dependency.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversed_by",
    )

    content_type = models.ForeignKey(
        ContentType,
        # PROTECT (delete never cascades): a transaction's generic link to its
        # source document is a real dependency, not something cascade removes.
        on_delete=models.PROTECT,
        null=False,
        blank=False,
        related_name="transactions",
    )
    object_id = models.PositiveIntegerField(null=False, blank=False)
    document = GenericForeignKey("content_type", "object_id")
    #: Calculation axis: the operation this transaction contributes to.
    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transactions",
        verbose_name=_("operation"),
    )

    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="transactions_supervised",
    )

    #: Batch number within the owning document (operation/adjustment): rows
    #: created in one action share the number (1, 2, 3, ...).
    batch_number = batch_number_field(
        help_text="Sequential batch number within the document (1, 2, 3, ...). "
        "Transactions created in one action share the number; one created "
        "on its own is a batch of one.",
    )
    #: AUTO = written by the action that created the document, MANUAL = later.
    origin = origin_model_field(
        help_text="AUTO when written with the document, MANUAL for later actions."
    )

    @property
    def owner(self):
        """The document (operation/adjustment) this transaction belongs to."""
        return self.document

    @property
    def is_reversed(self):
        """True when a counter-reversal transaction exists for this one."""
        return getattr(self, "reversed_by", None) is not None

    @property
    def is_reversal(self):
        """True when this transaction is itself a reversal mirror."""
        return self.reversal_of is not None

    def clean_type(self, **kwargs): ...

    def save(self, *args, **kwargs):
        return super().save(*args, **kwargs)

    def clean(self) -> None:
        """Require distinct source/target funds and a writable entry date.

        The floor/lock check is the ledger-level backstop: every transaction
        (direct, admin, or created by an operation flow) must be dated
        on/after both funds' start dates and after their books-lock dates.
        Only creations and date changes are checked, so metadata saves and
        soft deletes of historical rows are unaffected.
        """
        logger.debug(
            f"Transaction.clean() | type={self.type} | source={self.source} | "
            f"target={self.target} | amount={float(self.amount)}"
        )
        if self.source == self.target:
            logger.error(
                f"Source and target are the same | source={self.source} | "
                f"target={self.target}"
            )
            raise ValidationError(_("Source and target funds must be different."))
        if self._state.adding:
            for entity in (self.source, self.target):
                entity.validate_writable_date(self.date)
        elif self.pk and self.date is not None:
            original_date = type(self).objects.only("date").get(pk=self.pk).date
            if original_date != self.date:
                for entity in (self.source, self.target):
                    entity.validate_writable_date(
                        self.date, old_value=original_date
                    )
        logger.debug("Transaction validation passed")
        return super().clean()

    @classmethod
    def _live_next_batch_number(cls, content_type_id, object_id) -> int:
        """First free batch number derived from live rows (``max + 1``)."""
        from django.db.models import Max

        highest = cls.objects.filter(
            content_type_id=content_type_id, object_id=object_id
        ).aggregate(value=Max("batch_number"))["value"]
        return (highest or 0) + 1

    @classmethod
    def _next_batch_number(cls, content_type_id, object_id) -> int:
        """Peek the next free batch number for a document (never consumes).

        The persistent counter only ever advances on save, so a hard-deleted
        transaction's batch number is never reused and the sequence stays
        replay-stable. Consuming allocation happens in
        :meth:`_prepare_batch_number` at save time.
        """
        from apps.app_base import counters

        return counters.peek_number(
            content_type_id,
            object_id,
            0,
            "transaction_batch",
            live_next=cls._live_next_batch_number(content_type_id, object_id),
        )

    @classmethod
    def next_batch_number(cls, document) -> int:
        """Peek the next free transaction batch number for *document*
        (operation or adjustment). Read-only: safe from forms/GET."""
        ct = ContentType.objects.get_for_model(document.__class__, for_concrete_model=True)
        return cls._next_batch_number(ct.pk, document.pk)

    def _prepare_batch_number(self) -> None:
        """Allocate (adding, no number) or sync (explicit number) at save."""
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        if not (self.content_type_id and self.object_id):
            return
        if self.batch_number is None:
            if self._state.adding:
                self.batch_number = counters.allocate_number(
                    self.content_type_id,
                    self.object_id,
                    0,
                    NumberCounter.Kind.TRANSACTION_BATCH,
                    live_next=type(self)._live_next_batch_number(
                        self.content_type_id, self.object_id
                    ),
                )
        else:
            counters.sync_number(
                self.content_type_id,
                self.object_id,
                0,
                NumberCounter.Kind.TRANSACTION_BATCH,
                self.batch_number,
            )

    def full_clean(
        self, exclude=None, validate_unique=True, validate_constraints=True
    ):
        """Default the origin before validating.

        Batch allocation happens at save time in
        :meth:`_prepare_batch_number` (inside ``BaseModel.save()``), never
        during validation. Multi-row creation events pass an explicit shared
        batch; their first save syncs the counter past it.
        """
        if not self.origin:
            self.origin = Origin.MANUAL
        super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )

    @staticmethod
    def create(
        source: "Entity",
        target: "Entity",
        document,
        tx_type: TransactionType,
        amount: Decimal,
        officer: "AbstractBaseUser",
        description="",
        note="",
        date=None,
        origin=None,
        batch_number=None,
    ):
        """Create a validated Transaction between two funds.

        Validates the transaction type against the entity types and the document's
        operation type, resolves the date and audit-logs the creation.
        """
        logger.debug(
            f"Transaction.create() | type={tx_type} | source={source} | target={target} | "
            f"amount={float(amount)} | document_type={type(document).__name__} | "
            f"document_pk={getattr(document, 'pk', None)}"
        )

        logger.debug("Validating entity types")
        violation = tx_type.get_entity_type_violation(source, target)
        if violation:
            logger.error(
                f"Entity type violation | type={tx_type} | violation={violation}"
            )
            raise ValidationError(
                _(
                    "Transaction type '%(type)s' has invalid entity types: "
                    "%(violation)s."
                )
                % {"type": tx_type, "violation": violation}
            )
        logger.debug("Entity types valid")

        logger.debug("Validating operation type")
        if not tx_type.is_allowed_operation_type(document):
            logger.error(
                f"Operation type not allowed | type={tx_type} | "
                f"operation_type={type(document).__name__}"
            )
            raise ValidationError(
                _(
                    "Transaction type '%(type)s' is not allowed for operation "
                    "'%(operation)s'."
                )
                % {"type": tx_type, "operation": type(document).__name__}
            )
        logger.debug("Operation type valid")

        logger.debug("Resolving transaction date")
        resolved_date = date or timezone.now()
        if isinstance(resolved_date, datetime.date) and not isinstance(
            resolved_date, datetime.datetime
        ):
            resolved_date = timezone.make_aware(
                datetime.datetime.combine(resolved_date, datetime.time.min)
            )
        logger.debug(f"Date resolved | date={resolved_date}")

        logger.debug("Creating Transaction record in database")
        operation = None
        from apps.app_operation.models.operation import Operation

        if isinstance(document, Operation):
            operation = document
        else:
            operation = getattr(document, "operation", None)
        tx = Transaction.objects.create(
            source=source,
            target=target,
            type=tx_type,
            document=document,
            operation=operation,
            amount=Decimal(str(amount)) if not isinstance(amount, Decimal) else amount,
            officer=officer or document.officer,
            description=description
            or _("Transaction for %(description)s")
            % {"description": document.description},
            note=note,
            date=resolved_date,
            origin=origin,
            batch_number=batch_number,
        )
        logger.debug(f"Transaction created | transaction_pk={tx.pk}")

        # Audit log the transaction creation
        audit_logger.info(
            f"transaction_created | Transaction:{tx.pk} | "
            f"user={officer or document.officer} | "
            f"type={tx_type} | amount={float(amount)} | source={source} | "
            f"target={target} | document={document}"
        )
        return tx

    @db_transaction.atomic
    def reverse(self, officer, reason="", date=None):
        """Reverse this transaction individually, subject to the policy.

        Document reversal uses :meth:`_reverse_from_document` instead; this
        public path cannot bypass the policy.
        """
        from apps.app_transaction.reversal_policy import transaction_reversal_block

        block = transaction_reversal_block(self)
        if block is not None:
            logger.error(
                f"Transaction reversal blocked | transaction_pk={self.pk} | "
                f"code={block.code} | type={self.type}"
            )
            audit_logger.error(
                f"transaction_reversal_failed | Transaction:{self.pk} | user={officer} | "
                f"error={block.message} | reason={reason} | code={block.code}"
            )
            raise ValidationError(block.message)
        return self._reverse_creating_mirror(officer, reason=reason, date=date)

    @db_transaction.atomic
    def _reverse_from_document(self, officer, reason="", date=None):
        """Internal path for reversing a transaction with its owning document.

        Only document reversal orchestration may call this. It skips the
        individual-reversal policy because the document itself has already
        passed its reversal guards and selected the transactions it owns.
        """
        return self._reverse_creating_mirror(officer, reason=reason, date=date)

    def _reverse_creating_mirror(self, officer, reason="", date=None):
        """Create the counter-transaction for an already-authorized reversal."""
        import uuid
        txn_id = f"reverse_txn_{self.pk}_{uuid.uuid4().hex[:8]}"
        audit_logger.info(
            f"transaction_start | reverse_txn={txn_id} | reversing Transaction:{self.pk} | "
            f"type={self.type} | amount={float(self.amount)} | officer={officer} | "
            f"reason={reason}"
        )

        logger.debug(
            f"Transaction reversal authorized | transaction_pk={self.pk} | type={self.type} | "
            f"amount={float(self.amount)} | officer={officer} | reason={reason}"
        )

        logger.debug("Creating reversal transaction")
        resolved_date = date or timezone.now()
        if isinstance(resolved_date, datetime.date) and not isinstance(
            resolved_date, datetime.datetime
        ):
            resolved_date = timezone.make_aware(
                datetime.datetime.combine(resolved_date, datetime.time.min)
            )

        from apps.app_base.dates import as_business_date

        if as_business_date(resolved_date) < as_business_date(self.date):
            raise ValidationError(
                _("A reversal cannot be dated before the original transaction.")
            )

        logger.debug("Creating mirror-image transaction")
        reversal = Transaction(
            date=resolved_date,
            source=self.target,
            target=self.source,
            amount=self.amount,
            type=self.type,
            officer=officer,
            reversal_of=self,
            description=_("REVERSAL of ID %(id)s: %(reason)s")
            % {"id": self.id, "reason": reason},
            content_type=self.content_type,
            object_id=self.object_id,
            document=self.document,
            operation=self.operation,
        )
        from apps.app_audit import context as provenance
        from apps.app_audit import reasons

        with provenance.derived(reasons.ROLE_REVERSAL, reasons.REASON_REVERSAL):
            reversal.save()
        logger.debug(f"Reversal transaction created | reversal_pk={reversal.pk}")

        setattr(self, "reversed_by", reversal)
        logger.debug("Reversal linked to original transaction")

        audit_logger.info(
            f"transaction_commit | reverse_txn={txn_id} | original_txn={self.pk} | "
            f"reversal_txn={reversal.pk} | status=success"
        )
        audit_logger.info(
            f"transaction_reversed | Transaction:{self.pk} | user={officer} | "
            f"reversal_pk={reversal.pk} | reason={reason} | "
            f"original_amount={float(self.amount)}"
        )

        return reversal

    class Meta:
        indexes = [
            models.Index(fields=["operation", "type"], name="transaction_operation_type_idx"),
        ]

    def get_absolute_url(self):
        """URL of this transaction's detail page."""
        return reverse("transaction_detail", kwargs={"transaction_pk": self.pk})
