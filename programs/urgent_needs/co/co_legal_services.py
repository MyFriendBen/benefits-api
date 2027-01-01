from ..base import UrgentNeedFunction


class CoLegalServices(UrgentNeedFunction):
    dependencies = ["income_amount", "income_frequency", "household_size", "age"]
    max_age = 60
    fpl_percent = 1.25

    def eligible(self):
        """
        Return True if the household has an income at or below 125% FPL or someone in the household is over 60 years old
        """
        income = self.screen.calc_gross_income("yearly", ["all"])
        income_limit = int(self.urgent_need.year.get_limit(self.screen.household_size) * self.fpl_percent)
        is_income_eligible = income <= income_limit
        is_age_eligible = self.screen.num_adults(age_max=self.max_age) > 0
        main_eligibility = is_age_eligible or is_income_eligible
        has_rent_or_mortgage = self.screen.has_expense(["rent", "mortgage"])
        # don't apply the rent/mortgage condition to legal services need
        rent_mortgage_eligible = has_rent_or_mortgage or self.screen.needs_legal_services

        return main_eligibility and rent_mortgage_eligible
