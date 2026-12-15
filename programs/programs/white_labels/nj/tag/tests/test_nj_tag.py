"""NJ TAG scenarios, one per spec section 8, plus boundaries and the missing-answer cases.

Households are built from the spec's steps. Poverty lines are the 2026 48-state guidelines, the
program's year. Section 4's `immigration_status` has no test here: the program record's
`legal_status_required` enforces it and the calculator never reads it.
"""

from datetime import date

from programs.framework.base import Eligibility
from programs.models import TranslationOverride
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.nj.tag.calculator import VARIES_VALUE, NjTag
from programs.translation_overrides import warning_calculators
from programs.translation_overrides.nj import NjTagVaries
from programs.util import DependencyError, Dependencies
from screener.models import HouseholdMember, Screen

#: A student the screener says is enrolled half-time or more and not in job training.
STUDENT = {"student": True, "student_full_time": True, "student_job_training_program": False}


class NjTagTestCase(CustomCalculatorTestCase):
    calculator_class = NjTag
    white_label_code = "nj"
    state_code = "NJ"
    fpl_year = "2026"
    stores_age = False
    default_zipcode = "08608"
    default_county = "Mercer County"
    # Ages are stated as of the 2026-27 award year; the age-24 test reads December 31, 2026.
    reference_date = date(2026, 9, 1)

    def household(self, *members: tuple, assets: int = 0) -> Screen:
        """A household of `(relationship, age, wages, flags)` members."""
        screen = self.make_screen(household_size=len(members), household_assets=assets)
        for relationship, age, wages, *rest in members:
            flags = dict(rest[0]) if rest else {}
            income = flags.pop("income", {})
            member = self.add_member(screen, relationship, age=age, yearly_income=wages, **flags)
            for income_type, amount in income.items():
                self.add_income(member, amount, income_type=income_type, frequency="yearly")

        return screen

    def member(self, screen: Screen, index: int) -> HouseholdMember:
        return screen.household_members.order_by("id")[index]

    def assert_award(self, e: Eligibility, value: int) -> None:
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, value)

    def assert_ineligible(self, e: Eligibility) -> None:
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)


class TestRegistration(NjTagTestCase):
    def test_program_code(self):
        self.assertEqual(NjTag.program_code, "nj_tag")

    def test_varies_value_is_above_zero_and_below_every_award(self):
        # The results page drops a value of 0, and the override identifies "varies" by this value.
        self.assertGreater(VARIES_VALUE, 0)
        self.assertLess(VARIES_VALUE, 1_280)


class TestScenarios(NjTagTestCase):
    def test_scenario_1_independent_student_no_income(self):
        screen = self.household(("headOfHousehold", 30, 0, STUDENT))

        self.assert_award(self.calculate(screen), 3_098)

    def test_scenario_2_no_college_student(self):
        screen = self.household(("headOfHousehold", 45, 0), ("child", 19, 0))

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_3_job_training_student(self):
        screen = self.household(("headOfHousehold", 30, 0, {**STUDENT, "student_job_training_program": True}))

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_4_less_than_half_time(self):
        screen = self.household(("headOfHousehold", 30, 0, {**STUDENT, "student_full_time": False}))

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_5_two_students_each_get_an_award(self):
        screen = self.household(("headOfHousehold", 47, 0), ("child", 20, 0, STUDENT), ("child", 18, 0, STUDENT))

        self.assert_award(self.calculate(screen), 6_196)

    def test_scenario_6_savings_put_the_index_just_above_zero(self):
        screen = self.household(("headOfHousehold", 30, 0, STUDENT), assets=50_000)
        calculator = self.make_calculator(screen)
        student = self.member(screen, 0)

        self.assertEqual(calculator.estimated_sai(student), 845)
        self.assert_award(self.calculate(screen), 2_546)

    def test_scenario_7_dependent_student_parents_income(self):
        screen = self.household(
            ("headOfHousehold", 45, 55_000),
            ("spouse", 44, 0),
            ("child", 19, 0, STUDENT),
        )

        self.assertEqual(self.make_calculator(screen).estimated_sai(self.member(screen, 2)), 2_082)
        self.assert_award(self.calculate(screen), 2_206)

    def test_scenario_8_index_at_5999_is_the_last_county_band(self):
        screen = self.household(("headOfHousehold", 30, 32_818, STUDENT))

        self.assertEqual(self.make_calculator(screen).estimated_sai(self.member(screen, 0)), 5_999)
        self.assert_award(self.calculate(screen), 1_280)

    def test_scenario_9_index_at_6000_is_varies(self):
        screen = self.household(("headOfHousehold", 30, 32_820, STUDENT))

        self.assertEqual(self.make_calculator(screen).estimated_sai(self.member(screen, 0)), 6_000)
        self.assert_award(self.calculate(screen), VARIES_VALUE)

    def test_scenario_10_under_the_maximum_pell_line_the_index_is_zero(self):
        screen = self.household(("headOfHousehold", 30, 27_000, STUDENT))

        # The raw Formula B result is 3,312, which would be the 1,280 band.
        self.assertEqual(self.make_calculator(screen).estimated_sai(self.member(screen, 0)), 0)
        self.assert_award(self.calculate(screen), 3_098)

    def test_scenario_11_foster_child_is_independent(self):
        screen = self.household(
            ("headOfHousehold", 45, 40_000),
            ("fosterChild", 19, 0, {**STUDENT, "was_in_foster_care": False}),
        )

        self.assert_award(self.calculate(screen), 3_098)

    def test_scenario_12_index_at_10499_is_varies(self):
        screen = self.household(("headOfHousehold", 30, 42_563, STUDENT))

        self.assertEqual(self.make_calculator(screen).estimated_sai(self.member(screen, 0)), 10_499)
        self.assert_award(self.calculate(screen), VARIES_VALUE)

    def test_scenario_13_index_at_10500_is_not_eligible(self):
        screen = self.household(("headOfHousehold", 30, 42_565, STUDENT))

        self.assertEqual(self.make_calculator(screen).estimated_sai(self.member(screen, 0)), 10_500)
        self.assert_ineligible(self.calculate(screen))

    def test_scenario_14_dependent_with_no_parent_is_varies(self):
        screen = self.household(
            ("headOfHousehold", 68, 0, {"income": {"sSRetirement": 21_600}}),
            ("grandChild", 19, 0, STUDENT),
        )

        self.assertIsNone(self.make_calculator(screen).estimated_sai(self.member(screen, 1)))
        self.assert_award(self.calculate(screen), VARIES_VALUE)


class TestEdges(NjTagTestCase):
    def test_a_student_not_answered_is_not_eligible(self):
        screen = self.household(("headOfHousehold", 30, 0, {**STUDENT, "student": None}))

        self.assert_ineligible(self.calculate(screen))

    def test_full_time_not_answered_is_not_eligible(self):
        screen = self.household(("headOfHousehold", 30, 0, {**STUDENT, "student_full_time": None}))

        self.assert_ineligible(self.calculate(screen))

    def test_job_training_not_answered_is_not_job_training(self):
        screen = self.household(("headOfHousehold", 30, 0, {**STUDENT, "student_job_training_program": None}))

        self.assert_award(self.calculate(screen), 3_098)

    def test_band_edges(self):
        # Boundaries of the crosswalk, tested on the award itself: the index just under and at each edge.
        calculator = self.make_calculator(self.household(("headOfHousehold", 30, 0, STUDENT)))
        student = self.member(calculator.screen, 0)
        for sai, expected in [
            (-1_500, 3_098),
            (0, 3_098),
            (1, 2_546),
            (999, 2_546),
            (1_000, 2_206),
            (2_999, 2_206),
            (3_000, 1_280),
            (5_999, 1_280),
            (6_000, VARIES_VALUE),
            (10_499, VARIES_VALUE),
            (10_500, 0),
        ]:
            with self.subTest(sai=sai):
                calculator.estimated_sai = lambda _student, sai=sai: sai
                calculator._awards.clear()  # `award` is cached per student
                self.assertEqual(calculator.award(student), expected)

    def test_a_flagged_foster_youth_is_independent(self):
        screen = self.household(
            ("headOfHousehold", 45, 40_000),
            ("child", 19, 0, {**STUDENT, "was_in_foster_care": True}),
        )

        self.assert_award(self.calculate(screen), 3_098)

    def test_missing_income_answers_skip_the_program(self):
        screen = self.household(("headOfHousehold", 30, 0, STUDENT))

        with self.assertRaises(DependencyError):
            self.calculate(screen, missing=("income_amount",))


class TestVariesOverride(NjTagTestCase):
    def override_applies(self, screen: Screen) -> bool:
        override = TranslationOverride.objects.new_translation_override("nj", "nj_tag_varies", "estimated_value")
        override.program = self.program
        override.save()
        return NjTagVaries(screen, override, Dependencies()).calc()

    def test_registered(self):
        self.assertIs(warning_calculators["nj_tag_varies"], NjTagVaries)

    def test_applies_when_the_amount_is_unknown(self):
        screen = self.household(("headOfHousehold", 30, 32_820, STUDENT))

        self.assertTrue(self.override_applies(screen))

    def test_applies_for_a_dependent_with_no_parent(self):
        screen = self.household(("headOfHousehold", 68, 0), ("grandChild", 19, 0, STUDENT))

        self.assertTrue(self.override_applies(screen))

    def test_applies_when_one_of_two_students_is_unknown(self):
        screen = self.household(
            ("headOfHousehold", 68, 0),
            ("grandChild", 19, 0, STUDENT),
            ("grandChild", 20, 0, STUDENT),
        )
        # Neither grandchild has a parent in the household, so both start out unknown; a foster
        # care history makes the second independent, so it gets an estimate and the first does not.
        first, second = self.member(screen, 1), self.member(screen, 2)
        second.was_in_foster_care = True
        second.save()

        calculator = NjTag(screen, self.program, {}, Dependencies())
        self.assertIsNone(calculator.estimated_sai(first))
        self.assertIsInstance(calculator.estimated_sai(second), int)
        self.assertTrue(self.override_applies(screen))

    def test_does_not_apply_when_every_amount_is_estimated(self):
        screen = self.household(("headOfHousehold", 30, 0, STUDENT))

        self.assertFalse(self.override_applies(screen))

    def test_does_not_apply_to_a_household_with_no_eligible_student(self):
        screen = self.household(("headOfHousehold", 30, 0))

        self.assertFalse(self.override_applies(screen))

    def test_is_skipped_when_a_dependency_is_missing(self):
        screen = self.household(("headOfHousehold", 30, 32_820, STUDENT))
        override = TranslationOverride.objects.new_translation_override("nj", "nj_tag_varies", "estimated_value")
        override.program = self.program
        override.save()

        self.assertFalse(NjTagVaries(screen, override, Dependencies(["income_amount"])).calc())
