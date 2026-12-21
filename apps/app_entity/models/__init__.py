"""Entity domain models.

Defines :class:`Entity` (persons, projects, and system / virtual / world
entities), :class:`ContactInfo`, :class:`Stakeholder` and the
:class:`EntityType` / :class:`StakeholderRole` choice sets, together with the
balance, payables, receivables and profit/loss computations that derive from the
entity's financial transactions.
"""

import re
import typing
from datetime import date as date_type
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import models
from django.db import transaction as db_transaction
from django.forms import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.app_base.cache import get_or_set
from apps.app_base.dates import as_business_date, end_of_day, start_of_day
from apps.app_base.fields import BusinessDateTimeField
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.mixins import ImmutableMixin
from apps.app_base.models import BaseModel
from apps.app_base.money import quantize_money

User = get_user_model()


def _profit_loss_income_types():
    """Income transaction-type lists driving ``Entity.profit_loss()``.

    Returns ``(increase_types, decrease_types)``. Imported lazily to avoid a
    circular import (``transaction_type`` builds an operation map at import).
    See the method docstring for the project-as-vendor direction semantics.
    """
    from apps.app_transaction.transaction_type import TransactionType

    return (
        [
            TransactionType.SALE_ISSUANCE,
            TransactionType.CORRECTION_CREDIT_ISSUANCE,
            TransactionType.PURCHASE_ISSUANCE,  # project as vendor
            TransactionType.SALE_ADJUSTMENT_INCREASE,
            TransactionType.PURCHASE_ADJUSTMENT_INCREASE,  # project as vendor
            TransactionType.STOCK_TRANSFER_ISSUANCE,  # giver = payee
        ],
        [
            TransactionType.SALE_ADJUSTMENT_DECREASE,
            TransactionType.PURCHASE_ADJUSTMENT_DECREASE,  # project as vendor
        ],
    )


def _profit_loss_cost_types():
    """Cost transaction-type lists driving ``Entity.profit_loss()``.

    Returns ``(increase_types, decrease_types)``. Imported lazily to avoid a
    circular import (``transaction_type`` builds an operation map at import).
    See the method docstring for the project-as-client direction semantics.
    """
    from apps.app_transaction.transaction_type import TransactionType

    return (
        [
            TransactionType.PURCHASE_ISSUANCE,
            TransactionType.EXPENSE_ISSUANCE,
            TransactionType.CORRECTION_DEBIT_ISSUANCE,
            TransactionType.SALE_ISSUANCE,  # project as client
            TransactionType.PURCHASE_ADJUSTMENT_INCREASE,
            TransactionType.SALE_ADJUSTMENT_INCREASE,  # project as client
            TransactionType.EXPENSE_ADJUSTMENT_INCREASE,
            # Bad-debt write-off: a realized loss on the project (source side).
            TransactionType.SALE_BAD_DEBT_WRITE_OFF,
            TransactionType.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
            TransactionType.LOAN_BAD_DEBT_WRITE_OFF,
            TransactionType.STOCK_TRANSFER_ISSUANCE,  # receiver = payer
        ],
        [
            TransactionType.PURCHASE_ADJUSTMENT_DECREASE,
            TransactionType.SALE_ADJUSTMENT_DECREASE,  # project as client
            TransactionType.EXPENSE_ADJUSTMENT_DECREASE,
        ],
    )


def _fund_transaction_sum(fund, *, direction, types, tx_valid):
    """Signed sum of transactions on the given side of the *fund*.

    ``direction`` is ``"target"`` (the fund receives → income) or ``"source"``
    (the fund pays → cost). Reversal transactions are negated so cross-period
    reversals land in the correct period with the correct sign.

    A reversal counter-transaction swaps source and target, so it is matched
    on the **opposite** side of the fund from the original (and subtracted).
    Matching on either side would double-count dual-role types (e.g.
    ``SALE_ISSUANCE`` sits in both the income and cost buckets): the reversal
    must cancel in the same bucket its original landed in.
    """
    from django.db.models import Case, F, Q, Sum, When

    from apps.app_transaction.models import Transaction

    original = Q(reversal_of__isnull=True, **{direction: fund})
    opposite = "source" if direction == "target" else "target"
    reversal = Q(reversal_of__isnull=False, **{opposite: fund})
    return (
        Transaction.objects.filter(type__in=types, **tx_valid)
        .filter(original | reversal)
        .aggregate(
            total=Sum(
                Case(
                    When(reversal_of__isnull=False, then=-F("amount")),
                    default=F("amount"),
                )
            )
        )["total"]
        or Decimal("0.00")
    )


def _asof_key(dt):
    """Cache-key fragment for an as-of date/datetime (``None`` = unbounded)."""
    return dt.isoformat() if dt is not None else "none"


class EntityType(models.TextChoices):
    """The kind of an :class:`Entity`: person, project, system or world."""

    PERSON = "person", _("Person")
    PROJECT = "project", _("Project")
    SYSTEM = "system", _("System")
    WORLD = "world", _("World")


# NotebookLM notebook identifiers: the Gemini Notebook API addresses a notebook
# as ``notebooks/<id>``. The stored value is the bare id; users may paste the
# API resource form or a notebook URL instead.
NOTEBOOK_UID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def normalize_notebook_uid(value: str | None) -> str:
    """Normalize a user-entered NotebookLM notebook id.

    Accepts a bare id, the API resource form ``notebooks/<id>``, or a
    notebook URL containing ``/notebook/<id>``. Returns the bare id or an
    empty string; raises ``ValueError`` with a user-facing message when the
    value is malformed.
    """
    raw = (value or "").strip()
    if not raw:
        return ""
    raw = raw.rstrip("/")
    if raw.startswith("notebooks/"):
        raw = raw[len("notebooks/"):]
    elif "/notebook/" in raw:
        raw = raw.split("/notebook/", 1)[1].split("?", 1)[0].strip("/")
        raw = raw.split("/", 1)[0]
    if not NOTEBOOK_UID_RE.match(raw):
        raise ValueError(
            _(
                "Enter a valid NotebookLM notebook id (letters, digits, "
                "dashes or underscores; a notebooks/<id> prefix or notebook "
                "URL is also accepted)."
            )
        )
    return raw


class EntityFile(BaseModel):
    """A document or image attached to an entity (person or project).

    Each file carries its own date and title; images are displayed inline in
    the app and every file can be downloaded.
    """

    _hard_delete_allowed = True

    entity = models.ForeignKey(
        "Entity",
        on_delete=models.PROTECT,
        related_name="files",
        verbose_name=_("entity"),
    )
    title = models.CharField(_("title"), max_length=200)
    date = BusinessDateTimeField(_("date"), default=date_type.today)
    file = models.FileField(_("file"), upload_to="entity_files/%Y/%m/")
    officer = models.ForeignKey(
        get_user_model(),
        on_delete=models.PROTECT,
        related_name="entity_files_uploaded",
        verbose_name=_("officer"),
        null=True,
        blank=True,
    )

    @property
    def is_image(self) -> bool:
        """Whether the file is an image browsers can render inline."""
        from pathlib import Path

        from apps.app_base.uploads import IMAGE_EXTENSIONS

        return Path(self.file.name).suffix.lower() in IMAGE_EXTENSIONS

    def __str__(self):
        return f"{self.title} ({self.entity})"

    class Meta:
        verbose_name = _("entity file")
        verbose_name_plural = _("entity files")
        ordering = ["-date", "-created_at"]


class ContactInfo(ImmutableMixin, BaseModel):
    """Contact details (phone / email / address / website) attached to an entity.

    Values are immutable once saved; a single record per entity may be flagged
    as the primary contact.
    """

    _hard_delete_allowed = True

    TYPES = [
        ("phone", _("Phone")),
        ("email", _("Email")),
        ("address", _("Address")),
        ("website", _("Website")),
    ]

    LabelTypes = [
        ("work", _("Work")),
        ("personal", _("Personal")),
        ("home", _("Home")),
    ]

    entity = models.ForeignKey(
        "Entity",
        on_delete=models.PROTECT,
        related_name="contacts",
        verbose_name=_("entity"),
    )
    contact_type = models.CharField(_("contact type"), max_length=20, choices=TYPES)
    value = models.CharField(_("value"), max_length=255)
    label = models.CharField(_("label"), max_length=50, choices=LabelTypes)
    is_primary = models.BooleanField(_("is primary"), default=False)

    def save(self, *args, **kwargs):
        """Save contact info with logging."""
        is_new = self.pk is None
        action = "created" if is_new else "updated"
        logger.debug(
            f"ContactInfo.save() ({action}) | entity={self.entity} | "
            f"contact_type={self.contact_type} | label={self.label}"
        )
        result = super().save(*args, **kwargs)
        audit_logger.info(
            f"contact_info_{action} | ContactInfo:{self.pk} | user=system | "
            f"entity={self.entity} | type={self.contact_type}"
        )
        return result

    def __str__(self):
        return _("%(label)s: %(value)s") % {
            "label": self.get_label_display(),
            "value": self.value,
        }

    class Meta:
        verbose_name = _("contact info")
        verbose_name_plural = _("contact info")


class StakeholderRole(models.TextChoices):
    """The role a person holds in a project: worker, client, vendor or shareholder."""

    WORKER = "worker", _("Worker")
    CLIENT = "client", _("Client")
    VENDOR = "vendor", _("Vendor")
    SHAREHOLDER = "shareholder", _("Shareholder")


class Stakeholder(ImmutableMixin, BaseModel):
    """Links a person to a project under a fixed role.

    ``parent`` (a project or person) owns the relationship and ``target`` is the
    person acting in ``role`` — worker, vendor, client or shareholder. Both
    parties must be person / project entities and the role/parties are immutable.
    """

    _hard_delete_allowed = True

    _immutable_fields = {"parent": {}, "target": {}, "role": {}}

    # PROTECT, not CASCADE: a stakeholder link is a protected dependent of
    # both parties — an entity can't be deleted while it still has
    # stakeholders/memberships that are not owned (auto-collected).
    parent = models.ForeignKey(
        "Entity",
        on_delete=models.PROTECT,
        related_name="stakeholders",
        verbose_name=_("parent"),
    )
    target = models.ForeignKey(
        "Entity",
        on_delete=models.PROTECT,
        related_name="memberships",
        verbose_name=_("target"),
    )
    role = models.CharField(_("role"), max_length=30, choices=StakeholderRole)
    notes = models.TextField(_("notes"), blank=True)
    active = models.BooleanField(_("active"), default=True)

    def save(self, *args, **kwargs):
        """Save stakeholder with logging."""
        is_new = self.pk is None
        action = "created" if is_new else "updated"
        logger.debug(
            f"Stakeholder.save() ({action}) | parent={self.parent} | target={self.target} | "
            f"role={self.role} | active={self.active}"
        )
        result = super().save(*args, **kwargs)
        audit_logger.info(
            f"stakeholder_{action} | Stakeholder:{self.pk} | user=system | "
            f"parent={self.parent} | target={self.target} | role={self.role}"
        )
        return result

    def clean(self) -> None:
        """Validate the parent/target entity types and role compatibility."""
        allowed = {EntityType.PERSON, EntityType.PROJECT}
        if self.parent.entity_type not in allowed:
            raise ValidationError(
                _("The parent party should be a project or person entity.")
            )
        if self.target.entity_type not in allowed:
            raise ValidationError(
                _("The target party should be a project or person entity.")
            )
        if self.target.entity_type == EntityType.PROJECT and self.role in (
            "shareholder",
            "worker",
        ):
            raise ValidationError(
                _(
                    "The target party (project) can't be assigned as a worker or a shareholder."
                )
            )
        return super().clean()

    def __str__(self):
        return _("%(target)s as %(role)s in %(parent)s") % {
            "target": self.target,
            "role": self.get_role_display(),
            "parent": self.parent,
        }

    class Meta:
        verbose_name = _("stakeholder")
        verbose_name_plural = _("stakeholders")


class Entity(ImmutableMixin, BaseModel):
    """A participant in the farm's financial world.

    Persons, projects and the system / world entities all live on this table,
    and each entity doubles as a fund whose balance, payables and receivables
    are derived from its transactions. ``entity_type`` and the role flags are
    immutable after creation.
    """

    _hard_delete_allowed = True

    _immutable_fields = {
        "entity_type": {},
        "user": {},
    }

    # Reverse relations whose rows are AUTO-collected (hard-deleted) when this
    # entity is deleted (instead of blocking the deletion guard). These are
    # owned light rows — contact details, stakeholder/membership links,
    # category relations, and notes. Financial history (products, operations,
    # transactions) is NOT listed and therefore still blocks deletion until
    # handled first. The feasibility-study file and (entity, template)
    # product-tag counters are cleaned up by the delete plan.
    _hard_delete_auto_relations = (
        "contacts",
        "stakeholders",
        "memberships",
        "financial_categories_entities_relations",
        "notes",
    )

    entity_type = models.CharField(
        _("entity type"),
        max_length=10,
        choices=EntityType,
    )

    # Flat metadata
    name = models.CharField(_("name"), max_length=255, blank=True)
    description = models.TextField(_("description"), blank=True)

    # Project-only metadata (null for non-projects)
    feasibility_study = models.FileField(_("feasibility study"), null=True, blank=True)
    start_date = BusinessDateTimeField(_("start date"), null=True, blank=True)
    end_date = BusinessDateTimeField(_("end date"), null=True, blank=True)
    # Books-lock cut-off: entries dated on or before this day are rejected
    # (see ``validate_writable_date``). Staff-set via the entity edit form /
    # admin; ``None`` means the books are unlocked.
    locked_through = BusinessDateTimeField(
        _("books locked through"),
        null=True,
        blank=True,
        help_text=_(
            "Entries dated on or before this day are locked and cannot be "
            "created or re-dated. Leave empty for no lock."
        ),
    )

    #: Optional Gemini Notebook (NotebookLM) notebook id for this entity's
    #: scoped data export. Blank = no upload button / cron target.
    notebook_uid = models.CharField(
        _("NotebookLM notebook UID"),
        max_length=64,
        blank=True,
        default="",
        help_text=_(
            "NotebookLM notebook id for this entity's data export (a bare "
            "id, notebooks/<id>, or the notebook URL). Leave empty to disable "
            "the upload button and scheduled sync."
        ),
    )

    user = models.OneToOneField(
        to=User,
        on_delete=models.PROTECT,
        related_name="entity",
        null=True,
        blank=True,
        verbose_name=_("user"),
    )

    is_internal = models.BooleanField(_("is internal"), default=False)
    is_vendor = models.BooleanField(_("is vendor"), default=False)
    is_client = models.BooleanField(_("is client"), default=False)
    is_worker = models.BooleanField(_("is worker"), default=False)
    is_shareholder = models.BooleanField(_("is shareholder"), default=False)
    active = models.BooleanField(_("active"), default=True)

    # ------------------------------------------------------------------ #
    # Derived properties                                                   #
    # ------------------------------------------------------------------ #

    @property
    def notebook_url(self) -> str:
        """Public NotebookLM URL for this entity's registered notebook.

        Empty when ``notebook_uid`` is blank. The stored id is normalized by
        :func:`normalize_notebook_uid`, so it is safe to place in the URL.
        """
        if not self.notebook_uid:
            return ""
        return f"https://notebook.google.com/notebook/{self.notebook_uid}"

    @property
    def is_system(self) -> bool:
        """True for the singleton System entity."""
        return self.entity_type == EntityType.SYSTEM

    @property
    def is_world(self) -> bool:
        """True for the singleton World entity."""
        return self.entity_type == EntityType.WORLD

    @property
    def is_virtual(self) -> bool:
        """True for the virtual System or World entities."""
        return self.entity_type in (EntityType.SYSTEM, EntityType.WORLD)

    @property
    def is_project(self) -> bool:
        """True for Project entities."""
        return self.entity_type == EntityType.PROJECT

    @property
    def is_person(self) -> bool:
        """True for Person entities."""
        return self.entity_type == EntityType.PERSON

    def get_display_name(self):
        """Human-readable name for templates/links."""
        return self.name

    def get_absolute_url(self):
        """URL of the entity's detail page."""
        return reverse("entity_detail", kwargs={"pk": self.pk})

    def __str__(self) -> str:
        return self.name or _("Entity #%(pk)s") % {"pk": self.pk}

    def clean(self) -> None:
        """Enforce type rules and the System/World singletons on create."""
        logger.debug(
            f"Entity.clean() | is_new={self.pk is None} | pk={self.pk} | "
            f"entity_type={self.entity_type} | name={self.name[:50] if self.name else ''}"
        )

        if not self.entity_type:
            logger.error(f"Entity type is required | name={self.name}")
            raise ValidationError(_("Entity type is required. --"))

        if self.entity_type == EntityType.SYSTEM:
            self.is_internal = True
        elif self.entity_type == EntityType.WORLD:
            self.is_internal = False

        if self.is_virtual:
            self.is_vendor = False
            self.is_worker = False
            self.is_client = False
            self.is_shareholder = False

        is_new = self.pk is None
        if is_new and self.entity_type == EntityType.SYSTEM:
            if Entity.objects.filter(entity_type=EntityType.SYSTEM).exists():
                logger.error("System entity already exists")
                raise ValidationError(_("System entity already exists."))
        if is_new and self.entity_type == EntityType.WORLD:
            if Entity.objects.filter(entity_type=EntityType.WORLD).exists():
                logger.error("World entity already exists")
                raise ValidationError(_("World entity already exists."))

        if self.start_date is not None and as_business_date(self.start_date) > date_type.today():
            logger.error("Start date cannot be in the future")
            raise ValidationError(_("Start date cannot be in the future."))

        if (
            self.locked_through is not None
            and as_business_date(self.locked_through) > date_type.today()
        ):
            logger.error("Locked-through date cannot be in the future")
            raise ValidationError(_("Locked-through date cannot be in the future."))

        try:
            self.notebook_uid = normalize_notebook_uid(self.notebook_uid)
        except ValueError as exc:
            logger.warning(
                f"Entity notebook_uid invalid | entity_id={self.pk} | error={exc}"
            )
            raise ValidationError({"notebook_uid": str(exc)}) from exc

        logger.debug(
            f"Entity validation passed | entity_type={self.entity_type} | "
            f"name={self.name[:50] if self.name else ''}"
        )
        return super().clean()

    @classmethod
    def create(
        cls,
        entity_type: EntityType,
        name="",
        description="",
        auth_user=None,
        # role flags
        is_vendor=False,
        is_client=False,
        is_worker=False,
        is_shareholder=False,
        is_internal=False,
        active=True,
        # project-specific
        feasibility_study=None,
        start_date=None,
        end_date=None,
        notebook_uid="",
    ):
        """Create an entity (person/project/system/world) with proper defaults."""
        with db_transaction.atomic():
            # Resolve entity_type from legacy kwargs or owner type

            e = Entity()
            e.entity_type = entity_type
            # Canonical names for virtual singletons
            if entity_type == EntityType.SYSTEM:
                name = "System"
            elif entity_type == EntityType.WORLD:
                name = "World"

            e.name = name
            e.description = description
            e.user = auth_user
            e.is_client = is_client
            e.is_vendor = is_vendor
            e.is_worker = is_worker
            e.is_shareholder = is_shareholder
            e.is_internal = is_internal
            e.notebook_uid = notebook_uid or ""
            e.active = False

            if feasibility_study is not None:
                e.feasibility_study = feasibility_study
            if start_date is not None:
                if isinstance(start_date, date_type) and not isinstance(
                    start_date, datetime
                ):
                    start_date = timezone.make_aware(
                        datetime.combine(start_date, time.min)
                    )
                e.start_date = start_date
            if end_date is not None:
                e.end_date = end_date

            e.save()
            e.active = active
            e.save()
            return e

    class Meta:
        verbose_name = _("entity")
        verbose_name_plural = _("entities")
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                name="unique_entity_name_live",
            )
        ]

    # TODO consider revising the transaction type BIRTH, DEATH, CONSUMPTION
    def balance_at(self, dt) -> Decimal:
        """Fund balance as of *dt*, cached until the next ledger write."""
        return get_or_set(
            "ledger",
            ("entity", "balance_at", self.pk, _asof_key(dt)),
            lambda: self._balance_at_compute(dt),
        )

    def _balance_at_compute(self, dt) -> Decimal:
        """
        Fund balance as of dt (a date or datetime).
        Includes reversed and reversal transactions so that cross-period
        reversals land in the correct period with the correct sign.
        """
        from apps.app_transaction.transaction_type import TransactionType

        types = TransactionType.payment_types()
        return self._tx_sum("incoming", types, dt) - self._tx_sum("outgoing", types, dt)

    def _tx_sum(
        self, direction: str, types: typing.Iterable[str], dt: typing.Any
    ) -> Decimal:
        """Helper to sum transactions of specific types in a given direction."""
        from django.db.models import Sum

        from apps.app_transaction.models import Transaction

        filters = dict(
            type__in=types,
            date__lte=end_of_day(dt),
        )
        if direction == "incoming":
            filters["target"] = self  # type: ignore
        else:
            filters["source"] = self  # type: ignore

        return quantize_money(
            Transaction.objects.filter(**filters).aggregate(total=Sum("amount"))[
                "total"
            ]
        ) or Decimal("0.00")

    def _tx_sum_excluding_reversed(
        self, direction: str, types: typing.Iterable[str], dt: typing.Any
    ) -> Decimal:
        """Helper to sum transactions excluding those reversed before dt.

        Also excludes reversal (mirror) transactions: they are not independent
        obligations — they only undo an original that is already excluded here —
        and their swapped source/target role would otherwise be miscounted in
        the payables/receivables buckets.
        """
        from django.db.models import Q, Sum

        from apps.app_transaction.models import Transaction

        boundary = end_of_day(dt)
        filters = dict(
            type__in=types,
            date__lte=boundary,
            reversal_of__isnull=True,
        )
        if direction == "incoming":
            filters["target"] = self  # type: ignore
        else:
            filters["source"] = self  # type: ignore

        return quantize_money(
            Transaction.objects.filter(**filters)
            .filter(Q(reversed_by__isnull=True) | Q(reversed_by__date__gt=boundary))
            .aggregate(total=Sum("amount"))["total"]
        ) or Decimal("0.00")

    def payables_at(self, dt) -> Decimal:
        """Amount this entity owes as of *dt*, cached until the next ledger write."""
        return get_or_set(
            "ledger",
            ("entity", "payables_at", self.pk, _asof_key(dt)),
            lambda: self._payables_at_compute(dt),
        )

    def _payables_at_compute(self, dt) -> Decimal:
        """Amount this entity owes as of *dt* (net, reversal-aware)."""
        from apps.app_transaction.transaction_type import TransactionType as T

        increase_as_source = [
            T.PURCHASE_ISSUANCE,
            T.PURCHASE_ADJUSTMENT_INCREASE,
            T.SALE_ISSUANCE,
            T.SALE_ADJUSTMENT_INCREASE,
            T.EXPENSE_ISSUANCE,
            T.EXPENSE_ADJUSTMENT_INCREASE,
            T.PROJECT_REFUND_ISSUANCE,
            T.STOCK_TRANSFER_ISSUANCE,
        ]
        decrease_as_source = [
            T.PURCHASE_PAYMENT,
            T.SALE_COLLECTION,
            T.EXPENSE_PAYMENT,
            T.WORKER_ADVANCE_REPAYMENT,
            T.LOAN_REPAYMENT,
            T.PROJECT_REFUND_PAYMENT,
        ]
        increase_as_target = [T.WORKER_ADVANCE_PAYMENT, T.LOAN_PAYMENT]
        decrease_as_target = [
            T.PURCHASE_ADJUSTMENT_DECREASE,
            T.SALE_ADJUSTMENT_DECREASE,
            T.EXPENSE_ADJUSTMENT_DECREASE,
            # Bad-debt write-off: the debtor's obligation is extinguished.
            T.SALE_BAD_DEBT_WRITE_OFF,
            T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
            T.LOAN_BAD_DEBT_WRITE_OFF,
        ]
        return (
            self._tx_sum_excluding_reversed("outgoing", increase_as_source, dt)
            - self._tx_sum_excluding_reversed("outgoing", decrease_as_source, dt)
            + self._tx_sum_excluding_reversed("incoming", increase_as_target, dt)
            - self._tx_sum_excluding_reversed("incoming", decrease_as_target, dt)
        )

    def receivables_at(self, dt) -> Decimal:
        """Amount owed to this entity as of *dt*, cached until the next ledger write."""
        return get_or_set(
            "ledger",
            ("entity", "receivables_at", self.pk, _asof_key(dt)),
            lambda: self._receivables_at_compute(dt),
        )

    def _receivables_at_compute(self, dt) -> Decimal:
        """Amount owed to this entity as of *dt* (net, reversal-aware)."""
        from apps.app_transaction.transaction_type import TransactionType as T

        increase_as_source = [T.WORKER_ADVANCE_PAYMENT, T.LOAN_PAYMENT]
        decrease_as_source = [
            T.PURCHASE_ADJUSTMENT_DECREASE,
            T.SALE_ADJUSTMENT_DECREASE,
            T.EXPENSE_ADJUSTMENT_DECREASE,
            # Bad-debt write-off: the creditor's receivable is extinguished.
            T.SALE_BAD_DEBT_WRITE_OFF,
            T.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
            T.LOAN_BAD_DEBT_WRITE_OFF,
        ]
        increase_as_target = [
            T.PURCHASE_ISSUANCE,
            T.PURCHASE_ADJUSTMENT_INCREASE,
            T.SALE_ISSUANCE,
            T.SALE_ADJUSTMENT_INCREASE,
            T.EXPENSE_ISSUANCE,
            T.EXPENSE_ADJUSTMENT_INCREASE,
            T.PROJECT_REFUND_ISSUANCE,
            T.STOCK_TRANSFER_ISSUANCE,
        ]
        decrease_as_target = [
            T.PURCHASE_PAYMENT,
            T.SALE_COLLECTION,
            T.EXPENSE_PAYMENT,
            T.WORKER_ADVANCE_REPAYMENT,
            T.LOAN_REPAYMENT,
            T.PROJECT_REFUND_PAYMENT,
        ]
        return (
            self._tx_sum_excluding_reversed("outgoing", increase_as_source, dt)
            - self._tx_sum_excluding_reversed("outgoing", decrease_as_source, dt)
            + self._tx_sum_excluding_reversed("incoming", increase_as_target, dt)
            - self._tx_sum_excluding_reversed("incoming", decrease_as_target, dt)
        )

    def profit_loss(
        self,
        start: typing.Optional[date_type] = None,
        end: typing.Optional[date_type] = None,
    ) -> Decimal:
        """P&L over ``[start, end]``, cached until the next ledger write."""
        return get_or_set(
            "ledger",
            ("entity", "profit_loss", self.pk, _asof_key(start), _asof_key(end)),
            lambda: self._profit_loss_compute(start, end),
        )

    def _profit_loss_compute(
        self,
        start: typing.Optional[date_type] = None,
        end: typing.Optional[date_type] = None,
    ) -> Decimal:
        """
        P&L for a project fund over ``[start, end]`` (both bounds inclusive;
        ``None`` = unbounded), driven entirely by issuance/adjustment
        transactions.

        Income  (target=fund): SALE_ISSUANCE, PURCHASE_ISSUANCE (project as vendor),
                               CORRECTION_CREDIT_ISSUANCE,
                               plus SALE/PURCHASE adjustment INCREASE; minus DECREASE.
        Costs   (source=fund): PURCHASE_ISSUANCE, EXPENSE_ISSUANCE,
                               CORRECTION_DEBIT_ISSUANCE, SALE_ISSUANCE (project as client),
                               plus PURCHASE/SALE/EXPENSE adjustment INCREASE; minus DECREASE.

        Capital Gain / Loss and Consumption are NOT accounting transactions anymore:
        they are stock events whose P&L effect flows through inventory value
        (`stock.inventory_value()`) instead of P&L.

        Reversal transactions are negated so that cross-period reversals land in the
        correct period with the correct sign.

        Raises ValueError if the fund's entity is not a project.
        """
        if self.entity_type != EntityType.PROJECT:
            raise ValueError(_("profit_loss() is only defined for project funds."))

        fund = self
        # Include both originals and their reversals so that cross-period reversals
        # are counted with the correct sign in each period (reversals are negated below).
        tx_valid: typing.Dict[str, typing.Any] = dict()
        if start is not None:
            tx_valid["date__gte"] = start_of_day(start)
        if end is not None:
            # Both bounds inclusive; end means the end of that business day.
            tx_valid["date__lte"] = end_of_day(end)

        # fund direction disambiguates edge cases naturally:
        # - target=fund + PURCHASE_ISSUANCE → project acting as vendor (income)
        # - source=fund + PURCHASE_ISSUANCE → project acting as buyer  (cost)
        # - target=fund + SALE_ISSUANCE     → project acting as seller (income)
        # - source=fund + SALE_ISSUANCE     → project acting as client (cost)
        income_types, income_decrease_types = _profit_loss_income_types()
        cost_types, cost_decrease_types = _profit_loss_cost_types()

        income = _fund_transaction_sum(
            fund,
            direction="target",
            types=income_types,
            tx_valid=tx_valid,
        )
        # Decrease adjustments are recorded against the operation direction
        # (the counterparty pays the fund side that originally received —
        # e.g. a sale return is source=fund, target=client), so each
        # decrease bucket is summed on the *opposite* side from its
        # increase bucket. The side also disambiguates the dual-role types
        # (SALE/PURCHASE_ADJUSTMENT_DECREASE): source-side rows belong to
        # the seller/vendor fund, target-side rows to the buyer/client fund.
        income -= _fund_transaction_sum(
            fund,
            direction="source",
            types=income_decrease_types,
            tx_valid=tx_valid,
        )

        costs = _fund_transaction_sum(
            fund,
            direction="source",
            types=cost_types,
            tx_valid=tx_valid,
        )
        costs -= _fund_transaction_sum(
            fund,
            direction="target",
            types=cost_decrease_types,
            tx_valid=tx_valid,
        )

        return income - costs

    @property
    def balance(self) -> Decimal:
        """Current fund balance (as of today)."""
        from datetime import date

        return self.balance_at(date.today())

    @property
    def payables(self) -> Decimal:
        """Current payables (as of today)."""
        from datetime import date

        return self.payables_at(date.today())

    @property
    def receivables(self) -> Decimal:
        """Current receivables (as of today)."""
        from datetime import date

        return self.receivables_at(date.today())

    @property
    def entry_floor(self) -> typing.Optional[date_type]:
        """Earliest permissible domain (entry) date for this entity.

        The entity's explicit ``start_date`` when set, else its creation
        date. Virtual (system/world) entities are ungoverned accounting
        counterparties and have no floor.
        """
        if self.is_virtual:
            return None
        if self.start_date is not None:
            return as_business_date(self.start_date)
        if self.created_at is not None:
            return as_business_date(self.created_at)
        return None

    @property
    def earliest_writable_date(self) -> typing.Optional[date_type]:
        """First day a new entry may be dated: ``max(entry_floor, locked_through + 1)``."""
        candidates = []
        if self.entry_floor is not None:
            candidates.append(self.entry_floor)
        if self.locked_through is not None:
            candidates.append(as_business_date(self.locked_through) + timedelta(days=1))
        return max(candidates) if candidates else None

    def validate_writable_date(
        self,
        value: typing.Any,
        *,
        old_value: typing.Any = None,
    ) -> None:
        """Reject an entry date this entity may not be written on.

        ``value`` is a date/datetime domain date. A date is unwritable when
        it precedes ``entry_floor`` or falls on/before ``locked_through``.
        When ``old_value`` is given (a date *change*), the old date falling
        in the locked zone also rejects — an entry cannot be moved out of a
        locked period to rewrite it. Virtual entities are exempt.
        """
        if self.is_virtual or value is None:
            return

        day = as_business_date(value)
        if not isinstance(day, date_type):
            return
        floor = self.entry_floor
        if floor is not None and day < floor:
            raise ValidationError(
                _(
                    "Date %(date)s is before %(entity)s starts (%(floor)s); "
                    "entries cannot be dated before the entity's start date."
                )
                % {"date": day, "entity": self, "floor": floor}
            )
        locked_day = (
            as_business_date(self.locked_through)
            if self.locked_through is not None
            else None
        )
        if locked_day is not None and day <= locked_day:
            raise ValidationError(
                _(
                    "Books for %(entity)s are locked through %(locked)s; "
                    "entries cannot be dated on or before that date."
                )
                % {"entity": self, "locked": self.locked_through.date()}
            )
        if old_value is not None and locked_day is not None:
            old_day = as_business_date(old_value)
            if isinstance(old_day, date_type) and old_day <= locked_day:
                raise ValidationError(
                    _(
                        "This entry is dated within the locked period of "
                        "%(entity)s (locked through %(locked)s) and cannot "
                        "be re-dated."
                    )
                    % {"entity": self, "locked": self.locked_through.date()}
                )

    def can_pay(self, amount: Decimal, as_of: date_type | None = None) -> bool:
        """True if the entity is active and (for real internal funds) can cover *amount*.

        ``as_of`` is the date the funds are checked against. It defaults to
        today (current balance); operation guards pass the operation/payment
        date so a backdated entry is validated against the funds available on
        that date instead of later inflows.
        """
        if not self.active:
            return False
        # Only real (non-virtual) internal funds are balance-checked. External
        # funds (clients/vendors) and virtual funds (system/world) have no
        # enforceable balance, so they are always allowed to pay.
        if self.is_virtual or not self.is_internal:
            return True
        if as_of is None:
            as_of = date_type.today()
        return self.balance_at(as_of) >= amount

    @property
    def shows_balance(self) -> bool:
        """True for real internal funds whose balance is worth surfacing.

        Virtual (System/World) and external (non-internal) funds have no
        enforceable balance, so it is hidden from summaries/lists while still
        available on the entity detail page.
        """
        return not self.is_virtual and self.is_internal

    def get_notebook_export_state(self):
        """Return this entity's NotebookLM export range row, if any."""
        return EntityNotebookExport.objects.filter(entity=self).first()

    def reset_notebook_export_state(self) -> None:
        """Forget the exported range so the next upload is a full base."""
        state = self.get_notebook_export_state()
        if state is None:
            return
        if state.exported_from is None and state.exported_through is None and not state.last_source_name:
            return
        state.exported_from = None
        state.exported_through = None
        state.last_source_name = ""
        state.save()

    def record_notebook_export_range(
        self,
        *,
        exported_from,
        exported_through,
        source_name: str = "",
    ):
        """Persist the range of a successfully uploaded NotebookLM source."""
        state = self.get_notebook_export_state()
        if state is None:
            state = EntityNotebookExport(entity=self)
        state.exported_from = exported_from
        state.exported_through = exported_through
        state.last_source_name = source_name or ""
        state.save()
        return state

    def save(self, *args, **kwargs):
        """Persist the entity, audit the write, and audit books-lock changes."""
        is_new = self.pk is None
        old_locked_through = None
        old_notebook_uid = None
        if not is_new:
            old_values = (
                Entity.objects.filter(pk=self.pk)
                .values_list("locked_through", "notebook_uid")
                .first()
            )
            if old_values is not None:
                old_locked_through, old_notebook_uid = old_values

        with db_transaction.atomic():
            rv = super().save(*args, **kwargs)

            logger.debug(f"Entity saved | pk={self.pk}")

            # Audit the operation
            action = "entity_created" if is_new else "entity_updated"
            audit_logger.info(
                f"{action} | Entity:{self.pk} | user=system | "
                f"name={self.name} | entity_type={self.entity_type} | "
                f"is_internal={self.is_internal}"
            )
            if not is_new and old_locked_through != self.locked_through:
                audit_logger.info(
                    f"entity_books_lock_changed | Entity:{self.pk} | "
                    f"old_locked_through={old_locked_through} | "
                    f"new_locked_through={self.locked_through}"
                )
            if not is_new and old_notebook_uid != self.notebook_uid:
                self.reset_notebook_export_state()
                logger.info(
                    f"Entity notebook_uid changed; cleared NotebookLM export "
                    f"range | entity_id={self.pk}"
                )

            return rv


class EntityNotebookExport(BaseModel):
    """The last successfully uploaded NotebookLM export range for one entity.

    ``exported_through`` is the change-time watermark: the next upload exports
    rows whose ``created_at``/``updated_at`` fall after it (a delta). ``None``
    means no base has been uploaded yet, so the next upload is a full base.
    """

    entity = models.OneToOneField(
        Entity,
        on_delete=models.PROTECT,
        related_name="notebook_export",
        verbose_name=_("entity"),
    )
    exported_from = models.DateTimeField(
        _("exported from"),
        null=True,
        blank=True,
    )
    exported_through = models.DateTimeField(
        _("exported through"),
        null=True,
        blank=True,
    )
    last_source_name = models.CharField(
        _("last source name"),
        max_length=512,
        blank=True,
        default="",
    )

    class Meta:
        verbose_name = _("entity NotebookLM export")
        verbose_name_plural = _("entity NotebookLM exports")

    def __str__(self) -> str:
        return f"NotebookLM export for Entity #{self.entity_id}"


def validate_entry_dates(entities, value, *, old_value=None):
    """Validate ``value`` against each entity's floor/lock (see
    :meth:`Entity.validate_writable_date`). ``None`` entities are skipped."""
    for entity in entities:
        if entity is not None:
            entity.validate_writable_date(value, old_value=old_value)
