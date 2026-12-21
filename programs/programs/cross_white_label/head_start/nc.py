import math

from integrations.services.sheets.cache import GoogleSheetsCache
from programs.framework.base import MemberEligibility, ProgramCalculator, Eligibility
import programs.framework.eligibility_messages as messages
from programs.framework.pe_dependencies.spm import NcSccaCountableIncomeDependency
from programs.co_county_zips import counties_from_screen


class NcHeadStartMarketRatesCache(GoogleSheetsCache):
    CACHE_KEY = "nc_head_start_data"
    sheet_id = "1y7p8qkiOrMAM42rtSwT_ZXeA5tzew4edNkrTXACxf4M"
    range_name = "'Current report'!A2:F101"

    def _process(self, raw_data):
        rates = {}
        for row in raw_data:
            if len(row) < 6:
                continue
            county_name = row[0].strip()

            try:
                # Convert market rate strings to integers, removing commas
                rates[county_name] = {
                    "infant": int(row[1].replace(",", "")) if row[1] else 0,  # 0-1 years
                    "toddler": int(row[2].replace(",", "")) if row[2] else 0,  # 2 years
                    "preschool": int(row[3].replace(",", "")) if row[3] else 0,  # 3-5 years
                    "school_age": int(row[4].replace(",", "")) if row[4] else 0,  # 6-12 years
                    "teen_disabled": int(row[5].replace(",", "")) if row[5] else 0,  # 12-17 with disabilities
                }
            except ValueError:
                continue  # Skip rows with malformed rate values

        return rates


class NCHeadStart(ProgramCalculator):
    program_code = "nc_head_start"
    amount = 0
    member_amount = 0
    min_age = 0
    max_age = 5
    max_age_disabled = 17
    fpl_percent = 1.3  # 130% FPL
    market_rates = NcHeadStartMarketRatesCache()
    housing_cost_percent = 0.30  # 30% threshold for rent expense
    # Only these income types are counted for NC Head Start
    countable_income_types = ["wages", "selfEmployment", "unemployment", "pension", "veteran"]
    # Automatic eligibility for households receiving these benefits
    presumptive_eligibility = ["snap", "tanf", "ssi"]
    # Parent fee: 10% of monthly household income, one fee per household.
    # Income uses NC SCCA rules (child support counts, SSI does not).
    parent_fee_income_types = NcSccaCountableIncomeDependency.income_types
    dependencies = ["age", "household_size", "income_frequency", "income_type", "income_amount", "zipcode"]

    def household_eligible(self, e: Eligibility):
        # location - check if county has market rates (means it's eligible)
        counties = counties_from_screen(self.screen)
        market_rates_data = NCHeadStart.market_rates.get_data()

        in_eligible_county = False
        for county in counties:
            if county in market_rates_data:
                in_eligible_county = True
                break

        e.condition(in_eligible_county, messages.location())

        # Automatic eligibility for households receiving SNAP, TANF, or SSI
        presumed_eligibility = self.screen.has_benefit_from_list(NCHeadStart.presumptive_eligibility)
        if presumed_eligibility:
            e.condition(presumed_eligibility, messages.presumed_eligibility())
        else:
            # income - 130% FPL with housing cost adjustment
            household_size = self.screen.household_size
            base_limit = self.program.year.get_limit(household_size)
            income_limit = int(base_limit * NCHeadStart.fpl_percent)

            # Calculate gross countable income (only specific income types count)
            gross_income = int(self.screen.calc_gross_income("yearly", NCHeadStart.countable_income_types))

            # If income is over 130% FPL, check for housing cost adjustment
            countable_income = gross_income
            if gross_income > income_limit:
                # Check if household has rent expense
                has_rent = self.screen.has_expense(["rent"])
                if has_rent:
                    # Calculate housing cost adjustment
                    rent_expense = int(self.screen.calc_expenses("yearly", ["rent"]))
                    housing_cost_threshold = gross_income * NCHeadStart.housing_cost_percent

                    # If rent exceeds 30% of gross income, deduct the excess
                    if rent_expense > housing_cost_threshold:
                        housing_cost_adjustment = rent_expense - housing_cost_threshold
                        countable_income = max(0, gross_income - housing_cost_adjustment)

            # Check if adjusted income is below limit
            e.condition(countable_income <= income_limit, messages.income(countable_income, income_limit))

    def member_eligible(self, e: MemberEligibility):
        member = e.member

        # age - 0-5 years, or 6-17 with disability, or pregnant
        age = member.calc_age()
        is_eligible_age = (age >= NCHeadStart.min_age and age <= NCHeadStart.max_age) or (
            age > NCHeadStart.max_age and age <= NCHeadStart.max_age_disabled and member.has_disability()
        )
        is_pregnant = member.pregnant

        e.condition(is_eligible_age or is_pregnant)

    def household_value(self):
        """
        Calculate estimated annual savings based on county market rates and children's ages.
        Formula: (sum of the monthly market rates of all eligible members - monthly parent fee) * 12,
        not less than 0. The fee is taken once for the household, not once per child.
        """
        counties = counties_from_screen(self.screen)
        market_rates_data = NCHeadStart.market_rates.get_data()

        county_rates = None
        for county in counties:
            if county in market_rates_data:
                county_rates = market_rates_data[county]
                break

        if not county_rates:
            return 0

        total_monthly_rate = 0

        # Calculate total market rate for all eligible children
        for member in self.screen.household_members.all():
            # Check if member meets eligibility criteria
            age = member.calc_age()
            is_eligible_age = (age >= NCHeadStart.min_age and age <= NCHeadStart.max_age) or (
                age > NCHeadStart.max_age and age <= NCHeadStart.max_age_disabled and member.has_disability()
            )
            is_pregnant = member.pregnant

            # Skip if not eligible
            if not (is_eligible_age or is_pregnant):
                continue

            # Determine monthly rate based on age
            monthly_rate = 0

            # Handle pregnant person - use infant rate
            if is_pregnant:
                monthly_rate = county_rates["infant"]
            elif age <= 1:
                monthly_rate = county_rates["infant"]
            elif age == 2:
                monthly_rate = county_rates["toddler"]
            elif 3 <= age <= 5:
                monthly_rate = county_rates["preschool"]
            elif 12 <= age <= 17 and member.has_disability():
                monthly_rate = county_rates["teen_disabled"]
            elif 6 <= age <= 12:
                monthly_rate = county_rates["school_age"]

            total_monthly_rate += monthly_rate

        monthly_value = max(0, total_monthly_rate - self._monthly_parent_fee())

        return monthly_value * 12

    def _monthly_parent_fee(self) -> int:
        """
        10% of the household's monthly income (SCCA income rules), rounded down to whole dollars.
        Income is rounded to 6 decimals first to remove float errors: weekly income of $800
        becomes $3,479.9999999... a month. Rounding to cents could round up across a dollar.
        """
        monthly_income = self.screen.calc_gross_income("monthly", NCHeadStart.parent_fee_income_types)
        return max(0, math.floor(round(monthly_income, 6) / 10))

    def member_value(self, member):
        """
        Member value is calculated at the household level in household_value().
        Return 0 here to avoid double-counting.
        """
        return 0
