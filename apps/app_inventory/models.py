"""Inventory domain models.

Defines :class:`ProductTemplate` (the catalog entry with its nature, animal
attributes and tagging rules), :class:`InvoiceItem` (a priced line on a purchase
or sale invoice), :class:`Product` (individual or quantity-tracked stock items),
:class:`InventoryMovementLine` (the immutable stock movement ledger) and
:class:`ProductCapitalValuation`.
"""

from datetime import date as today_date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.utils.translation import gettext_lazy as _

from apps.app_base.batch import Origin
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.mixins import AmountCleanMixin, ImmutableMixin
from apps.app_base.models import BaseModel
from apps.app_base.money import MONEY_PLACES, QUANTITY_PLACES, quantize_quantity
from apps.app_base.reversal import active_records_q
from apps.app_operation.models.operation_type import OperationType


class ProductTemplate(BaseModel):
    """Catalog entry that defines an inventory product.

    Describes the product's nature (animal / feed / medicine / output), its
    tracking mode (individual tag vs commodity quantity), default unit and — for
    animals — species / gender plus what the animal produces or gives birth to.
    """

    class TrackingMode(models.TextChoices):
        """How products of this template are tracked: by tag or by quantity."""

        INDIVIDUAL = "INDIVIDUAL", _("Individual (Tag ID)")
        COMMODITY = "COMMODITY", _("Quantity (Weight/Volume)")

    class Nature(models.TextChoices):
        """Product nature: animal, consumable, biological or production output."""

        ANIMAL = "ANIMAL", _("Livestock Asset")
        FEED = "FEED", _("Consumable")
        MEDICINE = "MEDICINE", _("Biological")
        PRODUCT = "PRODUCT", _("Production Output")

    name = models.CharField(_("name"), max_length=100)  # e.g., "Fattening Calves"
    name_ar = models.CharField(_("name (Arabic)"), max_length=100, blank=True)
    nature = models.CharField(
        _("nature"), choices=Nature.choices, max_length=20, default=Nature.ANIMAL
    )

    sub_category = models.CharField(
        _("sub_category"),
        max_length=20,
        default=_("General"),
    )

    default_unit = models.CharField(
        _("default unit"), max_length=20, default="Head"
    )  # e.g., "Head", "Kg"
    has_tag = models.BooleanField(_("has tag"), default=False)
    tag_prefix = models.CharField(
        _("tag prefix"),
        max_length=20,
        blank=True,
        default="",
        help_text=_(
            "Prefix used to auto-generate unique tags for individually tracked "
            "animals (e.g. CALF, COW, LAMB). If blank, it is derived from the "
            "template name."
        ),
    )
    minimum_quantity = models.DecimalField(
        _("minimum quantity"),
        max_digits=12,
        decimal_places=QUANTITY_PLACES,
        default=Decimal("1.00"),
        help_text=_(
            "Smallest allowed quantity increment. Used as the `step` attribute on number inputs in forms "
            "and enforced on invoice/movement quantities (e.g. 1 for Head, 0.01 for Kg)."
        ),
    )

    tracking_mode = models.CharField(
        _("tracking mode"),
        choices=TrackingMode.choices,
        max_length=24,
        default=TrackingMode.INDIVIDUAL,
        help_text=_(
            "Resolved automatically from nature: ANIMAL → INDIVIDUAL, otherwise "
            "COMMODITY."
        ),
    )

    # ------------------------------------------------------------------
    # Animal-specific attributes (only meaningful when nature == ANIMAL)
    # ------------------------------------------------------------------

    class Gender(models.TextChoices):
        """Default sex options for an animal template."""

        MALE = "MALE", _("Male")
        FEMALE = "FEMALE", _("Female")
        MIXED = "MIXED", _("Mixed")
        NA = "NA", _("Not applicable")

    animal_type = models.CharField(
        _("animal type"),
        max_length=50,
        blank=True,
        default="",
        help_text=_("Species/type of animal, e.g. Cow, Buffalo, Sheep, Goat."),
    )
    gender = models.CharField(
        _("gender"),
        choices=Gender.choices,
        max_length=10,
        default=Gender.NA,
        help_text=_(
            "Default gender for animals created from this template "
            "(MALE/FEMALE/MIXED). NA for non-animal templates."
        ),
    )
    produces = models.ManyToManyField(
        "self",
        related_name="produced_by",
        verbose_name=_("produces"),
        blank=True,
        symmetrical=False,
        help_text=_(
            "Output templates this animal can produce (e.g. Milk, Manure). "
            "Metadata only — no production operation yet."
        ),
    )
    gives_birth_to = models.ForeignKey(
        "self",
        related_name="born_from",
        # PROTECT, not SET_NULL: delete() never hard-deletes or nulls, so a
        # referenced template is a protected dependency.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("gives birth to"),
        help_text=_(
            "Offspring template produced at birth (e.g. Dairy Cow → Calf). "
            "Only valid for ANIMAL templates with gender FEMALE or MIXED."
        ),
    )
    can_die = models.BooleanField(
        _("can die"),
        default=True,
        help_text=_("Whether this product can die. All animals can die."),
    )
    can_be_consumed = models.BooleanField(
        _("can be consumed"),
        default=True,
        help_text=_(
            "Whether this product can be consumed. No animal can be consumed "
            "(forced to False for ANIMAL templates)."
        ),
    )

    # TODO: only project entities are allowed
    entities = models.ManyToManyField(
        "app_entity.Entity",
        related_name="product_templates",
        verbose_name=_("entities"),
        blank=True,
    )

    _ALLOWED_OP_TYPES: dict[str, frozenset] = {
        "ANIMAL": frozenset(
            {
                "PURCHASE",
                "SALE",
                "BIRTH",
                "DEATH",
                "CAPITAL_GAIN",
                "CAPITAL_LOSS",
                "STOCK_TRANSFER",
            }
        ),
        "FEED": frozenset(
            {
                "PURCHASE",
                "SALE",
                "CONSUMPTION",
                "CAPITAL_GAIN",
                "CAPITAL_LOSS",
                "STOCK_TRANSFER",
            }
        ),
        "MEDICINE": frozenset(
            {
                "PURCHASE",
                "SALE",
                "CONSUMPTION",
                "CAPITAL_GAIN",
                "CAPITAL_LOSS",
                "STOCK_TRANSFER",
            }
        ),
        "PRODUCT": frozenset(
            {
                "PURCHASE",
                "SALE",
                "CAPITAL_GAIN",
                "CAPITAL_LOSS",
                "STOCK_TRANSFER",
            }
        ),
    }

    def accepts_operation(self, op_type: str) -> bool:
        """True if products of this template may take part in *op_type*."""
        from apps.app_operation.models.operation_type import OperationType

        allowed = self._ALLOWED_OP_TYPES.get(self.nature, frozenset())
        if op_type not in allowed:
            return False
        # Flag-level gating on top of the nature-based allow-list.
        if op_type == OperationType.DEATH and not self.can_die:
            return False
        if op_type == OperationType.CONSUMPTION and not self.can_be_consumed:
            return False
        return True

    @classmethod
    def tracking_mode_for_nature(cls, nature) -> str:
        """Nature-based tracking mode: ANIMAL → INDIVIDUAL, else → COMMODITY."""
        if nature == cls.Nature.ANIMAL:
            return cls.TrackingMode.INDIVIDUAL
        return cls.TrackingMode.COMMODITY

    def clean(self) -> None:
        """Derive tracking mode and enforce animal-template consistency rules."""
        # Tracking mode is derived from nature — there is no free choice.
        if self.nature:
            self.tracking_mode = self.tracking_mode_for_nature(self.nature)

        if self.nature == self.Nature.ANIMAL:
            # No animal can ever be consumed — force the flag off.
            self.can_be_consumed = False
            # A template that gives birth must be a female/mixed animal and its
            # offspring must itself be an animal template.
            if self.gives_birth_to is not None:
                if self.gives_birth_to.nature != self.Nature.ANIMAL:
                    raise ValidationError(
                        _("'gives birth to' must reference an ANIMAL template.")
                    )
                if self.gender not in (self.Gender.FEMALE, self.Gender.MIXED):
                    raise ValidationError(
                        _(
                            "Only templates with gender FEMALE or MIXED can give "
                            "birth."
                        )
                    )
            # 'produces' may only reference output (FEED/PRODUCT) templates.
            # M2M is only queryable once the instance is persisted.
            if self.pk is not None and self.produces.exists():
                bad = self.produces.exclude(
                    nature__in=(self.Nature.FEED, self.Nature.PRODUCT)
                )
                if bad.exists():
                    raise ValidationError(
                        _(
                            "'produces' may only reference FEED or PRODUCT "
                            "templates."
                        )
                    )
        else:
            # Non-animals don't die (they aren't livestock).
            if self.can_die:
                self.can_die = False

        return super().clean()

    @property
    def effective_tag_prefix(self) -> str:
        """Uppercase prefix used for auto-generated animal tags."""
        prefix = (self.tag_prefix or "").strip().upper()
        if prefix:
            return prefix
        # Derive a short prefix from the template name (e.g. "Calves" → "CALV").
        chars = "".join(c for c in self.name.upper() if c.isalnum())[:4]
        return chars or "AN"

    _hard_delete_allowed = True

    def next_tag(self, entity, reserved=()) -> str:
        """
        Next suggested unique tag for *entity* on this template (peek only).

        The suggestion is ``max(persistent counter, live-scan max suffix + 1)``
        so it never collides with the ``(entity, unique_id)`` unique constraint
        and never reuses a number issued to a since-deleted product. It never
        consumes: abandoned suggestions burn nothing (``Product.save()`` syncs
        the counter from the saved tag). The caller may edit the suggested
        value; the constraint is the hard backstop.

        *reserved* is an optional iterable of tags already spoken for but not
        yet persisted — e.g. sibling lines still sitting in a wizard session.
        The suggestion skips them so two pending lines never receive the same
        auto-generated tag before either exists in the database.
        """
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter
        from apps.app_inventory.models import Product

        prefix = self.effective_tag_prefix
        reserved = {str(r) for r in (reserved or ()) if r}
        existing = Product.objects.filter(
            entity=entity, product_template=self, unique_id__startswith=prefix
        ).values_list("unique_id", flat=True)
        max_num = 0
        for uid in existing:
            suffix = uid[len(prefix):] if uid else ""
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
        live_next = max_num + 1
        if entity is not None and getattr(entity, "pk", None):
            counter_next = counters.peek_number(
                counters.entity_scope_ct(),
                entity.pk,
                self.pk,
                NumberCounter.Kind.PRODUCT_TAG,
                live_next=live_next,
            )
        else:
            counter_next = live_next
        candidate = max(counter_next, live_next)
        while f"{prefix}{candidate}" in reserved:
            candidate += 1
        return f"{prefix}{candidate}"

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = _("product template")
        verbose_name_plural = _("product templates")
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "name",
                    "nature",
                    "sub_category",
                    "default_unit",
                    "tracking_mode",
                    "has_tag",
                ],
                name="unique_product_template_live",
            )
        ]


class InvoiceItem(AmountCleanMixin, BaseModel):
    """A priced line on an operation's invoice (purchase or sale).

    References the operation, the product template and the ordered quantity /
    unit price; the effective quantity and unit price reflect any active item
    adjustments.
    """

    _amount_name = "quantity"

    operation = models.ForeignKey(
        "app_operation.Operation",
        related_name="items",
        # PROTECT, not CASCADE: BaseModel.delete() soft-deletes only and never
        # cascades, so an operation's lines are protected dependents that must
        # be removed (reversed/deleted) before the operation itself.
        on_delete=models.PROTECT,
        verbose_name=_("operation"),
    )
    product_template = models.ForeignKey(
        ProductTemplate,
        on_delete=models.PROTECT,
        related_name="invoice_items",
        verbose_name=_("product template"),
        db_column="product_id",
    )
    description = models.TextField(_("description"), blank=True)
    quantity = models.DecimalField(
        _("quantity"), max_digits=12, decimal_places=QUANTITY_PLACES, default=1
    )
    unit_price = models.DecimalField(
        _("unit price"), max_digits=17, decimal_places=MONEY_PLACES
    )

    #: Batch number within the operation: items created in one action share
    #: the number (1, 2, 3, ...).
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        help_text=_(
            "Sequential batch number within the operation (1, 2, 3, ...). "
            "Items created in one action share the number; one created on "
            "its own is a batch of one."
        ),
    )
    #: AUTO = written with the operation, MANUAL = a later action.
    origin = models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
        help_text=_("AUTO when written with the operation, MANUAL for later actions."),
    )

    @classmethod
    def _live_next_batch_number(cls, operation) -> int:
        from django.db.models import Max

        highest = cls.objects.filter(operation=operation).aggregate(
            value=Max("batch_number")
        )["value"]
        return (highest or 0) + 1

    @classmethod
    def next_batch_number(cls, operation) -> int:
        """Peek the next free batch number for *operation* (never consumes).

        The persistent counter advances only at save time, so a deleted
        item's batch number is never reused. Allocation happens in
        :meth:`_prepare_batch_number`.
        """
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        return counters.peek_number(
            counters.operation_scope_ct(),
            operation.pk,
            0,
            NumberCounter.Kind.INVOICE_ITEM_BATCH,
            live_next=cls._live_next_batch_number(operation),
        )

    def _prepare_batch_number(self) -> None:
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        if self.operation_id is None:
            return
        if self.batch_number is None:
            if self._state.adding:
                self.batch_number = counters.allocate_number(
                    counters.operation_scope_ct(),
                    self.operation_id,
                    0,
                    NumberCounter.Kind.INVOICE_ITEM_BATCH,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                NumberCounter.Kind.INVOICE_ITEM_BATCH,
                self.batch_number,
            )

    def full_clean(
        self, exclude=None, validate_unique=True, validate_constraints=True
    ):
        """Default the origin before validating (batch allocates at save)."""
        if not self.origin:
            self.origin = Origin.MANUAL
        super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )

    @property
    def total_price(self):
        """Raw line total (original quantity × unit price, before adjustments)."""
        return self.quantity * self.unit_price

    # ------------------------------------------------------------------
    # Adjustment-aware properties
    # ------------------------------------------------------------------

    @property
    def has_addition_rows(self) -> bool:
        """Whether this item was created by an ``ADDED`` item adjustment."""
        from apps.app_adjustment.models import InvoiceItemAdjustmentKind

        return self.item_adjustments.filter(
            kind=InvoiceItemAdjustmentKind.ADDED
        ).exists()

    @property
    def is_void_added_item(self) -> bool:
        """True when an added item's addition was reversed and nothing is active."""
        if not self.has_addition_rows:
            return False
        return not self.item_adjustments.filter(
            reversed_by__isnull=True,
            reversal_of__isnull=True,
        ).exists()

    def adjusted_quantity_as_of(self, as_of=None) -> Decimal:
        """Effective quantity as of *as_of* (None = all active rows).

        Uses the latest active, non-mirror row dated on/before *as_of*, else
        the base quantity (0 for items created via an ``ADDED`` row).
        """
        qs = self.item_adjustments.filter(
            reversed_by__isnull=True,
            reversal_of__isnull=True,
            new_quantity__isnull=False,
        )
        if as_of is not None:
            qs = qs.filter(date__lte=as_of)
        last_qty = qs.order_by("-pk").values_list("new_quantity", flat=True).first()
        if last_qty is not None:
            return last_qty
        if self.has_addition_rows:
            return Decimal("0")
        return self.quantity

    @property
    def adjusted_quantity(self) -> Decimal:
        """Effective quantity = most recent ``new_quantity`` from active
        (non-reversed, non-mirror) item adjustments, else the base quantity.
        An item created via an ADDED row has base 0 (so a reversed addition
        leaves effective quantity 0)."""
        return self.adjusted_quantity_as_of(None)

    def adjusted_unit_price_as_of(self, as_of=None) -> Decimal:
        """Effective unit price as of *as_of* (None = all active rows)."""
        qs = self.item_adjustments.filter(
            reversed_by__isnull=True,
            reversal_of__isnull=True,
            new_unit_price__isnull=False,
        )
        if as_of is not None:
            qs = qs.filter(date__lte=as_of)
        last_price = qs.order_by("-pk").values_list("new_unit_price", flat=True).first()
        if last_price is not None:
            return last_price
        if self.has_addition_rows:
            return Decimal("0")
        return self.unit_price

    @property
    def adjusted_unit_price(self) -> Decimal:
        """Effective unit price = most recent ``new_unit_price`` from active
        (non-reversed, non-mirror) item adjustments, else the base price.
        An item created via an ADDED row has base 0."""
        return self.adjusted_unit_price_as_of(None)

    @property
    def adjusted_total_price(self) -> Decimal:
        """Effective total after all adjustments = adjusted_qty * adjusted_price."""
        return self.adjusted_quantity * self.adjusted_unit_price

    @property
    def adjustment_quantity_delta(self) -> Decimal:
        """Net change from original quantity to effective adjusted quantity."""
        return self.adjusted_quantity - self.quantity

    @property
    def adjustment_value_delta(self) -> Decimal:
        """Net change from original total to effective adjusted total."""
        return self.adjusted_total_price - self.total_price

    @property
    def has_adjustments(self) -> bool:
        """Whether any active (non-reversed, non-mirror) item adjustments exist."""
        return self.item_adjustments.filter(
            reversed_by__isnull=True, reversal_of__isnull=True
        ).exists()

    def clean_unit_price(self):
        """Reject negative unit prices."""
        if self.unit_price < 0:
            raise ValidationError(_("Unit price cannot be negative"))

    def clean(self) -> None:
        """Reject products whose template is incompatible with the operation."""
        # TODO: not well implemented,
        # The operation_type is empty
        try:
            op_type = self.operation.operation_type
            if not op_type:
                return super().clean()

        except Exception as e:
            return super().clean()
        # A row with no product selected (e.g. a birth form whose newborn
        # template is missing) must surface the friendly form-level error
        # instead of crashing on the unset FK (op_17_birth.md VC12).
        if self.product_template_id is None:
            return super().clean()
        if not self.product_template.accepts_operation(op_type):
            raise ValidationError(
                _(
                    "'%(product)s' (%(nature)s) cannot be used in a %(op_type)s operation."
                )
                % {
                    "product": self.product_template.name,
                    "nature": self.product_template.get_nature_display(),
                    "op_type": op_type,
                }
            )
        if (
            op_type == OperationType.SALE
            and self.product_template.tracking_mode
            == ProductTemplate.TrackingMode.INDIVIDUAL
            and self.quantity != Decimal("1")
        ):
            raise ValidationError(
                _("Each animal must be sold on its own line with quantity 1.")
            )
        # Unit consistency: quantity must be a positive multiple of the
        # template's minimum quantity increment (e.g. 1 for Head, 0.01 for Kg)
        # to prevent kg/head mistakes at contract (invoice) level.
        min_qty = self.product_template.minimum_quantity
        if min_qty and min_qty > 0 and (self.quantity % min_qty) != 0:
            raise ValidationError(
                _(
                    "Quantity %(qty)s must be a multiple of the minimum "
                    "increment %(min)s for '%(p)s'."
                )
                % {
                    "qty": self.quantity,
                    "min": min_qty,
                    "p": self.product_template,
                }
            )
        return super().clean()

    # ------------------------------------------------------------------
    # Pending-items lookup  (use stock.pending_items() instead)
    #
    # Previously had unreceived_purchases() and undelivered_sales() here,
    # but those used .exclude() on movement lines — broken for partial
    # deliveries.  Replaced by apps.app_inventory.stock.pending_items().
    # ------------------------------------------------------------------

    @classmethod
    def create_products_for_item(
        cls,
        invoice_item,
        entity,
        quantity,
        unit_price,
        unique_id=None,
        gender=None,
        birth_date=None,
        mother=None,
        reserved_unique_ids=None,
    ):
        """
        Create Product record(s) for *invoice_item* based on the template's
        tracking mode, owned by *entity*.

        **INDIVIDUAL** → one ``Product`` per head (qty=1 each), each with its
        own unique tag.  A provided ``unique_id`` is used for the first head;
        any remaining heads get an auto-generated tag via
        ``template.next_tag(entity)`` so every animal is uniquely identified.

        *reserved_unique_ids* is an optional set of tags that other lines of the
        same operation/entity will use (their explicit tags).  Auto-generated
        heads skip them so a bulk line never steals a tag reserved for a sibling
        line — the ``(entity, unique_id)`` UniqueConstraint is the hard backstop
        but must not be tripped during creation.

        **COMMODITY** → a single ``Product`` with the full quantity (bulk).

        Animal attributes:
        - ``gender`` (optional): MALE/FEMALE; when omitted, defaults to the
          template's gender when it is MALE/FEMALE, otherwise UNKNOWN.
        - ``birth_date`` (optional): set on the created animal (e.g. from a
          birth operation).
        - ``mother`` (optional): the Product that gave birth to this animal.

        Returns the list of created ``Product`` instances.
        """
        from apps.app_inventory.models import Product

        template = invoice_item.product_template
        qty = int(quantity)  # Product.quantity is PositiveIntegerField
        products = []

        if gender in (Product.Gender.MALE, Product.Gender.FEMALE):
            resolved_gender = gender
        elif template.gender in (Product.Gender.MALE, Product.Gender.FEMALE):
            resolved_gender = template.gender
        else:
            resolved_gender = Product.Gender.UNKNOWN

        animal_kwargs = {
            "gender": resolved_gender,
            "birth_date": birth_date,
            "mother": mother,
        }

        if template.tracking_mode == ProductTemplate.TrackingMode.INDIVIDUAL:
            # One Product per head — each gets its own unique tag.
            for i in range(max(qty, 1)):
                uid = unique_id if i == 0 else None
                if not uid:
                    uid = template.next_tag(
                        entity, reserved=reserved_unique_ids
                    )
                product = Product.objects.create(
                    entity=entity,
                    product_template=template,
                    quantity=1,
                    unit_price=unit_price,
                    unique_id=uid,
                    origin_operation=invoice_item.operation,
                    **animal_kwargs,
                )
                product.invoice_items.add(invoice_item)
                products.append(product)
        else:
            # COMMODITY — single Product with full quantity
            product = Product.objects.create(
                entity=entity,
                product_template=template,
                quantity=qty,
                unit_price=unit_price,
                unique_id=unique_id,
                origin_operation=invoice_item.operation,
                **animal_kwargs,
            )
            product.invoice_items.add(invoice_item)
            products.append(product)

        return products

    @classmethod
    def build_movement_json(cls, operation, as_of=None):
        """
        Build a JSON-serialisable dict of invoice-item data for the
        inventory-movement form.  Each key is the invoice-item PK; each
        value contains ``quantity``, ``already_moved`` and ``max_allowed``.

        ``quantity``/``max_allowed`` use the effective quantity as of *as_of*
        (the movement date when known; defaults to all active adjustments).
        """
        import json

        from django.db.models import Q, Sum

        # Direction-aware: for an outbound op (SALE) only the movements of the
        # dispatching entity count as "already moved" — an internal-client
        # sale also carries the buyer's receipt on the same invoice item.
        # Active movement lines only: originals that have since been reversed
        # no longer count as moved (nor do the reversal lines themselves).
        owner = operation.inventory_owner_entity
        already_filter = active_records_q(prefix="movement_lines__")
        if owner is not None:
            already_filter &= Q(movement_lines__product__entity=owner)

        items = cls.objects.filter(operation=operation).annotate(
            already_moved=Sum(
                "movement_lines__quantity",
                filter=already_filter,
            )
        )
        data = {}
        for item in items:
            already_moved = item.already_moved or Decimal("0.00")
            effective_qty = item.adjusted_quantity_as_of(as_of)
            data[item.pk] = {
                "quantity": float(effective_qty),
                "already_moved": float(already_moved),
                "max_allowed": float(max(effective_qty - already_moved, Decimal("0"))),
            }
        return json.dumps(data)

    def create_movements(
        self, operation, qty_to_move, date, officer, notes="", group_key=None,
        origin=None, product=None,
    ):
        """
        Create ``InventoryMovementLine`` records for this invoice item.

        Branches on the template's tracking mode:

        - **INDIVIDUAL** → one qty-1 line per head. For a PURCHASE receipt,
          obligated-only products (linked but never moved) are reused first;
          any remaining heads get a line with ``product=None`` so each line
          lazy-creates its own new tagged ``Product``. Existing already-moved
          products are never reused for a new inbound receipt. Other
          operations move the existing linked products.
        - **COMMODITY** → a single line with the full quantity (bulk).

        All created lines share *group_key* so the UI can group them. Assumes
        the caller holds the product locks (``Product.lock_ids``) and runs
        inside an atomic block. Returns the number of lines created.
        """
        from decimal import Decimal

        from apps.app_inventory.models import InventoryMovementLine, ProductTemplate

        template = self.product_template
        group_key = group_key or InventoryMovementLine.next_batch_number(operation)
        products = list(self.products.all())
        created_count = 0

        if operation.operation_type == OperationType.SALE and product is not None:
            qty = (
                Decimal("1.00")
                if template.tracking_mode
                == ProductTemplate.TrackingMode.INDIVIDUAL
                else qty_to_move
            )
            return InventoryMovementLine.create_sale_movement_lines(
                operation=operation,
                invoice_item=self,
                product=product,
                quantity=qty,
                date=date,
                officer=officer,
                notes=notes,
                group_key=group_key,
                origin=origin,
            )

        if template.tracking_mode == ProductTemplate.TrackingMode.INDIVIDUAL:
            heads_to_move = max(int(qty_to_move), 1)
            if operation.operation_type == OperationType.PURCHASE:
                # Inbound receipt: reuse products that have never been moved
                # (obligated-only), then materialise a new Product per extra
                # head. Never attach another inbound line to an already-moved
                # animal (e.g. after a quantity-increase item adjustment).
                reusable = [
                    product for product in products if product.is_obligated_only
                ][:heads_to_move]
                for product in reusable:
                    InventoryMovementLine.objects.create(
                        operation=operation,
                        invoice_item=self,
                        product=product,
                        quantity=Decimal("1.00"),
                        date=date,
                        officer=officer,
                        notes=notes,
                        group_key=group_key,
                        origin=origin,
                    )
                    created_count += 1
                for _head_idx in range(max(heads_to_move - created_count, 0)):
                    line = InventoryMovementLine(
                        operation=operation,
                        invoice_item=self,
                        product=None,  # lazy-created by save()
                        quantity=Decimal("1.00"),
                        date=date,
                        officer=officer,
                        notes=notes,
                        group_key=group_key,
                        origin=origin,
                    )
                    line.save()
                    created_count += 1
            elif products:
                # Outbound/other operations move the existing linked products.
                for product in products:
                    if created_count >= heads_to_move:
                        break
                    InventoryMovementLine.objects.create(
                        operation=operation,
                        invoice_item=self,
                        product=product,
                        quantity=Decimal("1.00"),
                        date=date,
                        officer=officer,
                        notes=notes,
                        group_key=group_key,
                        origin=origin,
                    )
                    created_count += 1
            elif operation.operation_type == OperationType.SALE:
                raise ValidationError(
                    _("Select a stock product for invoice item %(pk)s.")
                    % {"pk": self.pk}
                )
            else:
                # No products materialised yet — create one line per head; each
                # line lazy-creates its own tagged Product (INDIVIDUAL).
                for _head_idx in range(max(heads_to_move, 1)):
                    line = InventoryMovementLine(
                        operation=operation,
                        invoice_item=self,
                        product=None,  # lazy-created by save()
                        quantity=Decimal("1.00"),
                        date=date,
                        officer=officer,
                        notes=notes,
                        group_key=group_key,
                        origin=origin,
                    )
                    line.save()
                    created_count += 1
        else:
            # COMMODITY: single line with full qty.
            # If no product exists yet, product=None is fine —
            # InventoryMovementLine.save() will lazy-create one for PURCHASE.
            product = products[0] if products else None
            InventoryMovementLine.objects.create(
                operation=operation,
                invoice_item=self,
                product=product,
                quantity=qty_to_move,
                date=date,
                officer=officer,
                notes=notes,
                group_key=group_key,
                origin=origin,
            )
            created_count = 1

        return created_count

    def __str__(self):
        return f"{self.product_template.name} ({self.quantity})"

    class Meta:
        verbose_name = _("invoice item")
        verbose_name_plural = _("invoice items")


class Product(AmountCleanMixin, BaseModel):
    """A stock unit owned by an entity.

    An individual animal (tagged with a ``unique_id``) or a commodity quantity
    whose lifecycle is derived from its invoice items and inventory movement
    lines, determining its current status (active / sold / dead / consumed /
    removed).
    """

    _amount_name = "unit_price"

    class Status(models.TextChoices):
        """Lifecycle state of a product, derived from its movements."""

        ACTIVE = "ACTIVE", _("Active")
        SOLD = "SOLD", _("Sold")
        DEAD = "DEAD", _("Dead")
        CONSUMED = "CONSUMED", _("Consumed")
        REMOVED = "REMOVED", _("Removed")
        TRANSFERRED = "TRANSFERRED", _("Transferred")

    entity = models.ForeignKey(
        "app_entity.Entity",
        on_delete=models.PROTECT,
        related_name="products",
        verbose_name=_("entity"),
        null=True,
        blank=True,
    )
    product_template = models.ForeignKey(
        ProductTemplate, on_delete=models.PROTECT, verbose_name=_("product template")
    )
    invoice_items = models.ManyToManyField(
        InvoiceItem, related_name="products", verbose_name=_("invoice items")
    )
    # The operation whose receipt created this product (set by
    # ``create_products_for_item``). ``PROTECT``: grace hard-delete collects
    # origin products before the operation, so it never blocks a legitimate
    # Undo. ``NULL`` = origin unknown (direct creation) -> never collected.
    origin_operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="origin_products",
        verbose_name=_("origin operation"),
        null=True,
        blank=True,
    )
    unique_id = models.CharField(
        _("unique id"), max_length=50, db_index=True, null=True, blank=True
    )
    quantity = models.PositiveIntegerField(_("quantity"), default=1)
    unit_price = models.DecimalField(
        _("unit price"), max_digits=17, decimal_places=MONEY_PLACES
    )
    notes = models.TextField(_("notes"), blank=True)

    # --- Per-animal attributes (only meaningful for ANIMAL templates) ---
    class Gender(models.TextChoices):
        """Sex of an individual animal product."""

        MALE = "MALE", _("Male")
        FEMALE = "FEMALE", _("Female")
        UNKNOWN = "UNKNOWN", _("Unknown")

    gender = models.CharField(
        _("gender"),
        choices=Gender.choices,
        max_length=10,
        default=Gender.UNKNOWN,
        help_text=_("Individual animal sex; defaults from the template when born."),
    )
    birth_date = models.DateField(_("birth date"), null=True, blank=True)
    mother = models.ForeignKey(
        "self",
        related_name="offspring",
        # PROTECT, not SET_NULL: delete() never hard-deletes or nulls, so a
        # mother with offspring is a protected dependency.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("mother"),
        help_text=_("Mother animal that gave birth to this animal."),
    )

    @property
    def has_movement_lines(self) -> bool:
        """True when any movement line exists for this product (active or not).

        Distinguishes "never moved" (obligated only) from "moved and later
        fully reversed": both have no *active* movement lines, but only the
        former has no movement lines at all. ``physical_quantity`` /
        ``current_value`` branch on this so a fully-reversed product keeps
        the movement-based (zero) math instead of the nominal fallback.
        """
        return self.movement_lines.exists()

    @property
    def is_physically_moved(self) -> bool:
        """
        True if this product still has at least one active (non-reversed,
        non-reversal) InventoryMovementLine — i.e. its movements have not
        been fully undone.
        """
        return self.movement_lines.filter(active_records_q()).exists()

    @property
    def is_obligated_only(self) -> bool:
        """
        True if this product is registered (linked to an InvoiceItem) but has
        NOT yet been physically moved (no InventoryMovementLine records).
        Such products are "obligated" — committed on paper but not yet present.
        """
        return not self.has_movement_lines

    @property
    def movement_state_label(self) -> str:
        """Human-readable label for the movement state."""
        if self.is_physically_moved:
            return _("Physically Moved")
        if self.has_movement_lines:
            # Moved at some point, but every line is reversed — nothing is
            # physically present, yet the product is not merely "obligated".
            return _("No Active Stock")
        return _("Obligated Only")

    @property
    def status(self) -> str:
        """
        Physical status derived from the product's own movement lines (the
        physical truth) rather than from linked operations.

        - net presence > 0  → ACTIVE
        - net presence ≤ 0 with a terminal outbound movement
          (SALE/DEATH/CONSUMPTION/STOCK_TRANSFER) → SOLD / DEAD / CONSUMED /
          TRANSFERRED
        - no active movements → falls back to the linked-operation status
          (historical), so registered-but-unmoved products and restored
          (reversed) disposals keep prior semantics.
        """
        from apps.app_operation.models.operation_type import OperationType

        # Movements still active: not a reversal line, and not the original of a
        # reversal line (i.e. not reversed) — the same predicate as
        # ``is_physically_moved``, resolved through the shared stock helper.
        from apps.app_inventory.stock import active_lines_queryset

        active = list(active_lines_queryset(product=self).order_by("date", "created_at"))

        if active:
            net = Decimal("0.00")
            last_terminal_type = None
            for ml in active:
                op_type = ml.operation.operation_type
                if op_type in (OperationType.PURCHASE, OperationType.BIRTH):
                    net += ml.quantity
                elif op_type in (OperationType.DEATH, OperationType.CONSUMPTION):
                    net -= ml.quantity
                    last_terminal_type = op_type
                elif op_type == OperationType.SALE:
                    if self.entity_id == ml.operation.source_id:
                        net += ml.quantity  # buyer receipt (internal transfer)
                    else:
                        net -= ml.quantity  # seller dispatch
                        last_terminal_type = op_type
                elif op_type == OperationType.STOCK_TRANSFER:
                    if self.entity_id == ml.operation.destination_id:
                        net += ml.quantity  # receiving project
                    else:
                        net -= ml.quantity  # giving project
                        last_terminal_type = op_type
            if net > Decimal("0.00"):
                return self.Status.ACTIVE
            if last_terminal_type is not None:
                return TERMINAL_STATUS_BY_OP[last_terminal_type]
            return self.Status.ACTIVE

        return self._status_from_linked_operations()

    def _status_from_linked_operations(self) -> str:
        """
        Historical status derived from the linked operations — used when a
        product has no active movements (registered-but-unmoved items, or a
        reversal that restored stock). Direction-aware: receiver side → ACTIVE,
        disposer side → terminal.
        """
        from apps.app_operation.models.operation_type import OperationType

        STATUS_CHANGING_TYPES = {
            OperationType.PURCHASE,
            OperationType.BIRTH,
            OperationType.DEATH,
            OperationType.SALE,
            OperationType.CONSUMPTION,
            OperationType.STOCK_TRANSFER,
        }
        RECEIVER_SIDE = {
            OperationType.PURCHASE: "source",     # the buying project receives
            OperationType.BIRTH: "destination",   # the project receives
            OperationType.SALE: "source",         # the internal client receives
            OperationType.STOCK_TRANSFER: "destination",  # receiving project
        }
        DISPOSER_SIDE = {
            OperationType.SALE: "destination",    # the seller dispatches
            OperationType.DEATH: "source",        # the project writes off
            OperationType.CONSUMPTION: "source",  # the project consumes
            OperationType.STOCK_TRANSFER: "source",  # giving project
        }
        TYPE_TO_STATUS = {
            OperationType.PURCHASE: self.Status.ACTIVE,
            OperationType.BIRTH: self.Status.ACTIVE,
            OperationType.DEATH: self.Status.DEAD,
            OperationType.SALE: self.Status.SOLD,
            OperationType.CONSUMPTION: self.Status.CONSUMED,
            OperationType.STOCK_TRANSFER: self.Status.TRANSFERRED,
        }

        last_item = (
            self.invoice_items.filter(
                operation__operation_type__in=STATUS_CHANGING_TYPES,
            )
            .filter(active_records_q(prefix="operation__"))
            .select_related("operation", "operation__source", "operation__destination")
            .order_by("-operation__date", "-operation__created_at")
            .first()
        )

        if last_item is None:
            # A product whose only entry into stock was a reversed BIRTH no
            # longer belongs in stock → REMOVED.
            if self.invoice_items.filter(
                operation__operation_type=OperationType.BIRTH,
                operation__reversed_by__isnull=False,
            ).exists():
                return self.Status.REMOVED
            # A destination copy whose transfer receipt was reversed never
            # really belonged in the destination → REMOVED.
            if self.invoice_items.filter(
                operation__operation_type=OperationType.STOCK_TRANSFER,
                operation__reversed_by__isnull=False,
                operation__destination=self.entity,
            ).exists():
                return self.Status.REMOVED
            return self.Status.ACTIVE

        op = last_item.operation
        op_type = op.operation_type

        receiver_side = RECEIVER_SIDE.get(op_type)
        if receiver_side is not None:
            receiver = getattr(op, receiver_side)
            if receiver is not None and self.entity_id == receiver.id:
                return self.Status.ACTIVE

        disposer_side = DISPOSER_SIDE.get(op_type)
        if disposer_side is not None:
            disposer = getattr(op, disposer_side)
            if disposer is not None and self.entity_id == disposer.id:
                return TERMINAL_STATUS_BY_OP[op_type]

        return TYPE_TO_STATUS[op_type]

    @property
    def physical_quantity(self) -> Decimal:
        """Quantity physically on hand right now.

        Movement-based, so a partially sold commodity batch reports its
        remaining quantity. A product with no movements yet (obligated only)
        falls back to the nominal registered ``quantity``.
        """
        from apps.app_inventory.stock import movement_quantity

        if self.has_movement_lines:
            return movement_quantity(self)
        return Decimal(self.quantity)

    @property
    def current_value(self) -> Decimal:
        """
        Current book value — the movement-based valuation (the same basis
        financial-period inventory uses). For a product with no movements yet it
        is the nominal carried value (unit_price × quantity).
        """
        from apps.app_inventory.stock import movement_state

        if self.has_movement_lines:
            return movement_state(self, as_of=today_date.today())["value"]
        return self.unit_price * self.quantity

    def validate_active(
        self,
        allow_reversal: bool = False,
        allow_adjustment: bool = False,
        allow_obligated: bool = False,
    ) -> None:
        """
        Raise ValidationError if product can't participate in operations.

        SOLD/DEAD/CONSUMED/REMOVED/TRANSFERRED products are forbidden in normal
        operations, but allowed in:
        - Reversals (allow_reversal=True): undoing a sale, death or consumption
        - Adjustments (allow_adjustment=True): correcting records

        Obligated-only products (registered but not physically moved) are
        forbidden in downstream operations (SALE, DEATH, CONSUMPTION, etc.),
        but allowed in:
        - Movement lines (allow_obligated=True): this IS the physical move
        - Reversals (allow_reversal=True)
        """
        status = self.status
        if status in (
            self.Status.SOLD,
            self.Status.DEAD,
            self.Status.CONSUMED,
            self.Status.REMOVED,
            self.Status.TRANSFERRED,
        ):
            if allow_reversal or allow_adjustment:
                return
            raise ValidationError(
                _(
                    "Product '%(id)s' has status %(status)s and cannot be used in new operations."
                )
                % {"id": self.unique_id or self.pk, "status": status}
            )

        # Block obligated-only products from downstream operations
        # (they are registered on an invoice item but haven't physically moved yet).
        if self.is_obligated_only and not allow_obligated and not allow_reversal:
            raise ValidationError(
                _(
                    "Product '%(id)s' is obligated only (registered but not "
                    "yet physically moved). It cannot be used in operations "
                    "until it has been moved into stock."
                )
                % {"id": self.unique_id or self.pk}
            )

    def clean(self) -> None:
        """Validate the product against its linked invoice items' operations."""
        logger.debug(
            f"Product.clean() | pk={self.pk} | "
            f"product={self.product_template.name if self.product_template else ''} | "
            f"quantity={self.quantity} | status={self.status if self.pk else 'new'}"
        )
        super().clean()  # AmountCleanMixin: unit_price > 0
        # M2M is unavailable until the object has been persisted.
        if self.pk is None:
            logger.debug("Product validation passed (not yet persisted)")
            return
        for item in self.invoice_items.select_related("operation").all():
            op_type = item.operation.operation_type
            if not self.product_template.accepts_operation(op_type):
                logger.error(
                    f"Product incompatible with operation | "
                    f"product={self.product_template.name} | operation_type={op_type}"
                )
                raise ValidationError(
                    _("Product '%(p)s' is not compatible with operation type %(op)s.")
                    % {"p": self.product_template.name, "op": op_type}
                )
        logger.debug("Product validation passed")

    def _prepare_batch_number(self) -> None:
        """Sync the persistent product-tag counter from this row's tag.

        Runs at save time (inside ``BaseModel.save()``'s atomic block): an
        explicit tag ``AN99`` advances the ``(entity, template)`` counter to
        at least 100, so a later hard-deleted product's number is never
        reused. Tags without trailing digits sync nothing.
        """
        if not (self.entity_id and self.product_template_id and self.unique_id):
            return
        # Only tags in the template's own prefix space advance its counter;
        # foreign-prefixed tags (e.g. "OTHER5") are ignored.
        prefix = self.product_template.effective_tag_prefix
        suffix = str(self.unique_id)[len(prefix):]
        if not str(self.unique_id).startswith(prefix) or not suffix.isdigit():
            return
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        counters.sync_number(
            counters.entity_scope_ct(),
            self.entity_id,
            self.product_template_id,
            NumberCounter.Kind.PRODUCT_TAG,
            int(suffix),
        )

    def save(self, *args, **kwargs):
        """Save product with audit logging."""
        is_new = self.pk is None
        action = "created" if is_new else "updated"
        result = super().save(*args, **kwargs)
        logger.debug(f"Product {action} | pk={self.pk}")

        audit_logger.info(
            f"product_{action} | Product:{self.pk} | user=system | "
            f"product_template={self.product_template.name if self.product_template else ''} | "
            f"quantity={self.quantity} | unit_price={float(self.unit_price)} | "
            f"status={self.status}"
        )
        return result

    # ------------------------------------------------------------------
    # Concurrency helpers
    # ------------------------------------------------------------------

    @classmethod
    def lock_ids(cls, product_ids):
        """
        Acquire row locks (``SELECT ... FOR UPDATE``) on the given products for
        the duration of the current transaction.

        Must be called inside an active ``atomic()`` block so the locks are held
        until commit — this serializes concurrent movements/checks on the same
        stock. On backends without row locking (e.g. SQLite) it is a no-op.

        Returns the locked ``Product`` instances as a list.
        """
        if not product_ids:
            return []
        return list(cls.objects.select_for_update().filter(id__in=product_ids))

    # ------------------------------------------------------------------
    # Valuation helpers
    # ------------------------------------------------------------------

    def compute_valuation_delta(self, new_unit_price: Decimal) -> dict:
        """
        Calculate the valuation delta when re-evaluating this product.

        Returns a dict with:
        - ``quantity`` — the physical quantity the delta is computed on
          (movement-based, so a partially sold batch revalues only what is
          still on hand)
        - ``current_unit_price`` — the current per-unit value
        - ``delta`` — the total value change (new - current) * quantity
        """
        quantity = self.physical_quantity
        current_value = self.current_value
        current_unit_price = (current_value / quantity) if quantity else Decimal("0.00")
        delta = (new_unit_price - current_unit_price) * (quantity or 1)
        return {
            "current_unit_price": current_unit_price,
            "delta": delta,
        }

    class Meta:
        verbose_name = _("product")
        verbose_name_plural = _("products")
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "unique_id"],
                condition=Q(unique_id__isnull=False),
                name="unique_product_tag_per_entity",
            )
        ]


# Terminal product status per terminal outbound operation type (single source
# of truth — shared by Product.status, _status_from_linked_operations and
# InventoryMovementLine._validate_status_allowance).
TERMINAL_STATUS_BY_OP = {
    OperationType.DEATH: Product.Status.DEAD,
    OperationType.SALE: Product.Status.SOLD,
    OperationType.CONSUMPTION: Product.Status.CONSUMED,
    OperationType.STOCK_TRANSFER: Product.Status.TRANSFERRED,
}


class InventoryMovementLine(ImmutableMixin, BaseModel):
    """
    A flat record of a physical inventory movement (receipt or dispatch).

    Direction is implicit from the parent operation type (PURCHASE=inbound,
    SALE=outbound).  Reversal lines are linked via ``reversal_of`` and are
    excluded (together with their reversed originals) from the stock queries.

    Every line carries its own ``operation``, ``date``, ``officer`` and
    ``group_key`` directly — there is no separate ledger table anymore.
    """

    _immutable_fields = {
        "operation": {},
        "invoice_item": {},
        "quantity": {},
        "product": {},
    }

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="movement_lines",
        verbose_name=_("operation"),
    )
    invoice_item = models.ForeignKey(
        InvoiceItem,
        on_delete=models.PROTECT,
        related_name="movement_lines",
        verbose_name=_("invoice item"),
    )
    product = models.ForeignKey(
        "Product",
        on_delete=models.PROTECT,
        related_name="movement_lines",
        verbose_name=_("product"),
        null=True,
        blank=True,
    )
    quantity = models.DecimalField(
        _("quantity"),
        max_digits=12,
        decimal_places=QUANTITY_PLACES,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    date = models.DateField(_("date"), default=today_date.today)
    notes = models.TextField(_("notes"), blank=True)
    reversal_of = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversed_by",
        verbose_name=_("reversal of"),
    )
    group_key = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        help_text=_(
            "Sequential batch number within the operation (1, 2, 3, ...). "
            "Lines created together in one submission share the number; a "
            "line created on its own is a batch of one."
        ),
    )
    #: AUTO = written with the operation, MANUAL = a later action (deferred
    #: receipt, reversal, ...).
    origin = models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
        help_text=_("AUTO when written with the operation, MANUAL for later actions."),
    )
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="movement_lines_supervised",
        verbose_name=_("officer"),
        null=True,
        blank=True,
    )

    def _outbound_owner_entity(self):
        """
        The entity whose physical inventory this movement line reduces.

        Delegates to the operation's canonical ``inventory_owner_entity`` so the
        ownership mapping lives in one place. Returns None for inbound
        (PURCHASE/BIRTH) and non-inventory operations.

        Direction-aware: on a SALE, a movement line whose product is owned by the
        SALE **source** (an internal-client buyer receipt) is inbound — it has no
        outbound owner. On a STOCK_TRANSFER, a line whose product is owned by the
        **destination** is the inbound receipt — likewise no outbound owner, so
        the ownership/availability guards do not apply.
        """
        from apps.app_operation.models.operation_type import OperationType

        if self.operation_id is not None and self.product_id is not None:
            op_type = self.operation.operation_type
            if (
                op_type == OperationType.SALE
                and self.product.entity_id == self.operation.source_id
            ):
                return None
            if (
                op_type == OperationType.STOCK_TRANSFER
                and self.product.entity_id == self.operation.destination_id
            ):
                return None
        return self.operation.inventory_owner_entity

    def _validate_availability(self):
        """
        Raise ValidationError if this outbound (non-reversal) movement would
        move more than the product physically holds (computed from the active
        movement lines via ``stock.movement_state``).

        SALE products that are created at sale time (never received into
        stock) are exempt — the sale itself is what records them.  DEATH and
        CONSUMPTION always enforce availability: you cannot write off more
        than the project actually holds.
        """
        if self.reversal_of_id is not None or self.product_id is None:
            return
        from apps.app_operation.models.operation_type import OperationType

        if self._outbound_owner_entity() is None:
            return
        if (
            self.operation.operation_type == OperationType.SALE
            and not self.product.is_physically_moved
        ):
            return
        from apps.app_inventory.stock import movement_state

        available = movement_state(self.product, as_of=self.date)["quantity"]
        if self.quantity > available:
            raise ValidationError(
                _(
                    "Insufficient stock: %(qty)s requested but only %(avail)s "
                    "available for '%(p)s'."
                )
                % {"qty": self.quantity, "avail": available, "p": self.product}
            )

    def clean(self):
        """Validate cross-field integrity."""
        # Entry-date floor/lock for both operation parties (creation / date
        # change; skipped while the operation is not yet assigned).
        if self.operation_id:
            from apps.app_entity.models import validate_entry_dates

            _op = self.operation
            _parties = (getattr(_op, "source", None), getattr(_op, "destination", None))
            if self._state.adding:
                validate_entry_dates(_parties, self.date)
            elif self.pk and self.date is not None:
                _original_date = (
                    type(self).objects.only("date").get(pk=self.pk).date
                )
                if _original_date != self.date:
                    validate_entry_dates(
                        _parties, self.date, old_value=_original_date
                    )
        # Ensure the invoice item belongs to the same operation (skip check when
        # operation is not yet assigned, e.g. during form validation before the
        # view sets line.operation).
        self._validate_operation_match()

        # Prevent over-delivery (skip for reversal lines). Direction-aware: only
        # movements of the same owner count, so an internal-client sale's buyer
        # receipt does not consume the seller's invoice-item budget.
        self._validate_over_delivery()

        # Validate the product can be moved (SOLD/DEAD allowed for reversals)
        # (skip when product is not yet assigned, e.g. during form validation).
        if self.product_id is not None:
            if self.reversal_of_id is None:
                # Ownership: the moved product must belong to the entity whose
                # inventory it leaves (reversal lines are exempt — they restore
                # stock to its original location).
                self._validate_ownership()
                # Availability: never move more than the product physically holds.
                self._validate_availability()
                # Unit consistency: quantity must be a positive multiple of the
                # template's minimum increment (e.g. 1 for Head, 0.01 for Kg).
                self._validate_unit_multiple()
                self._validate_individual_quantity()
            # Movement lines ARE the physical move, so obligated-only products are
            # allowed here; terminal operations carry the matching terminal status.
            self._validate_status_allowance()

        super().clean()

    def _validate_operation_match(self):
        """Ensure the invoice item belongs to the same operation (skipped when
        operation is not yet assigned, e.g. during form validation before the
        view sets line.operation)."""
        if (
            self.operation_id is not None
            and self.invoice_item.operation_id != self.operation_id
        ):
            raise ValidationError(_("Invoice item does not belong to this operation."))

    def _validate_over_delivery(self):
        """Prevent over-delivery (skip for reversal lines).

        Direction-aware: only movements of the same owner count, so an
        internal-client sale's buyer receipt does not consume the seller's
        invoice-item budget. Originals that have since been reversed no longer
        count as moved.
        """
        if self.reversal_of_id is None:
            from apps.app_inventory.stock import active_lines_queryset

            already_moved_qs = active_lines_queryset(invoice_item=self.invoice_item)
            if self.product_id is not None:
                already_moved_qs = already_moved_qs.filter(
                    product__entity=self.product.entity
                )
            already_moved = quantize_quantity(
                already_moved_qs.exclude(pk=self.pk).aggregate(total=Sum("quantity"))[
                    "total"
                ]
            ) or Decimal("0")
            effective_qty = self.invoice_item.adjusted_quantity_as_of(self.date)
            if already_moved + self.quantity > effective_qty:
                raise ValidationError(
                    _(
                        "Total moved quantity (%(moved)s) would exceed the invoice "
                        "item quantity (%(max)s)."
                    )
                    % {
                        "moved": already_moved + self.quantity,
                        "max": effective_qty,
                    }
                )

    def _validate_ownership(self):
        """Ownership: for outbound operations the moved product must belong to
        the entity whose inventory it leaves. Prevents moving another project's
        stock out of this project. Reversal lines are exempt (they restore stock
        to its original location)."""
        owner = self._outbound_owner_entity()
        if owner is not None and self.product.entity_id != owner.id:
            raise ValidationError(
                _(
                    "Product '%(p)s' does not belong to '%(entity)s' and "
                    "cannot be moved out of it."
                )
                % {"p": self.product, "entity": owner}
            )

    def _validate_unit_multiple(self):
        """Unit consistency: quantity must be a positive multiple of the
        template's minimum increment (e.g. 1 for Head, 0.01 for Kg)."""
        min_qty = self.product.product_template.minimum_quantity
        if min_qty and min_qty > 0 and (self.quantity % min_qty) != 0:
            raise ValidationError(
                _(
                    "Quantity %(qty)s must be a multiple of the minimum "
                    "increment %(min)s for '%(p)s'."
                )
                % {"qty": self.quantity, "min": min_qty, "p": self.product}
            )

    def _validate_individual_quantity(self):
        """On a SALE, an INDIVIDUAL product moves one head per line (qty 1)."""
        if (
            self.operation_id is not None
            and self.operation.operation_type == OperationType.SALE
            and self.product.product_template.tracking_mode
            == ProductTemplate.TrackingMode.INDIVIDUAL
            and self.quantity != Decimal("1")
        ):
            raise ValidationError(
                _("Each animal must be moved on its own line with quantity 1.")
            )

    def _validate_status_allowance(self):
        """Movement lines ARE the physical move, so obligated-only products
        (registered but not yet moved) are allowed here. For terminal operations
        (SALE/DEATH/CONSUMPTION) the moved product legitimately carries the
        matching terminal status (SOLD/DEAD/CONSUMED), so it must be allowed too.
        """
        op_type = self.operation.operation_type
        if op_type in (OperationType.PURCHASE, OperationType.BIRTH):
            # Inbound receipt (PURCHASE/BIRTH) brings the purchased/born lot INTO
            # stock, so the lot's own current status (e.g. SOLD after a partial
            # dispatch) must never block receiving the remaining quantity. The
            # purchase created the Product instance and the movement only
            # materialises it further — receiving the rest of a lot that was
            # partially sold re-activates it.
            allow_status = True
        else:
            allow_status = self.product.status == TERMINAL_STATUS_BY_OP.get(op_type)
        self.product.validate_active(
            allow_reversal=self.reversal_of_id is not None,
            allow_obligated=True,
            allow_adjustment=allow_status,
        )

    def save(self, *args, **kwargs):
        """Persist the movement line, lazily materialising its product if missing."""
        is_new = self.pk is None
        # Lazy-create Product if not provided (e.g. purchase flow where the
        # caller passes product=None expecting save() to materialise it from
        # the invoice_item's product_template).
        #
        # ``_lazy_unique_id`` (a transient, non-model attribute) lets the caller
        # forward the user-edited tag through to the created product; when
        # absent, create_products_for_item() auto-generates one for INDIVIDUAL
        # templates.  ``_lazy_reserved_tags`` carries the tags reserved by
        # sibling lines so auto-generated heads never collide with them.
        #
        # ``_lazy_gender`` / ``_lazy_birth_date`` / ``_lazy_mother`` are set by
        # the birth flow so a lazily-created newborn carries its sex, birth date
        # and mother link.
        if is_new and self.product_id is None and self.invoice_item_id is not None:
            # The owning entity is the project — for PURCHASE that is the source,
            # for BIRTH the destination (its source is the System entity).
            receiving_entity = self.operation.inventory_receiving_entity
            from apps.app_audit import context as provenance
            from apps.app_audit import reasons

            with provenance.derived(
                reasons.ROLE_PRODUCT, reasons.REASON_AUTO_PRODUCT
            ):
                products = InvoiceItem.create_products_for_item(
                    invoice_item=self.invoice_item,
                    entity=receiving_entity or self.operation.source,
                    quantity=self.quantity,
                    unit_price=self.invoice_item.adjusted_unit_price,
                    unique_id=getattr(self, "_lazy_unique_id", None) or None,
                    gender=getattr(self, "_lazy_gender", None),
                    birth_date=getattr(self, "_lazy_birth_date", None),
                    mother=getattr(self, "_lazy_mother", None),
                    reserved_unique_ids=getattr(
                        self, "_lazy_reserved_tags", None
                    ),
                )
            self.product = products[0]
        super().save(*args, **kwargs)

    @classmethod
    def _live_next_batch_number(cls, operation) -> int:
        from django.db.models import Max

        highest = cls.objects.filter(operation=operation).aggregate(
            value=Max("group_key")
        )["value"]
        return (highest or 0) + 1

    @classmethod
    def next_batch_number(cls, operation) -> int:
        """Peek the next free movement batch number for *operation*.

        Read-only: safe from GET/formset construction. The persistent counter
        advances only at save time (:meth:`_prepare_batch_number`), so a
        deleted line's batch number is never reused and concurrent batches
        cannot merge.
        """
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        return counters.peek_number(
            counters.operation_scope_ct(),
            operation.pk,
            0,
            NumberCounter.Kind.MOVEMENT_GROUP,
            live_next=cls._live_next_batch_number(operation),
        )

    def _prepare_batch_number(self) -> None:
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        if self.operation_id is None:
            return
        if self.group_key is None:
            if self._state.adding:
                self.group_key = counters.allocate_number(
                    counters.operation_scope_ct(),
                    self.operation_id,
                    0,
                    NumberCounter.Kind.MOVEMENT_GROUP,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                NumberCounter.Kind.MOVEMENT_GROUP,
                self.group_key,
            )

    def full_clean(self, exclude=None, validate_unique=True, validate_constraints=True):
        """Validate the line (batch allocates at save, never during validation)."""
        if not self.origin:
            self.origin = Origin.MANUAL
        super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )

    def reverse(self, officer, date=None, group_key=None):
        """
        Create a reversal line that negates this one.  Stock queries exclude
        reversal lines (and the originals they reverse).
        """
        if InventoryMovementLine.objects.filter(reversal_of=self).exists():
            raise ValidationError(
                _("Movement line %(pk)s has already been reversed.") % {"pk": self.pk}
            )
        return InventoryMovementLine.objects.create(
            operation=self.operation,
            invoice_item=self.invoice_item,
            product=self.product,
            quantity=self.quantity,
            date=date or today_date.today(),
            notes=_("Reversal of movement line %(pk)s") % {"pk": self.pk},
            reversal_of=self,
            group_key=group_key,
            officer=officer,
        )

    @classmethod
    def batch_reverse(cls, lines, officer, date=None):
        """
        Reverse every line in the *lines* queryset.

        All lines must belong to the same operation; the reversal lines form
        one new batch, numbered after the operation's existing batches.
        Returns the list of newly created reversal lines.
        """
        created = []
        if not lines:
            return created
        batch_number = cls.next_batch_number(lines[0].operation)
        for line in lines:
            if not cls.objects.filter(reversal_of=line).exists():
                created.append(
                    line.reverse(
                        officer=officer, date=date, group_key=batch_number
                    )
                )
        return created

    @classmethod
    def create_sale_movement_lines(
        cls,
        *,
        operation,
        invoice_item,
        product,
        quantity,
        date,
        officer,
        notes="",
        group_key=None,
        origin=None,
    ):
        """Record an outbound SALE movement against *product* and link it.

        Also mints + receives the buyer's copy for an internal client, matching
        ``SaleOperation._link_sold_product``. Returns the number of lines
        created (1 for an external sale; 2 for an internal-client INDIVIDUAL
        receipt, etc.).
        """
        product.invoice_items.add(invoice_item)
        group_key = group_key or cls.next_batch_number(operation)
        cls.objects.create(
            operation=operation,
            invoice_item=invoice_item,
            product=product,
            quantity=quantity,
            date=date,
            officer=officer,
            notes=notes,
            group_key=group_key,
            origin=origin,
        )
        created_count = 1
        client = operation.source
        if getattr(client, "is_internal", False):
            buyer_products = InvoiceItem.create_products_for_item(
                invoice_item=invoice_item,
                entity=client,
                quantity=quantity,
                unit_price=invoice_item.adjusted_unit_price,
            )
            per_product_qty = (
                Decimal("1") if len(buyer_products) > 1 else quantity
            )
            for buyer_product in buyer_products:
                cls.objects.create(
                    operation=operation,
                    invoice_item=invoice_item,
                    product=buyer_product,
                    quantity=per_product_qty,
                    date=date,
                    officer=officer,
                    notes=notes,
                    group_key=group_key,
                    origin=origin,
                )
                created_count += 1
        return created_count

    @classmethod
    def create_for_operation(cls, operation, formset, date, officer, notes=""):
        """
        Create ``InventoryMovementLine`` records from a validated movement formset.

        Encapsulates the movement-creation rules shared by the purchase/sale
        movement views:

        * PURCHASE + INDIVIDUAL templates → one qty-1 line per head with
          ``product=None`` so ``save()`` lazily creates a new tagged ``Product``
          per animal ("one line per purchased animal" — the same contract as
          ``create_from_session`` / ``register_deferred_movements``).
        * Otherwise → a single line; the product is derived from the invoice
          item's first linked ``Product`` (with an ownership guard) when not
          explicitly chosen.

        Assumes the caller holds the product locks (``Product.lock_ids``) and
        runs inside an atomic block. Returns the number of lines created.
        """
        from decimal import Decimal

        from django.utils.translation import gettext as _

        from apps.app_operation.models.operation_type import OperationType

        lines = formset.save(commit=False)
        created_count = 0
        for line in lines:
            line.operation = operation
            line.date = date
            line.officer = officer
            line.notes = notes

            template = line.invoice_item.product_template
            is_individual_purchase = (
                operation.operation_type == OperationType.PURCHASE
                and template.tracking_mode == ProductTemplate.TrackingMode.INDIVIDUAL
            )
            if is_individual_purchase:
                # One movement line per animal (qty=1 each). Leaving
                # product=None lets InventoryMovementLine.save() lazy-create a
                # new tagged Product per line. Reusing the item's first linked
                # product would keep writing every new line against the same
                # animal instead of materialising a new one.
                for head_idx in range(max(int(line.quantity), 1)):
                    sub = cls(
                        operation=operation,
                        invoice_item=line.invoice_item,
                        product=None,  # lazy-created by save()
                        quantity=Decimal("1.00"),
                        date=date,
                        officer=officer,
                        notes=notes,
                        group_key=line.group_key,
                    )
                    sub.full_clean()
                    sub.save()
                    created_count += 1
                continue

            if operation.operation_type == OperationType.SALE:
                product = line.product
                if product is None:
                    product = line.invoice_item.products.first()
                if product is None:
                    raise ValidationError(
                        _("Select a stock product for invoice item %(pk)s.")
                        % {"pk": line.invoice_item.pk}
                    )
                if line.group_key is None:
                    line.group_key = cls.next_batch_number(operation)
                created_count += cls.create_sale_movement_lines(
                    operation=operation,
                    invoice_item=line.invoice_item,
                    product=product,
                    quantity=line.quantity,
                    date=date,
                    officer=officer,
                    notes=notes,
                    group_key=line.group_key,
                )
                continue

            # Derive the product from the invoice_item's first linked Product
            if not line.product_id:
                first_product = line.invoice_item.products.first()
                if first_product is None:
                    raise ValidationError(
                        _("Invoice item %(pk)s has no linked product.")
                        % {"pk": line.invoice_item.pk}
                    )
                # Ownership guard (clearer message before model-level full_clean
                # catches the same case below).
                owner = operation.inventory_owner_entity
                if owner is not None and first_product.entity_id != owner.id:
                    raise ValidationError(
                        _(
                            "Product '%(p)s' does not belong to '%(entity)s' "
                            "and cannot be moved out of it."
                        )
                        % {"p": first_product, "entity": owner}
                    )
                line.product = first_product
            line.full_clean()
            line.save()
            created_count += 1
        return created_count

    @classmethod
    def create_received_movement_lines(
        cls,
        *,
        operation,
        invoice_item,
        quantity,
        date,
        officer,
        group_key,
        lazy_unique_id=None,
        reserved_unique_ids=None,
        origin=None,
    ):
        """
        Create inbound ``InventoryMovementLine``(s) for a received quantity.

        INDIVIDUAL templates → one qty-1 line per head, each lazy-creating its
        own tagged ``Product``; the first head takes *lazy_unique_id* (the
        user-typed tag), subsequent heads auto-generate from the template's
        tag prefix. COMMODITY → a single flat line with the full quantity.

        *reserved_unique_ids* is an optional set of tags that other lines of the
        same operation will use; auto-generated heads skip them so a bulk line
        never collides with a sibling line's explicit tag.

        Shared by the ``create_from_session`` factories (Purchase / Sale
        internal-client receipt) and mirrors the INDIVIDUAL-expansion contract
        of ``create_for_operation``. Returns the number of lines created.
        """
        if (
            invoice_item.product_template.tracking_mode
            == ProductTemplate.TrackingMode.INDIVIDUAL
        ):
            created_count = 0
            uid = lazy_unique_id
            for _head_idx in range(max(int(quantity), 1)):
                line = cls(
                    operation=operation,
                    invoice_item=invoice_item,
                    product=None,  # lazy-created by save()
                    quantity=Decimal("1"),
                    date=date,
                    officer=officer,
                    notes="",
                    group_key=group_key,
                    origin=origin,
                )
                line._lazy_unique_id = uid
                if uid is None:
                    line._lazy_reserved_tags = reserved_unique_ids
                line.save()
                uid = None  # subsequent heads auto-generate their tag
                created_count += 1
            return created_count

        cls.objects.create(
            operation=operation,
            invoice_item=invoice_item,
            product=None,  # lazy-created by save()
            quantity=quantity,
            date=date,
            officer=officer,
            notes="",
            group_key=group_key,
            origin=origin,
        )
        return 1

    def __str__(self):
        return (
            f"MovementLine {self.pk} — {self.invoice_item} "
            f"qty={self.quantity} op={self.operation_id}"
        )

    class Meta:
        verbose_name = _("inventory movement line")
        verbose_name_plural = _("inventory movement lines")
        ordering = ["-date", "-created_at"]


class ProductCapitalValuation(ImmutableMixin, BaseModel):
    """
    Value-only capital gain/loss entry linking a Product to a signed value for a
    Capital Gain/Loss operation.

    No physical movement is recorded: quantity stays untouched and the product
    stays ACTIVE — only the movement-based inventory value rises/falls via
    ``stock.capital_delta()`` (signed: positive = gain, negative = loss).

    Reversability is operation-level: this row carries no ``reversal_of``; the
    stock queries exclude rows whose operation has been reversed
    (``operation__reversed_by__isnull=True``).
    """

    _immutable_fields = {
        "operation": {},
        "product": {},
        "amount": {},
        "valued_quantity": {},
        "date": {},
    }

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="capital_valuations",
        verbose_name=_("operation"),
    )
    product = models.ForeignKey(
        "Product",
        on_delete=models.PROTECT,
        related_name="capital_valuations",
        verbose_name=_("product"),
    )
    amount = models.DecimalField(
        _("amount"),
        max_digits=17,
        decimal_places=MONEY_PLACES,
        help_text=_(
            "Signed capital value: positive for a gain, negative for a loss."
        ),
    )
    valued_quantity = models.DecimalField(
        _("valued quantity"),
        max_digits=14,
        decimal_places=QUANTITY_PLACES,
        null=True,
        blank=True,
        help_text=_(
            "Quantity the signed amount was computed on. The mark is released "
            "proportionally as that quantity leaves stock."
        ),
    )
    date = models.DateField(_("date"), default=today_date.today)
    notes = models.TextField(_("notes"), blank=True)
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="capital_valuations_supervised",
        verbose_name=_("officer"),
        null=True,
        blank=True,
    )
    #: Batch number within the operation: valuations created in one action
    #: share the number (1, 2, 3, ...).
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        help_text=_(
            "Sequential batch number within the operation (1, 2, 3, ...). "
            "Valuations created in one action share the number; one created "
            "on its own is a batch of one."
        ),
    )
    #: AUTO = written with the operation, MANUAL = a later action.
    origin = models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
        help_text=_("AUTO when written with the operation, MANUAL for later actions."),
    )

    @classmethod
    def _live_next_batch_number(cls, operation) -> int:
        from django.db.models import Max

        highest = cls.objects.filter(operation=operation).aggregate(
            value=Max("batch_number")
        )["value"]
        return (highest or 0) + 1

    @classmethod
    def next_batch_number(cls, operation) -> int:
        """Peek the next free batch number for *operation* (never consumes)."""
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        return counters.peek_number(
            counters.operation_scope_ct(),
            operation.pk,
            0,
            NumberCounter.Kind.CAPITAL_VALUATION_BATCH,
            live_next=cls._live_next_batch_number(operation),
        )

    def _prepare_batch_number(self) -> None:
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        if self.operation_id is None:
            return
        if self.batch_number is None:
            if self._state.adding:
                self.batch_number = counters.allocate_number(
                    counters.operation_scope_ct(),
                    self.operation_id,
                    0,
                    NumberCounter.Kind.CAPITAL_VALUATION_BATCH,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                NumberCounter.Kind.CAPITAL_VALUATION_BATCH,
                self.batch_number,
            )

    def full_clean(
        self, exclude=None, validate_unique=True, validate_constraints=True
    ):
        """Default the valued quantity/origin before validating (batch at save)."""
        if not self.origin:
            self.origin = Origin.MANUAL
        if self.valued_quantity is None and self.product_id is not None:
            self.valued_quantity = Decimal(self.product.quantity)
        super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )

    def clean(self) -> None:
        """Restrict valuations to Gain/Loss operations with the correct signed amount."""
        from apps.app_operation.models.operation_type import OperationType

        if self.operation_id is not None:
            op_type = self.operation.operation_type
            if op_type not in (
                OperationType.CAPITAL_GAIN,
                OperationType.CAPITAL_LOSS,
            ):
                raise ValidationError(
                    _(
                        "Capital valuations can only be attached to Capital "
                        "Gain or Capital Loss operations."
                    )
                )
            # The signed amount must match the operation's direction.
            if self.amount is not None:
                is_gain = op_type == OperationType.CAPITAL_GAIN
                if self.amount == 0 or (self.amount > 0) != is_gain:
                    raise ValidationError(
                        _(
                            "A %(op)s must carry a %(sign)s amount."
                        )
                        % {
                            "op": op_type,
                            "sign": _("positive") if is_gain else _("negative"),
                        }
                    )
            # Ownership guard (VC10): the product must belong to the project
            # whose inventory this operation values.
            if self.product_id is not None:
                owner = self.operation.inventory_owner_entity
                if owner is not None and self.product.entity_id != owner.id:
                    raise ValidationError(
                        _(
                            "Product '%(p)s' does not belong to '%(entity)s' "
                            "and cannot be evaluated."
                        )
                        % {"p": self.product, "entity": owner}
                    )
                # Template compatibility: the product's nature must accept the op.
                if not self.product.product_template.accepts_operation(op_type):
                    raise ValidationError(
                        _(
                            "Product '%(p)s' is not compatible with operation "
                            "type %(op)s."
                        )
                        % {"p": self.product.product_template.name, "op": op_type}
                    )
                # The product stays ACTIVE (SC6) — terminal-status products
                # (SOLD/DEAD/CONSUMED/REMOVED) are rejected, unless this row
                # belongs to a reversal operation. Obligated-only products are
                # allowed: a value write-up needs no physical presence.
                is_reversal = (
                    getattr(self.operation, "reversal_of_id", None) is not None
                )
                self.product.validate_active(
                    allow_reversal=is_reversal, allow_obligated=True
                )
        super().clean()

    def __str__(self):
        return (
            f"CapitalValuation {self.pk} — {self.product} "
            f"amount={self.amount} op={self.operation_id}"
        )

    class Meta:
        verbose_name = _("capital valuation")
        verbose_name_plural = _("capital valuations")
        ordering = ["-date", "-created_at"]
