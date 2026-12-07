"""
Unit tests for Colorado ETV (``co_etv``), one per scenario in the spec's section 8.

Spec: program-ops ``programs/cross_white_label/etv/co/etv_co_spec.md``.

Colorado sets two things on the federal base: a minimum age of 17 and an age limit of 26. The
rules the base owns (foster care tile, student, the $5,000 cap) are tested in ``test_base.py``;
here each is checked once, at Colorado's own values.

The value is the annual $5,000 maximum, not an award. The spec's "Known scenario gaps" (adoption
and guardianship route, DYS placement, FAFSA, satisfactory progress, non-citizen status) are not
evaluated by the calculator, so they have no test; scenarios 1, 3 and 6 assert the approximations
that follow from them. Citizenship is enforced by the program record's ``legal_status_required``
and is covered by the record check, not here.
"""

from datetime import date
from typing import Any

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.etv.base import VOUCHER_CAP, Etv
from programs.programs.cross_white_label.etv.co import CoEtv
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError
from screener.models import Screen


class TestCoEtvClass(CustomCalculatorTestCase):
    calculator_class = CoEtv
    needs_program_row = False

    def test_program_code_matches_the_record(self) -> None:
        """``co_etv`` is the record's ``name_abbreviated``."""
        self.assertEqual(CoEtv.program_code, "co_etv")

    def test_is_a_concrete_subclass_of_the_base(self) -> None:
        self.assertTrue(issubclass(CoEtv, Etv))
        self.assertFalse(CoEtv._abstract)

    def test_colorado_ages_and_value(self) -> None:
        """Spec §2 and §4: at least 17, younger than 26; §7: the $5,000 cap per member."""
        self.assertEqual(CoEtv.age_floor, 17)
        self.assertEqual(CoEtv.etv_age_limit, 26)
        self.assertEqual(CoEtv.member_amount, VOUCHER_CAP)
        self.assertEqual(VOUCHER_CAP, 5_000)

    def test_dependencies_are_the_bases(self) -> None:
        self.assertEqual(set(CoEtv.dependencies), {"age", "student"})


class TestCoEtvScenarios(CustomCalculatorTestCase):
    calculator_class = CoEtv
    white_label_code = "co"
    state_code = "CO"
    default_zipcode = "80202"
    default_county = "Denver County"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_person(
        self, screen: Screen, relationship: str, age: int, foster: bool, student: bool, **kwargs: Any
    ) -> None:
        self.add_member(screen, relationship, age=age, was_in_foster_care=foster, student=student, **kwargs)

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def test_scenario_1_two_former_foster_youth_enrolled_with_a_parent_who_does_not_qualify(self) -> None:
        screen = self.make_screen(3)
        self.add_person(screen, "headOfHousehold", 50, False, False, monthly_income=3_500)
        self.add_person(screen, "child", 19, True, True)
        self.add_person(screen, "child", 21, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True, True])
        self.assertEqual(e.value, 10_000)

    def test_scenario_2_student_who_was_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, False, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_3_former_foster_youth_who_is_not_a_student(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, False)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_4_former_foster_youth_aged_17(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 17, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_5_former_foster_youth_aged_16(self) -> None:
        """Above the federal floor of 14, below Colorado's 17."""
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 16, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_6_former_foster_youth_aged_25(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 25, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_7_former_foster_youth_aged_26(self) -> None:
        """The limit is exclusive: "has not yet reached 26"."""
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 26, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_8_former_foster_youth_who_is_the_heads_spouse(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 24, False, False, monthly_income=2_800)
        self.add_person(screen, "spouse", 22, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(e.value, 5_000)

    def test_scenario_9_two_foster_children_only_one_a_student(self) -> None:
        screen = self.make_screen(3)
        self.add_person(screen, "headOfHousehold", 45, False, False, monthly_income=4_000)
        self.add_person(screen, "fosterChild", 18, True, True)
        self.add_person(screen, "fosterChild", 19, True, False)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True, False])
        self.assertEqual(e.value, 5_000)


class TestCoEtvBoundariesAndMissingAnswers(CustomCalculatorTestCase):
    """What the spec's scenarios cannot show: ages from a birth month, and blank answers."""

    calculator_class = CoEtv
    white_label_code = "co"
    state_code = "CO"
    default_zipcode = "80202"
    default_county = "Denver County"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_youth(self, screen: Screen, **kwargs: Any) -> None:
        kwargs.setdefault("age", 19)
        self.add_member(screen, "headOfHousehold", was_in_foster_care=True, student=True, **kwargs)

    def test_turning_17_this_month_is_eligible(self) -> None:
        """Born December 2009: 17 on 2026-12-01, since the screener collects no day of birth."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2009, 12, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_17_next_month_is_not_eligible(self) -> None:
        """Born January 2010: 16 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2010, 1, 1))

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

        self.assertFalse(self.calculate(screen, missing=screen.missing_fields()).eligible)

    def test_blank_student_answer_drops_the_program(self) -> None:
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19, was_in_foster_care=True, student=None)

        missing = screen.missing_fields()
        self.assertIn("student", missing)
        with self.assertRaises(DependencyError):
            self.calculate(screen, missing=missing)
