"""Entity-scoped row graph for the Markdown export.

``build_entity_scope(entity_id)`` walks one anchor entity (any
``Entity.entity_type``) and collects the primary keys of the rows that describe
that entity's business: the anchor row itself, every Operation where it is the
source or destination, and the ledger, adjustment, settlement, inventory,
stakeholder, note, file, category and user rows related to those operations.

Other entities that the anchor traded with appear only as referenced context
rows; their own operations, transactions, products and notes are intentionally
left out so a notebook answer cannot mix unrelated business data (for example
another, finished project) into this entity's picture.
"""

from __future__ import annotations

from typing import Iterable

from django.db.models import Q

#: Models and labels that participate in a scoped export. Anything else
#: (NumberCounter, ReplayRun, framework tables, audit) is omitted.
SCOPED_MODEL_LABELS = (
    "app_base.User",
    "app_entity.Entity",
    "app_entity.EntityFile",
    "app_entity.ContactInfo",
    "app_entity.Stakeholder",
    "app_entity.FinancialCategory",
    "app_entity.FinancialCategoriesEntitiesRelations",
    "app_operation.Operation",
    "app_operation.ExpenseLine",
    "app_operation.OperationAttachment",
    "app_transaction.Transaction",
    "app_adjustment.Adjustment",
    "app_adjustment.ExpenseLineAdjustment",
    "app_adjustment.InvoiceItemAdjustment",
    "app_adjustment.InvoiceItemAdjustmentLine",
    "app_inventory.ProductTemplate",
    "app_inventory.Product",
    "app_inventory.InvoiceItem",
    "app_inventory.InventoryMovementLine",
    "app_inventory.ProductCapitalValuation",
    "app_animal.MedicalRecord",
    "app_note.Note",
    "app_settlement.ObligationSettlement",
)


class EntityScopeError(ValueError):
    """The requested export scope cannot be resolved."""


class EntityScope:
    """Resolved anchor entity plus the included primary-key sets per model."""

    def __init__(self, entity, ids: dict[str, set[int]]) -> None:
        self.entity = entity
        self.ids = {label: set(ids.get(label, ())) for label in SCOPED_MODEL_LABELS}

    def ids_for(self, label: str) -> set[int]:
        return self.ids.get(label, set())

    def allows(self, label: str, pk) -> bool:
        return pk in self.ids_for(label)

    def has_rows(self, label: str) -> bool:
        return bool(self.ids_for(label))


def _add_all(ids: dict[str, set[int]], label: str, values: Iterable) -> None:
    ids.setdefault(label, set()).update(
        value for value in values if value is not None
    )


def build_entity_scope(entity_id: int) -> EntityScope:
    """Resolve *entity_id* and collect every related row's primary key.

    Raises :class:`EntityScopeError` when the entity does not exist or the id is
    not a positive integer. Any ``Entity.entity_type`` is accepted.
    """
    try:
        entity_id = int(entity_id)
    except (TypeError, ValueError) as exc:
        raise EntityScopeError(f"invalid entity id: {entity_id!r}") from exc
    if entity_id <= 0:
        raise EntityScopeError(f"invalid entity id: {entity_id!r}")

    # Local imports keep app-registry loading lazy and avoid circular imports.
    from apps.app_adjustment.models import (
        Adjustment,
        ExpenseLineAdjustment,
        InvoiceItemAdjustment,
        InvoiceItemAdjustmentLine,
    )
    from apps.app_animal.models import MedicalRecord
    from apps.app_entity.models import (
        ContactInfo,
        Entity,
        EntityFile,
        Stakeholder,
    )
    from apps.app_entity.models.category import (
        FinancialCategoriesEntitiesRelations,
        FinancialCategory,
    )
    from apps.app_inventory.models import (
        InventoryMovementLine,
        InvoiceItem,
        Product,
        ProductCapitalValuation,
        ProductTemplate,
    )
    from apps.app_note.models import Note
    from apps.app_operation.models import (
        ExpenseLine,
        Operation,
        OperationAttachment,
    )
    from apps.app_settlement.models import ObligationSettlement
    from apps.app_transaction.models import Transaction
    from django.contrib.contenttypes.models import ContentType

    try:
        anchor = Entity.objects.get(pk=entity_id)
    except Entity.DoesNotExist as exc:
        raise EntityScopeError(f"entity #{entity_id} does not exist") from exc

    ids: dict[str, set[int]] = {label: set() for label in SCOPED_MODEL_LABELS}
    user_ids: set[int] = set()
    entity_ids: set[int] = {anchor.pk}

    # -- 1. Operations involving the anchor (source or destination) -------- #
    op_rows = list(
        Operation.objects.filter(
            Q(source_id=anchor.pk) | Q(destination_id=anchor.pk)
        ).values("pk", "source_id", "destination_id", "officer_id", "category_id")
    )
    op_ids = {row["pk"] for row in op_rows}
    ids["app_operation.Operation"] = set(op_ids)
    for row in op_rows:
        entity_ids.update(
            value
            for value in (row["source_id"], row["destination_id"])
            if value is not None
        )
        _add_all(ids, "app_base.User", [row["officer_id"]])
    category_ids: set[int] = {
        row["category_id"] for row in op_rows if row["category_id"] is not None
    }

    # -- 2. Operation children: expense lines, attachments, invoice items -- #
    expense_rows = list(
        ExpenseLine.objects.filter(operation_id__in=op_ids).values(
            "pk", "category_id"
        )
    )
    _add_all(ids, "app_operation.ExpenseLine", [r["pk"] for r in expense_rows])
    category_ids.update(
        r["category_id"] for r in expense_rows if r["category_id"] is not None
    )

    attachment_rows = list(
        OperationAttachment.objects.filter(operation_id__in=op_ids).values(
            "pk", "officer_id"
        )
    )
    _add_all(
        ids,
        "app_operation.OperationAttachment",
        [r["pk"] for r in attachment_rows],
    )
    _add_all(ids, "app_base.User", [r["officer_id"] for r in attachment_rows])

    item_rows = list(
        InvoiceItem.objects.filter(operation_id__in=op_ids).values(
            "pk", "product_template_id"
        )
    )
    item_ids = {r["pk"] for r in item_rows}
    _add_all(ids, "app_inventory.InvoiceItem", item_ids)
    template_ids: set[int] = {
        r["product_template_id"]
        for r in item_rows
        if r["product_template_id"] is not None
    }

    # -- 3. Adjustments, item adjustments and settlements ------------------ #
    adj_rows = list(
        Adjustment.objects.filter(operation_id__in=op_ids).values(
            "pk", "officer_id"
        )
    )
    adj_ids = {r["pk"] for r in adj_rows}
    _add_all(ids, "app_adjustment.Adjustment", adj_ids)
    _add_all(ids, "app_base.User", [r["officer_id"] for r in adj_rows])

    item_adj_rows = list(
        InvoiceItemAdjustment.objects.filter(operation_id__in=op_ids).values(
            "pk", "officer_id"
        )
    )
    item_adj_ids = {r["pk"] for r in item_adj_rows}
    _add_all(ids, "app_adjustment.InvoiceItemAdjustment", item_adj_ids)
    _add_all(ids, "app_base.User", [r["officer_id"] for r in item_adj_rows])

    item_adj_line_ids = set(
        InvoiceItemAdjustmentLine.objects.filter(
            adjustment_id__in=item_adj_ids
        ).values_list("pk", flat=True)
    )
    _add_all(
        ids,
        "app_adjustment.InvoiceItemAdjustmentLine",
        item_adj_line_ids,
    )

    expense_line_adj_rows = list(
        ExpenseLineAdjustment.objects.filter(operation_id__in=op_ids).values(
            "pk", "officer_id"
        )
    )
    _add_all(
        ids,
        "app_adjustment.ExpenseLineAdjustment",
        [r["pk"] for r in expense_line_adj_rows],
    )
    _add_all(
        ids,
        "app_base.User",
        [r["officer_id"] for r in expense_line_adj_rows],
    )

    settlement_rows = list(
        ObligationSettlement.objects.filter(operation_id__in=op_ids).values(
            "pk", "officer_id"
        )
    )
    settlement_ids = {r["pk"] for r in settlement_rows}
    _add_all(ids, "app_settlement.ObligationSettlement", settlement_ids)
    _add_all(ids, "app_base.User", [r["officer_id"] for r in settlement_rows])

    # -- 4. Transactions belonging to included documents ------------------- #
    tx_filter = Q()
    has_tx_filter = False
    for model_class, document_ids in (
        (Operation, op_ids),
        (Adjustment, adj_ids),
        (ObligationSettlement, settlement_ids),
    ):
        if document_ids:
            content_type = ContentType.objects.get_for_model(model_class)
            tx_filter |= Q(
                content_type_id=content_type.pk, object_id__in=document_ids
            )
            has_tx_filter = True

    tx_rows: list[dict] = []
    if has_tx_filter:
        tx_ids = set(
            Transaction.objects.filter(tx_filter).values_list("pk", flat=True)
        )
        # Follow reversal links (both directions) so a reversal line never
        # points at an original that is absent from the export.
        for _ in range(10):
            tx_rows = list(
                Transaction.objects.filter(
                    Q(pk__in=tx_ids) | Q(reversal_of_id__in=tx_ids)
                ).values(
                    "pk",
                    "source_id",
                    "target_id",
                    "officer_id",
                    "reversal_of_id",
                )
            )
            expanded = {r["pk"] for r in tx_rows}
            expanded.update(
                r["reversal_of_id"]
                for r in tx_rows
                if r["reversal_of_id"] is not None
            )
            if expanded == tx_ids:
                break
            tx_ids = expanded
        ids["app_transaction.Transaction"] = tx_ids
        for row in tx_rows:
            entity_ids.update(
                value
                for value in (row["source_id"], row["target_id"])
                if value is not None
            )
            _add_all(ids, "app_base.User", [row["officer_id"]])

    # -- 5. Stakeholders attached to the anchor ---------------------------- #
    stakeholder_rows = list(
        Stakeholder.objects.filter(
            Q(parent_id=anchor.pk) | Q(target_id=anchor.pk)
        ).values("pk", "parent_id", "target_id")
    )
    _add_all(
        ids, "app_entity.Stakeholder", [r["pk"] for r in stakeholder_rows]
    )
    for row in stakeholder_rows:
        entity_ids.update(
            value
            for value in (row["parent_id"], row["target_id"])
            if value is not None
        )

    # -- 6. Inventory: movements, valuations, products, templates ---------- #
    movement_seed_rows = list(
        InventoryMovementLine.objects.filter(
            Q(operation_id__in=op_ids) | Q(invoice_item_id__in=item_ids)
        ).values("pk", "product_id")
    )
    movement_seed_ids = {r["pk"] for r in movement_seed_rows}
    valuation_seed_rows = list(
        ProductCapitalValuation.objects.filter(operation_id__in=op_ids).values(
            "pk", "product_id"
        )
    )
    valuation_seed_ids = {r["pk"] for r in valuation_seed_rows}

    product_q = Q(entity_id=anchor.pk) | Q(origin_operation_id__in=op_ids)
    if item_ids:
        product_q |= Q(invoice_items__in=item_ids)
    if movement_seed_ids:
        product_q |= Q(movement_lines__in=movement_seed_ids)
    if valuation_seed_ids:
        product_q |= Q(capital_valuations__in=valuation_seed_ids)
    product_ids = set(
        Product.objects.filter(product_q).distinct().values_list("pk", flat=True)
    )

    # Recursively include the mother chain of included animals.
    while True:
        mother_ids = {
            mother_id
            for mother_id in Product.objects.filter(
                pk__in=product_ids, mother_id__isnull=False
            ).values_list("mother_id", flat=True)
        }
        new_ids = mother_ids - product_ids
        if not new_ids:
            break
        product_ids |= new_ids

    movement_rows = list(
        InventoryMovementLine.objects.filter(
            Q(operation_id__in=op_ids)
            | Q(invoice_item_id__in=item_ids)
            | Q(product_id__in=product_ids)
        ).values("pk", "product_id", "officer_id")
    )
    movement_ids = {r["pk"] for r in movement_rows}
    _add_all(ids, "app_inventory.InventoryMovementLine", movement_ids)
    _add_all(ids, "app_base.User", [r["officer_id"] for r in movement_rows])

    valuation_rows = list(
        ProductCapitalValuation.objects.filter(
            Q(operation_id__in=op_ids) | Q(product_id__in=product_ids)
        ).values("pk", "product_id", "officer_id")
    )
    valuation_ids = {r["pk"] for r in valuation_rows}
    _add_all(
        ids, "app_inventory.ProductCapitalValuation", valuation_ids
    )
    _add_all(ids, "app_base.User", [r["officer_id"] for r in valuation_rows])

    product_rows = list(
        Product.objects.filter(pk__in=product_ids).values(
            "pk", "entity_id", "product_template_id"
        )
    )
    _add_all(ids, "app_inventory.Product", [r["pk"] for r in product_rows])
    for row in product_rows:
        if row["entity_id"] is not None:
            entity_ids.add(row["entity_id"])
        if row["product_template_id"] is not None:
            template_ids.add(row["product_template_id"])

    # Follow gives_birth_to links between included templates so FK labels do
    # not dangle; M2M ``produces``/``entities`` cells are filtered separately.
    while True:
        birth_template_ids = {
            target_id
            for target_id in ProductTemplate.objects.filter(
                pk__in=template_ids, gives_birth_to_id__isnull=False
            ).values_list("gives_birth_to_id", flat=True)
        }
        new_ids = birth_template_ids - template_ids
        if not new_ids:
            break
        template_ids |= new_ids
    _add_all(ids, "app_inventory.ProductTemplate", template_ids)

    medical_rows = list(
        MedicalRecord.objects.filter(product_id__in=product_ids).values(
            "pk", "officer_id"
        )
    )
    _add_all(ids, "app_animal.MedicalRecord", [r["pk"] for r in medical_rows])
    _add_all(ids, "app_base.User", [r["officer_id"] for r in medical_rows])

    # -- 7. Categories and relations --------------------------------------- #
    relation_rows = list(
        FinancialCategoriesEntitiesRelations.objects.filter(
            entity_id=anchor.pk
        ).values("pk", "category_id")
    )
    category_ids.update(
        r["category_id"] for r in relation_rows if r["category_id"] is not None
    )
    _add_all(ids, "app_entity.FinancialCategory", category_ids)

    relation_ids = set(
        FinancialCategoriesEntitiesRelations.objects.filter(
            Q(entity_id=anchor.pk)
            | Q(category_id__in=category_ids, entity_id__in=entity_ids)
        ).values_list("pk", flat=True)
    )
    _add_all(
        ids,
        "app_entity.FinancialCategoriesEntitiesRelations",
        relation_ids,
    )

    # -- 8. Notes, entity files, contacts, and entity rows ----------------- #
    note_rows = list(
        Note.objects.filter(project_id=anchor.pk).values("pk", "author_id")
    )
    _add_all(ids, "app_note.Note", [r["pk"] for r in note_rows])
    _add_all(ids, "app_base.User", [r["author_id"] for r in note_rows])

    contact_ids = set(
        ContactInfo.objects.filter(entity_id__in=entity_ids).values_list(
            "pk", flat=True
        )
    )
    _add_all(ids, "app_entity.ContactInfo", contact_ids)

    file_rows = list(
        EntityFile.objects.filter(entity_id__in=entity_ids).values(
            "pk", "officer_id"
        )
    )
    _add_all(ids, "app_entity.EntityFile", [r["pk"] for r in file_rows])
    _add_all(ids, "app_base.User", [r["officer_id"] for r in file_rows])

    entity_rows = list(
        Entity.objects.filter(pk__in=entity_ids).values("pk", "user_id")
    )
    _add_all(ids, "app_entity.Entity", [r["pk"] for r in entity_rows])
    _add_all(ids, "app_base.User", [r["user_id"] for r in entity_rows])

    _add_all(ids, "app_base.User", user_ids)
    return EntityScope(anchor, ids)
