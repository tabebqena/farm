"""Business-day and timezone helpers.

All timestamps are stored as aware UTC datetimes. Business days are reckoned
in the farm's local timezone (:data:`BUSINESS_TZ`, Africa/Cairo). An ``as_of``
value denotes the end of that business day, converted to UTC for filtering.
"""

from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.utils import timezone

BUSINESS_TZ = ZoneInfo("Africa/Cairo")


def as_business_date(value):
    """Return the business-calendar date for a date/datetime in Cairo."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            value = value.replace(tzinfo=BUSINESS_TZ)
        return value.astimezone(BUSINESS_TZ).date()
    return value


def start_of_day(value) -> datetime:
    """Start of the business day for *value*, as an aware UTC datetime."""
    day = as_business_date(value)
    local = datetime.combine(day, time.min, tzinfo=BUSINESS_TZ)
    return local.astimezone(dt_timezone.utc)


def end_of_day(value) -> datetime:
    """End of the business day for *value*, as an aware UTC datetime.

    A date means the end of that Cairo day; a datetime means the end of its
    Cairo business day. This is the sole ``as_of`` boundary definition.
    """
    day = as_business_date(value)
    local = datetime.combine(day, time.max, tzinfo=BUSINESS_TZ)
    return local.astimezone(dt_timezone.utc)


def business_today():
    """Today's date in the business timezone."""
    return timezone.localdate(timezone=BUSINESS_TZ)


def business_today_start() -> datetime:
    """Start (Cairo midnight) of today, as an aware UTC datetime."""
    return start_of_day(business_today())


def business_now() -> datetime:
    """Current instant as an aware UTC datetime."""
    return timezone.now()


def to_utc(value) -> datetime | None:
    """Coerce a date/datetime/string-ish value to an aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            value = value.replace(tzinfo=BUSINESS_TZ)
        return value.astimezone(dt_timezone.utc)
    if isinstance(value, date):
        return start_of_day(value)
    raise TypeError(f"Unsupported date value: {value!r}")
