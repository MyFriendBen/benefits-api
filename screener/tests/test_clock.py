"""`screener.clock`: the real date in production, `TEST_TODAY` in tests unless one opts out."""

from datetime import date
from typing import Callable

import pytest
from django.test import SimpleTestCase
from django.utils import timezone

from programs.programs.testing_fixtures.clock import TEST_TODAY
from screener import clock
from screener.models import Screen


@pytest.mark.real_clock
class TestRealClock(SimpleTestCase):
    """On the real date: what's under test is that the screener follows today, not any value
    tied to a year."""

    def assertIsToday(self, read: Callable[[], date]) -> None:
        """Bracketed by the server's date, so a run crossing midnight still passes."""
        before = timezone.localdate()
        result = read()
        after = timezone.localdate()
        self.assertIn(result, {before, after})

    def test_today_is_the_servers_date(self) -> None:
        self.assertIsToday(clock.today)

    def test_a_screen_is_screened_today(self) -> None:
        self.assertIsToday(lambda: Screen().get_reference_date())


class TestPinnedByDefault(SimpleTestCase):
    def test_a_test_without_its_own_date_runs_on_test_today(self) -> None:
        self.assertEqual(clock.today(), TEST_TODAY)
        self.assertEqual(Screen().get_reference_date(), TEST_TODAY)
