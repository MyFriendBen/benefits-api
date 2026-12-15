"""Today's date, as eligibility sees it."""

from datetime import date

from django.utils import timezone


def today() -> date:
    """Today's date in the server's time zone.

    Every screener read of the calendar goes through here: a screen's reference date and member
    ages, the serializer's future-birth check, the month SNAP is read at, and the prior-tax-year
    warning. That gives tests one place to set
    the date (`conftest.py::frozen_screening_date`). Call it as `clock.today()`, not as an
    imported name, or that patch can't reach the caller.
    """
    return timezone.localdate()
