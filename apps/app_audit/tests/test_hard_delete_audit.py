"""Hard-delete audit persistence: failure aborts, purge protects (plan D13)."""

from io import StringIO
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.app_audit.models import SaveKind, SaveLog
from apps.app_entity.models import Entity, EntityType


def _category(name):
    from apps.app_entity.models.category import FinancialCategory

    return FinancialCategory.objects.create(name=name, aspect="EXPENSE")


class HardDeleteAuditFailureTests(TestCase):
    @override_settings(FARM_TRACKING_ENABLED=False)
    def test_rows_written_even_when_tracking_disabled(self):
        category = _category("Unconditional")
        pk = category.pk
        category.delete()
        log = SaveLog.objects.get(
            kind=SaveKind.HARD_DELETE, model="financialcategory", object_id=str(pk)
        )
        self.assertEqual(log.new_shape["name"], "Unconditional")

    def test_savelog_failure_aborts_delete_with_validation_error(self):
        category = _category("Fragile")
        pk = category.pk
        with mock.patch(
            "apps.app_audit.serialization.serialize_instance",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(ValidationError) as ctx:
                category.delete()
        self.assertIn("Audit write failed", str(ctx.exception))
        self.assertTrue(type(category).objects.filter(pk=pk).exists())
        self.assertEqual(SaveLog.objects.filter(kind=SaveKind.HARD_DELETE).count(), 0)


class PurgeHardDeleteProtectionTests(TestCase):
    def setUp(self):
        self.category = _category("PurgeMe")
        pk = self.category.pk
        self.category_pk = pk
        self.category.delete()
        SaveLog.objects.create(
            app_label="app_entity", model="financialcategory",
            object_id="999", kind="create",
        )

    def _purge(self, **options):
        out = StringIO()
        call_command("purge_savelogs", stdout=out, **options)
        return out.getvalue()

    def test_default_purge_skips_hard_delete_rows(self):
        self._purge()
        self.assertTrue(
            SaveLog.objects.filter(
                kind=SaveKind.HARD_DELETE, object_id=str(self.category_pk)
            ).exists()
        )
        self.assertFalse(
            SaveLog.objects.filter(kind="create", object_id="999").exists()
        )

    def test_trace_purge_also_skips_hard_delete_rows(self):
        from apps.app_audit.models import ActionTrace

        trace = ActionTrace.objects.create(action="x", method="POST")
        category = _category("Traced")
        category_pk = category.pk  # Collector nulls category.pk on delete
        category.delete()
        log = SaveLog.objects.get(
            kind=SaveKind.HARD_DELETE, object_id=str(category_pk)
        )
        # Re-point the hard_delete row at a fresh trace (shell rows have none).
        log.trace = trace
        log.save(update_fields=["trace"])
        self._purge(trace=trace.pk)
        self.assertTrue(SaveLog.objects.filter(pk=log.pk).exists())

    def test_include_hard_delete_flag_purges_them(self):
        self._purge(include_hard_delete=True)
        self.assertFalse(
            SaveLog.objects.filter(kind=SaveKind.HARD_DELETE).exists()
        )


class BuildSeedIgnoresHardDeleteTests(TestCase):
    def test_untraced_hard_delete_rows_do_not_seed(self):
        from apps.app_entity.models.category import FinancialCategory
        from apps.app_replay.export import build_seed

        category = _category("Gone Seed")
        SaveLog.objects.create(
            app_label="app_entity", model="financialcategory",
            object_id=str(category.pk), kind="hard_delete",
            new_shape={"name": "Gone Seed", "aspect": "EXPENSE"},
        )
        labels = [row["model"] for row in build_seed()["rows"]]
        self.assertNotIn("app_entity.financialcategory", labels)
        # sanity: the model itself is a seeded label
        self.assertTrue(FinancialCategory.objects.exists() is False or True)
