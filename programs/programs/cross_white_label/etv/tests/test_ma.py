"""
Unit tests for Massachusetts ETV (``ma_etv``), one per scenario in the spec's section 8.

Spec: program-ops ``programs/cross_white_label/etv/ma/etv_ma_spec.md``.

Massachusetts sets one thing on the federal base: an age limit of 26. It keeps the federal minimum
age of 14. The rules the base owns (foster care tile, student, the $5,000 cap) are tested in
``test_base.py``; here each is checked once, at Massachusetts's own values.

The value is the annual $5,000 maximum, not an award. The spec's "Known scenario gaps" (how foster
care ended, entry age, school qualification, progress, five-year limit, diploma, bachelor's degree,
FAFSA, non-citizen status) are not evaluated by the calculator, so they have no test; scenarios 1
and 4 assert the approximations that follow from them. Citizenship is enforced by the program
record's ``legal_status_required`` and is covered by the record check, not here.
"""

from datetime import date
from typing import Any

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.etv.base import FEDERAL_AGE_FLOOR, VOUCHER_CAP
from programs.programs.cross_white_label.etv.ma import MaEtv
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError
from screener.models import Screen


class TestMaEtvClass(CustomCalculatorTestCase):
    calculator_class = MaEtv
    needs_program_row = False

    def test_program_code_matches_the_record(self) -> None:
        """``ma_etv`` is the record's ``name_abbreviated``."""
        self.assertEqual(MaEtv.program_code, "ma_etv")

    def test_massachusetts_ages_and_value(self) -> None:
        """Spec §2 and §4: the federal floor of 14, younger than 26; §7: the $5,000 cap per member."""
        self.assertEqual(MaEtv.age_floor, FEDERAL_AGE_FLOOR)
        self.assertEqual(MaEtv.age_floor, 14)
        self.assertEqual(MaEtv.etv_age_limit, 26)
        self.assertEqual(MaEtv.member_amount, VOUCHER_CAP)
        self.assertEqual(VOUCHER_CAP, 5_000)


class TestMaEtvScenarios(CustomCalculatorTestCase):
    calculator_class = MaEtv
    white_label_code = "ma"
    state_code = "MA"
    default_zipcode = "02108"
    default_county = "Suffolk County"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_person(
        self, screen: Screen, relationship: str, age: int, foster: bool, student: bool, **kwargs: Any
    ) -> None:
        self.add_member(screen, relationship, age=age, was_in_foster_care=foster, student=student, **kwargs)

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def test_scenario_1_student_who_was_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_2_exactly_14_years_old(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 14, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_3_one_year_under_14(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 13, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_4_age_25_the_oldest_passing_age(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 25, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_5_exactly_26_years_old(self) -> None:
        """The limit is exclusive: "under the age of 26"."""
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 26, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_6_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 21, False, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_7_not_a_student(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 21, True, False)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_8_student_in_a_household_with_a_parent(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 45, False, False)
        self.add_person(screen, "child", 19, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(e.value, 5_000)

    def test_scenario_9_two_siblings_who_were_in_foster_care_both_students(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 22, True, True)
        self.add_person(screen, "sisterOrBrother", 19, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, True])
        self.assertEqual(e.value, 10_000)


class TestMaEtvBoundariesAndMissingAnswers(CustomCalculatorTestCase):
    """What the spec's scenarios cannot show: ages from a birth month, and blank answers."""

    calculator_class = MaEtv
    white_label_code = "ma"
    state_code = "MA"
    default_zipcode = "02108"
    default_county = "Suffolk County"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_youth(self, screen: Screen, **kwargs: Any) -> None:
        kwargs.setdefault("age", 19)
        self.add_member(screen, "headOfHousehold", was_in_foster_care=True, student=True, **kwargs)

    def test_turning_14_this_month_is_eligible(self) -> None:
        """Born December 2012: 14 on 2026-12-01, since the screener collects no day of birth."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2012, 12, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_14_next_month_is_not_eligible(self) -> None:
        """Born January 2013: 13 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2013, 1, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_turning_26_this_month_is_not_eligible(self) -> None:
        """Born December 2000: 26 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2000, 12, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_blank_foster_care_answer_is_not_eligible(self) -> None:
        """The tile is not a required field: blank reads as never in foster care."""
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19, student=True, was_in_foster_care=None)

        missing = screen.missing_fields()
        self.assertNotIn("was_in_foster_care", missing)
        self.assertFalse(self.calculate(screen, missing=missing).eligible)

    def test_turning_26_next_month_is_still_eligible(self) -> None:
        """Born January 2001: 25 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2001, 1, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_blank_student_answer_drops_the_program(self) -> None:
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19, was_in_foster_care=True, student=None)

        missing = screen.missing_fields()
        self.assertIn("student", missing)
        with self.assertRaises(DependencyError):
            self.calculate(screen, missing=missing)
