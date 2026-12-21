"""Shared fixtures for the accounting-adjustment tests."""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from apps.app_adjustment.models import Adjustment
from apps.app_entity.models import Entity, EntityType
from apps.app_operation.tests.helpers import (
    inject_project,
    make_client_entity,
    make_client_stakeholder,
    make_expense_op,
    make_officer,
    make_person_entity,
    make_project_entity,
    make_purchase_op,
    make_sale_op,
    make_vendor_project_entity,
    make_vendor_stakeholder,
)


def _make_adjustment(operation, adj_type, officer, amount=Decimal("100.00"), reason=""):
    adj = Adjustment(
        operation=operation,
        type=adj_type,
        amount=amount,
        reason=reason,
        date=date.today(),
        officer=officer,
    )
    adj.save()
    return adj


_make_officer = make_officer
_make_project_entity = make_project_entity
_make_person_entity = make_person_entity
_make_vendor_entity = make_vendor_project_entity
_make_client_entity = make_client_entity
_make_vendor_stakeholder = make_vendor_stakeholder
_make_client_stakeholder = make_client_stakeholder
_inject_project = inject_project
_make_purchase_op = make_purchase_op
_make_sale_op = make_sale_op
_make_expense_op = make_expense_op


class AdjustmentTestBase(TestCase):
    """Canonical adjustment world: system, officer, funded project, vendor, op."""

    def setUp(self):
        self.system_entity = Entity.create(EntityType.SYSTEM)
        self.officer = _make_officer()
        self.project_entity = _make_project_entity("Test Farm")
        _inject_project(
            self.system_entity,
            self.project_entity,
            Decimal("5000.00"),
            self.officer,
        )
        self.vendor_entity = _make_vendor_entity("Vendor Ltd")
        _make_vendor_stakeholder(self.project_entity, self.vendor_entity)
        self.op = _make_purchase_op(
            self.project_entity, self.vendor_entity, self.officer
        )
