"""
Unit tests for Texas ETV (``tx_etv``), one per scenario in the spec's section 8.

Spec: program-ops ``programs/cross_white_label/etv/tx/etv_tx_spec.md``.

Texas sets two things on the federal base: a minimum age of 16 and an age limit of 23 (it did not
adopt the federal option to serve youth to 26). The rules the base owns (foster care tile,
student, the $5,000 cap) are tested in ``test_base.py``; here each is checked once, at Texas's
own values.

The value is the annual $5,000 maximum, not an award. The spec's "Known scenario gaps" (how and
when foster care ended, the juvenile-justice route, the 6-semester-hour minimum, diploma, direct
deposit, satisfactory progress, the five-year limit) are not evaluated by the calculator, so they
have no test; scenario 1 shows the end-to-end happy path, which approximates all of them.
Citizenship is enforced by the program record's ``legal_status_required`` (program-ops
``tx_etv_program_record.json``), not by the calculator, so it has no test here.
"""

from datetime import date
from typing import Any

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.etv.base import VOUCHER_CAP
from programs.programs.cross_white_label.etv.tx import TxEtv
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError
from screener.models import Screen


class TestTxEtvClass(CustomCalculatorTestCase):
    calculator_class = TxEtv
    needs_program_row = False

    def test_program_code_matches_the_record(self) -> None:
        """``tx_etv`` is the record's ``name_abbreviated``."""
        self.assertEqual(TxEtv.program_code, "tx_etv")

    def test_texas_ages_and_value(self) -> None:
        """Spec §4: at least 16, younger than 23; §7: the $5,000 cap per member."""
        self.assertEqual(TxEtv.age_floor, 16)
        self.assertEqual(TxEtv.etv_age_limit, 23)
        self.assertEqual(TxEtv.member_amount, VOUCHER_CAP)
        self.assertEqual(VOUCHER_CAP, 5_000)


class TestTxEtvScenarios(CustomCalculatorTestCase):
    calculator_class = TxEtv
    white_label_code = "tx"
    state_code = "TX"
    default_zipcode = "78229"
    default_county = "Bexar"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_person(
        self, screen: Screen, relationship: str, age: int, foster: bool, student: bool, **kwargs: Any
    ) -> None:
        self.add_member(screen, relationship, age=age, was_in_foster_care=foster, student=student, **kwargs)

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def test_scenario_1_former_foster_youth_in_college_end_to_end(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 19, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_2_foster_youth_at_exactly_16(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 16, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_3_foster_youth_at_15(self) -> None:
        """Above the federal floor of 14, below Texas's 16."""
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 15, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_4_former_foster_youth_at_22(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 22, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_5_former_foster_youth_at_23(self) -> None:
        """The limit is exclusive ("under the age of 23"), and well below the federal 26."""
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 23, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_6_college_student_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 19, False, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_7_former_foster_youth_not_in_school(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 19, True, False)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_8_two_former_foster_youth_in_college_in_one_household(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 21, True, True)
        self.add_person(screen, "sisterOrBrother", 19, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, True])
        self.assertEqual(e.value, 10_000)

    def test_scenario_9_foster_history_and_enrollment_on_different_members(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 20, False, True)
        self.add_person(screen, "sisterOrBrother", 19, True, False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, False])

    def test_scenario_10_youth_in_foster_care_living_with_a_foster_parent(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 45, False, False, monthly_income=3_000)
        self.add_person(screen, "fosterChild", 17, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(e.value, 5_000)


class TestTxEtvBoundariesAndMissingAnswers(CustomCalculatorTestCase):
    """What the spec's scenarios cannot show: ages from a birth month, and blank answers."""

    calculator_class = TxEtv
    white_label_code = "tx"
    state_code = "TX"
    default_zipcode = "78229"
    default_county = "Bexar"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_youth(self, screen: Screen, **kwargs: Any) -> None:
        kwargs.setdefault("age", 19)
        self.add_member(screen, "headOfHousehold", was_in_foster_care=True, student=True, **kwargs)

    def test_turning_16_this_month_is_eligible(self) -> None:
        """Born December 2010: 16 on 2026-12-01, since the screener collects no day of birth."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2010, 12, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_16_next_month_is_not_eligible(self) -> None:
        """Born January 2011: 15 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2011, 1, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_turning_23_this_month_is_not_eligible(self) -> None:
        """Born December 2003: 23 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2003, 12, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_turning_23_next_month_is_still_eligible(self) -> None:
        """Born January 2004: 22 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2004, 1, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_blank_foster_care_answer_is_not_eligible(self) -> None:
        """The tile is not a required field: blank reads as never in foster care."""
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19, student=True, was_in_foster_care=None)

        missing = screen.missing_fields()
        self.assertNotIn("was_in_foster_care", missing)
        self.assertFalse(self.calculate(screen, missing=missing).eligible)

    def test_blank_student_answer_drops_the_program(self) -> None:
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19, was_in_foster_care=True, student=None)

        missing = screen.missing_fields()
        self.assertIn("student", missing)
        with self.assertRaises(DependencyError):
            self.calculate(screen, missing=missing)
