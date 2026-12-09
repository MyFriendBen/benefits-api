"""
Tests for CoFostered, one per scenario in the spec's section 8 (program-ops
``programs/white_labels/co/fostered/co_fostered_spec.md``), plus the class constants.

Value is "Varies": ``member_amount = 1`` per eligible member, so the figure asserted is a
placeholder that keeps the program visible, not a dollar estimate.
"""

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.co.fostered.calculator import CoFostered


class TestCoFostered(CustomCalculatorTestCase):
    calculator_class = CoFostered
    white_label_code = "co"
    state_code = "CO"
    default_zipcode = "80202"
    default_county = "Denver County"
    needs_program_row = False

    def eligible_flags(self, e: Eligibility) -> list[bool]:
        return [m.eligible for m in e.eligible_members]

    def test_registration_and_constants(self) -> None:
        self.assertEqual(CoFostered.program_code, "co_fostered")
        self.assertEqual(CoFostered.payment_unit, PaymentUnit.MEMBER)
        self.assertEqual(CoFostered.member_amount, 1)
        self.assertEqual(CoFostered.amount, 0)
        self.assertEqual(CoFostered.dependencies, ["student"])

    def test_scenario_1_golden_path(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=19, yearly_income=12_000, student=True, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 1)

    def test_scenario_2_foster_youth_not_a_student(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=19, yearly_income=12_000, student=False, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_scenario_3_student_never_in_foster_care(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=19, yearly_income=12_000, student=True, was_in_foster_care=False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_scenario_4_student_and_foster_youth_are_different_people(self) -> None:
        screen = self.make_screen(household_size=2)
        self.add_member(screen, age=40, yearly_income=40_000, student=False, was_in_foster_care=True)
        self.add_member(screen, "child", age=19, student=True, was_in_foster_care=False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, False])

    def test_scenario_5_unrelated_roommate_is_eligible(self) -> None:
        screen = self.make_screen(household_size=2)
        self.add_member(screen, age=30, yearly_income=45_000, student=False, was_in_foster_care=False)
        self.add_member(screen, "roommate", age=22, yearly_income=14_000, student=True, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])
        self.assertEqual(e.value, 1)

    def test_scenario_6_two_eligible_students(self) -> None:
        screen = self.make_screen(household_size=2)
        self.add_member(screen, age=21, yearly_income=15_000, student=True, was_in_foster_care=True)
        self.add_member(screen, "sisterOrBrother", age=19, student=True, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, True])
        self.assertEqual(e.value, 2)

    def test_scenario_7_no_age_limit(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=45, yearly_income=12_000, student=True, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 1)

    def test_scenario_8_only_the_member_who_is_both_counts(self) -> None:
        screen = self.make_screen(household_size=3)
        self.add_member(screen, age=22, yearly_income=14_000, student=True, was_in_foster_care=True)
        self.add_member(screen, "sisterOrBrother", age=19, student=True, was_in_foster_care=False)
        self.add_member(screen, "sisterOrBrother", age=24, yearly_income=28_000, student=False, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [True, False, False])
        self.assertEqual(e.value, 1)

    def test_scenario_9_kinship_relationship_alone_is_not_foster_care(self) -> None:
        screen = self.make_screen(household_size=2)
        self.add_member(screen, age=55, yearly_income=40_000, student=False, was_in_foster_care=False)
        self.add_member(screen, "fosterChild", age=19, student=True, was_in_foster_care=False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_scenario_10_foster_child_relationship_does_not_block(self) -> None:
        screen = self.make_screen(household_size=2)
        self.add_member(screen, age=55, yearly_income=40_000, student=False, was_in_foster_care=False)
        self.add_member(screen, "fosterChild", age=19, student=True, was_in_foster_care=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(self.eligible_flags(e), [False, True])

    def test_blank_foster_care_answer_reads_as_never(self) -> None:
        """The tile isn't a required field, so a blank answer is ineligible, not a dropped program."""
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=19, student=True, was_in_foster_care=None)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)

    def test_missing_student_answer_drops_the_program(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=19, student=None, was_in_foster_care=True)

        calculator = self.make_calculator(screen, missing=("student",))

        self.assertFalse(calculator.can_calc())
