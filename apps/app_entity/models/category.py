"""Financial-category models.

Defines :class:`FinancialCategory` (a named, typed category such as EXPENSE)
and :class:`FinancialCategoriesEntitiesRelations`, the through model linking
categories to entities with an optional spending ``max_limit``.
"""

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.app_base.models import BaseModel
from apps.app_base.money import MONEY_PLACES



# ─────────────────────────────────────────────────────────────────────────────
# Financial Category
# ─────────────────────────────────────────────────────────────────────────────


class FinancialCategory(BaseModel):
    """A named, typed spending category (e.g. an EXPENSE aspect).

    Categories are linked to entities through
    :class:`FinancialCategoriesEntitiesRelations`, which can cap the category
    per entity via ``max_limit``. Relations and expense lines block deletion
    (they are never auto-collected with the category).
    """

    _hard_delete_allowed = True

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, null=True)
    aspect = models.CharField(max_length=100)
    entity = models.ManyToManyField(
        "Entity",
        through="FinancialCategoriesEntitiesRelations",
        related_name="categories",
    )

    class Meta:
        verbose_name_plural = _("financial categories")
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                name="unique_financial_category_name_live",
            )
        ]

    def __str__(self):
        return f"{self.name}"


class FinancialCategoriesEntitiesRelations(BaseModel):
    """Through model linking a :class:`FinancialCategory` to an :class:`Entity`.

    Carries an optional ``max_limit`` on the category for that entity and an
    ``is_active`` flag; relations may be deactivated, and the relation row
    itself may be hard-deleted through the code path.
    """

    _hard_delete_allowed = True

    # PROTECT, not CASCADE: a relation row is a protected dependent of both
    # its entity and its category — remove the relation first (or deactivate
    # it) before deleting the category; with an entity it is auto-collected.
    entity = models.ForeignKey(
        "Entity",
        on_delete=models.PROTECT,
        related_name="financial_categories_entities_relations",
    )
    category = models.ForeignKey(
        FinancialCategory,
        on_delete=models.PROTECT,
        related_name="entities_relations",
    )
    max_limit = models.DecimalField(
        max_digits=14,
        decimal_places=MONEY_PLACES,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name_plural = _("financial categories entities relations")
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "category"],
                name="unique_entity_category_relation_live",
            )
        ]

    def __str__(self):
        return f"{self.entity} - {self.category}"
