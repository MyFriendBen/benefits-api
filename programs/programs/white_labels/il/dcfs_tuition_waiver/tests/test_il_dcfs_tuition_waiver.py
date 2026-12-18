"""Tests for the Illinois DCFS Tuition and Fee Waiver.

Scenarios 1–8 are the spec's §8 test scenarios, one test each (program-ops
`programs/white_labels/il/dcfs_tuition_waiver/il_dcfs_tuition_waiver_spec.md`). Each eligible
member is valued at the spec §7 estimate, $5,130 a year.
"""

from typing import Optional

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.il.dcfs_tuition_waiver.calculator import IlDcfsTuitionWaiver
from screener.models import HouseholdMember, Screen

VALUE = 5_130

#: The screener's answers for a student enrolled half-time or more, not in job training, with no
#: work study, working under 20 hours a week.
ENROLLED = {
    "student": True,
    "student_full_time": True,
    "student_job_training_program": False,
    "student_has_work_study": False,
    "student_works_20_plus_hrs": False,
}


class TestIlDcfsTuitionWaiver(CustomCalculatorTestCase):
    calculator_class = IlDcfsTuitionWaiver
    white_label_code = "il"
    state_code = "IL"
    default_zipcode = "60601"
    default_county = "Cook"
    needs_program_row = False

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def member_values(self, e: Eligibility) -> list[int]:
        return [m.value for m in e.eligible_members]

    def add(
        self,
        screen: Screen,
        relationship: str,
        age: int,
        foster: Optional[bool],
        student: Optional[dict] = None,
        monthly_income: int = 0,
    ) -> HouseholdMember:
        return self.add_member(
            screen,
            relationship,
            age,
            monthly_income=monthly_income,
            was_in_foster_care=foster,
            **(student or {"student": False}),
        )

    # --- class attributes ---

    def test_program_code_matches_record(self) -> None:
        self.assertEqual(IlDcfsTuitionWaiver.program_code, "il_dcfs_tuition_waiver")

    def test_valued_per_member_at_the_spec_estimate(self) -> None:
        self.assertEqual(IlDcfsTuitionWaiver.payment_unit, PaymentUnit.MEMBER)
        self.assertEqual(IlDcfsTuitionWaiver.member_amount, VALUE)
        self.assertEqual(IlDcfsTuitionWaiver.amount, 0)

    def test_dependencies(self) -> None:
        self.assertEqual(IlDcfsTuitionWaiver.dependencies, ["student"])

    # --- spec §8 scenarios ---

    def test_scenario_1_former_foster_youth_enrolled_in_college(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 19, True, ENROLLED, monthly_income=1_200)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    def test_scenario_2_college_student_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 19, False, ENROLLED, monthly_income=1_200)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_3_former_foster_youth_not_enrolled(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 19, True, monthly_income=1_200)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_4_enrolled_less_than_half_time(self) -> None:
        """Below half-time rules out the full-time enrollment the law requires (312.160(b))."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, True, {**ENROLLED, "student_full_time": False})

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_5_foster_history_and_enrollment_on_different_members(self) -> None:
        """Both rules are tested on the same member, not across the household."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 45, False, ENROLLED, monthly_income=3_000)
        self.add(screen, "child", 17, True)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, False])
        self.assertEqual(e.value, 0)

    def test_scenario_6_two_former_foster_youth_both_enrolled(self) -> None:
        """The value is per eligible member."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 21, True, ENROLLED, monthly_income=1_500)
        self.add(screen, "sisterOrBrother", 19, True, ENROLLED)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.member_values(e), [VALUE, VALUE])
        self.assertEqual(e.value, 10_260)

    def test_scenario_7_sibling_who_is_neither(self) -> None:
        """Only the member who passes both rules counts toward the value."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 21, True, ENROLLED, monthly_income=1_500)
        self.add(screen, "sisterOrBrother", 19, False)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, False])
        self.assertEqual(self.member_values(e), [VALUE, 0])
        self.assertEqual(e.value, VALUE)

    def test_scenario_8_job_training_program(self) -> None:
        """The job-training answer can't tell a public community college from a private trade school."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, True, {**ENROLLED, "student_job_training_program": True})

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    # --- edges beyond the scenarios ---

    def test_blank_half_time_answer_still_passes(self) -> None:
        """Only an explicit "no" fails; a blank answer can't rule out full-time."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, True, {**ENROLLED, "student_full_time": None})

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    def test_job_training_student_below_half_time_does_not_qualify(self) -> None:
        """The below-half-time rule applies to job-training students too."""
        screen = self.make_screen(1)
        self.add(
            screen,
            "headOfHousehold",
            20,
            True,
            {**ENROLLED, "student_full_time": False, "student_job_training_program": True},
        )

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_foster_child_relationship_without_the_tile_does_not_qualify(self) -> None:
        """The spec reads the tile only; "Foster Child / Kinship Care" also covers informal kinship care."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 50, False, monthly_income=3_500)
        self.add(screen, "fosterChild", 19, False, ENROLLED)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_no_age_ceiling(self) -> None:
        """The enrollment-before-26 rule is a data gap, not an age limit on current age."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 40, True, ENROLLED, monthly_income=3_000)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    def test_unanswered_foster_care_tile_reads_as_no(self) -> None:
        """The tile isn't a reported-missing field, so a null answer must not qualify anyone."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 19, None, ENROLLED)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_missing_student_answer_skips_the_program(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 19, True, ENROLLED)

        calculator = self.make_calculator(screen, missing=("student",))

        self.assertFalse(calculator.can_calc())
