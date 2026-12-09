"""The date tests run on."""

from datetime import date

#: The date `screener.clock.today()` returns in every test that doesn't set its own
#: (`conftest.py::frozen_screening_date`). It falls in claim year 2026, after tax year 2025,
#: which are the years programs are configured for, so no test needs a figure that hasn't
#: been published yet.
TEST_TODAY = date(2026, 6, 15)
