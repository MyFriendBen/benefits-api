"""
Unit tests for North Carolina ETV (``nc_etv``), one per scenario in the spec's section 8.

Spec: program-ops ``programs/cross_white_label/etv/nc/etv_nc_spec.md``.

North Carolina sets a minimum age of 18 and an age limit of 26 on the federal base, and pays a
student enrolled less than half-time $2,500 instead of $5,000, unless they are in job training.
The rules the base owns are tested in ``test_base.py``; here each is checked once, at North
Carolina's own values.

The value is the annual maximum, not an award. The spec's "Known scenario gaps" (how and when
foster care ended, school qualification, prior ETV before 21, satisfactory progress, the five-year
limit, qualified non-citizen status, accepted-not-enrolled, responsible state) are not evaluated,
so they have no test. Citizenship is enforced by the program record's ``legal_status_required``.
"""

from datetime import date
from typing import Any, Optional

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.etv.base import VOUCHER_CAP
from programs.programs.cross_white_label.etv.nc import PART_TIME_CAP, NcEtv
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError
from screener.models import Screen


class TestNcEtvClass(CustomCalculatorTestCase):
    calculator_class = NcEtv
    needs_program_row = False

    def test_program_code_matches_the_record(self) -> None:
        self.assertEqual(NcEtv.program_code, "nc_etv")

    def test_north_carolina_ages_and_value(self) -> None:
        """Spec §4: at least 18, younger than 26; §7: $5,000 full time, $2,500 part time."""
        self.assertEqual(NcEtv.age_floor, 18)
        self.assertEqual(NcEtv.etv_age_limit, 26)
        self.assertEqual(VOUCHER_CAP, 5_000)
        self.assertEqual(PART_TIME_CAP, 2_500)

    def test_student_full_time_is_not_a_declared_dependency(self) -> None:
        """A blank answer reads as full time, so it must not drop the program."""
        self.assertNotIn("student_full_time", NcEtv.dependencies)

    def test_student_job_training_program_is_not_a_declared_dependency(self) -> None:
        """A blank answer reads as not job training, so it must not drop the program."""
        self.assertNotIn("student_job_training_program", NcEtv.dependencies)


class NcEtvBase(CustomCalculatorTestCase):
    calculator_class = NcEtv
    white_label_code = "nc"
    state_code = "NC"
    default_zipcode = "27601"
    default_county = "Wake County"
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_person(
        self,
        screen: Screen,
        relationship: str,
        age: int,
        foster: bool,
        student: bool,
        full_time: Optional[bool] = True,
        job_training: Optional[bool] = False,
        **kwargs: Any,
    ) -> None:
        self.add_member(
            screen,
            relationship,
            age=age,
            was_in_foster_care=foster,
            student=student,
            student_full_time=full_time if student else None,
            student_job_training_program=job_training if student else None,
            **kwargs,
        )

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]


class TestNcEtvScenarios(NcEtvBase):
    def test_scenario_1_half_time_or_more_student_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, True, full_time=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_2_less_than_half_time_student(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, True, full_time=False)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 2_500)

    def test_scenario_3_exactly_18(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 18, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_4_one_year_under_18(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 17, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_5_age_25(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 25, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_scenario_6_exactly_26(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 26, True, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_7_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 21, False, True)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_8_not_a_student(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 21, True, False)

        self.assertFalse(self.calculate(screen).eligible)

    def test_scenario_9_student_in_household_with_a_parent(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 45, False, False)
        self.add_person(screen, "child", 19, True, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(e.value, 5_000)

    def test_scenario_10_two_siblings_one_enrolled_less_than_half_time(self) -> None:
        screen = self.make_screen(2)
        self.add_person(screen, "headOfHousehold", 20, True, True, full_time=True)
        self.add_person(screen, "sisterOrBrother", 19, True, True, full_time=False)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, True])
        self.assertEqual([m.value for m in e.eligible_members], [5_000, 2_500])
        self.assertEqual(e.value, 7_500)

    def test_scenario_11_job_training_student_who_answered_no_to_the_half_time_question(self) -> None:
        screen = self.make_screen(1)
        self.add_person(screen, "headOfHousehold", 20, True, True, full_time=False, job_training=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)


class TestNcEtvBoundariesAndMissingAnswers(NcEtvBase):
    """What the spec's scenarios cannot show: ages from a birth month, and blank answers."""

    def add_youth(self, screen: Screen, **kwargs: Any) -> None:
        kwargs.setdefault("age", 20)
        self.add_member(
            screen, "headOfHousehold", was_in_foster_care=True, student=True, student_full_time=True, **kwargs
        )

    def test_turning_18_this_month_is_eligible(self) -> None:
        """Born December 2008: 18 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2008, 12, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_18_next_month_is_not_eligible(self) -> None:
        """Born January 2009: 17 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2009, 1, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_turning_26_this_month_is_not_eligible(self) -> None:
        """Born December 2000: 26 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2000, 12, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_turning_26_next_month_is_still_eligible(self) -> None:
        """Born January 2001: 25 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2001, 1, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_blank_full_time_answer_gets_the_full_time_amount(self) -> None:
        """Spec §7: ``None`` is not "less than half-time", so it keeps the $5,000 cap."""
        screen = self.make_screen(1)
        self.add_member(
            screen, "headOfHousehold", age=20, was_in_foster_care=True, student=True, student_full_time=None
        )

        missing = screen.missing_fields()
        self.assertNotIn("student_full_time", missing)
        e = self.calculate(screen, missing=missing)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_blank_job_training_answer_with_less_than_half_time_gets_the_part_time_amount(self) -> None:
        """Spec §7: only a job-training answer of ``True`` keeps the $5,000 cap."""
        screen = self.make_screen(1)
        self.add_member(
            screen,
            "headOfHousehold",
            age=20,
            was_in_foster_care=True,
            student=True,
            student_full_time=False,
            student_job_training_program=None,
        )

        missing = screen.missing_fields()
        self.assertNotIn("student_job_training_program", missing)
        e = self.calculate(screen, missing=missing)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 2_500)

    def test_blank_foster_care_answer_is_not_eligible(self) -> None:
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
