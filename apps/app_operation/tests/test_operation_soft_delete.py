"""Restricted-delete behaviour for :class:`Operation`.

``Operation.delete()`` always raises (operations are reversal-only, plus the
grace-window ``hard_delete`` exception): it must never silently hard-delete
itself or orphan its GenericForeignKey ledger transactions. The grace path
removes the operation together with its transactions in one atomic batch.
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CorrectionOperation
from apps.app_transaction.models import Transaction

User = get_user_model()


class OperationRestrictedDeleteTests(TestCase):
    def setUp(self):
        self.officer = User.objects.create_user(
            username="officer", password="x", is_staff=True
        )
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = Entity.create(EntityType.PROJECT, name="Test Project")

    def _correction(self):
        op = CorrectionOperation(
            source=self.system,
            destination=self.project,
            amount=Decimal("10.00"),
            operation_type=OperationType.CORRECTION_CREDIT,
            date=date.today(),
            description="correction",
            officer=self.officer,
        )
        op.save()
        return op

    def test_delete_raises_and_transactions_stay_intact(self):
        op = self._correction()
        self.assertEqual(op.get_all_transactions().count(), 2)

        with self.assertRaises(ValidationError) as ctx:
            op.delete()
        self.assertIn("hard_delete", str(ctx.exception))

        self.assertEqual(op.get_all_transactions().count(), 2)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_queryset_delete_raises_and_nothing_deleted(self):
        from apps.app_operation.models.operation import Operation

        op = self._correction()
        with self.assertRaises(ValidationError):
            Operation.objects.filter(pk=op.pk).delete()
        self.assertTrue(Operation.objects.filter(pk=op.pk).exists())
        self.assertEqual(Transaction.objects.count(), 2)

    def test_grace_hard_delete_removes_linked_transactions_and_unblocks_entity(self):
        op = self._correction()
        op_pk, project_pk = op.pk, self.project.pk
        self.assertTrue(self.project.get_delete_blockers())

        self.assertTrue(op.hard_delete(officer=self.officer))

        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual(Entity.objects.filter(pk=project_pk).count(), 1)
        self.assertEqual(self.project.get_delete_blockers(), [])
        self.project.delete()
        self.assertFalse(Entity.objects.filter(pk=project_pk).exists())

    def test_reversal_mirror_transactions_do_not_block_grace_delete(self):
        from apps.app_operation.models.operation import Operation

        op = self._correction()
        issuance = op.get_all_transactions().get(
            type=op._issuance_transaction_type
        )
        # Document-reversal internal path (individual reversal of issuance
        # transactions is blocked by the 2.21.0 reversal policy).
        issuance._reverse_from_document(officer=self.officer)
        # The operation itself is not reversed (only its transaction is), so
        # the grace path may still run; mirror + original go together.
        self.assertEqual(op.get_all_transactions().count(), 3)
        op_pk = op.pk

        self.assertTrue(op.hard_delete(officer=self.officer))

        self.assertFalse(Operation.objects.filter(pk=op_pk).exists())
        self.assertEqual(Transaction.objects.count(), 0)
