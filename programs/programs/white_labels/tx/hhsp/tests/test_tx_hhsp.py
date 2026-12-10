"""Tests for the Texas Homeless Housing and Services Program (HHSP).

Scenarios 1–7 are the spec's §8 test scenarios, one test each
(program-ops `programs/white_labels/tx/hhsp/tx_hhsp_spec.md`). An eligible household is valued at
the 1-dollar sentinel; the "Varies" text comes from the program record.
"""

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.tx.hhsp.calculator import TxHhsp
from programs.util import DependencyError
from screener.models import Screen


class TestTxHhsp(CustomCalculatorTestCase):
    calculator_class = TxHhsp
    white_label_code = "tx"
    state_code = "TX"
    default_zipcode = "77002"
    default_county = "Harris"
    needs_program_row = False

    def single_adult(self, yearly_income: int = 0, county: str = "Harris", zipcode: str = "77002") -> Screen:
        screen = self.make_screen(household_size=1, county=county, zipcode=zipcode)
        self.add_member(screen, "headOfHousehold", 35, yearly_income=yearly_income)
        return screen

    def dallas_family_of_four(self, yearly_income: int) -> Screen:
        screen = self.make_screen(household_size=4, county="Dallas", zipcode="75201")
        self.add_member(screen, "headOfHousehold", 38, yearly_income=yearly_income)
        self.add_member(screen, "spouse", 36)
        self.add_member(screen, "child", 10)
        self.add_member(screen, "child", 7)
        return screen

    def assert_eligible(self, e: Eligibility) -> None:
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 1)

    def assert_ineligible(self, e: Eligibility) -> None:
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    # --- class attributes ---

    def test_program_code_matches_record(self) -> None:
        self.assertEqual(TxHhsp.program_code, "tx_hhsp")

    def test_valued_per_household_at_the_sentinel(self) -> None:
        self.assertEqual(TxHhsp.payment_unit, PaymentUnit.HOUSEHOLD)
        self.assertEqual(TxHhsp.amount, 1)
        self.assertEqual(TxHhsp.member_amount, 0)

    def test_dependencies(self) -> None:
        self.assertEqual(
            TxHhsp.dependencies,
            ["county", "household_size", "income_amount", "income_frequency"],
        )

    def test_served_counties(self) -> None:
        """The principal county of each of the nine funded cities; Arlington and Fort Worth share Tarrant."""
        self.assertEqual(
            set(TxHhsp.income_limits),
            {"Tarrant", "Travis", "Nueces", "Dallas", "El Paso", "Harris", "Collin", "Bexar"},
        )

    def test_income_table_has_eight_rising_sizes_per_county(self) -> None:
        for county, limits in TxHhsp.income_limits.items():
            with self.subTest(county=county):
                self.assertEqual(len(limits), 8)
                self.assertEqual(list(limits), sorted(limits))

    # --- spec §8 scenarios ---

    def test_scenario_1_houston_adult_with_no_income(self) -> None:
        self.assert_eligible(self.calculate(self.single_adult()))

    def test_scenario_2_single_adult_exactly_at_the_limit(self) -> None:
        """The line is "below 30 percent", so a household exactly at it fails."""
        self.assert_ineligible(self.calculate(self.single_adult(yearly_income=21_850)))

    def test_scenario_3_single_adult_one_dollar_under_the_limit(self) -> None:
        self.assert_eligible(self.calculate(self.single_adult(yearly_income=21_849)))

    def test_scenario_4_dallas_family_of_four_exactly_at_the_limit(self) -> None:
        self.assert_ineligible(self.calculate(self.dallas_family_of_four(36_350)))

    def test_scenario_5_dallas_family_of_four_one_dollar_under_the_limit(self) -> None:
        self.assert_eligible(self.calculate(self.dallas_family_of_four(36_349)))

    def test_scenario_6_lubbock_adult_with_no_income(self) -> None:
        """Lubbock County has no HHSP-funded city."""
        self.assert_ineligible(self.calculate(self.single_adult(county="Lubbock", zipcode="79401")))

    def test_scenario_7_pasadena_adult_in_harris_county(self) -> None:
        """Approximation `city_limits`: a Harris County suburb outside Houston is shown the program."""
        self.assert_eligible(self.calculate(self.single_adult(zipcode="77506")))

    # --- income_limit edges ---

    def test_household_of_nine_uses_the_eight_person_limit(self) -> None:
        """Approximation `large_household_size`: the table stops at 8 people."""
        for income, eligible in ((41_199, True), (41_200, False)):
            with self.subTest(income=str(income)):
                screen = self.make_screen(household_size=9)
                self.add_member(screen, "headOfHousehold", 40, yearly_income=income)
                for _ in range(8):
                    self.add_member(screen, "child", 5)

                self.assertEqual(self.calculate(screen).eligible, eligible)

    def test_income_counts_every_member_and_every_type(self) -> None:
        """Gross income is the whole household's, earned and unearned."""
        screen = self.make_screen(household_size=2)
        self.add_member(screen, "headOfHousehold", 40, yearly_income=20_000)
        spouse = self.add_member(screen, "spouse", 40)
        self.add_income(spouse, 5_000, income_type="sSDisability", frequency="yearly")

        # 25,000 is at the Harris 2-person line; neither member alone reaches it
        self.assert_ineligible(self.calculate(screen))

    def test_limit_read_from_the_households_own_county(self) -> None:
        """Travis's 1-person line is above Harris's, so the same income passes in Austin only."""
        self.assert_ineligible(self.calculate(self.single_adult(yearly_income=25_000)))
        self.assert_eligible(self.calculate(self.single_adult(yearly_income=25_000, county="Travis", zipcode="78701")))

    def test_each_served_county_at_its_own_line(self) -> None:
        """Figures copied from TDHCA's 2026 ESG table, not read back from the calculator."""
        cases = (
            # county, ZIP in that county, household size, 30% AMFI figure
            ("Tarrant", "76102", 3, 29_800),
            ("Tarrant", "76102", 8, 43_700),
            ("Travis", "78701", 3, 36_300),
            ("Travis", "78701", 8, 53_200),
            ("Nueces", "78401", 3, 22_600),
            ("Nueces", "78401", 8, 33_150),
            ("Dallas", "75201", 3, 32_750),
            ("Dallas", "75201", 8, 48_000),
            ("El Paso", "79901", 3, 22_600),
            ("El Paso", "79901", 8, 33_150),
            ("Harris", "77002", 3, 28_100),
            ("Harris", "77002", 8, 41_200),
            ("Collin", "75074", 3, 32_750),
            ("Collin", "75074", 8, 48_000),
            ("Bexar", "78205", 3, 27_200),
            ("Bexar", "78205", 8, 39_900),
        )
        for county, zipcode, size, limit in cases:
            for income, eligible in ((limit - 1, True), (limit, False)):
                with self.subTest(county=county, size=size, income=str(income)):
                    screen = self.make_screen(household_size=size, county=county, zipcode=zipcode)
                    self.add_member(screen, "headOfHousehold", 40, yearly_income=income)
                    for _ in range(size - 1):
                        self.add_member(screen, "child", 5)

                    self.assertEqual(self.calculate(screen).eligible, eligible)

    # --- missing answers ---

    def test_cents_over_the_line_fail(self) -> None:
        """Income is compared unrounded, so a few cents over the whole-dollar line still fails."""
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, "headOfHousehold", 35)
        self.add_income(head, 21_850.40, frequency="yearly")

        self.assert_ineligible(self.calculate(screen))

    def test_split_income_exactly_at_the_line_fails(self) -> None:
        """Three incomes adding to the Harris 3-person line sum to 28,099.999… as floats."""
        screen = self.make_screen(household_size=3)
        for relationship, income in (("headOfHousehold", 3.69), ("spouse", 21_020.17), ("child", 7_076.14)):
            member = self.add_member(screen, relationship, 30)
            self.add_income(member, income, frequency="yearly")

        self.assert_ineligible(self.calculate(screen))

    def test_annualized_fraction_of_a_cent_under_the_line_passes(self) -> None:
        """Weekly pay annualizes to fractions of a cent: 400.04 × 52.1429 + 990.75 = 21,849.9957."""
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, "headOfHousehold", 35)
        self.add_income(head, 400.04, frequency="weekly")
        self.add_income(head, 990.75, frequency="yearly")

        self.assert_eligible(self.calculate(screen))

    def test_income_table_is_read_only(self) -> None:
        with self.assertRaises(TypeError):
            TxHhsp.income_limits["Lubbock"] = (1,) * 8

    def test_blank_county_is_not_served(self) -> None:
        self.assert_ineligible(self.calculate(self.single_adult(county="")))

    def test_missing_county_skips_the_program(self) -> None:
        with self.assertRaises(DependencyError):
            self.calculate(self.single_adult(), missing=("county",))
