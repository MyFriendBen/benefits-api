"""
NJ ACA Premium Tax Credit (``NjAca``): one test per Test Scenario in the NJ spec
(``programs/cross_white_label/aca/nj/aca_nj_spec.md`` in program-ops), then NJ's benchmark
premium and the paths no scenario reaches.

Every scenario but 20 is screened between November 1, 2026 and October 31, 2027 (coverage year
2027), so the reference date is pinned inside that window; scenario 20 pins it to October 15,
2026 (coverage year 2026). NJ Medicaid and NJ CHIP results are passed
in, as the screener does, rather than calculated: scenarios 4 and 7 are adults NJ FamilyCare
covers, and scenario 13's child is one NJ CHIP covers.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from programs.framework.base import Eligibility, MemberEligibility
from programs.programs.cross_white_label.aca.nj import NJ_BASE_RATES, NjAca
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError, UpstreamAbsentError
from screener.models import HouseholdMember, Screen


def covers(*members: HouseholdMember) -> Eligibility:
    """An upstream program's result that finds exactly ``members`` eligible."""
    result = Eligibility()
    for member in members:
        result.add_member_eligibility(MemberEligibility(member))

    return result


def nj_familycare(medicaid: tuple = (), chip: tuple = ()) -> dict[str, Eligibility]:
    """NJ Medicaid's and NJ CHIP's results; nobody is covered unless named."""
    return {"nj_medicaid": covers(*medicaid), "nj_chip": covers(*chip)}


class NjAcaTestCase(CustomCalculatorTestCase):
    calculator_class = NjAca
    white_label_code = "nj"
    state_code = "NJ"
    fpl_year = "2026"
    default_zipcode = "07102"
    default_county = "Essex County"
    reference_date = date(2026, 11, 15)

    def calculate_nj(self, screen: Screen, medicaid: tuple = (), chip: tuple = ()) -> Eligibility:
        return self.calculate(screen, data=nj_familycare(medicaid, chip))

    def member_result(self, e: Eligibility, member: HouseholdMember) -> MemberEligibility:
        return next(member_e for member_e in e.eligible_members if member_e.member.id == member.id)

    def single_adult(self, age: int = 40, wages: int = 40_000) -> tuple[Screen, HouseholdMember]:
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=age, yearly_income=wages)
        return screen, head


class TestNjAcaRegistration(NjAcaTestCase):
    def test_program_code(self):
        self.assertEqual(NjAca.program_code, "nj_aca_ptc")

    def test_reads_nj_familycare_medicaid_and_chip(self):
        self.assertEqual(NjAca.medicaid_chip_program_codes, ("nj_medicaid", "nj_chip"))
        self.assertEqual(NjAca.gates_on, ("nj_medicaid", "nj_chip"))


class TestNjAcaScenarios(NjAcaTestCase):
    def test_scenario_1_single_adult_at_250_percent(self):
        screen, _ = self.single_adult(wages=40_000)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 4_311)

    def test_scenario_2_single_adult_exactly_at_400_percent(self):
        screen, _ = self.single_adult(wages=63_840)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 1_251)

    def test_scenario_3_single_adult_one_dollar_over_400_percent(self):
        screen, _ = self.single_adult(wages=63_841)

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)

    def test_scenario_4_single_adult_one_dollar_under_the_poverty_line(self):
        screen, head = self.single_adult(wages=15_959)

        e = self.calculate_nj(screen, medicaid=(head,))

        self.assertFalse(e.eligible)
        self.assertFalse(self.member_result(e, head).eligible)

    def test_scenario_5_family_of_three_exactly_at_400_percent(self):
        screen = self.make_screen(household_size=3)
        self.add_member(screen, age=40, yearly_income=109_280)
        self.add_member(screen, relationship="spouse", age=40)
        self.add_member(screen, relationship="child", age=10)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 9_036)

    def test_scenario_6_family_of_three_one_dollar_over_400_percent(self):
        screen = self.make_screen(household_size=3)
        self.add_member(screen, age=40, yearly_income=109_281)
        self.add_member(screen, relationship="spouse", age=40)
        self.add_member(screen, relationship="child", age=10)

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)

    def test_scenario_7_single_adult_nj_familycare_would_cover(self):
        screen, head = self.single_adult(wages=18_000)

        e = self.calculate_nj(screen, medicaid=(head,))

        self.assertFalse(e.eligible)
        self.assertFalse(self.member_result(e, head).eligible)

    def test_scenario_8_single_adult_reporting_medicaid(self):
        screen, head = self.single_adult(wages=40_000)
        self.add_insurance(head, medicaid=True, none=False)

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)

    def test_scenario_9_adult_aged_66_drawing_social_security_retirement(self):
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=66, yearly_income=20_000)
        self.add_income(head, 20_000, income_type="sSRetirement", frequency="yearly")

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)

    def test_scenario_10_adult_under_65_drawing_social_security_disability(self):
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=50, yearly_income=20_000)
        self.add_income(head, 15_000, income_type="sSDisability", frequency="yearly")

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)

    def test_scenario_11_single_adult_enrolled_in_job_based_coverage(self):
        screen, head = self.single_adult(wages=40_000)
        self.add_insurance(head, employer=True, none=False)

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)

    def test_scenario_12_couple_where_only_the_spouse_has_job_based_coverage(self):
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=40, yearly_income=50_000)
        spouse = self.add_member(screen, relationship="spouse", age=40)
        self.add_insurance(spouse, employer=True, none=False)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 3_800)
        self.assertTrue(self.member_result(e, head).eligible)
        self.assertFalse(self.member_result(e, spouse).eligible)

    def test_scenario_13_parent_and_child_nj_chip_would_cover(self):
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=40, yearly_income=50_000)
        child = self.add_member(screen, relationship="child", age=10)

        e = self.calculate_nj(screen, chip=(child,))

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 3_800)
        self.assertTrue(self.member_result(e, head).eligible)
        # The spec's Kills: the household is eligible either way, so only Person 2's own
        # result catches an NJ CHIP left out of the list.
        self.assertFalse(self.member_result(e, child).eligible)

    def test_scenario_14_adult_aged_62_drawing_social_security_retirement(self):
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=62, yearly_income=20_000)
        self.add_income(head, 20_000, income_type="sSRetirement", frequency="yearly")

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 14_014)

    def parent_and_teen(self, parent_wages: int, teen_wages: int) -> tuple[Screen, HouseholdMember, HouseholdMember]:
        """Scenarios 15–17: a parent aged 62 and a 16-year-old on job-based coverage."""
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=62, yearly_income=parent_wages)
        teen = self.add_member(screen, relationship="child", age=16, yearly_income=teen_wages)
        self.add_insurance(teen, employer=True, none=False)
        return screen, head, teen

    def test_scenario_15_teen_one_dollar_under_the_dependent_filing_threshold(self) -> None:
        screen, head, teen = self.parent_and_teen(70_000, 16_599)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 10_324)
        self.assertTrue(self.member_result(e, head).eligible)
        self.assertFalse(self.member_result(e, teen).eligible)

    def test_scenario_16_teen_exactly_at_the_dependent_filing_threshold(self) -> None:
        screen, _, _ = self.parent_and_teen(70_000, 16_600)

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)
        # The teen must file, so their wages count: $86,600 > 4.00 × $21,640 = $86,560.
        self.assertEqual(self.make_calculator(screen, data=nj_familycare()).household_income(), 86_600)

    def test_scenario_17_teen_who_must_file_only_on_total_income(self) -> None:
        screen, _, teen = self.parent_and_teen(81_000, 5_000)
        self.add_income(teen, 1_000, income_type="investment", frequency="yearly")

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)
        # $6,000 is over the teen's $5,500 standard deduction, so it counts: $87,000 > $86,560.
        self.assertEqual(self.make_calculator(screen, data=nj_familycare()).household_income(), 87_000)

    def test_scenario_18_single_adult_in_a_county_where_wellcare_is_second_lowest(self):
        screen = self.make_screen(household_size=1, zipcode="07601", county="Bergen County")
        self.add_member(screen, age=40, yearly_income=40_000)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 4_941)

    def test_scenario_19_single_adult_in_a_county_where_oscar_is_second_lowest(self):
        screen = self.make_screen(household_size=1, zipcode="08801", county="Hunterdon County")
        self.add_member(screen, age=40, yearly_income=40_000)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 4_953)

    def test_scenario_21_adult_turning_65_in_july_drawing_social_security_retirement(self):
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=None, birth_year_month=date(1962, 7, 1), yearly_income=20_000)
        self.add_income(head, 20_000, income_type="sSRetirement", frequency="yearly")

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 6 * (1_521 - 289))

    def test_scenario_22_single_adult_between_133_and_150_percent(self):
        screen, _ = self.single_adult(wages=22_800)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 6_909)

    def test_scenario_23_single_adult_at_175_percent(self):
        screen, _ = self.single_adult(wages=27_930)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 6_228)

    def pension_at_66(self, pension: int) -> tuple[Screen, HouseholdMember]:
        """Scenarios 24–25: NJ Medicaid finds the adult ineligible (``calculate_nj`` covers
        nobody by default), as the pension is over NJ FamilyCare's aged limit."""
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=66)
        self.add_income(head, pension, income_type="pension", frequency="yearly")
        return screen, head

    def test_scenario_24_adult_aged_66_with_a_pension_under_133_percent(self):
        screen, head = self.pension_at_66(21_226)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 17_795)
        self.assertTrue(self.member_result(e, head).eligible)

    def test_scenario_25_adult_aged_66_with_a_pension_at_133_percent(self):
        screen, head = self.pension_at_66(21_227)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 17_565)
        self.assertTrue(self.member_result(e, head).eligible)

    def test_scenario_26_child_alone_in_the_coverage_family_whose_credit_is_zero(self):
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=40, yearly_income=82_232)
        self.add_insurance(head, employer=True, none=False)
        child = self.add_member(screen, relationship="child", age=10)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 0)
        self.assertFalse(self.member_result(e, head).eligible)
        self.assertTrue(self.member_result(e, child).eligible)

    def test_scenario_27_parent_and_four_children_where_only_three_are_priced(self):
        screen = self.make_screen(household_size=5)
        self.add_member(screen, age=40, yearly_income=146_984)
        for _ in range(4):
            self.add_member(screen, relationship="child", age=10)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 6_715)

    def test_scenario_28_adult_turning_65_in_january_drawing_social_security_retirement(self):
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=None, birth_year_month=date(1962, 1, 1), yearly_income=20_000)
        self.add_income(head, 20_000, income_type="sSRetirement", frequency="yearly")

        e = self.calculate_nj(screen)

        self.assertFalse(e.eligible)


class TestNjAcaScenario20(NjAcaTestCase):
    """Screened before open enrollment for 2027: coverage year 2026, on 2026 rates and table."""

    reference_date = date(2026, 10, 15)
    # The guideline in effect when open enrollment for 2026 opened, which the 2026 coverage year
    # reads.
    fpl_year = "2025"

    def test_scenario_20_single_adult_screened_before_open_enrollment(self):
        screen, _ = self.single_adult(wages=40_000)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 3_101)


class TestNjAcaBenchmarkPremium(NjAcaTestCase):
    def test_base_rate_times_the_age_factor(self):
        screen, head = self.single_adult(age=40)

        calculator = self.make_calculator(screen, data=nj_familycare())

        self.assertEqual(calculator.benchmark_premium([head]), Decimal("506.97") * Decimal("1.278"))

    def test_the_base_rate_is_read_by_county_for_2027(self):
        """All 21 counties, as the spec's §7 ``base_rate`` lists them."""
        expected = {
            **dict.fromkeys(
                (
                    "Atlantic",
                    "Burlington",
                    "Camden",
                    "Cape May",
                    "Essex",
                    "Gloucester",
                    "Hudson",
                    "Mercer",
                    "Middlesex",
                    "Monmouth",
                    "Ocean",
                    "Somerset",
                    "Union",
                ),
                "506.97",
            ),
            **dict.fromkeys(("Bergen", "Cumberland", "Morris", "Passaic", "Salem", "Sussex"), "548.06"),
            **dict.fromkeys(("Hunterdon", "Warren"), "548.87"),
        }
        self.assertEqual(len(expected), 21)
        for name, rate in expected.items():
            county = f"{name} County"
            with self.subTest(county=county):
                screen = self.make_screen(household_size=1, county=county)
                head = self.add_member(screen, age=40, yearly_income=40_000)

                calculator = self.make_calculator(screen, data=nj_familycare())

                self.assertEqual(calculator.benchmark_premium([head]), Decimal(rate) * Decimal("1.278"))

    def test_every_nj_county_has_a_rate_for_each_coverage_year(self):
        counties = set(NJ_BASE_RATES[2027])

        self.assertEqual(len(counties), 21)
        self.assertEqual(set(NJ_BASE_RATES[2026]), counties)
        self.assertEqual(set(NJ_BASE_RATES[2026].values()), {Decimal("426.25")})
        self.assertEqual(
            sorted(set(NJ_BASE_RATES[2027].values())), [Decimal("506.97"), Decimal("548.06"), Decimal("548.87")]
        )

    def test_a_coverage_year_the_table_does_not_list_raises(self):
        with patch.object(Screen, "get_reference_date", lambda _self: date(2027, 11, 1)):
            screen, head = self.single_adult()
            calculator = self.make_calculator(screen, data=nj_familycare())

            with self.assertRaisesRegex(ValueError, "coverage year 2028"):
                calculator.benchmark_premium([head])

    def test_a_county_the_table_does_not_list_raises(self):
        for county in ("", "Essex", "Not A County"):
            with self.subTest(county=county):
                screen = self.make_screen(household_size=1, county=county)
                head = self.add_member(screen, age=40, yearly_income=40_000)
                calculator = self.make_calculator(screen, data=nj_familycare())

                with self.assertRaisesRegex(ValueError, "base rate for county"):
                    calculator.benchmark_premium([head])

    def test_a_screen_without_a_county_is_left_out(self):
        self.assertIn("county", NjAca.dependencies)

        screen = self.make_screen(household_size=1, county=None)
        self.add_member(screen, age=40, yearly_income=40_000)

        with self.assertRaises(DependencyError):
            self.calculate(screen, data=nj_familycare(), missing=screen.missing_fields())

    def test_age_factors_at_the_table_edges(self):
        self.assertEqual(NjAca.age_rating_factor(0), Decimal("0.765"))
        self.assertEqual(NjAca.age_rating_factor(14), Decimal("0.765"))
        self.assertEqual(NjAca.age_rating_factor(15), Decimal("0.833"))
        self.assertEqual(NjAca.age_rating_factor(63), Decimal("2.952"))
        self.assertEqual(NjAca.age_rating_factor(64), Decimal("3.000"))
        self.assertEqual(NjAca.age_rating_factor(80), Decimal("3.000"))

    def test_only_the_three_oldest_dependent_children_under_20_are_priced(self):
        screen = self.make_screen(household_size=6)
        head = self.add_member(screen, age=40, yearly_income=60_000)
        spouse = self.add_member(screen, relationship="spouse", age=40)
        children = [self.add_member(screen, relationship="child", age=age) for age in (10, 10, 16, 17)]

        calculator = self.make_calculator(screen, data=nj_familycare())

        # 0.885 (17) + 0.859 (16) + 0.765 (one of the 10-year-olds)
        expected = Decimal("506.97") * (Decimal("1.278") * 2 + Decimal("2.509"))
        self.assertEqual(calculator.benchmark_premium([head, spouse, *children]), expected)

    def test_a_dependent_aged_20_is_priced_as_an_adult(self):
        screen = self.make_screen(household_size=5)
        head = self.add_member(screen, age=40, yearly_income=60_000)
        children = [self.add_member(screen, relationship="child", age=age) for age in (10, 10, 10)]
        student = self.add_member(screen, relationship="child", age=20, student=True)

        calculator = self.make_calculator(screen, data=nj_familycare())

        expected = Decimal("506.97") * (Decimal("1.278") + Decimal("0.765") * 3 + Decimal("0.970"))
        self.assertEqual(calculator.benchmark_premium([head, *children, student]), expected)

    def test_age_rating_needs_an_age(self):
        with self.assertRaises(ValueError):
            NjAca.age_rating_factor(None)


class TestNjAcaGates(NjAcaTestCase):
    def test_left_out_when_nj_medicaid_was_not_calculated(self):
        """NJ Medicaid is a PolicyEngine program, so while its row is switched off it isn't
        calculated, and this program is left out rather than guessed at."""
        screen, _ = self.single_adult()

        with self.assertRaises(UpstreamAbsentError):
            self.calculate(screen, data={"nj_chip": covers()})

    def test_left_out_when_nj_chip_was_not_calculated(self):
        screen, _ = self.single_adult()

        with self.assertRaises(UpstreamAbsentError):
            self.calculate(screen, data={"nj_medicaid": covers()})


class TestNjAcaOutsideTheScenarios(NjAcaTestCase):
    def test_a_member_turning_65_mid_year_on_retirement_income_counts_until_that_month(self):
        """Monthly path: in the coverage family for January–May only."""
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, age=None, birth_year_month=date(1962, 6, 1), yearly_income=20_000)
        self.add_income(head, 20_000, income_type="sSRetirement", frequency="yearly")

        e = self.calculate_nj(screen)

        # $40,000 is 250%, so 8.66%: $3,464 a year, $289 a month. Age 64 prices at 3.000:
        # $506.97 × 3.000 = $1,520.91, $1,521 a month. Five months of $1,521 − $289.
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5 * (1_521 - 289))

    def test_a_member_turning_65_mid_year_without_retirement_income_counts_all_year(self):
        screen = self.make_screen(household_size=1)
        self.add_member(screen, age=None, birth_year_month=date(1962, 6, 1), yearly_income=40_000)

        e = self.calculate_nj(screen)

        # Full-year path: $1,520.91 × 12 = $18,251, less $3,464.
        self.assertEqual(e.value, 18_251 - 3_464)

    def test_an_eligible_household_whose_contribution_exceeds_the_benchmark_gets_nothing(self):
        """Age 21 at 400%: $506.97 × 12 = $6,084 against a $6,524 contribution."""
        screen, _ = self.single_adult(age=21, wages=63_840)

        e = self.calculate_nj(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 0)

    def test_a_domestic_partner_is_left_out_with_their_income(self):
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=40, yearly_income=40_000)
        partner = self.add_member(screen, relationship="domesticPartner", age=40, yearly_income=40_000)

        e = self.calculate_nj(screen)

        # Scenario 1's household: the partner adds neither a person nor income.
        self.assertEqual(e.value, 4_311)
        self.assertTrue(self.member_result(e, head).eligible)
        self.assertFalse(self.member_result(e, partner).eligible)

    def test_a_roommate_is_not_in_the_coverage_family(self):
        screen = self.make_screen(household_size=2)
        self.add_member(screen, age=40, yearly_income=40_000)
        roommate = self.add_member(screen, relationship="roommate", age=40, yearly_income=40_000)

        e = self.calculate_nj(screen)

        self.assertEqual(e.value, 4_311)
        self.assertFalse(self.member_result(e, roommate).eligible)

    def test_reporting_va_or_medicare_takes_a_member_out(self):
        for coverage in ("va", "medicare", "chp"):
            with self.subTest(coverage=coverage):
                screen, head = self.single_adult()
                self.add_insurance(head, none=False, **{coverage: True})

                self.assertFalse(self.calculate_nj(screen).eligible)


class TestNjAcaCoverageYear(NjAcaTestCase):
    reference_date = None

    def coverage_year_on(self, day: date) -> int:
        with patch.object(Screen, "get_reference_date", lambda _self: day):
            screen, _ = self.single_adult()
            return self.make_calculator(screen, data=nj_familycare()).coverage_year()

    def test_open_enrollment_starts_next_years_coverage(self):
        self.assertEqual(self.coverage_year_on(date(2026, 10, 31)), 2026)
        self.assertEqual(self.coverage_year_on(date(2026, 11, 1)), 2027)
        self.assertEqual(self.coverage_year_on(date(2027, 10, 31)), 2027)

    def test_a_poverty_guideline_for_another_coverage_year_is_reported(self):
        """Before November 1, 2026 the coverage year is 2026, which uses the 2025 guideline;
        the record carries the 2026 one."""
        with patch.object(Screen, "get_reference_date", lambda _self: date(2026, 10, 15)):
            screen, _ = self.single_adult()
            with patch("programs.programs.cross_white_label.aca.mfb_base.capture_message") as report:
                self.calculate_nj(screen)

        report.assert_called()
        self.assertIn("2026 poverty guideline for coverage year 2026", report.call_args.args[0])
