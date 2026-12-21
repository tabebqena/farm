"""Entity fund-balance history and SVG chart geometry.

The loader reads every payment transaction touching an entity up to the end
date in a single query, groups the signed movements by Cairo business date and
turns them into a cumulative balance series. Opening and closing balances use
the same rules as :meth:`Entity.balance_at`, so the closing balance reconciles
with that method.

The SVG builder is pure: it takes a :class:`BalanceHistory` and returns
step-line path coordinates, point positions and axis ticks. Callers format the
tick values (dates/money) and render the markup.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from django.db.models import Q

from apps.app_base.dates import as_business_date, business_today, end_of_day
from apps.app_base.money import quantize_money
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType

ZERO = Decimal("0")


@dataclass(frozen=True)
class BalancePoint:
    """Net movement on one business date and the balance after it."""

    date: date
    delta: Decimal
    balance: Decimal


@dataclass(frozen=True)
class BalanceHistory:
    """Cumulative fund balance over a date range.

    ``opening_balance`` is the balance before ``start_date``. ``points`` holds
    only dates with movement inside the range. ``closing_balance`` is the
    balance at the end of ``end_date``.
    """

    start_date: date
    end_date: date
    opening_balance: Decimal
    closing_balance: Decimal
    points: tuple[BalancePoint, ...]


@dataclass(frozen=True)
class BalanceChartPoint:
    """A movement point positioned in SVG coordinates."""

    date: date
    delta: Decimal
    balance: Decimal
    x: float
    y: float


@dataclass(frozen=True)
class BalanceChartXTick:
    """An x-axis tick on a business date."""

    date: date
    x: float


@dataclass(frozen=True)
class BalanceChartYTick:
    """A y-axis tick at a balance value."""

    value: Decimal
    y: float


@dataclass(frozen=True)
class BalanceChartGeometry:
    """SVG geometry for a step-line balance chart."""

    width: int
    height: int
    plot_left: float
    plot_right: float
    plot_top: float
    plot_bottom: float
    y_label_x: float
    x_label_y: float
    line_path: str
    points: tuple[BalanceChartPoint, ...]
    x_ticks: tuple[BalanceChartXTick, ...]
    y_ticks: tuple[BalanceChartYTick, ...]
    zero_y: float | None


def load_balance_history(entity, *, start=None, end=None) -> BalanceHistory:
    """Load an entity's fund-balance series in one query.

    Only cash-movement types are counted, with the sign convention used by
    :meth:`Entity.balance_at` (incoming adds, outgoing subtracts). Reversal
    rows are included on their own dates. Transactions after ``end`` are
    excluded, so ``closing_balance`` equals ``entity.balance_at(end)``.

    Without ``start`` the series begins on the first activity date (or ends on
    ``end`` when there is no activity). With ``start``, earlier activity is
    collapsed into ``opening_balance``.
    """
    end_date = as_business_date(end) if end is not None else business_today()
    start_date = as_business_date(start) if start is not None else None
    if start_date is not None and start_date > end_date:
        raise ValueError("start must not be after end")

    entity_pk = entity.pk
    rows = (
        Transaction.objects.filter(
            Q(source_id=entity_pk) | Q(target_id=entity_pk),
            type__in=TransactionType.payment_types(),
            date__lte=end_of_day(end_date),
        ).values_list("date", "amount", "source_id", "target_id")
    )

    daily: dict[date, Decimal] = {}
    for when, amount, source_id, target_id in rows:
        delta = ZERO
        if target_id == entity_pk:
            delta += amount
        if source_id == entity_pk:
            delta -= amount
        if delta == ZERO:
            continue
        day = as_business_date(when)
        daily[day] = daily.get(day, ZERO) + delta

    days = sorted(daily)
    if start_date is None:
        effective_start = days[0] if days else end_date
        opening = ZERO
        range_days = days
    else:
        effective_start = start_date
        opening = sum((daily[day] for day in days if day < start_date), ZERO)
        range_days = [day for day in days if day >= start_date]

    opening = quantize_money(opening)
    running = opening
    points = []
    for day in range_days:
        delta = quantize_money(daily[day])
        running = quantize_money(running + delta)
        points.append(BalancePoint(date=day, delta=delta, balance=running))

    return BalanceHistory(
        start_date=effective_start,
        end_date=end_date,
        opening_balance=opening,
        closing_balance=running,
        points=tuple(points),
    )


def build_balance_chart(
    history: BalanceHistory,
    *,
    width: int = 720,
    height: int = 240,
    margin_left: int = 56,
    margin_right: int = 16,
    margin_top: int = 16,
    margin_bottom: int = 28,
) -> BalanceChartGeometry:
    """Build responsive-ready SVG geometry for a balance history.

    The line is a step-after path: the old balance holds up to each movement
    date, then changes vertically on that date and stays flat until the next
    movement. Dates are placed on a true time axis, not evenly by point index.
    """
    plot_left = float(margin_left)
    plot_right = float(width - margin_right)
    plot_top = float(margin_top)
    plot_bottom = float(height - margin_bottom)
    if plot_right <= plot_left or plot_bottom <= plot_top:
        raise ValueError("chart margins leave no plotting area")

    domain_start = history.start_date
    domain_end = history.end_date
    if domain_start >= domain_end:
        # A one-day range still gets a readable horizontal span.
        domain_start = domain_end - timedelta(days=1)
    span_days = (domain_end - domain_start).days
    plot_width = plot_right - plot_left
    plot_height = plot_bottom - plot_top

    def x_of(day: date) -> float:
        return plot_left + ((day - domain_start).days / span_days) * plot_width

    values = [history.opening_balance, history.closing_balance]
    values.extend(point.balance for point in history.points)
    y_min, y_max = _nice_bounds(min(values), max(values))

    def y_of(value: Decimal) -> float:
        fraction = (value - y_min) / (y_max - y_min)
        return plot_bottom - float(fraction) * plot_height

    step = _nice_step((y_max - y_min) / Decimal("4"))
    tick_count = int((y_max - y_min) / step) + 1
    y_ticks = tuple(
        BalanceChartYTick(value=y_min + step * index, y=y_of(y_min + step * index))
        for index in range(tick_count)
    )
    zero_y = y_of(ZERO) if y_min <= ZERO <= y_max else None

    points = tuple(
        BalanceChartPoint(
            date=point.date,
            delta=point.delta,
            balance=point.balance,
            x=x_of(point.date),
            y=y_of(point.balance),
        )
        for point in history.points
    )

    x_start = x_of(domain_start)
    x_end = x_of(domain_end)
    path = [f"M {_format_coord(x_start)} {_format_coord(y_of(history.opening_balance))}"]
    previous_balance = history.opening_balance
    for point in points:
        path.append(f"L {_format_coord(point.x)} {_format_coord(y_of(previous_balance))}")
        path.append(f"L {_format_coord(point.x)} {_format_coord(point.y)}")
        previous_balance = point.balance
    path.append(f"L {_format_coord(x_end)} {_format_coord(y_of(previous_balance))}")

    tick_days = min(5, span_days + 1)
    x_ticks = []
    seen_dates = set()
    for index in range(tick_days):
        offset = round(span_days * index / (tick_days - 1))
        tick_date = domain_start + timedelta(days=offset)
        if tick_date in seen_dates:
            continue
        seen_dates.add(tick_date)
        x_ticks.append(BalanceChartXTick(date=tick_date, x=x_of(tick_date)))

    return BalanceChartGeometry(
        width=width,
        height=height,
        plot_left=plot_left,
        plot_right=plot_right,
        plot_top=plot_top,
        plot_bottom=plot_bottom,
        y_label_x=plot_left - 8,
        x_label_y=plot_bottom + 20,
        line_path=" ".join(path),
        points=points,
        x_ticks=tuple(x_ticks),
        y_ticks=y_ticks,
        zero_y=zero_y,
    )


def _nice_bounds(low: Decimal, high: Decimal) -> tuple[Decimal, Decimal]:
    """Pad the value range and snap it to whole nice-axis steps."""
    if low == high:
        if low == ZERO:
            low, high = Decimal("-1"), Decimal("1")
        else:
            padding = max(abs(low) * Decimal("0.1"), Decimal("1"))
            low -= padding
            high += padding
    else:
        padding = (high - low) * Decimal("0.1")
        low -= padding
        high += padding

    step = _nice_step((high - low) / Decimal("4"))
    lower = (low / step).to_integral_value(rounding=ROUND_FLOOR) * step
    upper = (high / step).to_integral_value(rounding=ROUND_CEILING) * step
    return lower, upper


def _nice_step(raw_step: Decimal) -> Decimal:
    """Round a step up to 1, 2, 5 or 10 times a power of ten."""
    power = Decimal(1).scaleb(raw_step.adjusted())
    fraction = raw_step / power
    if fraction <= 1:
        return power
    if fraction <= 2:
        return Decimal(2) * power
    if fraction <= 5:
        return Decimal(5) * power
    return Decimal(10) * power


def _format_coord(value: float) -> str:
    """Format an SVG coordinate without negative zero."""
    text = f"{value:.2f}"
    return "0.00" if text == "-0.00" else text
