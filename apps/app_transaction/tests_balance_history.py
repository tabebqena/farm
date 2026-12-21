"""Tests for balance-history series and SVG geometry."""

from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CorrectionOperation
from apps.app_operation.tests.base import make_officer
from apps.app_transaction.balance_history import (
    BalanceHistory,
    BalancePoint,
    build_balance_chart,
    load_balance_history,
)
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType


class BalanceHistoryTests(TestCase):
    def setUp(self):
        self.officer = make_officer()
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = Entity.create(EntityType.PROJECT, "History Project")
        self.day1 = date(2026, 6, 1)
        self.day2 = date(2026, 6, 2)
        self.day3 = date(2026, 6, 3)
        self.day4 = date(2026, 6, 4)
        self.day5 = date(2026, 6, 5)
        self.project.start_date = self.day1 - timedelta(days=1)
        self.project.save()

    def _correction(self, amount, day, *, debit=False):
        if debit:
            source, destination = self.project, self.system
            operation_type = OperationType.CORRECTION_DEBIT
        else:
            source, destination = self.system, self.project
            operation_type = OperationType.CORRECTION_CREDIT
        operation = CorrectionOperation(
            source=source,
            destination=destination,
            amount=amount,
            operation_type=operation_type,
            date=day,
            description="Test correction",
            officer=self.officer,
        )
        operation.save()
        return operation

    def _payment_transaction(self, operation):
        return operation.get_all_transactions().get(
            type__in=TransactionType.payment_types()
        )

    def test_loads_one_query_groups_by_day_and_reconciles_balance_at(self):
        self._correction(Decimal("1000.00"), self.day1)
        self._correction(Decimal("500.00"), self.day1)
        self._correction(Decimal("200.00"), self.day2, debit=True)

        with CaptureQueriesContext(connection) as queries:
            history = load_balance_history(self.project, end=self.day4)

        self.assertEqual(len(queries), 1)
        self.assertEqual(history.start_date, self.day1)
        self.assertEqual(history.end_date, self.day4)
        self.assertEqual(history.opening_balance, Decimal("0.0000"))
        self.assertEqual(
            [(point.date, point.delta, point.balance) for point in history.points],
            [
                (self.day1, Decimal("1500.0000"), Decimal("1500.0000")),
                (self.day2, Decimal("-200.0000"), Decimal("1300.0000")),
            ],
        )
        self.assertEqual(history.closing_balance, Decimal("1300.0000"))
        self.assertEqual(history.closing_balance, self.project.balance_at(self.day4))
        self.assertEqual(
            history.points[-1].balance, self.project.balance_at(history.end_date)
        )

    def test_start_collapses_earlier_activity_into_opening_balance(self):
        self._correction(Decimal("1000.00"), self.day1)
        self._correction(Decimal("200.00"), self.day3, debit=True)

        history = load_balance_history(
            self.project, start=self.day2, end=self.day4
        )

        self.assertEqual(history.start_date, self.day2)
        self.assertEqual(history.opening_balance, Decimal("1000.0000"))
        self.assertEqual(len(history.points), 1)
        point = history.points[0]
        self.assertEqual(point.date, self.day3)
        self.assertEqual(point.delta, Decimal("-200.0000"))
        self.assertEqual(point.balance, Decimal("800.0000"))
        self.assertEqual(history.closing_balance, self.project.balance_at(self.day4))

    def test_transactions_after_end_are_excluded(self):
        self._correction(Decimal("1000.00"), self.day1)
        self._correction(Decimal("300.00"), self.day5, debit=True)

        history = load_balance_history(self.project, end=self.day3)

        self.assertEqual(history.closing_balance, Decimal("1000.0000"))
        self.assertEqual(history.closing_balance, self.project.balance_at(self.day3))
        self.assertEqual([point.date for point in history.points], [self.day1])

    def test_reversal_is_counted_on_its_own_date(self):
        operation = self._correction(Decimal("1000.00"), self.day1)
        original = self._payment_transaction(operation)
        Transaction.objects.create(
            source=original.target,
            target=original.source,
            type=original.type,
            amount=original.amount,
            officer=self.officer,
            description="Test reversal",
            date=self.day2,
            content_type_id=original.content_type_id,
            object_id=original.object_id,
            reversal_of=original,
        )

        history = load_balance_history(self.project, end=self.day3)

        self.assertEqual(
            [(point.date, point.balance) for point in history.points],
            [
                (self.day1, Decimal("1000.0000")),
                (self.day2, Decimal("0.0000")),
            ],
        )
        self.assertEqual(history.closing_balance, self.project.balance_at(self.day3))

    def test_groups_by_cairo_business_date(self):
        # 22:30 UTC is 00:30 on the next day in Cairo.
        other = Entity.create(EntityType.PROJECT, "Document Project")
        other.start_date = self.day1 - timedelta(days=1)
        other.save()
        operation = CorrectionOperation(
            source=self.system,
            destination=other,
            amount=Decimal("50.00"),
            operation_type=OperationType.CORRECTION_CREDIT,
            date=self.day1,
            description="Document source",
            officer=self.officer,
        )
        operation.save()
        template_tx = self._payment_transaction(operation)
        Transaction.objects.create(
            source=self.system,
            target=self.project,
            type=TransactionType.CORRECTION_CREDIT_PAYMENT,
            amount=Decimal("75.00"),
            officer=self.officer,
            description="Late UTC movement",
            date=datetime(2026, 6, 1, 22, 30, tzinfo=dt_timezone.utc),
            content_type_id=template_tx.content_type_id,
            object_id=template_tx.object_id,
        )

        history = load_balance_history(self.project, end=self.day3)

        self.assertEqual(len(history.points), 1)
        self.assertEqual(history.points[0].date, self.day2)
        self.assertEqual(history.points[0].balance, Decimal("75.0000"))

    def test_empty_history_and_invalid_range(self):
        with CaptureQueriesContext(connection) as queries:
            history = load_balance_history(
                self.project, start=self.day2, end=self.day2
            )

        self.assertEqual(len(queries), 1)
        self.assertEqual(history.points, ())
        self.assertEqual(history.opening_balance, Decimal("0.0000"))
        self.assertEqual(history.closing_balance, Decimal("0.0000"))
        self.assertEqual(history.closing_balance, self.project.balance_at(self.day2))

        with self.assertRaises(ValueError):
            load_balance_history(self.project, start=self.day3, end=self.day2)


class BalanceChartGeometryTests(TestCase):
    def test_step_path_points_ticks_and_zero_line(self):
        start = date(2026, 6, 1)
        end = date(2026, 6, 5)
        history = BalanceHistory(
            start_date=start,
            end_date=end,
            opening_balance=Decimal("100.00"),
            closing_balance=Decimal("-50.00"),
            points=(
                BalancePoint(
                    date=date(2026, 6, 2),
                    delta=Decimal("-150.00"),
                    balance=Decimal("-50.00"),
                ),
            ),
        )

        chart = build_balance_chart(history)

        self.assertEqual(chart.width, 720)
        self.assertEqual(chart.height, 240)
        self.assertEqual(len(chart.points), 1)
        self.assertAlmostEqual(chart.points[0].x, chart.plot_left + (
            chart.plot_right - chart.plot_left
        ) / 4)
        self.assertTrue(
            chart.plot_top <= chart.points[0].y <= chart.plot_bottom
        )
        self.assertTrue(chart.line_path.startswith("M "))
        self.assertEqual(chart.line_path.count("L "), 3)
        # One horizontal hold before the drop and one vertical drop.
        self.assertEqual(chart.points[0].balance, Decimal("-50.00"))
        self.assertIsNotNone(chart.zero_y)
        self.assertTrue(any(tick.value == 0 for tick in chart.y_ticks))
        self.assertEqual(chart.x_ticks[0].date, start)
        self.assertEqual(chart.x_ticks[-1].date, end)
        self.assertEqual(
            [tick.x for tick in chart.x_ticks],
            sorted(tick.x for tick in chart.x_ticks),
        )
        self.assertEqual(
            [tick.value for tick in chart.y_ticks],
            sorted(tick.value for tick in chart.y_ticks),
        )

    def test_flat_single_day_chart_has_readable_span(self):
        day = date(2026, 6, 1)
        history = BalanceHistory(
            start_date=day,
            end_date=day,
            opening_balance=Decimal("0.00"),
            closing_balance=Decimal("0.00"),
            points=(),
        )

        chart = build_balance_chart(history)

        self.assertEqual(chart.line_path.count("L "), 1)
        self.assertEqual(len(chart.x_ticks), 2)
        self.assertGreater(chart.x_ticks[1].x, chart.x_ticks[0].x)
        self.assertIsNotNone(chart.zero_y)

    def test_invalid_dimensions_are_rejected(self):
        day = date(2026, 6, 1)
        history = BalanceHistory(day, day, Decimal("0"), Decimal("0"), ())
        with self.assertRaises(ValueError):
            build_balance_chart(history, width=60, margin_left=56, margin_right=16)
