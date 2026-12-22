"""Hard-delete audit persistence: DB_Event delete rows, failure aborts."""

from io import StringIO
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.app_audit.models import (
    ActionTrace,
    DB_Event,
    DBEventAction,
    SaveKind,
    SaveLog,
)
from apps.app_entity.models.category import FinancialCategory


def _category(name):
    return FinancialCategory.objects.create(name=name, aspect="EXPENSE")


class HardDeleteAuditFailureTests(TestCase):
    @override_settings(FARM_TRACKING_ENABLED=False)
    def test_delete_rows_written_even_when_tracking_disabled(self):
        category = _category("Unconditional")
        pk = category.pk
        category.delete()
        event = DB_Event.objects.get(
            action=DBEventAction.DELETE,
            model="financialcategory",
            object_id=str(pk),
        )
        self.assertEqual(event.old_state["name"], "Unconditional")

    def test_event_insert_failure_aborts_delete_with_validation_error(self):
        category = _category("Fragile")
        pk = category.pk
        with mock.patch(
            "apps.app_base.models.record_hard_delete_rows",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(ValidationError) as ctx:
                category.delete()
        self.assertIn("Audit write failed", str(ctx.exception))
        self.assertTrue(type(category).objects.filter(pk=pk).exists())
        self.assertEqual(
            DB_Event.objects.filter(action=DBEventAction.DELETE).count(), 0
        )


class PurgeLegacySaveLogProtectionTests(TestCase):
    """The legacy purge command still protects old hard_delete rows."""

    def setUp(self):
        self.purge_row = SaveLog.objects.create(
            app_label="app_entity",
            model="financialcategory",
            object_id="100",
            kind=SaveKind.HARD_DELETE,
            new_shape={"name": "Old"},
        )
        SaveLog.objects.create(
            app_label="app_entity",
            model="financialcategory",
            object_id="999",
            kind="create",
        )

    def _purge(self, **options):
        out = StringIO()
        call_command("purge_savelogs", stdout=out, **options)
        return out.getvalue()

    def test_default_purge_skips_hard_delete_rows(self):
        self._purge()
        self.assertTrue(SaveLog.objects.filter(pk=self.purge_row.pk).exists())
        self.assertFalse(
            SaveLog.objects.filter(kind="create", object_id="999").exists()
        )

    def test_include_hard_delete_flag_purges_them(self):
        self._purge(include_hard_delete=True)
        self.assertFalse(SaveLog.objects.exists())
