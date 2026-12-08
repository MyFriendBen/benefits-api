"""IL Rental Housing Support scenarios, one per spec section 8, plus the structural checks.

Spec: program-ops `programs/white_labels/il/rhs/il_rhs_spec.md`. Each scenario states a monthly
value; the calculator returns the annual figure every program value carries, so each
assertion is the monthly amount times 12.

Not tested, because the calculator does not evaluate them (spec section 3): the Long Term
Operating Support and IDOC Re-Entry routes, and the gaps section 5 marks as unevaluated.
"""

from decimal import Decimal

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.il.rhs.calculator import (
    INCOME_LIMITS_30_PERCENT,
    MAXIMUM_RENTS,
    TENANT_CONTRIBUTION_BANDS,
    IlRhs,
)
from configuration.white_labels.il import IlConfigurationData
from screener.models import Screen
from screener.serializers import _write_current_benefits
from screener.tests.helpers import seed_program

CHAMPAIGN = ("61820", "Champaign")
# The screener asks the full-time question only once "student" is ticked, and clears it when
# "student" is unticked, so a full-time student always carries both flags.
STUDENT = {"student": True, "student_full_time": True}


class IlRhsTestCase(CustomCalculatorTestCase):
    calculator_class = IlRhs
    white_label_code = "il"
    state_code = "IL"
    default_zipcode, default_county = CHAMPAIGN
    # The calculator never reads `self.program`.
    needs_program_row = False
    # The calculator reads age only through `calc_age()`.
    stores_age = False

    def household(self, *members: tuple, location: tuple[str, str] = CHAMPAIGN) -> Screen:
        """A household of `(relationship, age, yearly_wages, flags)` members."""
        zipcode, county = location
        screen = self.make_screen(household_size=len(members), zipcode=zipcode, county=county)
        for relationship, age, wages, *flags in members:
            self.add_member(screen, relationship, age=age, yearly_income=wages, **(flags[0] if flags else {}))

        return screen

    def single(self, wages: int, location: tuple[str, str] = CHAMPAIGN) -> Screen:
        return self.household(("headOfHousehold", 40, wages), location=location)

    def family(self, head: tuple[int, int], spouse_age: int, *child_ages: int) -> Screen:
        """A head `(age, yearly_wages)`, a spouse with no income, and children of the given ages."""
        head_age, head_wages = head
        members = [("headOfHousehold", head_age, head_wages), ("spouse", spouse_age, 0)]
        members += [("child", age, 0) for age in child_ages]
        return self.household(*members)

    def assert_monthly(self, e: Eligibility, monthly: int) -> None:
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, monthly * 12)

    def assert_ineligible(self, e: Eligibility) -> None:
        self.assertFalse(e.eligible)


class TestStructure(IlRhsTestCase):
    def test_program_code_matches_the_record(self) -> None:
        self.assertEqual(IlRhs.program_code, "il_rhs")

    def test_paid_for_the_household(self) -> None:
        self.assertEqual(IlRhs.payment_unit, PaymentUnit.HOUSEHOLD)

    def test_21_served_counties_with_both_tables(self) -> None:
        self.assertEqual(len(INCOME_LIMITS_30_PERCENT), 21)
        self.assertEqual(set(INCOME_LIMITS_30_PERCENT), set(MAXIMUM_RENTS))
        self.assertTrue(all(len(limits) == 8 for limits in INCOME_LIMITS_30_PERCENT.values()))
        self.assertTrue(all(len(rents) == 5 for rents in MAXIMUM_RENTS.values()))

    def test_county_names_match_the_screener(self) -> None:
        # The service-area check is an exact match on `Screen.county`, so a name the IL ZIP map
        # never produces (`LaSalle` for `La Salle`) would silently leave that county unserved.
        screener_counties = {
            county for counties in IlConfigurationData.counties_by_zipcode.values() for county in counties
        }
        self.assertEqual(set(INCOME_LIMITS_30_PERCENT) - screener_counties, set())

    def test_missing_county_drops_the_program(self) -> None:
        screen = self.single(9_000)
        calculator = self.make_calculator(screen, missing=("county",))

        self.assertFalse(calculator.can_calc())


class TestSpecScenarios(IlRhsTestCase):
    def test_scenario_01_single_adult_below_the_limit(self) -> None:
        self.assert_monthly(self.calculate(self.single(9_000)), 1_248 - 117)

    def test_scenario_02_single_adult_at_the_limit(self) -> None:
        self.assert_monthly(self.calculate(self.single(23_310)), 1_248 - 467)

    def test_scenario_03_single_adult_one_dollar_over(self) -> None:
        self.assert_ineligible(self.calculate(self.single(23_311)))

    def test_scenario_04_four_people_at_their_limit(self) -> None:
        screen = self.household(("headOfHousehold", 35, 33_270), ("spouse", 33, 0), ("child", 10, 0), ("child", 6, 0))
        self.assert_monthly(self.calculate(screen), 1_498 - 750)

    def test_scenario_05_four_people_one_dollar_over(self) -> None:
        screen = self.household(("headOfHousehold", 35, 33_271), ("spouse", 33, 0), ("child", 10, 0), ("child", 6, 0))
        self.assert_ineligible(self.calculate(screen))

    def test_scenario_06_housing_choice_voucher(self) -> None:
        screen = self.single(9_000)
        seed_program(self.white_label, "il_hcv")
        _write_current_benefits(screen, ["il_hcv"])
        screen.invalidate_current_benefits_cache()

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_07_county_with_no_local_agency(self) -> None:
        self.assert_ineligible(self.calculate(self.single(9_000, location=("62914", "Alexander"))))

    def test_scenario_08_suburban_cook_takes_cooks_rent(self) -> None:
        self.assert_monthly(self.calculate(self.single(9_000, location=("60004", "Cook"))), 1_897 - 117)

    def test_scenario_09_six_people_three_bedrooms(self) -> None:
        self.assert_monthly(self.calculate(self.family((38, 25_000), 36, 14, 12, 9, 6)), 1_730 - 667)

    def test_scenario_10_seven_people_four_bedrooms(self) -> None:
        self.assert_monthly(self.calculate(self.family((40, 20_000), 38, 15, 13, 11, 8, 5)), 1_930 - 567)

    def test_scenario_11_eleven_people_above_the_published_tables(self) -> None:
        self.assert_monthly(self.calculate(self.family((45, 36_000), 43, 17, 16, 15, 14, 12, 11, 9, 7, 5)), 2_130 - 875)

    def test_scenario_12_no_income(self) -> None:
        self.assert_monthly(self.calculate(self.single(0)), 1_248)

    def test_scenario_13_lowest_paid_band(self) -> None:
        self.assert_monthly(self.calculate(self.single(3_000)), 1_248 - 29)

    def test_scenario_14_ten_thousand_band(self) -> None:
        self.assert_monthly(self.calculate(self.single(12_000)), 1_248 - 233)

    def test_scenario_15_aurora_passes_on_its_county(self) -> None:
        self.assert_monthly(self.calculate(self.single(9_000, location=("60505", "Kane"))), 1_897 - 117)

    def test_scenario_16_minor_earnings_not_counted(self) -> None:
        screen = self.household(("headOfHousehold", 45, 22_000), ("child", 16, 5_000))
        self.assert_monthly(self.calculate(screen), 1_248 - 467)

    def test_scenario_17_student_over_18_counts_480(self) -> None:
        screen = self.household(("headOfHousehold", 45, 22_000), ("child", 19, 5_000, STUDENT))
        self.assert_monthly(self.calculate(screen), 1_248 - 467)

    def test_scenario_18_member_aged_18_adds_no_income(self) -> None:
        screen = self.household(("headOfHousehold", 45, 22_000), ("child", 18, 5_000))
        self.assert_monthly(self.calculate(screen), 1_248 - 467)

    def test_scenario_19_nine_people_under_their_own_limit(self) -> None:
        self.assert_monthly(self.calculate(self.family((45, 46_000), 43, 17, 15, 13, 11, 9, 7, 5)), 2_130 - 875)

    def test_scenario_20_nine_people_over_their_own_limit(self) -> None:
        self.assert_ineligible(self.calculate(self.family((45, 47_000), 43, 17, 15, 13, 11, 9, 7, 5)))

    def test_scenario_21_county_whose_agency_withdrew(self) -> None:
        self.assert_ineligible(self.calculate(self.single(9_000, location=("62301", "Adams"))))


class TestCountableIncome(IlRhsTestCase):
    def income(self, screen: Screen) -> Decimal:
        return self.make_calculator(screen).countable_income()

    def test_adult_over_18_counts_in_full(self) -> None:
        screen = self.household(("headOfHousehold", 45, 18_000), ("child", 19, 5_000))
        self.assertEqual(self.income(screen), Decimal(23_000))

    def test_unanswered_student_question_counts_as_not_a_student(self) -> None:
        screen = self.household(
            ("headOfHousehold", 45, 18_000), ("child", 19, 5_000, {"student": True, "student_full_time": None})
        )
        self.assertEqual(self.income(screen), Decimal(23_000))

    def test_student_keeps_unearned_income_and_earnings_under_the_cap(self) -> None:
        screen = self.household(("headOfHousehold", 45, 18_000), ("child", 20, 300, STUDENT))
        student = screen.household_members.get(relationship="child")
        self.add_income(student, 1_000, income_type="sSI", frequency="yearly")

        self.assertEqual(self.income(screen), Decimal(18_000 + 300 + 1_000))

    def test_student_head_or_spouse_counts_in_full(self) -> None:
        screen = self.household(
            ("headOfHousehold", 25, 9_000, STUDENT),
            ("spouse", 24, 6_000, STUDENT),
        )
        self.assertEqual(self.income(screen), Decimal(15_000))

    def test_minor_spouse_counts_in_full(self) -> None:
        screen = self.household(("headOfHousehold", 19, 9_000), ("spouse", 17, 6_000))
        self.assertEqual(self.income(screen), Decimal(15_000))

    def test_minor_unearned_income_not_counted(self) -> None:
        screen = self.household(("headOfHousehold", 45, 9_000), ("child", 10, 0))
        child = screen.household_members.get(relationship="child")
        self.add_income(child, 2_000, income_type="sSI", frequency="yearly")

        self.assertEqual(self.income(screen), Decimal(9_000))


class TestIncomeLimit(IlRhsTestCase):
    def limit(self, size: int) -> Decimal:
        screen = self.make_screen(household_size=size)
        return self.make_calculator(screen).income_limit()

    def test_published_sizes_read_the_table(self) -> None:
        self.assertEqual(self.limit(1), Decimal(23_310))
        self.assertEqual(self.limit(8), Decimal(43_920))

    def test_larger_households_extend_the_four_person_limit(self) -> None:
        self.assertEqual(self.limit(9), Decimal("46578.00"))
        self.assertEqual(self.limit(11), Decimal("51901.20"))


class TestValue(IlRhsTestCase):
    def test_bedroom_count(self) -> None:
        for size, bedrooms in ((1, 1), (2, 1), (3, 2), (4, 2), (5, 3), (8, 4), (9, 5), (11, 5)):
            with self.subTest(size=size):
                calculator = self.make_calculator(self.make_screen(household_size=size))
                self.assertEqual(calculator.bedroom_count(), bedrooms)

    def test_contribution_band_edges(self) -> None:
        cases = (
            (Decimal(0), 0),
            (Decimal("0.01"), 29),
            (Decimal("4999.99"), 29),
            (Decimal(5_000), 117),
            (Decimal("9999.99"), 117),
            (Decimal(25_000), 583),
            (Decimal(30_000), 700),
            (Decimal(40_000), 700),
        )
        for income, contribution in cases:
            with self.subTest(income=str(income)):
                self.assertEqual(IlRhs.tenant_contribution(income, 1), contribution)

    def test_value_is_positive_for_every_county_size_and_band(self) -> None:
        # The frontend hides a program worth 0, so an eligible household must never land there.
        band_incomes = [Decimal(0), Decimal("0.01")] + [Decimal(lower) for lower, _ in TENANT_CONTRIBUTION_BANDS]
        for county, rents in MAXIMUM_RENTS.items():
            for bedrooms in range(1, 6):
                for income in band_incomes:
                    with self.subTest(county=county, bedrooms=bedrooms, income=str(income)):
                        contribution = IlRhs.tenant_contribution(income, bedrooms)
                        self.assertGreater(rents[bedrooms - 1] - contribution, 0)
