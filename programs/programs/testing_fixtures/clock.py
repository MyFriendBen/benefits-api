"""The date tests run on."""

from datetime import date

#: The date `screener.clock.today()` returns in a test that pins none of its own and isn't
#: marked `real_clock` (`conftest.py::frozen_screening_date`). It's a fallback that keeps such
#: tests off the real date. A test whose values belong to a year pins its date from that year,
#: so moving this date changes no result: the whole suite passes with it anywhere in 2026–2028.
TEST_TODAY = date(2026, 6, 15)
