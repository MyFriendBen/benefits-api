import math
from types import MappingProxyType

from programs.framework.base import Eligibility, PaymentUnit, ProgramCalculator
import programs.framework.eligibility_messages as messages


class TxHhsp(ProgramCalculator):
    """
    Texas Homeless Housing and Services Program (HHSP), run by TDHCA through providers in the
    state's largest cities. It pays for shelter, case management, rent, deposits, utilities and
    other help for households that are homeless or at risk of homelessness.

    Spec: program-ops `programs/white_labels/tx/hhsp/tx_hhsp_spec.md`.

    Rules evaluated (spec §4), both on the household:
      - `served_city`: the household's county is the principal county of one of the nine
        funded cities. Approximation `city_limits`: the screener has no city, so a suburb in
        one of these counties is shown the program and a city resident in a neighboring county
        is not.
      - `income_limit`: yearly gross income is below TDHCA's ESG 30% AMFI figure for the county
        and household size. Approximations: `subrecipient_income_limit` (each provider sets its
        own limit; 30% stands in for all of them) and `large_household_size` (households of 9
        or more use the 8-person figure, the table's largest).
    `legal_status` is enforced by the program record.

    Data gaps (spec §5), not screened: housing status (`homeless_status`,
    `at_risk_housing_condition`, `no_other_resources`, `at_risk_youth_other_federal`). The
    `homeless` route is therefore not evaluated; homeless households under the income line are
    shown HHSP through the `at_risk` route.

    Value: what a provider pays depends on the provider and the household's rent, neither of
    which the screener collects. The calculator returns 1 for the household so the program
    clears the frontend's `value > 0` filter; the record's "Varies" estimated_value override is
    shown instead and keeps the program out of totals.
    """

    program_code = "tx_hhsp"

    payment_unit = PaymentUnit.HOUSEHOLD

    # Nominal sentinel; the "Varies" override is what the household sees.
    amount = 1

    # TDHCA, ESG Area Median Family Income, effective 2026-06-01, sheet
    # "2026 30% AMFI Limits - Texas": the "30% Area Median Income for N people" figures,
    # households of 1 to 8, for the principal county of each HHSP city. Read-only, since the
    # class attribute is shared by every screen.
    income_limits = MappingProxyType(
        {
            "Tarrant": (23_200, 26_500, 29_800, 33_100, 35_750, 38_400, 41_050, 43_700),  # Arlington, Fort Worth
            "Travis": (28_250, 32_250, 36_300, 40_300, 43_550, 46_750, 50_000, 53_200),  # Austin
            "Nueces": (17_600, 20_100, 22_600, 25_100, 27_150, 29_150, 31_150, 33_150),  # Corpus Christi
            "Dallas": (25_450, 29_100, 32_750, 36_350, 39_300, 42_200, 45_100, 48_000),  # Dallas
            "El Paso": (17_600, 20_100, 22_600, 25_100, 27_150, 29_150, 31_150, 33_150),  # El Paso
            "Harris": (21_850, 25_000, 28_100, 31_200, 33_700, 36_200, 38_700, 41_200),  # Houston
            "Collin": (25_450, 29_100, 32_750, 36_350, 39_300, 42_200, 45_100, 48_000),  # Plano
            "Bexar": (21_150, 24_200, 27_200, 30_200, 32_650, 35_050, 37_450, 39_900),  # San Antonio
        }
    )

    dependencies = [
        "county",
        "household_size",
        "income_amount",
        "income_frequency",
    ]

    def household_eligible(self, e: Eligibility) -> None:
        limits = self.income_limits.get(self.screen.county)

        # served_city
        e.condition(limits is not None, messages.location())
        if limits is None:
            return

        # income_limit: strictly below the line ("below 30 percent of median family income")
        gross_income = self.screen.calc_gross_income("yearly", ["all"])
        income_limit = self.income_limit(limits)
        e.condition(self.is_below(gross_income, income_limit), messages.income(gross_income, income_limit))

    @staticmethod
    def is_below(income: float, limit: int) -> bool:
        """
        Members' incomes are summed as floats, so cents adding to exactly the line can total a
        hair under it (28,099.999…). Within float noise of the line counts as on it. Rounding
        to cents would go too far: weekly pay is annualized with a fractional factor, so a real
        total such as 21,849.9957 is below the line and must stay below it.
        """
        return income < limit and not math.isclose(income, limit, rel_tol=0, abs_tol=1e-6)

    def income_limit(self, limits: tuple[int, ...]) -> int:
        size = min(max(self.screen.household_size, 1), len(limits))
        return limits[size - 1]
