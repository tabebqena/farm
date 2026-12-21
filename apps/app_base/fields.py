"""Custom model fields used across the project."""

from datetime import date, datetime, time, timezone as dt_timezone

from django.db import models
from django.utils import timezone

from .dates import BUSINESS_TZ


class BusinessDateTimeField(models.DateTimeField):
    """UTC-stored datetime field whose input dates mean Cairo business dates.

    * a ``date`` (or a date string parsed by Django) is interpreted at Cairo
      midnight and converted to UTC;
    * a naive ``datetime`` is interpreted in the business timezone;
    * an aware datetime is converted to UTC.

    Values read from the DB are aware UTC datetimes.
    """

    def to_python(self, value):
        if value is None:
            return None
        if isinstance(value, str):
            value = super().to_python(value)
            if value is None:
                return None
        if isinstance(value, datetime):
            if timezone.is_naive(value):
                value = value.replace(tzinfo=BUSINESS_TZ)
            return value.astimezone(dt_timezone.utc)
        if isinstance(value, date):
            return datetime.combine(value, time.min, tzinfo=BUSINESS_TZ).astimezone(dt_timezone.utc)
        return super().to_python(value)
