"""Forms and formsets for inventory data entry.

Provides forms for product templates and invoice items (create and select
variants), inventory movement lines for purchase receive / sale dispatch, and
the deferred-movement registration form used by the inventory flows.
"""

from datetime import date
from decimal import Decimal

from django import forms
from django.forms import BaseModelFormSet, modelformset_factory
from django.utils.translation import gettext_lazy as _

from apps.app_base.batch import Origin
from apps.app_base.form_logging import LoggingFormMixin
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType

from .models import (
    InventoryMovementLine,
    InvoiceItem,
    Product,
    ProductTemplate,
)


class ProductTemplateForm(LoggingFormMixin, forms.ModelForm):
    """Create/edit a Product Template including the animal-specific attributes."""

    class Meta:
        model = ProductTemplate
        fields = (
            "name",
            "nature",
            "sub_category",
            "default_unit",
            "has_tag",
            "tag_prefix",
            "animal_type",
            "gender",
            "produces",
            "gives_birth_to",
            "can_die",
            "can_be_consumed",
        )
        widgets = {
            "animal_type": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": _("e.g. Cow, Buffalo, Sheep, Goat"),
                }
            ),
            "sub_category": forms.TextInput(
                attrs={"class": "form-control", "placeholder": _("e.g. Cattle, Poultry")}
            ),
            "default_unit": forms.TextInput(
                attrs={"class": "form-control", "placeholder": _("e.g. Head, Kg, Liter")}
            ),
            "tag_prefix": forms.TextInput(
                attrs={"class": "form-control", "placeholder": _("e.g. CALF, COW, LAMB")}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 'produces' may only reference output (FEED/PRODUCT) templates.
        self.fields["produces"].queryset = ProductTemplate.objects.filter(
            nature__in=(ProductTemplate.Nature.FEED, ProductTemplate.Nature.PRODUCT)
        )
        # 'gives_birth_to' must reference an ANIMAL template.
        self.fields["gives_birth_to"].queryset = ProductTemplate.objects.filter(
            nature=ProductTemplate.Nature.ANIMAL
        )
        self.fields["produces"].required = False
        self.fields["gives_birth_to"].required = False

    def clean(self):
        cleaned = super().clean()
        nature = cleaned.get("nature")
        if nature == ProductTemplate.Nature.ANIMAL:
            # No animal can be consumed — force the flag off.
            cleaned["can_be_consumed"] = False
        return cleaned


# ---------------------------------------------------------------------------
# Create-mode: used by PURCHASE and BIRTH
# Each form row specifies a ProductTemplate + quantity/price.
# The view creates a Product instance from each saved InvoiceItem.
# ---------------------------------------------------------------------------


class HasTagSelect(forms.Select):
    """Select widget that stamps each ProductTemplate option with data-has-tag
    and its minimum quantity increment (for client-side unit validation)."""

    def __init__(self, *args, **kwargs):
        self.has_tag_pks = set()
        self.minimum_quantity_pks = {}
        super().__init__(*args, **kwargs)

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        if value:
            pk = str(value.value if hasattr(value, "value") else value)
            option["attrs"]["data-has-tag"] = (
                "true" if pk in self.has_tag_pks else "false"
            )
            if pk in self.minimum_quantity_pks:
                option["attrs"]["data-minimum-quantity"] = self.minimum_quantity_pks[pk]
        return option


class InvoiceItemCreateForm(LoggingFormMixin, forms.ModelForm):
    """
    One row = one Product (or a bulk batch for COMMODITY) to be created.
    `unique_id` is an extra non-model field: for INDIVIDUAL (ANIMAL) tracking
    it is auto-suggested from the template's tag prefix and editable; optional
    for COMMODITY templates.

    A bulk quantity is allowed for INDIVIDUAL templates — the backend creates
    one tagged Product per head.

    Pass `project` (an Entity instance) to filter the `product` dropdown to
    only ProductTemplates linked to that project.
    """

    product_template = forms.ModelChoiceField(
        queryset=ProductTemplate.objects.all(),
        label=_("Product"),
        empty_label=_("— select —"),
        required=False,
        widget=HasTagSelect(
            attrs={"class": "form-select form-select-sm product-select"}
        ),
    )
    unique_id = forms.CharField(
        required=False,
        label=_("Tag / ID"),
        help_text=_("Auto-suggested for individually tracked animals; editable."),
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": _("Tag / ID"),
            }
        ),
    )

    # Birth-only fields: used when ``is_birth=True`` (see __init__).
    mother = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        required=False,
        label=_("Mother"),
        empty_label=_("— select mother —"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    gender = forms.ChoiceField(
        choices=(
            ("", _("— select —")),
            ("MALE", _("Male")),
            ("FEMALE", _("Female")),
        ),
        required=False,
        label=_("Gender"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    birth_date = forms.DateField(
        required=False,
        label=_("Birth Date"),
        widget=forms.DateInput(
            attrs={"type": "date", "class": "form-control form-control-sm"}
        ),
    )

    class Meta:
        model = InvoiceItem
        fields = ("product_template", "description", "quantity", "unit_price")
        # `product_template` here is the FK to ProductTemplate (what type is being acquired)
        widgets = {
            "description": forms.TextInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "placeholder": _("Description (optional)"),
                }
            ),
            "quantity": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm amount-input qty-input",
                    "step": "0.0001",
                    "inputmode": "decimal",
                }
            ),
            "unit_price": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm amount-input price-input",
                    "step": "0.0001",
                    "inputmode": "decimal",
                }
            ),
        }

    def __init__(self, *args, project=None, is_birth=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.is_birth = is_birth
        if project is not None:
            qs = ProductTemplate.objects.filter(entities=project)
            self.fields["product_template"].queryset = qs
            self.fields["product_template"].widget.has_tag_pks = set(
                str(pk) for pk in qs.filter(has_tag=True).values_list("pk", flat=True)
            )
            self.fields["product_template"].widget.minimum_quantity_pks = {
                str(pk): str(mq)
                for pk, mq in qs.values_list("pk", "minimum_quantity")
            }
        self.fields["unit_price"].required = False

        if is_birth:
            # Restrict mother selection to ACTIVE female/mixed animals owned by
            # this project, and default the birth date to today.
            #
            # ``status`` is a derived (movement-based) property, not a DB field,
            # so the ACTIVE filter is applied in Python — the same pattern the
            # sale wizard uses to pick sellable products (a project's herd is
            # small, so materialising the candidates is cheap).
            if project is not None:
                candidates = Product.objects.filter(
                    entity=project,
                    product_template__nature=ProductTemplate.Nature.ANIMAL,
                    product_template__gender__in=(
                        ProductTemplate.Gender.FEMALE,
                        ProductTemplate.Gender.MIXED,
                    ),
                ).select_related("product_template")
                active_pks = [
                    p.pk for p in candidates if p.status == Product.Status.ACTIVE
                ]
                self.fields["mother"].queryset = Product.objects.filter(
                    pk__in=active_pks
                ).select_related("product_template")
            if not self.fields["birth_date"].initial:
                self.fields["birth_date"].initial = date.today()
        else:
            # Remove the birth-only fields for non-birth operations (PURCHASE).
            for f in ("mother", "gender", "birth_date"):
                self.fields.pop(f, None)

    def clean(self):
        cleaned = super().clean()
        template = cleaned.get("product_template")
        uid = cleaned.get("unique_id", "").strip()

        # ── Birth flow ────────────────────────────────────────────────────
        if getattr(self, "is_birth", False):
            mother = cleaned.get("mother")
            if mother:
                # Ownership guard: never allow a mother owned by another project.
                if self.project is not None and mother.entity_id != self.project.id:
                    self.add_error(
                        "mother",
                        _("Mother must belong to the same project."),
                    )
                    return cleaned
                # The picker only lists ACTIVE animals, but a crafted POST can
                # still reference a sold/dead/consumed/removed mother — enforce
                # the ACTIVE guard at model level (VC17).
                try:
                    mother.validate_active(allow_obligated=True)
                except ValidationError:
                    self.add_error(
                        "mother",
                        _("Only ACTIVE animals can be selected as a mother."),
                    )
                    return cleaned
                # Default the newborn template to the mother's gives_birth_to
                # (e.g. Dairy Cow → Calf) unless the user picked another one.
                gbt_id = mother.product_template.gives_birth_to_id
                if gbt_id and (template is None or template.pk == mother.product_template_id):
                    template = cleaned["product_template"] = mother.product_template.gives_birth_to
                if not cleaned.get("birth_date"):
                    cleaned["birth_date"] = date.today()
                if template is None:
                    self.add_error(
                        "product_template",
                        _(
                            "Newborn template is required (or select a mother whose "
                            "template has a 'gives birth to' template)."
                        ),
                    )
                    return cleaned

        # If product is selected, require unit_price
        if template and not cleaned.get("unit_price"):
            self.add_error(
                "unit_price",
                _("Unit price is required when a product is selected."),
            )

        # Individual tracking: auto-suggest a unique tag when left blank, so
        # the user sees the suggestion and may edit it.  A bulk quantity is
        # allowed — the backend creates one tagged Product per head.
        if (
            template
            and template.tracking_mode == ProductTemplate.TrackingMode.INDIVIDUAL
        ):
            if not uid and self.project is not None:
                uid = template.next_tag(self.project)
                cleaned["unique_id"] = uid
            if not uid:
                self.add_error(
                    "unique_id",
                    _("Tag / ID is required for individually tracked animals."),
                )

        if uid:
            # Friendly duplicate-tag message; the DB UniqueConstraint on
            # (entity, unique_id) is the hard backstop.
            qs = Product.objects.filter(unique_id=uid)
            if self.project is not None:
                qs = qs.filter(entity=self.project)
            if qs.exists():
                self.add_error(
                    "unique_id",
                    _("This tag is already in use for this project."),
                )
        return cleaned


class BatchOriginInvoiceItemFormsetMixin:
    """One shared batch (origin AUTO) for every invoice item an operation's
    creation formset saves.

    The batch is computed lazily on the first save (the operation is saved by
    then) and stashed so all items of the creation event share one number.
    """

    def _creation_batch(self):
        batch = getattr(self, "_batch", None)
        if batch is None:
            batch = self._batch = InvoiceItem.next_batch_number(self.instance)
        return batch

    def save_new(self, form, commit=True):
        setattr(form.instance, self.fk.name, self.instance)
        obj = form.save(commit=False)
        obj.batch_number = self._creation_batch()
        obj.origin = Origin.AUTO
        if commit:
            obj.save()
        return obj


class BaseInvoiceItemCreateFormSet(
    BatchOriginInvoiceItemFormsetMixin, forms.BaseInlineFormSet
):
    """Passes `project` and `is_birth` down to each InvoiceItemCreateForm."""

    def __init__(self, *args, project=None, is_birth=False, **kwargs):
        self.project = project
        self.is_birth = is_birth
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs["project"] = self.project
        kwargs["is_birth"] = self.is_birth
        return kwargs


InvoiceItemCreateFormSet = forms.inlineformset_factory(
    Operation,
    InvoiceItem,
    form=InvoiceItemCreateForm,
    formset=BaseInvoiceItemCreateFormSet,
    extra=1,
    can_delete=True,
)


# ---------------------------------------------------------------------------
# Select-mode: used by SALE, DEATH, CONSUMPTION
# Each form row picks an existing Product (animal/batch) and records the
# price/quantity for this operation.
# The view links the saved InvoiceItem back to the Product via M2M.
# (Capital Gain/Loss no longer use invoice items — they record value on a
# dedicated ProductCapitalValuation row via the capital proxy.)
# ---------------------------------------------------------------------------


class ProductSelect(forms.Select):
    """Select widget that stamps each Product option with its on-hand quantity,
    unit, quantity step and carried price.

    The consumption create form uses these attributes to show the maximum
    allowed quantity, cap the qty input (``max``/``step``) and prefill the unit
    price — mirroring the one-step ``quick_consume`` form.
    """

    def __init__(self, *args, **kwargs):
        self.product_limits = {}
        super().__init__(*args, **kwargs)

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        if value:
            pk = str(value.value if hasattr(value, "value") else value)
            limits = self.product_limits.get(pk)
            if limits:
                option["attrs"].update(
                    {
                        "data-available": limits["available"],
                        "data-unit": limits["unit"],
                        "data-step": limits["step"],
                        "data-price": limits["price"],
                        "data-tag": limits.get("tag", ""),
                        "data-individual": limits.get("individual", "false"),
                    }
                )
        return option


class InvoiceItemSelectForm(LoggingFormMixin, forms.ModelForm):
    """
    One row = one existing Product being referenced (sold / died / gained / lost).
    `selected_product` is a non-model field — the view resolves the M2M link.
    The ProductTemplate FK on InvoiceItem is filled from the selection.

    Pass ``entity`` (the owning project) to restrict the selectable products to
    those belonging to that entity — prevents moving another project's stock.

    For a CONSUMPTION form pass ``operation_type=CONSUMPTION`` and
    ``enforce_availability=True``: the dropdown is then restricted to the
    project's consumable (FEED/MEDICINE + ``can_be_consumed``) products that are
    physically on hand as of ``as_of``, each option shows its usable name and
    available quantity, and the row rejects over-consumption.
    """

    selected_product = forms.ModelChoiceField(
        queryset=Product.objects.select_related("product_template").all(),
        label=_("Animal / Product"),
        empty_label=_("— select —"),
        widget=ProductSelect(
            attrs={"class": "form-select form-select-sm product-select"}
        ),
    )
    # STOCK_TRANSFER + INDIVIDUAL only: the tag the animal will carry in the
    # destination project. Prefilled from the source tag; must be unique in the
    # destination (the (entity, unique_id) constraint is the DB backstop).
    destination_unique_id = forms.CharField(
        required=False,
        label=_("Destination Tag"),
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": _("Destination tag"),
            }
        ),
    )

    class Meta:
        model = InvoiceItem
        fields = ("quantity", "unit_price", "description")
        widgets = {
            "description": forms.TextInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "placeholder": _("Description (optional)"),
                }
            ),
            "quantity": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm amount-input qty-input",
                    "step": "0.0001",
                    "inputmode": "decimal",
                }
            ),
            "unit_price": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm amount-input price-input",
                    "step": "0.0001",
                    "inputmode": "decimal",
                }
            ),
        }

    def __init__(
        self,
        *args,
        entity=None,
        destination=None,
        operation_type=None,
        as_of=None,
        enforce_availability=False,
        availability=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.entity = entity
        self.destination = destination
        self.operation_type = operation_type
        self.as_of = as_of or date.today()
        # Availability enforcement: consumption is restricted to consumable
        # on-hand products; a transfer may move any on-hand product.
        self.enforce_availability = bool(
            enforce_availability
            and operation_type
            in (OperationType.CONSUMPTION, OperationType.STOCK_TRANSFER)
        )
        self.restrict_consumable = operation_type == OperationType.CONSUMPTION
        self.availability = dict(availability or {})
        self.product_limits = {}
        self._configure_product_field()

    def _configure_product_field(self):
        """Restrict the product choices and attach labels/limits to the widget."""
        field = self.fields["selected_product"]
        qs = field.queryset

        if self.entity is not None:
            qs = qs.filter(entity=self.entity)

        if self.enforce_availability:
            # Only physically present products (movement-based on-hand > 0) are
            # selectable. Consumption additionally restricts the natures to
            # consumables (FEED/MEDICINE + can_be_consumed); a transfer may move
            # any on-hand product (animals included).
            if not self.availability:
                from apps.app_inventory.stock import portfolio_queryset

                self.availability = {
                    product.pk: product.stock_quantity
                    for product in portfolio_queryset(self.entity, as_of=self.as_of)
                }
            qs = qs.filter(pk__in=list(self.availability))
            if self.restrict_consumable:
                consumable_natures = [
                    nature
                    for nature, allowed in ProductTemplate._ALLOWED_OP_TYPES.items()
                    if OperationType.CONSUMPTION in allowed
                ]
                qs = qs.filter(
                    product_template__nature__in=consumable_natures,
                    product_template__can_be_consumed=True,
                )
            qs = qs.order_by("product_template__name", "unique_id")

        field.queryset = qs

        if self.enforce_availability:
            self.product_limits = {}
            for product in qs:
                template = product.product_template
                available = self.availability.get(
                    product.pk, Decimal("0.00")
                )
                step = template.minimum_quantity or Decimal("0.01")
                self.product_limits[str(product.pk)] = {
                    "available": f"{available:.4f}",
                    "unit": template.default_unit,
                    "step": f"{step:.4f}",
                    "price": f"{product.unit_price:.4f}",
                    "tag": product.unique_id or "",
                    "individual": (
                        "true"
                        if template.tracking_mode
                        == ProductTemplate.TrackingMode.INDIVIDUAL
                        else "false"
                    ),
                }
            field.widget.product_limits = self.product_limits
            field.label_from_instance = self._consumption_label

    def _consumption_label(self, product):
        """Useful option label: template name, tag (if any) and available qty."""
        available = self.availability.get(product.pk)
        if available is None:
            return product.product_template.name
        name = product.product_template.name
        if product.unique_id:
            name = f"{name} [{product.unique_id}]"
        return _("%(name)s — %(qty)s %(unit)s available") % {
            "name": name,
            "qty": f"{available:.4f}",
            "unit": product.product_template.default_unit,
        }

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get("selected_product")
        if product:
            product.validate_active()
            # Ownership guard: never allow selecting a product owned by another
            # entity, even if a crafted request bypasses the filtered queryset.
            if self.entity is not None and product.entity_id != self.entity.id:
                from django.utils.translation import gettext as _

                self.add_error(
                    "selected_product",
                    _(
                        "Product '%(p)s' does not belong to '%(entity)s' and "
                        "cannot be used in this operation."
                    )
                    % {"p": product, "entity": self.entity},
                )
                return cleaned
            # Derive the required ProductTemplate FK from the selected Product
            self.instance.product_template = product.product_template
            if self.enforce_availability:
                self._validate_availability_quantity(product, cleaned)
            if self.operation_type == OperationType.STOCK_TRANSFER:
                self._validate_transfer_line(product, cleaned)
        return cleaned

    def _validate_transfer_line(self, product, cleaned):
        """Enforce the transfer-only rules: one animal per line, a unique
        destination tag, and a value-neutral (carried-price) transfer value."""
        template = product.product_template
        quantity = cleaned.get("quantity")

        if template.tracking_mode == ProductTemplate.TrackingMode.INDIVIDUAL:
            if quantity is not None and quantity != Decimal("1"):
                self.add_error(
                    "quantity",
                    _(
                        "Each animal must be transferred on its own line with "
                        "quantity 1."
                    ),
                )
            destination_tag = (cleaned.get("destination_unique_id") or "").strip()
            if not destination_tag:
                destination_tag = product.unique_id or ""
            if not destination_tag:
                self.add_error(
                    "destination_unique_id",
                    _("A destination tag is required for each transferred animal."),
                )
            else:
                if self.destination is not None and Product.objects.filter(
                    entity=self.destination, unique_id=destination_tag
                ).exists():
                    suggestion = template.next_tag(self.destination)
                    self.add_error(
                        "destination_unique_id",
                        _(
                            "Tag '%(tag)s' is already used in the destination "
                            "project. Choose a unique tag (suggestion: "
                            "'%(suggestion)s')."
                        )
                        % {"tag": destination_tag, "suggestion": suggestion},
                    )
                cleaned["destination_unique_id"] = destination_tag

        unit_price = cleaned.get("unit_price")
        if unit_price is not None and unit_price != product.unit_price:
            self.add_error(
                "unit_price",
                _(
                    "The transfer value must equal the carried value "
                    "(%(carried)s). Record a Capital Gain/Loss first to revalue "
                    "the stock."
                )
                % {"carried": product.unit_price},
            )

    def _validate_availability_quantity(self, product, cleaned):
        """Reject a line that over-consumes/over-transfers or breaks the
        quantity increment."""
        quantity = cleaned.get("quantity")
        if quantity is None:
            return
        available = self.availability.get(product.pk, Decimal("0.00"))
        if quantity > available:
            self.add_error(
                "quantity",
                _(
                    "Insufficient stock: %(qty)s requested but only %(avail)s "
                    "available for '%(p)s'."
                )
                % {"qty": quantity, "avail": available, "p": product},
            )
            return
        min_qty = product.product_template.minimum_quantity
        if min_qty and min_qty > 0 and (quantity % min_qty) != 0:
            self.add_error(
                "quantity",
                _(
                    "Quantity %(qty)s must be a multiple of the minimum "
                    "increment %(min)s for '%(p)s'."
                )
                % {"qty": quantity, "min": min_qty, "p": product},
            )


class BaseInvoiceItemSelectFormSet(
    BatchOriginInvoiceItemFormsetMixin, forms.BaseInlineFormSet
):
    """Passes the owning entity and the consumption availability down to each
    InvoiceItemSelectForm; enforces one line per product."""

    def __init__(
        self,
        *args,
        entity=None,
        destination=None,
        operation_type=None,
        as_of=None,
        enforce_availability=False,
        **kwargs,
    ):
        self.entity = entity
        self.destination = destination
        self.operation_type = operation_type
        self.as_of = as_of or date.today()
        self.enforce_availability = bool(
            enforce_availability
            and operation_type
            in (OperationType.CONSUMPTION, OperationType.STOCK_TRANSFER)
        )
        self.availability = {}
        if self.enforce_availability and entity is not None:
            from apps.app_inventory.stock import portfolio_queryset

            self.availability = {
                product.pk: product.stock_quantity
                for product in portfolio_queryset(entity, as_of=self.as_of)
            }
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs.update(
            entity=self.entity,
            destination=self.destination,
            operation_type=self.operation_type,
            as_of=self.as_of,
            enforce_availability=self.enforce_availability,
            availability=self.availability,
        )
        return kwargs

    def clean(self):
        super().clean()
        if not self.enforce_availability:
            return
        # One product per operation: consuming/transferring the same product on
        # two lines is ambiguous for the stock movement and makes the cap harder
        # to read.
        seen = set()
        seen_tags = set()
        for form in self.forms:
            cleaned = getattr(form, "cleaned_data", None)
            if not cleaned or cleaned.get("DELETE"):
                continue
            product = cleaned.get("selected_product")
            if not product:
                continue
            if product.pk in seen:
                form.add_error(
                    "selected_product",
                    _("'%(p)s' is already selected on another line.") % {"p": product},
                )
            seen.add(product.pk)
            if self.operation_type == OperationType.STOCK_TRANSFER:
                tag = (cleaned.get("destination_unique_id") or "").strip()
                if tag:
                    if tag in seen_tags:
                        form.add_error(
                            "destination_unique_id",
                            _("Tag '%(tag)s' is used on more than one line.")
                            % {"tag": tag},
                        )
                    seen_tags.add(tag)


InvoiceItemSelectFormSet = forms.inlineformset_factory(
    Operation,
    InvoiceItem,
    form=InvoiceItemSelectForm,
    formset=BaseInvoiceItemSelectFormSet,
    extra=1,
    can_delete=True,
)


# ---------------------------------------------------------------------------
# Inventory Movement Line: used to record physical movement of items
# Each form row specifies an InvoiceItem and the quantity being moved.
# ---------------------------------------------------------------------------


class InventoryMovementLineForm(LoggingFormMixin, forms.ModelForm):
    """
    One row = one InvoiceItem being physically moved (received/dispatched).
    Pass `operation` to filter the `invoice_item` dropdown to only items
    belonging to that operation.
    """

    invoice_item = forms.ModelChoiceField(
        queryset=InvoiceItem.objects.all(),
        label=_("Product"),
        empty_label=_("— select —"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    # SALE dispatch: select the active stock product (animal / bulk lot) being
    # moved out. Required for items with no linked product (e.g. added lines).
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        required=False,
        label=_("Stock Product"),
        empty_label=_("— select product —"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    # The batch number is assigned by the formset / model save, never typed,
    # so the hidden input stays optional even though the column is not.
    group_key = forms.IntegerField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = InventoryMovementLine
        fields = ("invoice_item", "product", "quantity", "group_key")
        widgets = {
            "quantity": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm amount-input",
                    "step": "0.0001",
                    "placeholder": "0.00",
                    "inputmode": "decimal",
                }
            ),
        }

    def __init__(self, *args, operation=None, **kwargs):
        super().__init__(*args, **kwargs)
        if operation is not None:
            self.fields["invoice_item"].queryset = InvoiceItem.objects.filter(
                operation=operation
            ).select_related("product_template")
            if operation.operation_type == OperationType.SALE:
                owner = operation.inventory_owner_entity
                self.fields["product"].queryset = Product.objects.filter(
                    entity=owner
                ).select_related("product_template").order_by(
                    "product_template__name", "unique_id", "pk"
                )
            # Pre-set the operation on the instance so model-level field
            # validation (non-nullable FK) doesn't reject it before the view
            # has a chance to assign line.operation after form validation.
            if self.instance.pk is None:
                self.instance.operation = operation

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get("product")
        invoice_item = cleaned.get("invoice_item")
        if (
            product is not None
            and invoice_item is not None
            and product.product_template_id != invoice_item.product_template_id
        ):
            self.add_error(
                "product",
                _("Product does not match the invoice item's template."),
            )
        return cleaned


class BaseInventoryMovementLineFormSet(BaseModelFormSet):
    """
    Standalone model formset for InventoryMovementLine.

    Passes ``operation`` down to each form so the invoice_item dropdown is
    filtered to items belonging to the current operation.

    Auto-assigns the operation's next batch number (``group_key``) to all
    newly created lines, allowing the UI to group lines that were created
    together in a single submission.
    """

    def __init__(self, *args, operation=None, **kwargs):
        self.operation = operation
        self.group_key = (
            InventoryMovementLine.next_batch_number(operation)
            if operation is not None
            else None
        )
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs["operation"] = self.operation
        return kwargs

    def save_new(self, form, commit=True):
        """Set the ``group_key`` before persisting."""
        obj = form.save(commit=False)
        if not obj.group_key:
            obj.group_key = self.group_key
        if commit:
            obj.save()
        return obj


InventoryMovementLineFormSet = modelformset_factory(
    InventoryMovementLine,
    form=InventoryMovementLineForm,
    formset=BaseInventoryMovementLineFormSet,
    extra=1,
    can_delete=False,
)


# ---------------------------------------------------------------------------
# Deferred Movement Form – register movements for unmoved products
# A single form where the officer selects an invoice item, then enters the
# quantity to move. The backend creates the appropriate
# InventoryMovementLine records based on the template's tracking mode.
# ---------------------------------------------------------------------------


class DeferredMovementForm(LoggingFormMixin, forms.Form):
    """
    Register inventories movements for unmoved products on an operation.

    The officer picks an ``InvoiceItem`` from the operation and enters the
    quantity being moved.  The backend uses the product template's tracking
    mode to decide how many ``InventoryMovementLine`` records to create:
      - INDIVIDUAL → one ``InventoryMovementLine`` per product (qty=1 each)
      - BATCH/COMMODITY → one ``InventoryMovementLine`` with the full qty
    """

    invoice_item = forms.ModelChoiceField(
        queryset=InvoiceItem.objects.all(),
        label=_("Invoice Item"),
        empty_label=_("— select item —"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        required=False,
        label=_("Stock Product"),
        empty_label=_("— select product —"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    quantity = forms.DecimalField(
        label=_("Quantity to move"),
        max_digits=12,
        decimal_places=4,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "step": "0.0001",
                "placeholder": "0.00",
            }
        ),
    )
    notes = forms.CharField(
        label=_("Notes"),
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Optional notes")}
        ),
    )

    def __init__(self, *args, operation=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.operation = operation
        if operation is not None:
            self.fields["invoice_item"].queryset = InvoiceItem.objects.filter(
                operation=operation
            ).select_related("product_template")
            if operation.operation_type == OperationType.SALE:
                owner = operation.inventory_owner_entity
                self.fields["product"].queryset = Product.objects.filter(
                    entity=owner
                ).select_related("product_template").order_by(
                    "product_template__name", "unique_id", "pk"
                )

    def clean(self):
        cleaned = super().clean()
        operation = self.operation
        invoice_item = cleaned.get("invoice_item")
        product = cleaned.get("product")
        if operation is not None and operation.operation_type == OperationType.SALE:
            if product is None and invoice_item is not None:
                if not invoice_item.products.exists():
                    self.add_error(
                        "product",
                        _("Select a stock product for this item."),
                    )
            if (
                product is not None
                and invoice_item is not None
                and product.product_template_id != invoice_item.product_template_id
            ):
                self.add_error(
                    "product",
                    _("Product does not match the invoice item's template."),
                )
        return cleaned
