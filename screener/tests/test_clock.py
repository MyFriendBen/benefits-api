"""`screener.clock`: the real date in production, `TEST_TODAY` in tests unless one opts out."""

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

    def test_today_is_the_servers_date(self) -> None:
        self.assertEqual(clock.today(), timezone.localdate())

    def test_a_screen_is_screened_today(self) -> None:
        self.assertEqual(Screen().get_reference_date(), timezone.localdate())


class TestPinnedByDefault(SimpleTestCase):
    def test_a_test_without_its_own_date_runs_on_test_today(self) -> None:
        self.assertEqual(clock.today(), TEST_TODAY)
        self.assertEqual(Screen().get_reference_date(), TEST_TODAY)
