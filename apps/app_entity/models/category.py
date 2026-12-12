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
    per entity via ``max_limit``.
    """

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
        # Uniqueness is scoped to live rows only, so a soft-deleted category no
        # longer keeps its name "taken" forever (the old ``unique=True`` applied
        # to every row, tombstones included).
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_financial_category_name_live",
            )
        ]

    def __str__(self):
        return f"{self.name}"


class FinancialCategoriesEntitiesRelations(BaseModel):
    """Through model linking a :class:`FinancialCategory` to an :class:`Entity`.

    Carries an optional ``max_limit`` on the category for that entity and an
    ``is_active`` flag; relations are deactivated rather than hard-deleted.
    """

    # PROTECT, not CASCADE: delete() only soft-deletes, so a relation row is a
    # protected dependent of both its entity and its category — remove the
    # relation first (or deactivate it) before deleting either side.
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
        # Scoped to live rows: soft-deleting a relation frees the (entity,
        # category) pair so it can be re-linked later. The old
        # ``unique_together`` applied to tombstones as well.
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "category"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_entity_category_relation_live",
            )
        ]

    def __str__(self):
        return f"{self.entity} - {self.category}"
