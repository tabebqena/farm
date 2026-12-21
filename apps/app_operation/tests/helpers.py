"""Shared fixtures for operation tests.

Canonical implementations of helpers that were copy-pasted across the
operation test modules. Tests import the names they need from here (often
aliased to keep their local naming).
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model

from apps.app_entity.models import (
    Entity,
    EntityType,
    Stakeholder,
    StakeholderRole,
)
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    CorrectionOperation,
    ExpenseOperation,
    PurchaseOperation,
    SaleOperation,
)
from apps.app_operation.tests.base import (
    inject_person_fund as _inject,
    inject_project_fund as _inject_project_cash,
    make_officer,
    make_stakeholder,
)

User = get_user_model()


def make_project_entity(name="Test Project"):
    return Entity.create(EntityType.PROJECT, name=name)


def make_person_entity(name):
    return Entity.create(EntityType.PERSON, name=name)


def make_client_entity(name):
    return Entity.create(EntityType.PERSON, name=name, is_client=True)


def make_vendor_entity(name):
    return Entity.create(EntityType.PERSON, name=name, is_vendor=True)


def make_vendor_project_entity(name):
    return Entity.create(EntityType.PROJECT, name=name, is_vendor=True)


def make_world_entity():
    return Entity.create(EntityType.WORLD)


def make_system_entity():
    return Entity.create(EntityType.SYSTEM)


def make_internal_person(name):
    return Entity.create(EntityType.PERSON, name=name, is_internal=True)


def make_internal_project(name):
    return Entity.create(EntityType.PROJECT, name=name, is_internal=True)


def make_project(name="Test Project"):
    return Entity.create(EntityType.PROJECT, name=name)


def make_wizard_client(name="Test Client"):
    return make_client_entity(name)


def make_vendor_stakeholder(project_entity, vendor_entity, active=True):
    sh = Stakeholder(
        parent=project_entity,
        target=vendor_entity,
        role=StakeholderRole.VENDOR,
        active=active,
    )
    sh.save()
    return sh


def make_client_stakeholder(project_entity, client_entity, active=True):
    sh = Stakeholder(
        parent=project_entity,
        target=client_entity,
        role=StakeholderRole.CLIENT,
        active=active,
    )
    sh.save()
    return sh


def link_client_to_project(project, client):
    """Create client stakeholder relationship."""
    return Stakeholder.objects.create(
        parent=project,
        target=client,
        role=StakeholderRole.CLIENT,
        active=True,
    )


def inject_project(system_entity, dest_entity, amount, officer_user):
    """Seed a Project entity's fund via CapitalGain."""
    CapitalValuationOperation(
        source=system_entity,
        destination=dest_entity,
        amount=amount,
        operation_type=OperationType.CAPITAL_GAIN,
        date=date.today(),
        description="Seed project balance",
        officer=officer_user,
    ).save()


def inject_project_cash(system_entity, dest_entity, amount, officer_user):
    """Seed a Project entity's fund with spendable cash via CorrectionCredit."""
    CorrectionOperation(
        source=system_entity,
        destination=dest_entity,
        amount=amount,
        operation_type=OperationType.CORRECTION_CREDIT,
        date=date.today(),
        description="Seed project balance",
        officer=officer_user,
    ).save()


def seed_balance(system_entity, project_entity, officer_user, amount):
    """Give a project fund some balance via a CapitalGain."""
    CapitalValuationOperation(
        source=system_entity,
        destination=project_entity,
        amount=amount,
        operation_type=OperationType.CAPITAL_GAIN,
        date=date.today(),
        description="Seed balance",
        officer=officer_user,
    ).save()


def seed_client_fund(world_entity, client_entity, amount, officer):
    """Seed a Client entity's fund via CashInjection so collections can deduct."""
    from apps.app_operation.models.proxies import CashInjectionOperation

    CashInjectionOperation(
        source=world_entity,
        destination=client_entity,
        amount=amount,
        operation_type=OperationType.CASH_INJECTION,
        date=date.today(),
        description="Seed client balance",
        officer=officer,
    ).save()


def make_purchase_op(
    project_entity, vendor_entity, officer_user, amount=Decimal("1000.00")
):
    op = PurchaseOperation(
        source=project_entity,
        destination=vendor_entity,
        amount=amount,
        operation_type=OperationType.PURCHASE,
        date=date.today(),
        description="Test purchase",
        officer=officer_user,
    )
    op.save()
    return op


def make_sale_op(
    client_entity, project_entity, officer_user, amount=Decimal("1000.00")
):
    op = SaleOperation(
        source=client_entity,
        destination=project_entity,
        amount=amount,
        operation_type=OperationType.SALE,
        date=date.today(),
        description="Test sale",
        officer=officer_user,
    )
    op.save()
    return op


def make_expense_op(
    project_entity, world_entity, officer_user, amount=Decimal("1000.00")
):
    cat, _ = FinancialCategory.objects.get_or_create(
        name="Veterinary Consultation",
        aspect="Medications",
    )
    op = ExpenseOperation(
        source=project_entity,
        destination=world_entity,
        amount=amount,
        operation_type=OperationType.EXPENSE,
        date=date.today(),
        description="Test expense",
        officer=officer_user,
        category=cat,
    )
    op.save()
    return op


def make_expense_category(
    parent_entity, name="Veterinary Consultation", aspect="Medications"
):
    cat, _ = FinancialCategory.objects.get_or_create(
        name=name,
        aspect=aspect,
    )
    FinancialCategoriesEntitiesRelations.objects.get_or_create(
        entity=parent_entity, category=cat, defaults={"max_limit": Decimal("0.00")}
    )
    return cat


def make_category(project, name="Fuel", aspect="Medications"):
    cat, _ = FinancialCategory.objects.get_or_create(name=name, aspect=aspect)
    FinancialCategoriesEntitiesRelations.objects.get_or_create(
        entity=project, category=cat, defaults={"max_limit": Decimal("0.00")}
    )
    return cat


def setup_sale_world(
    case,
    *,
    project_name="Farm Project",
    client_name="Big Buyer Corp",
    client_fund=Decimal("5000.00"),
):
    """Populate a test case with the canonical funded sale world."""
    case.system_entity = Entity.create(EntityType.SYSTEM)
    case.world_entity = Entity.create(EntityType.WORLD)
    case.officer = make_officer()
    case.project_entity = make_project_entity(project_name)
    case.client_entity = make_client_entity(client_name)
    seed_client_fund(
        case.world_entity, case.client_entity, client_fund, case.officer
    )
    make_client_stakeholder(case.project_entity, case.client_entity)


def setup_expense_world(case, *, project_name="Farm Project"):
    """Populate a test case with the canonical funded expense world."""
    case.system_entity = Entity.create(EntityType.SYSTEM)
    case.world_entity = make_world_entity()
    case.officer_user = make_officer()
    case.project_entity = make_project_entity(project_name)
    inject_project(
        case.system_entity,
        case.project_entity,
        Decimal("5000.00"),
        case.officer_user,
    )
    case.category = make_expense_category(case.project_entity)


def save_expense_operation(
    project_entity,
    world_entity,
    officer_user,
    category,
    amount=Decimal("1000.00"),
    **kwargs,
):
    defaults = dict(
        source=project_entity,
        destination=world_entity,
        amount=amount,
        operation_type=OperationType.EXPENSE,
        date=date.today(),
        description="Test expense",
        officer=officer_user,
        category=category,
    )
    defaults.update(kwargs)
    op = ExpenseOperation(**defaults)
    op.save()
    return op


def setup_purchase_world(case, *, project_name="Farm Project", cash=False):
    """Populate a test case with the canonical funded purchase world."""
    case.system_entity = Entity.create(EntityType.SYSTEM)
    case.officer_user = make_officer()
    case.project_entity = make_project_entity(project_name)
    seed = inject_project_cash if cash else inject_project
    seed(
        case.system_entity,
        case.project_entity,
        Decimal("5000.00"),
        case.officer_user,
    )
    case.vendor_entity = make_vendor_entity("Agri Supplies Ltd")
    make_vendor_stakeholder(case.project_entity, case.vendor_entity)


# ---------------------------------------------------------------------------
# Legacy aliases matching the local helper names used by existing test files
# ---------------------------------------------------------------------------

_make_officer = make_officer
_make_project_entity = make_project_entity
_make_person_entity = make_person_entity
_make_client_entity = make_client_entity
_make_vendor_entity = make_vendor_entity
_make_vendor_stakeholder = make_vendor_stakeholder
_make_client_stakeholder = make_client_stakeholder
_make_purchase_op = make_purchase_op
_make_sale_op = make_sale_op
_make_expense_op = make_expense_op
_make_project = make_project
_make_client = make_wizard_client
_link_client_to_project = link_client_to_project
_make_world_entity = make_world_entity
_make_system_entity = make_system_entity
_make_internal_person = make_internal_person
_make_internal_project = make_internal_project
_make_expense_category = make_expense_category
_seed_client_fund = seed_client_fund
_seed_balance = seed_balance
_inject_project = inject_project
_inject_project_cash = inject_project_cash
