"""Shared fixture builders for inventory/operation stock tests."""

from datetime import date
from decimal import Decimal

from apps.app_inventory.models import (
    InventoryMovementLine,
    Product,
    ProductTemplate,
)
from apps.app_inventory.tests.general import make_invoice_item
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation, StockTransferOperation


def make_moved_product(
    *,
    project,
    template,
    officer,
    vendor=None,
    qty=Decimal("5.00"),
    price=Decimal("100.00"),
    plain_operation=False,
):
    """Create an ACTIVE, physically-moved product owned by *project*.

    Uses a plain ``Operation`` container when *plain_operation* is true (so no
    proxy-level issuance transaction exists), otherwise a ``PurchaseOperation``.
    """
    vendor = vendor or project
    amount = (qty * price).quantize(Decimal("0.01"))
    if plain_operation:
        purchase = Operation.objects.create(
            source=project,
            destination=vendor,
            officer=officer,
            operation_type=OperationType.PURCHASE,
            amount=amount,
            date=date.today(),
        )
    else:
        purchase = PurchaseOperation.objects.create(
            source=project,
            destination=vendor,
            officer=officer,
            operation_type=OperationType.PURCHASE,
            amount=amount,
            date=date.today(),
        )
    item = make_invoice_item(purchase, template, qty, price)
    product = Product.objects.create(
        product_template=template,
        entity=project,
        unit_price=price,
        quantity=int(qty),
    )
    product.invoice_items.add(item)
    InventoryMovementLine.objects.create(
        operation=purchase,
        invoice_item=item,
        product=product,
        quantity=qty,
        date=date.today(),
        officer=officer,
    )
    return product


def transfer_stock(
    *,
    source,
    destination,
    officer,
    product,
    qty=Decimal("5500"),
    price=Decimal("10"),
    description="Hay transfer",
    **kwargs,
):
    """Create a StockTransferOperation moving *qty* of *product* at *price*."""
    raw_post = {
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "0",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-id": "",
        "items-0-quantity": str(qty),
        "items-0-unit_price": str(price),
        "items-0-description": "",
        "items-0-selected_product": str(product.pk),
        "items-0-destination_unique_id": "",
        "items-0-DELETE": "",
    }
    return StockTransferOperation.create(
        operation_type=OperationType.STOCK_TRANSFER,
        source=source,
        destination=destination,
        amount=(qty * price).quantize(Decimal("0.01")),
        date=kwargs.pop("date", date.today()),
        description=description,
        officer=officer,
        amount_paid=Decimal("0.00"),
        raw_post=raw_post,
        project=source,
        **kwargs,
    )
