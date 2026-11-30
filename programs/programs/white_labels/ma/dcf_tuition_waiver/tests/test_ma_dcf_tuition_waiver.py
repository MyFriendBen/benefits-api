"""Tests for the Massachusetts DCF Foster Child Tuition Waiver and Fee Assistance.

Scenarios 1–9 are the spec's §8 test scenarios, one test each (program-ops
`programs/white_labels/ma/dcf_tuition_waiver/ma_dcf_tuition_waiver_spec.md`). Each eligible
member is valued at the spec §7 estimate, $8,422 a year.

Members are saved with a birth month and no stored `age`, so the calculator is tested on the
age the screener derives (`calc_age()`), not on the legacy column.
"""

from typing import Optional

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.ma.dcf_tuition_waiver.calculator import MaDcfTuitionWaiver
from screener.models import HouseholdMember, Screen

VALUE = 8_422


class TestMaDcfTuitionWaiver(CustomCalculatorTestCase):
    calculator_class = MaDcfTuitionWaiver
    white_label_code = "ma"
    state_code = "MA"
    default_zipcode = "02119"
    default_county = "Boston"
    needs_program_row = False
    stores_age = False

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def member_values(self, e: Eligibility) -> list[int]:
        return [m.value for m in e.eligible_members]

    def add(self, screen: Screen, relationship: str, age: int, foster: Optional[bool]) -> HouseholdMember:
        return self.add_member(screen, relationship, age, was_in_foster_care=foster)

    # --- class attributes ---

    def test_program_code_matches_record(self) -> None:
        self.assertEqual(MaDcfTuitionWaiver.program_code, "ma_dcf_tuition_waiver")

    def test_valued_per_member_at_the_spec_estimate(self) -> None:
        self.assertEqual(MaDcfTuitionWaiver.payment_unit, PaymentUnit.MEMBER)
        self.assertEqual(MaDcfTuitionWaiver.member_amount, VALUE)
        self.assertEqual(MaDcfTuitionWaiver.amount, 0)

    def test_age_range(self) -> None:
        self.assertEqual(MaDcfTuitionWaiver.min_age, 17)
        self.assertEqual(MaDcfTuitionWaiver.max_age, 24)

    def test_dependencies(self) -> None:
        self.assertEqual(MaDcfTuitionWaiver.dependencies, ["age"])

    # --- spec §8 scenarios ---

    def test_scenario_1_former_foster_youth_age_20(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    def test_scenario_2_young_adult_never_in_foster_care(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_3_foster_youth_aged_16(self) -> None:
        """One year under the age-17 screening floor."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 16, True)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_4_foster_youth_aged_17(self) -> None:
        """At the screening floor: a high school senior still in care finds the program."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 17, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    def test_scenario_5_former_foster_youth_aged_24(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 24, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, VALUE)

    def test_scenario_6_former_foster_youth_aged_25(self) -> None:
        """ "Under 25" is not "25 or under"."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 25, True)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_7_two_former_foster_youth_in_one_household(self) -> None:
        """The value is per eligible member."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 22, True)
        self.add(screen, "sisterOrBrother", 19, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.member_values(e), [VALUE, VALUE])
        self.assertEqual(e.value, 16_844)

    def test_scenario_8_former_foster_youth_with_a_spouse_never_in_care(self) -> None:
        """The foster care test is per person, not household-wide."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 21, True)
        self.add(screen, "spouse", 22, False)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, False])
        self.assertEqual(self.member_values(e), [VALUE, 0])
        self.assertEqual(e.value, VALUE)

    def test_scenario_9_foster_youth_aged_18_living_with_a_foster_parent(self) -> None:
        """The eligible youth isn't the head of household."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 45, False)
        self.add(screen, "fosterChild", 18, True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(self.member_values(e), [0, VALUE])
        self.assertEqual(e.value, VALUE)

    # --- edges beyond the scenarios ---

    def test_foster_child_relationship_without_the_tile_does_not_qualify(self) -> None:
        """The spec reads the tile only; "Foster Child / Kinship-Guardianship Care" isn't DCF custody."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 50, False)
        self.add(screen, "fosterChild", 19, False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_foster_parent_in_household_does_not_qualify_the_head(self) -> None:
        """Unlike the Texas waiver, a listed foster parent says nothing here; only the tile counts."""
        screen = self.make_screen(2)
        self.add(screen, "headOfHousehold", 19, False)
        self.add(screen, "fosterParent", 50, False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_unanswered_foster_care_tile_reads_as_no(self) -> None:
        """The tile isn't a reported-missing field, so a null answer must not qualify anyone."""
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, None)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_no_student_answer_needed(self) -> None:
        """Enrollment is a data gap: a youth not yet in college still sees the program."""
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", 18, was_in_foster_care=True, student=False)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)

    def test_unknown_age_does_not_qualify(self) -> None:
        screen = self.make_screen(1)
        member = self.add(screen, "headOfHousehold", 20, True)
        self.set_age(member, None)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_missing_age_skips_the_program(self) -> None:
        screen = self.make_screen(1)
        self.add(screen, "headOfHousehold", 20, True)

        calculator = self.make_calculator(screen, missing=("age",))

        self.assertFalse(calculator.can_calc())
