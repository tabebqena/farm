"""Shared fixtures for the invoice-item adjustment tests."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model

from apps.app_adjustment.models import InvoiceItemAdjustment
from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import InvoiceItem, Product, ProductTemplate
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation, SaleOperation

User = get_user_model()


def make_officer(username="officer"):
    return User.objects.create_user(username=username, password="x", is_staff=True)


def make_project(name="Farm"):
    return Entity.create(EntityType.PROJECT, name=name)


def make_vendor(name="Vendor"):
    return Entity.create(EntityType.PERSON, name=name, is_vendor=True)


def make_client(name="Client"):
    return Entity.create(EntityType.PROJECT, name=name, is_client=True)


def link_vendor(project_entity, vendor_entity):
    Stakeholder(
        parent=project_entity,
        target=vendor_entity,
        role=StakeholderRole.VENDOR,
        active=True,
    ).save()


def link_client(project_entity, client_entity):
    Stakeholder(
        parent=project_entity,
        target=client_entity,
        role=StakeholderRole.CLIENT,
        active=True,
    ).save()


def make_purchase_op(
    project_entity, vendor_entity, officer, amount=Decimal("1000.00")
):
    return PurchaseOperation.objects.create(
        source=project_entity,
        destination=vendor_entity,
        amount=amount,
        operation_type=OperationType.PURCHASE,
        date=date.today(),
        officer=officer,
    )


def make_sale_op(client_entity, project_entity, officer, amount=Decimal("1000.00")):
    return SaleOperation.objects.create(
        source=client_entity,
        destination=project_entity,
        amount=amount,
        operation_type=OperationType.SALE,
        date=date.today(),
        officer=officer,
    )


def make_product_template(name="Cattle"):
    return ProductTemplate.objects.create(
        name=name,
        nature=ProductTemplate.Nature.ANIMAL,
        tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
        default_unit="Head",
    )


def make_commodity_template(name="Feed Mix"):
    return ProductTemplate.objects.create(
        name=name,
        nature=ProductTemplate.Nature.FEED,
        sub_category="Feed",
        tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
        default_unit="Kg",
        minimum_quantity=Decimal("0.01"),
    )


def make_invoice_with_item(operation, template, quantity, unit_price):
    return InvoiceItem.objects.create(
        operation=operation,
        product_template=template,
        quantity=quantity,
        unit_price=unit_price,
    )


def make_product_for_item(template, item, unit_price, quantity=1):
    product = Product.objects.create(
        product_template=template, unit_price=unit_price, quantity=quantity
    )
    product.invoice_items.add(item)
    return product


def make_item_adj(
    operation,
    adj_type,
    officer,
    invoice_item,
    reason="",
    date_value=None,
    **kwargs,
):
    row = InvoiceItemAdjustment(
        operation=operation,
        invoice_item=invoice_item,
        type=adj_type,
        reason=reason,
        date=date_value or date.today(),
        officer=officer,
        **kwargs,
    )
    row.full_clean()
    row.save()
    return row
