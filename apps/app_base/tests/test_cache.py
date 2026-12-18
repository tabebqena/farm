"""Tests for :mod:`apps.app_base.cache` and its ledger invalidation.

The helper tests run against a real (locmem) backend via
``override_settings(CACHES=...)`` — the test settings otherwise use the
dummy backend so cached values can never leak between tests. The
integration tests prove the end-to-end contract: a committed ledger
write invalidates cached balances/statements, an uncommitted one (the
``TestCase`` default) does not.
"""

from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models.signals import post_delete
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.app_base.cache import (
    LEDGER_NAMESPACE,
    bump_generation,
    bump_ledger_generation,
    get_or_set,
    ledger_generation,
    make_key,
)
from apps.app_entity.models import Entity
from apps.app_inventory.tests.general import (
    make_person_entity,
    make_project_entity,
    make_user,
)
from apps.app_report import reporting
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType

from .general import make_entity

LOCMEM_CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
}
GENERATION_KEY = f"farm:{LEDGER_NAMESPACE}:generation"
User = get_user_model()


@override_settings(CACHES=LOCMEM_CACHES)
class CacheHelperTests(SimpleTestCase):
    """``get_or_set`` / generation mechanics against a real backend."""

    def setUp(self):
        cache.clear()

    def test_producer_runs_once(self):
        calls = []

        def produce():
            calls.append(1)
            return Decimal("42.00")

        first = get_or_set("ledger", ("answer",), produce)
        second = get_or_set("ledger", ("answer",), produce)
        self.assertEqual(first, Decimal("42.00"))
        self.assertEqual(second, Decimal("42.00"))
        self.assertEqual(len(calls), 1)

    def test_different_parts_are_different_entries(self):
        calls = []
        get_or_set("ledger", ("a", 1), lambda: calls.append("a") or 1)
        get_or_set("ledger", ("a", 2), lambda: calls.append("b") or 2)
        self.assertEqual(calls, ["a", "b"])

    def test_explicit_timeout_is_accepted(self):
        calls = []
        produce = lambda: calls.append(1) or "value"  # noqa: E731
        self.assertEqual(get_or_set("ledger", ("t",), produce, timeout=60), "value")
        self.assertEqual(get_or_set("ledger", ("t",), produce, timeout=60), "value")
        self.assertEqual(len(calls), 1)

    def test_none_result_is_never_stored(self):
        calls = []
        produce = lambda: calls.append(1) or None  # noqa: E731
        self.assertIsNone(get_or_set("ledger", ("none",), produce))
        self.assertIsNone(get_or_set("ledger", ("none",), produce))
        self.assertEqual(len(calls), 2)

    def test_bump_generation_orphans_previous_entries(self):
        calls = []
        produce = lambda: calls.append(1) or len(calls)  # noqa: E731
        self.assertEqual(get_or_set("ledger", ("counter",), produce), 1)
        bump_generation()
        self.assertEqual(get_or_set("ledger", ("counter",), produce), 2)

    def test_generation_starts_at_zero_then_increments(self):
        self.assertEqual(ledger_generation(), 0)
        bump_generation()  # missing key: ValueError path initializes it
        self.assertEqual(ledger_generation(), 1)
        bump_generation()  # existing key: incr path
        self.assertEqual(ledger_generation(), 2)

    def test_bump_ledger_generation_increments_ledger_namespace(self):
        bump_ledger_generation()
        self.assertEqual(ledger_generation(), 1)
        self.assertEqual(ledger_generation("other"), 0)

    def test_non_integer_generation_reads_as_zero(self):
        cache.set(GENERATION_KEY, "junk", timeout=None)
        self.assertEqual(ledger_generation(), 0)
        cache.set(GENERATION_KEY, True, timeout=None)
        self.assertEqual(ledger_generation(), 0)

    def test_make_key_changes_with_generation(self):
        before = make_key("ledger", "entity", 1)
        bump_generation()
        self.assertNotEqual(before, make_key("ledger", "entity", 1))


class CacheFailureToleranceTests(SimpleTestCase):
    """A broken cache backend must degrade to plain computation."""

    def test_read_failure_behaves_as_miss(self):
        fake = mock.MagicMock()
        fake.get.side_effect = RuntimeError("backend down")
        calls = []
        with mock.patch("apps.app_base.cache.cache", fake):
            value = get_or_set(
                "ledger", ("x",), lambda: calls.append(1) or 42
            )
        self.assertEqual(value, 42)
        self.assertEqual(len(calls), 1)

    def test_generation_read_failure_returns_zero(self):
        fake = mock.MagicMock()
        fake.get.side_effect = RuntimeError("backend down")
        with mock.patch("apps.app_base.cache.cache", fake):
            self.assertEqual(ledger_generation(), 0)

    def test_write_failure_is_ignored(self):
        fake = mock.MagicMock()
        fake.get.return_value = None
        fake.set.side_effect = RuntimeError("backend down")
        with mock.patch("apps.app_base.cache.cache", fake):
            value = get_or_set("ledger", ("x",), lambda: "computed")
        self.assertEqual(value, "computed")

    def test_bump_failure_is_ignored(self):
        fake = mock.MagicMock()
        fake.incr.side_effect = RuntimeError("backend down")
        with mock.patch("apps.app_base.cache.cache", fake):
            bump_generation()  # must not raise


@override_settings(CACHES=LOCMEM_CACHES)
class LedgerInvalidationTests(TestCase):
    """Ledger writes bump the generation on-commit; other writes do not."""

    def setUp(self):
        cache.clear()

    def test_entity_save_bumps_generation_on_commit(self):
        entity = make_entity("Cache Entity")
        before = ledger_generation()
        with self.captureOnCommitCallbacks(execute=True):
            entity.name = "Renamed Entity"
            entity.save()
        self.assertEqual(ledger_generation(), before + 1)

    def test_non_ledger_save_does_not_bump(self):
        before = ledger_generation()
        with self.captureOnCommitCallbacks(execute=True):
            User.objects.create_user(username="plain_user", password="x")
        self.assertEqual(ledger_generation(), before)

    def test_hard_delete_signal_bumps_generation(self):
        entity = make_entity("Doomed Entity")
        before = ledger_generation()
        with self.captureOnCommitCallbacks(execute=True):
            post_delete.send(sender=Entity, instance=entity)
        self.assertEqual(ledger_generation(), before + 1)

    def test_hard_delete_signal_ignores_non_ledger_models(self):
        user = User.objects.create_user(username="plain_user2", password="x")
        before = ledger_generation()
        with self.captureOnCommitCallbacks(execute=True):
            post_delete.send(sender=User, instance=user)
        self.assertEqual(ledger_generation(), before)


@override_settings(CACHES=LOCMEM_CACHES)
class CachedAggregateTests(TestCase):
    """End-to-end: computed once, cached, refreshed by a committed write."""

    @classmethod
    def setUpTestData(cls):
        cls.officer = make_user(username="cache_officer", is_staff=True)
        cls.project = make_project_entity("Cache Project")
        cls.person = make_person_entity("Cache Person")
        cls.client_entity = make_person_entity("Cache Client", is_client=True)

    def setUp(self):
        cache.clear()

    def _tx(self, source, target, tx_type, amount):
        return Transaction.objects.create(
            source=source,
            target=target,
            type=tx_type,
            amount=Decimal(str(amount)),
            officer=self.officer,
            description="cache test tx",
            date=timezone.now(),
            document=self.project,
        )

    def test_balance_at_second_call_hits_cache(self):
        self._tx(self.project, self.person, TransactionType.SALE_COLLECTION, "30.00")
        with self.assertNumQueries(2):
            first = self.person.balance_at(date.today())
        with self.assertNumQueries(0):
            second = self.person.balance_at(date.today())
        self.assertEqual(first, Decimal("30.00"))
        self.assertEqual(second, first)

    def test_balance_at_refreshes_after_committed_write(self):
        self.assertEqual(self.person.balance_at(date.today()), Decimal("0.00"))
        with self.captureOnCommitCallbacks(execute=True):
            self._tx(
                self.project, self.person, TransactionType.SALE_COLLECTION, "30.00"
            )
        self.assertEqual(self.person.balance_at(date.today()), Decimal("30.00"))

    def test_income_statement_second_call_hits_cache(self):
        self._tx(self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "100.00")
        # Four bucket aggregates (income / income-decrease / costs /
        # costs-decrease are summed on separate sides).
        with self.assertNumQueries(4):
            first = reporting.income_statement(self.project)
        with self.assertNumQueries(0):
            second = reporting.income_statement(self.project)
        self.assertEqual(first, second)
        # Enum keys survive the pickle round-trip through the cache.
        self.assertEqual(
            second["income"][TransactionType.SALE_ISSUANCE], Decimal("100.00")
        )

    def test_income_statement_refreshes_after_committed_write(self):
        self.assertEqual(
            reporting.income_statement(self.project)["net"], Decimal("0.00")
        )
        with self.captureOnCommitCallbacks(execute=True):
            self._tx(
                self.client_entity, self.project, TransactionType.SALE_ISSUANCE, "50.00"
            )
        self.assertEqual(
            reporting.income_statement(self.project)["net"], Decimal("50.00")
        )

    def test_basic_numbers_cached_labels_are_plain_strings(self):
        self._tx(self.project, self.person, TransactionType.PURCHASE_ISSUANCE, "60.00")
        first = reporting.basic_numbers(self.project)
        with self.assertNumQueries(0):
            second = reporting.basic_numbers(self.project)
        self.assertEqual(first, second)
        labels = [c["label"] for c in second["payables"]["components"]]
        self.assertIn("Suppliers", labels)
        # Lazy gettext proxies were resolved to plain str before caching.
        self.assertTrue(all(type(label) is str for label in labels))
