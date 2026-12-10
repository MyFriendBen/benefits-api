"""
Unit tests for Illinois ETV (``il_etv``), one per scenario in the spec's section 8.

Spec: program-ops ``programs/cross_white_label/etv/il/etv_il_spec.md``.

Illinois sets one thing on the federal base: an age limit of 26. It inherits the federal minimum
age of 14; the spec marks that inheritance unconfirmed and no Illinois source states a floor (see
``IlEtv``). The rules the base owns (foster care tile, student, the $5,000 cap) are tested in
``test_base.py``; here each is checked once, at Illinois's own values.

The value is the annual $5,000 maximum, not an award. The spec's "Known scenario gaps" (how foster
care ended, adoption or guardianship at 16 or older, school qualification, prior participation,
satisfactory progress, the five-year limit, accreditation listing, financial need, FAFSA, school
aid paperwork) are not evaluated by the calculator, so they have no test; scenario 1 shows the
end-to-end happy path, which approximates all of them. Citizenship is enforced by the program
record's ``legal_status_required``, not by the calculator.
"""

from datetime import date
from typing import Any

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.etv.base import VOUCHER_CAP
from programs.programs.cross_white_label.etv.il import IlEtv
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError
from screener.models import Screen


class TestIlEtvClass(CustomCalculatorTestCase):
    calculator_class = IlEtv
    needs_program_row = False

    def test_program_code_matches_the_record(self) -> None:
        """``il_etv`` is the record's ``name_abbreviated``."""
        self.assertEqual(IlEtv.program_code, "il_etv")

    def test_illinois_ages_and_value(self) -> None:
        """Spec §4: the federal floor of 14 (inherited, unconfirmed for IL), younger than 26; §7: the $5,000 cap."""
        self.assertEqual(IlEtv.age_floor, 14)
        self.assertEqual(IlEtv.etv_age_limit, 26)
        self.assertEqual(IlEtv.member_amount, VOUCHER_CAP)
        self.assertEqual(VOUCHER_CAP, 5_000)


class TestIlEtvScenarios(CustomCalculatorTestCase):
    calculator_class = IlEtv
    white_label_code = "il"
    state_code = "IL"
    default_zipcode = "60601"
    default_county = "Cook"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_person(
        self, screen: Screen, relationship: str, age: int, foster: bool, student: bool, **kwargs: Any
    ) -> None:
        self.add_member(screen, relationship, age=age, was_in_foster_care=foster, student=student, **kwargs)

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def assert_sole_member_rejected(self, e: Eligibility) -> None:
        """The one member is excluded (not the screen dropped) and carries no value."""
        self.assertFalse(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False])
        self.assertEqual(e.value, 0)

    def test_scenario_1_former_foster_youth_in_college(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_2_student_at_the_minimum_age(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 14, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_3_student_one_year_under_the_minimum_age(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 13, True, True)

        self.assert_sole_member_rejected(self.calculate(screen))

    def test_scenario_4_student_at_the_oldest_eligible_age(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 25, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_5_student_who_has_turned_26(self) -> None:
        """The limit is exclusive ("until they attain age 26")."""
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 26, True, True)

        self.assert_sole_member_rejected(self.calculate(screen))

    def test_scenario_6_student_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, False, True)

        self.assert_sole_member_rejected(self.calculate(screen))

    def test_scenario_7_former_foster_youth_not_in_school(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, False, monthly_income=1_500)

        self.assert_sole_member_rejected(self.calculate(screen))

    def test_scenario_8_two_former_foster_youth_only_one_in_college(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 23, True, False, monthly_income=2_000)
        self.add_person(screen, "sisterOrBrother", 19, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(e.value, 5_000)

    def test_scenario_9_three_siblings_in_college_one_never_in_foster_care(self) -> None:
        screen = self.make_screen(3)
        self.add_person(screen, "headOfHousehold", 24, False, True, monthly_income=1_500)
        self.add_person(screen, "sisterOrBrother", 19, True, True)
        self.add_person(screen, "sisterOrBrother", 21, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True, True])
        self.assertEqual(e.value, 10_000)


class TestIlEtvBoundariesAndMissingAnswers(CustomCalculatorTestCase):
    """What the spec's scenarios cannot show: ages from a birth month, and blank answers."""

    calculator_class = IlEtv
    white_label_code = "il"
    state_code = "IL"
    default_zipcode = "60601"
    default_county = "Cook"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_youth(self, screen: Screen, **kwargs: Any) -> None:
        kwargs.setdefault("age", 20)
        self.add_member(screen, "headOfHousehold", was_in_foster_care=True, student=True, **kwargs)

    def assert_sole_member_rejected(self, e: Eligibility) -> None:
        self.assertFalse(e.eligible)
        self.assertEqual([m.eligible for m in e.eligible_members], [False])
        self.assertEqual(e.value, 0)

    def test_turning_26_this_month_is_not_eligible(self) -> None:
        """Born December 2000: 26 on 2026-12-01, since the screener collects no day of birth."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2000, 12, 1))

        self.assert_sole_member_rejected(self.calculate(screen))

    def test_turning_26_next_month_is_still_eligible(self) -> None:
        """Born January 2001: 25 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2001, 1, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_14_this_month_is_eligible(self) -> None:
        """Born December 2012: 14 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2012, 12, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_14_next_month_is_not_eligible(self) -> None:
        """Born January 2013: 13 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2013, 1, 1))

        self.assert_sole_member_rejected(self.calculate(screen))

    def test_blank_foster_care_answer_is_not_eligible(self) -> None:
        """The tile is not a required field: blank reads as never in foster care."""
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=20, student=True, was_in_foster_care=None)

        missing = screen.missing_fields()
        self.assertNotIn("was_in_foster_care", missing)
        self.assertFalse(self.calculate(screen, missing=missing).eligible)

    def test_blank_student_answer_drops_the_program(self) -> None:
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=20, was_in_foster_care=True, student=None)

        missing = screen.missing_fields()
        self.assertIn("student", missing)
        with self.assertRaises(DependencyError):
            self.calculate(screen, missing=missing)
