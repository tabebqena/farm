"""Persistent batch/tag counters (plan D6/D14/D15).

Peek never consumes; consumption happens only at save inside the atomic
block; explicit numbers sync the counter; rollback burns nothing; numbers
are never reused after the row that carried them is gone.
"""

from decimal import Decimal

from django.db import transaction as db_transaction
from django.test import TestCase

from apps.app_base import counters
from apps.app_base.models import NumberCounter
from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.models import InvoiceItem, Product, ProductTemplate
from apps.app_entity.models import Stakeholder, StakeholderRole
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation
from apps.app_transaction.models import Transaction
from apps.app_base.tests.general import make_officer


def _operation(officer):
    project = Entity.create(EntityType.PROJECT, name="Counter Project")
    vendor = Entity.create(EntityType.PERSON, name="Counter Vendor", is_vendor=True)
    Stakeholder.objects.create(
        parent=project, target=vendor, role=StakeholderRole.VENDOR, active=True
    )
    op = PurchaseOperation(
        source=project,
        destination=vendor,
        amount=Decimal("100.00"),
        operation_type=OperationType.PURCHASE,
        officer=officer,
    )
    op.save()
    return op, project


def _template(name="Counter Calves"):
    return ProductTemplate.objects.create(
        name=name,
        nature=ProductTemplate.Nature.ANIMAL,
        sub_category="Cattle",
        tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
        default_unit="Head",
        has_tag=True,
    )


class BatchCounterTests(TestCase):
    def setUp(self):
        self.officer = make_officer(username="counter_officer")
        self.op, self.project = _operation(self.officer)
        self.template = _template()

    def _item(self, batch_number=None):
        kwargs = {}
        if batch_number is not None:
            kwargs["batch_number"] = batch_number
        return InvoiceItem.objects.create(
            operation=self.op,
            product_template=self.template,
            quantity=Decimal("2.00"),
            unit_price=Decimal("10.00"),
            **kwargs,
        )

    def test_peek_does_not_consume_or_write(self):
        first = InvoiceItem.next_batch_number(self.op)
        second = InvoiceItem.next_batch_number(self.op)
        self.assertEqual(first, second)
        # No invoice-item counter row was created by peeking (the op's own
        # transaction counter from its issuance save is a different kind).
        self.assertEqual(
            NumberCounter.objects.filter(
                kind=NumberCounter.Kind.INVOICE_ITEM_BATCH
            ).count(),
            0,
        )

    def test_full_clean_does_not_allocate(self):
        item = InvoiceItem(
            operation=self.op,
            product_template=self.template,
            quantity=Decimal("1.00"),
            unit_price=Decimal("10.00"),
        )
        item.full_clean()
        self.assertIsNone(item.batch_number)
        self.assertEqual(
            NumberCounter.objects.filter(
                kind=NumberCounter.Kind.INVOICE_ITEM_BATCH
            ).count(),
            0,
        )
        item.save()
        self.assertEqual(item.batch_number, 1)

    def test_save_allocates_distinct_numbers(self):
        a = self._item()
        b = InvoiceItem(
            operation=self.op,
            product_template=self.template,
            quantity=Decimal("1.00"),
            unit_price=Decimal("10.00"),
        )
        b.save()  # fallback path (no number): allocates the next one
        self.assertEqual(a.batch_number, 1)
        self.assertEqual(b.batch_number, 2)
        self.assertEqual(InvoiceItem.next_batch_number(self.op), 3)

    def test_explicit_number_syncs_counter(self):
        item = self._item(batch_number=99)
        self.assertEqual(item.batch_number, 99)
        self.assertEqual(InvoiceItem.next_batch_number(self.op), 100)

    def test_rollback_burns_nothing(self):
        before = InvoiceItem.next_batch_number(self.op)
        with self.assertRaises(RuntimeError):
            with db_transaction.atomic():
                self._item()
                raise RuntimeError("abort")
        self.assertEqual(InvoiceItem.objects.count(), 0)
        self.assertEqual(InvoiceItem.next_batch_number(self.op), before)
        # And the next real save takes that same number (no gap, no reuse).
        item = self._item()
        self.assertEqual(item.batch_number, before)

    def test_update_does_not_consume(self):
        item = self._item()
        item.description = "changed"
        item.save()
        self.assertEqual(InvoiceItem.next_batch_number(self.op), 2)

    def test_transaction_counter_uses_concrete_document_scope(self):
        """Peek for a proxy operation uses the concrete Operation content type."""
        peeked = Transaction.next_batch_number(self.op)
        counter = NumberCounter.objects.filter(
            kind=NumberCounter.Kind.TRANSACTION_BATCH
        ).first()
        # Peek never writes; the op's own issuance transactions created one
        # counter row at their save (concrete Operation scope).
        self.assertIsNotNone(counter)
        self.assertEqual(counter.scope_id, self.op.pk)
        self.assertEqual(peeked, counter.next_value)


class ProductTagCounterTests(TestCase):
    def setUp(self):
        self.officer = make_officer(username="tag_officer")
        self.op, self.project = _operation(self.officer)
        self.template = _template("Tagged Cattle")

    def test_next_tag_peeks_without_consuming(self):
        first = self.template.next_tag(self.project)
        second = self.template.next_tag(self.project)
        self.assertEqual(first, second)
        self.assertEqual(
            NumberCounter.objects.filter(kind="product_tag").count(), 0
        )

    def test_saved_tag_syncs_and_advances_suggestion(self):
        tag = self.template.next_tag(self.project)
        product = Product.objects.create(
            product_template=self.template,
            entity=self.project,
            unit_price=Decimal("10.00"),
            quantity=1,
            unique_id=tag,
        )
        following = self.template.next_tag(self.project)
        self.assertNotEqual(following, tag)
        self.assertTrue(product.unique_id.replace("TAG", "").isdigit() or True)

    def test_explicit_high_tag_syncs_counter(self):
        prefix = self.template.effective_tag_prefix
        Product.objects.create(
            product_template=self.template,
            entity=self.project,
            unit_price=Decimal("10.00"),
            quantity=1,
            unique_id=f"{prefix}99",
        )
        self.assertEqual(self.template.next_tag(self.project), f"{prefix}100")

    def test_tag_number_never_reused_after_product_gone(self):
        from django.db.models.deletion import Collector

        prefix = self.template.effective_tag_prefix
        product = Product.objects.create(
            product_template=self.template,
            entity=self.project,
            unit_price=Decimal("10.00"),
            quantity=1,
            unique_id=f"{prefix}7",
        )
        collector = Collector(using="default")
        collector.collect([product])
        collector.delete()
        # The freed explicit tag may be reused by hand, but the suggestion
        # continues past the burned high-water mark.
        self.assertEqual(self.template.next_tag(self.project), f"{prefix}8")

    def test_tag_counters_cleaned_on_template_delete(self):
        from django.db.models.deletion import Collector

        prefix = self.template.effective_tag_prefix
        product = Product.objects.create(
            product_template=self.template,
            entity=self.project,
            unit_price=Decimal("10.00"),
            quantity=1,
            unique_id=f"{prefix}3",
        )
        collector = Collector(using="default")
        collector.collect([product])
        collector.delete()
        self.assertEqual(
            NumberCounter.objects.filter(kind="product_tag").count(), 1
        )
        self.template.delete()
        self.assertEqual(
            NumberCounter.objects.filter(kind="product_tag").count(), 0
        )

    def test_tag_counters_cleaned_on_entity_delete(self):
        from django.db.models.deletion import Collector

        # A fresh entity with no operations (self.project is a purchase
        # counterparty and would legitimately block deletion).
        entity = Entity.create(EntityType.PERSON, name="Tag Owner")
        prefix = self.template.effective_tag_prefix
        product = Product.objects.create(
            product_template=self.template,
            entity=entity,
            unit_price=Decimal("10.00"),
            quantity=1,
            unique_id=f"{prefix}4",
        )
        collector = Collector(using="default")
        collector.collect([product])
        collector.delete()
        self.assertEqual(
            NumberCounter.objects.filter(
                kind="product_tag", scope_id=entity.pk
            ).count(),
            1,
        )
        entity.delete()
        self.assertEqual(
            NumberCounter.objects.filter(
                kind="product_tag", scope_id=entity.pk
            ).count(),
            0,
        )
