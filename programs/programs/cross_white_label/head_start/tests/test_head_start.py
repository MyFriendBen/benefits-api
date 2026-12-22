from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase, add_expense, add_income
from programs.programs.cross_white_label.head_start.nc import NCHeadStart
from unittest.mock import patch
from datetime import date
from typing import ClassVar


class TestNCHeadStart(CustomCalculatorTestCase):
    """
    Test cases for NC Head Start Program Calculator

    These tests verify:
    - Location eligibility (county has market rates)
    - Presumptive eligibility (SNAP, TANF, SSI)
    - Income eligibility (130% FPL)
    - Housing cost adjustment (rent > 30% of income)
    - Age eligibility (0-5, 6-17 with disability, pregnant)
    - Value calculation (estimated annual savings by county and age, minus the parent fee)
    """

    calculator_class = NCHeadStart
    white_label_code = "nc"
    state_code = "NC"

    # Scenarios give literal 2025 birth years alongside the ages they had then.
    reference_date = date(2025, 6, 1)

    # 2025 Market rates from Google Sheet for 4-star child care centers
    MARKET_RATES_DATA: ClassVar[dict] = {
        "Alamance County": {
            "infant": 956,  # 0-1 years
            "toddler": 942,  # 2 years
            "preschool": 844,  # 3-5 years
            "school_age": 718,  # 6-12 years
            "teen_disabled": 323,  # 12-17 with disabilities
        },
        "Alexander County": {
            "infant": 726,
            "toddler": 682,
            "preschool": 634,
            "school_age": 585,
            "teen_disabled": 263,
        },
        "Bertie County": {
            "infant": 827,
            "toddler": 769,
            "preschool": 750,
            "school_age": 595,
            "teen_disabled": 268,
        },
        "Durham County": {
            "infant": 1401,
            "toddler": 1259,
            "preschool": 1167,
            "school_age": 845,
            "teen_disabled": 380,
        },
    }

    def create_household_member(
        self,
        screen,
        relationship="child",
        age=4,
        pregnant=False,
        disabled=False,
        has_income=False,
        # insurance_type=None,
        birth_year=None,
        birth_month=None,
    ):
        """Helper method to create household members"""
        if birth_year and birth_month:
            kwargs = {"birth_year_month": date(birth_year, birth_month, 1)}
        else:
            kwargs = {}

        member = self.add_member(
            screen,
            relationship,
            age,
            pregnant=pregnant,
            disabled=disabled,
            has_income=has_income,
            **kwargs,
        )

        return member

    def add_income(self, screen, member, income_type, amount, frequency="monthly"):
        return add_income(member, amount, income_type=income_type, frequency=frequency)

    def add_expense(self, screen, member, expense_type, amount, frequency="monthly"):
        return add_expense(member, amount, expense_type=expense_type, frequency=frequency)

    # ============================================================================
    # TEST CASE 1: Pregnant with SSI (Presumptive Eligibility)
    # ============================================================================
    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_case_1_pregnant_with_ssi_eligible(self, mock_fetch):
        """
        Test Case 1: Bertie County, HH=2
        Person 1: Jan 2000, pregnant, no insurance, Wages $2,220/month (125% FPL)
        Person 2: Spouse, Jan 2000, Medicaid, SSI $393/month

        Expected: ELIGIBLE
        - Household receives SSI (presumptive eligibility) so income check is skipped
        - Infant rate (pregnant person): $827/month
        - Parent fee: 10% of $2,220 = $222/month (SSI is not counted with SCCA's income rules)
        - Estimated savings: ($827 - $222) × 12 = $7,260/year
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27805", county="Bertie County", household_assets=0)

        # Person 1: Pregnant person with wages
        person1 = self.create_household_member(
            screen=screen,
            relationship="headOfHousehold",
            age=25,
            pregnant=True,
            has_income=True,
            birth_year=2000,
            birth_month=1,
        )
        self.add_income(screen, person1, "wages", 2220, "monthly")

        # Person 2: Spouse with SSI
        person2 = self.create_household_member(
            screen=screen, relationship="spouse", age=25, has_income=True, birth_year=2000, birth_month=1
        )
        self.add_income(screen, person2, "ssi", 393, "monthly")

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should be eligible due to SSI (presumptive eligibility)
        self.assertTrue(eligibility.eligible, "Should be eligible due to SSI presumptive eligibility")
        # Value: (infant rate - parent fee) × 12 = ($827 - $222) × 12 = $7,260
        self.assertEqual(eligibility.value, (827 - 222) * 12, "Estimated value should be $7,260")

    # ============================================================================
    # TEST CASE 2: Over Income Without Presumptive Eligibility
    # ============================================================================
    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_case_2_over_income_not_eligible(self, mock_fetch):
        """
        Test Case 2: Bertie County, HH=2
        Person 1: Jan 2000, pregnant, no insurance, Wages $2,330/month (132% FPL)
        Person 2: Spouse, Jan 2000, Medicaid, no income

        Expected: NOT ELIGIBLE
        - Income is above 130% FPL ($2,330 × 12 = $27,960 > 130% FPL for HH of 2)
        - No presumptive eligibility (no SNAP/TANF/SSI)
        - No housing cost adjustment to reduce income
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27805", county="Bertie County", household_assets=0)

        # Person 1: Pregnant person with wages above 130% FPL
        person1 = self.create_household_member(
            screen=screen,
            relationship="headOfHousehold",
            age=25,
            pregnant=True,
            has_income=True,
            birth_year=2000,
            birth_month=1,
        )
        self.add_income(screen, person1, "wages", 2330, "monthly")

        # Person 2: Spouse with no income
        person2 = self.create_household_member(
            screen=screen, relationship="spouse", age=25, has_income=False, birth_year=2000, birth_month=1
        )

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should NOT be eligible - income too high (132% FPL > 130% FPL)
        self.assertFalse(
            eligibility.eligible, "Should NOT be eligible - income exceeds 130% FPL without housing adjustment"
        )

    # ============================================================================
    # TEST CASE 3: Over Income with Low Rent (Not Enough Adjustment)
    # ============================================================================
    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_case_3_over_income_low_rent_not_eligible(self, mock_fetch):
        """
        Test Case 3: Durham County, HH=3
        Person 1: Jan 2000, no insurance, Wages $3,500/month + Child Support $1,000/month
        Person 2: Child, Jan 2019, Medicaid, no income
        Person 3: Child, Jan 2022, Medicaid, no income
        Expenses: Rent $1,100/month

        Expected: NOT ELIGIBLE
        - Countable income: $3,500/month (child support NOT counted)
        - Gross annual: $3,500 × 12 = $42,000
        - 130% FPL for HH of 3: $26,650 × 1.3 = $34,645
        - 30% of gross income: $3,500 × 0.3 = $1,050/month
        - Rent: $1,100/month exceeds $1,050 by only $50/month
        - Housing adjustment: $50 × 12 = $600/year
        - Adjusted income: $42,000 - $600 = $41,400 (still > $34,645)
        - Result: NOT ELIGIBLE
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=3, zipcode="27706", county="Durham County", household_assets=0)

        # Person 1: Parent with wages and child support
        person1 = self.create_household_member(
            screen=screen, relationship="headOfHousehold", age=25, has_income=True, birth_year=2000, birth_month=1
        )
        self.add_income(screen, person1, "wages", 3500, "monthly")
        # Child support is NOT a countable income type
        self.add_income(screen, person1, "childSupport", 1000, "monthly")
        self.add_expense(screen, person1, "rent", 1100, "monthly")

        # Person 2: Child born Jan 2019 (age 6) - not eligible (too old, no disability)
        person2 = self.create_household_member(
            screen=screen, relationship="child", age=6, birth_year=2019, birth_month=1
        )

        # Person 3: Child born Jan 2022 (age 3) - eligible
        person3 = self.create_household_member(
            screen=screen, relationship="child", age=3, birth_year=2022, birth_month=1
        )

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should NOT be eligible - rent adjustment not enough
        self.assertFalse(
            eligibility.eligible,
            "Should NOT be eligible - rent adjustment of $50/month not enough to bring income below 130% FPL",
        )

    # ============================================================================
    # TEST CASE 4: Over Income with High Rent (Housing Cost Adjustment)
    # ============================================================================
    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_case_4_over_income_high_rent_eligible(self, mock_fetch):
        """
        Test Case 4: Durham County, HH=3
        Person 1: Jan 2000, no insurance, Wages $3,500/month + Child Support $1,000/month
        Person 2: Child, Jan 2019, Medicaid, no income
        Person 3: Child, Jan 2022, Medicaid, no income
        Expenses: Rent $2,000/month

        Expected: ELIGIBLE
        - Countable income: $3,500/month (child support NOT counted)
        - Gross annual: $3,500 × 12 = $42,000 (157% FPL)
        - 130% FPL for HH of 3: $26,650 × 1.3 = $34,645
        - 30% of gross income: $3,500 × 0.3 = $1,050/month
        - Rent: $2,000/month exceeds $1,050 by $950/month
        - Housing adjustment: $950 × 12 = $11,400/year
        - Adjusted income: $42,000 - $11,400 = $30,600 (114% FPL) - ELIGIBLE!

        Eligible children:
        - Person 2 (age 6): NOT eligible (school-age, no disability)
        - Person 3 (age 3): ELIGIBLE (preschool age)

        Value calculation (MFB-1631 ticket test case 1):
        - Only Person 3 is eligible: preschool rate = $1,167/month
        - Parent fee: 10% of ($3,500 + $1,000) = $450/month (child support counts for the fee)
        - Estimated savings: ($1,167 - $450) × 12 = $717 × 12 = $8,604/year
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=3, zipcode="27706", county="Durham County", household_assets=0)

        # Person 1: Parent with wages and child support
        person1 = self.create_household_member(
            screen=screen, relationship="headOfHousehold", age=25, has_income=True, birth_year=2000, birth_month=1
        )
        self.add_income(screen, person1, "wages", 3500, "monthly")
        self.add_income(
            screen, person1, "childSupport", 1000, "monthly"
        )  # Not counted for eligibility; counted for the parent fee
        self.add_expense(screen, person1, "rent", 2000, "monthly")

        # Person 2: Child born Jan 2019 (age 6) - not eligible (too old, no disability)
        person2 = self.create_household_member(
            screen=screen, relationship="child", age=6, birth_year=2019, birth_month=1
        )

        # Person 3: Child born Jan 2022 (age 3) - eligible
        person3 = self.create_household_member(
            screen=screen, relationship="child", age=3, birth_year=2022, birth_month=1
        )

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should be ELIGIBLE due to housing cost adjustment
        self.assertTrue(
            eligibility.eligible, "Should be ELIGIBLE - housing cost adjustment brings income below 130% FPL"
        )

        # Should have 1 eligible child (the 3-year-old) - parent doesn't count since not pregnant
        eligible_children = [m for m in eligibility.eligible_members if m.member.relationship == "child" and m.eligible]
        self.assertEqual(len(eligible_children), 1, "Should have 1 eligible child (3-year-old)")

        # Value: (preschool rate - parent fee) × 12 = ($1,167 - $450) × 12 = $8,604
        self.assertEqual(eligibility.value, (1167 - 450) * 12, "Estimated value should be $8,604")

    # ============================================================================
    # ADDITIONAL TESTS: Age Eligibility
    # ============================================================================
    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_child_age_0_to_5_eligible(self, mock_fetch):
        """Test that children aged 0-5 are eligible"""
        mock_fetch.return_value = self.MARKET_RATES_DATA

        # Test various ages 0-5
        ages_to_test = {
            0: "infant",
            1: "infant",
            2: "toddler",
            3: "preschool",
            4: "preschool",
            5: "preschool",
        }

        for age, _ in ages_to_test.items():
            with self.subTest(age=age):
                screen = self.make_screen(household_size=1, zipcode="27706", county="Durham County", household_assets=0)

                child = self.create_household_member(
                    screen=screen, relationship="child", age=age, birth_year=2025 - age, birth_month=1
                )

                calculator = self.make_calculator(screen)
                eligibility = calculator.calc()

                # Check that child is eligible
                self.assertTrue(len(eligibility.eligible_members) > 0, f"Child age {age} should be eligible")

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_pregnant_member_eligible(self, mock_fetch):
        """Test that pregnant household member is eligible regardless of age"""
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=1, zipcode="27706", county="Durham County", household_assets=0)

        # Pregnant 25-year-old (outside normal age range for Head Start)
        pregnant_person = self.create_household_member(
            screen=screen, relationship="headOfHousehold", age=25, pregnant=True, birth_year=2000, birth_month=1
        )

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should have 1 eligible member (the pregnant person using infant rate)
        self.assertEqual(len(eligibility.eligible_members), 1, "Pregnant person should be eligible (uses infant rate)")

    # ============================================================================
    # ADDITIONAL TESTS: County Market Rate Data
    # ============================================================================
    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_multiple_children_different_ages(self, mock_fetch):
        """Test value calculation with multiple children at different ages"""
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=3, zipcode="27806", county="Alamance County", household_assets=0)

        # Parent
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30)

        # Create multiple children at different ages
        # Child 1: age 1 (infant rate: $956/month)
        child1 = self.create_household_member(
            screen=screen, relationship="child", age=1, birth_year=2024, birth_month=1
        )

        # Child 2: age 2 (toddler rate: $942/month)
        child2 = self.create_household_member(
            screen=screen, relationship="child", age=2, birth_year=2023, birth_month=1
        )

        # Child 3: age 4 (preschool rate: $844/month)
        child3 = self.create_household_member(
            screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1
        )

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Parent has no income, so the parent fee is $0
        # Expected value: (956 + 942 + 844) * 12 = 2742 * 12 = $32,904
        expected_value = (956 + 942 + 844) * 12

        eligible_children = [m for m in eligibility.eligible_members if m.member.relationship == "child"]
        self.assertEqual(len(eligible_children), 3, "Should have 3 eligible children")
        self.assertEqual(eligibility.value, expected_value, f"Estimated value should be ${expected_value}")

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_ineligible_county(self, mock_fetch):
        """Test household in county without Head Start market rates"""
        # Mock with limited counties (exclude the test county)
        mock_fetch.return_value = {
            "Alamance County": self.MARKET_RATES_DATA["Alamance County"],
            "Alexander County": self.MARKET_RATES_DATA["Alexander County"],
        }

        screen = self.make_screen(household_size=2, zipcode="27701", county="Wake County", household_assets=0)

        # Parent
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30)

        # Eligible child
        child = self.create_household_member(screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1)

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should NOT be eligible - county not in market rates
        self.assertFalse(eligibility.eligible, "Should NOT be eligible - county not in market rates")

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_countable_income_types_only(self, mock_fetch):
        """Test that only specific income types are counted"""
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27806", county="Alamance County", household_assets=0)

        # Parent with income
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30, has_income=True)

        # Add countable income (wages) - $2,000/month = $24,000/year
        self.add_income(screen, parent, "wages", 2000, "monthly")

        # Add non-countable income (child support) - should be ignored
        self.add_income(screen, parent, "childSupport", 1000, "monthly")

        # Child
        child = self.create_household_member(screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1)

        calculator = self.make_calculator(screen)
        eligibility = calculator.calc()

        # Should be eligible because only wages count ($2,000 × 12 = $24,000)
        # 130% FPL for HH of 2: $21,150 × 1.3 = $27,495
        # $24,000 < $27,495, so ELIGIBLE
        # Child support is NOT counted
        self.assertTrue(
            eligibility.eligible, "Should be eligible - only wages ($2,000/month) are counted, child support ignored"
        )

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_member_value_returns_zero(self, mock_fetch):
        """Test that member_value returns 0 (all value at household level)"""
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27806", county="Alamance County", household_assets=0)

        # Parent
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30)

        # Child
        child = self.create_household_member(screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1)

        calculator = self.make_calculator(screen)

        # member_value should return 0 to avoid double-counting
        self.assertEqual(
            calculator.member_value(child), 0, "member_value should return 0 (value calculated at household level)"
        )

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_fee_larger_than_rates_gives_zero(self, mock_fetch):
        """
        Durham County, HH=2. Child support $12,000/month, no wages.
        Head Start does not count child support, so the household is eligible.
        Parent fee (SCCA income rules): 10% of $12,000 = $1,200/month, more than the
        preschool rate ($1,167), so the value is $0 and not negative.
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27701", county="Durham County", household_assets=0)
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30, has_income=True)
        self.add_income(screen, parent, "childSupport", 12000, "monthly")
        self.create_household_member(screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1)

        eligibility = self.make_calculator(screen).calc()

        self.assertTrue(eligibility.eligible)
        self.assertEqual(eligibility.value, 0)

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_fee_rounds_down_monthly(self, mock_fetch):
        """
        Durham County, HH=2. Wages $26,995/year = $2,249.58/month.
        Parent fee: 10% = $224.96, rounded down to $224/month.
        Value: ($1,167 - $224) × 12 = $11,316/year.
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27701", county="Durham County", household_assets=0)
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30, has_income=True)
        self.add_income(screen, parent, "wages", 26995, "yearly")
        self.create_household_member(screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1)

        eligibility = self.make_calculator(screen).calc()

        self.assertTrue(eligibility.eligible)
        self.assertEqual(eligibility.value, (1167 - 224) * 12)

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_fee_with_weekly_income(self, mock_fetch):
        """
        Durham County, HH=2. Child support $800/week (not counted for eligibility).
        $800/week becomes $3,479.9999.../month, so the income is rounded to cents ($3,480) first.
        Parent fee: 10% of $3,480 = $348/month (not $347).
        Value: ($1,167 - $348) × 12 = $9,828/year.
        """
        mock_fetch.return_value = self.MARKET_RATES_DATA

        screen = self.make_screen(household_size=2, zipcode="27701", county="Durham County", household_assets=0)
        parent = self.create_household_member(screen=screen, relationship="headOfHousehold", age=30, has_income=True)
        self.add_income(screen, parent, "childSupport", 800, "weekly")
        self.create_household_member(screen=screen, relationship="child", age=4, birth_year=2021, birth_month=1)

        eligibility = self.make_calculator(screen).calc()

        self.assertTrue(eligibility.eligible)
        self.assertEqual(eligibility.value, (1167 - 348) * 12)


class TestNCHeadStartTicketCase2(CustomCalculatorTestCase):
    """
    MFB-1631 ticket test case 2. Uses the 2026 FPL. With the 2025 FPL this household is over the income limit.

    Durham County, HH=4. Parent: wages $3,548/month + child support $577/month. No expenses.
    Twins born Jan 2025 (infant rate $1,401 each), child born Jan 2018 (age 8, not eligible).

    - Head Start income (wages only): $3,548 × 12 = $42,576 <= 130% FPL 2026 ($33,000 × 1.3 = $42,900)
    - Parent fee (SCCA income rules): 10% of $4,125 = $412.50, rounded down to $412/month
    - Value: ($1,401 × 2 - $412) × 12 = $2,390 × 12 = $28,680/year
    """

    calculator_class = NCHeadStart
    white_label_code = "nc"
    state_code = "NC"
    fpl_year = "2026"
    reference_date = date(2026, 6, 1)

    @patch("programs.programs.cross_white_label.head_start.nc.NcHeadStartMarketRatesCache.get_data")
    def test_twins_share_one_fee(self, mock_fetch):
        mock_fetch.return_value = TestNCHeadStart.MARKET_RATES_DATA

        screen = self.make_screen(household_size=4, zipcode="27701", county="Durham County", household_assets=0)
        parent = self.add_member(screen, "headOfHousehold", 36, has_income=True, birth_year_month=date(1990, 1, 1))
        add_income(parent, 3548, income_type="wages", frequency="monthly")
        add_income(parent, 577, income_type="childSupport", frequency="monthly")
        self.add_member(screen, "child", 1, birth_year_month=date(2025, 1, 1))
        self.add_member(screen, "child", 1, birth_year_month=date(2025, 1, 1))
        self.add_member(screen, "child", 8, birth_year_month=date(2018, 1, 1))

        eligibility = self.make_calculator(screen).calc()

        self.assertTrue(eligibility.eligible)
        self.assertEqual(eligibility.value, (1401 * 2 - 412) * 12)
