import math
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping

from programs.framework.base import Eligibility, PaymentUnit, ProgramCalculator
import programs.framework.eligibility_messages as messages
from screener.models import HouseholdMember

# IHDA 2026 Income and Rent Limits workbook, effective June 1, 2026, for the 21 counties a
# local administering agency serves. IHDA program staff report that the Illinois Association of
# Community Action Agencies is withdrawing, so the counties only it served are left out although
# IHDA's agency list still shows them (spec section 4, `service_area`). Copied from the spec's snapshot
# `2026-12-01--ihda-income-rent-limits-2026`; refresh both when IHDA publishes a new year.
#
# RHS Income Limits tab, each county's 30% row: the annual limit for households of 1 to 8.
INCOME_LIMITS_30_PERCENT: Mapping[str, tuple[int, ...]] = MappingProxyType(
    {
        "Boone": (18840, 21540, 24240, 26910, 29070, 31230, 33390, 35550),
        "Bureau": (19320, 22080, 24840, 27570, 29790, 32010, 34200, 36420),
        "Champaign": (23310, 26640, 29970, 33270, 35940, 38610, 41280, 43920),
        "Cook": (25530, 29160, 32820, 36450, 39390, 42300, 45210, 48120),
        "DuPage": (25530, 29160, 32820, 36450, 39390, 42300, 45210, 48120),
        "Grundy": (24390, 27870, 31350, 34830, 37620, 40410, 43200, 45990),
        "Henry": (20490, 23400, 26340, 29250, 31590, 33930, 36270, 38610),
        "Jo Daviess": (20940, 23910, 26910, 29880, 32280, 34680, 37080, 39450),
        "Kane": (25530, 29160, 32820, 36450, 39390, 42300, 45210, 48120),
        "Kankakee": (21060, 24090, 27090, 30090, 32490, 34890, 37320, 39720),
        "Kendall": (28530, 32610, 36690, 40740, 44010, 47280, 50520, 53790),
        "Lake": (25530, 29160, 32820, 36450, 39390, 42300, 45210, 48120),
        "Madison": (23850, 27240, 30660, 34050, 36780, 39510, 42240, 44970),
        "McHenry": (25530, 29160, 32820, 36450, 39390, 42300, 45210, 48120),
        "Ogle": (21270, 24300, 27330, 30360, 32790, 35220, 37650, 40080),
        "Rock Island": (20490, 23400, 26340, 29250, 31590, 33930, 36270, 38610),
        "Sangamon": (24150, 27600, 31050, 34470, 37230, 39990, 42750, 45510),
        "St. Clair": (23850, 27240, 30660, 34050, 36780, 39510, 42240, 44970),
        "Stark": (22290, 25470, 28650, 31830, 34380, 36930, 39480, 42030),
        "Will": (25530, 29160, 32820, 36450, 39390, 42300, 45210, 48120),
        "Winnebago": (18840, 21540, 24240, 26910, 29070, 31230, 33390, 35550),
    }
)

MAXIMUM_RENTS: Mapping[str, tuple[int, ...]] = MappingProxyType(
    {
        "Boone": (1074, 1410, 1866, 1913, 2200),
        "Bureau": (1035, 1242, 1534, 1720, 1978),
        "Champaign": (1248, 1498, 1730, 1930, 2130),
        "Cook": (1897, 2137, 2753, 3184, 3661),
        "DuPage": (1897, 2137, 2753, 3184, 3661),
        "Grundy": (1342, 1751, 2375, 2644, 2738),
        "Henry": (1114, 1372, 1798, 2183, 2510),
        "Jo Daviess": (1121, 1345, 1554, 1734, 1913),
        "Kane": (1897, 2137, 2753, 3184, 3661),
        "Kankakee": (1213, 1591, 2094, 2129, 2448),
        "Kendall": (1874, 2460, 3383, 3502, 4027),
        "Lake": (1897, 2137, 2753, 3184, 3661),
        "Madison": (1277, 1533, 1882, 2174, 2501),
        "McHenry": (1897, 2137, 2753, 3184, 3661),
        "Ogle": (1139, 1366, 1638, 1922, 2210),
        "Rock Island": (1114, 1372, 1798, 2183, 2510),
        "Sangamon": (1293, 1552, 1933, 2018, 2321),
        "St. Clair": (1277, 1533, 1882, 2174, 2501),
        "Stark": (1194, 1432, 1655, 1846, 2037),
        "Will": (1897, 2137, 2753, 3184, 3661),
        "Winnebago": (1074, 1410, 1866, 1913, 2200),
    }
)

# Monthly tenant contribution by bedroom count (1 to 5), for each annual income band, from
# 47 Ill. Adm. Code 380.305 and the program guide's Attachment 1. The schedule's studio column
# is left out because one bedroom per two members, rounded up, never gives a studio. Each band
# runs from its lower bound up to the next band's: the source prints whole-dollar bands, and the
# screener stores income to the cent. Income of exactly 0 pays nothing.
TENANT_CONTRIBUTION_BANDS: tuple[tuple[int, tuple[int, ...]], ...] = (
    (30_000, (700, 750, 800, 850, 875)),
    (25_000, (583, 625, 667, 708, 729)),
    (20_000, (467, 500, 533, 567, 583)),
    (15_000, (350, 375, 400, 425, 438)),
    (10_000, (233, 250, 267, 283, 292)),
    (5_000, (117, 125, 133, 142, 146)),
)
LOWEST_PAID_BAND: tuple[int, ...] = (29, 31, 33, 35, 36)


class IlRhs(ProgramCalculator):
    """
    Illinois Rental Housing Support Program: an ongoing rent subsidy, paid to the landlord, for
    extremely low-income households in a participating unit. IHDA funds local administering
    agencies; the City of Chicago designates its own. Spec:
    program-ops `programs/white_labels/il/rhs/il_rhs_spec.md`.

    Eligibility (route `lease_in_service_area`, the only route the screener can evaluate):
    countable income at or below the county's 30% limit, no Housing Choice Voucher, and a county
    a local agency serves. Countable income follows 47 Ill. Adm. Code 380.103: the head's and
    spouse's income and that of every other member over 18, with a full-time student's earnings
    capped at 480 a year (24 CFR 5.609(c)(11)).

    Value: the county's maximum rent for one bedroom per two members (capped at 5) minus the
    fixed tenant contribution for that size and income band, monthly, paid for the household.

    Approximations and gaps the spec records: every income stream counts, with no exclusions and
    no business expenses netted out; the county is where the household lives now, not where the
    unit stands; served counties pass whole, though some agencies serve only part of one
    (Aurora, Joliet, Springfield, Rock Island, Rockford); the voucher stands in for all federal rental assistance; the
    student flag records half-time or more in higher education, not a school's full-time status;
    a Chicago household is valued on the statewide schedule. Households over 8 extend the
    4-person limit by HUD's family-size rule. The Long Term Operating Support and IDOC
    Re-Entry routes are not evaluated.
    """

    program_code = "il_rhs"
    payment_unit = PaymentUnit.HOUSEHOLD

    voucher_program = "il_hcv"

    student_earnings_cap = 480
    largest_published_size = 8
    max_bedrooms = 5
    # HUD's family-size adjustment for households over 8: the 4-person limit times 132%, plus
    # 8% for each person over 8.
    large_household_base_factor = Decimal("1.32")
    large_household_step = Decimal("0.08")

    dependencies = (
        "county",
        "household_size",
        "age",
        "relationship",
        "income_type",
        "income_amount",
        "income_frequency",
    )

    def household_eligible(self, e: Eligibility) -> None:
        served = self.screen.county in INCOME_LIMITS_30_PERCENT
        e.condition(served, messages.location())

        # The income limits are published only for served counties, so an unserved county has
        # no limit to compare against; it already fails on location above.
        if served:
            income = self.countable_income()
            limit = self.income_limit()
            e.condition(income <= limit, messages.income(income, limit))

        e.condition(not self.screen.has_benefit(self.voucher_program), messages.must_not_have_benefit("Section 8"))

    def household_value(self) -> int:
        bedrooms = self.bedroom_count()
        maximum_rent = MAXIMUM_RENTS[self.screen.county][bedrooms - 1]
        contribution = self.tenant_contribution(self.countable_income(), bedrooms)

        return max(0, maximum_rent - contribution) * 12

    def countable_income(self) -> Decimal:
        """Yearly income of the head, the spouse and every other member over 18."""
        total = Decimal(0)
        for member in self.screen.household_members.all():
            if member.is_head() or member.is_spouse():
                total += self._yearly(member, ["all"])
                continue

            age = member.calc_age()
            if age is None or age <= 18:
                continue

            if member.student_full_time is True:
                earned = min(self._yearly(member, ["earned"]), Decimal(self.student_earnings_cap))
                total += self._yearly(member, ["unearned"]) + earned
            else:
                total += self._yearly(member, ["all"])

        return total

    def income_limit(self) -> Decimal:
        """The served county's 30% limit for the household's size."""
        limits = INCOME_LIMITS_30_PERCENT[self.screen.county]
        size = self.screen.household_size
        if size <= self.largest_published_size:
            return Decimal(limits[size - 1])

        factor = self.large_household_base_factor + self.large_household_step * (size - self.largest_published_size)
        return Decimal(limits[3]) * factor

    def bedroom_count(self) -> int:
        """One bedroom for every two members, rounded up, capped at 5."""
        return min(math.ceil(self.screen.household_size / 2), self.max_bedrooms)

    @staticmethod
    def tenant_contribution(income: Decimal, bedrooms: int) -> int:
        """The monthly contribution for an annual income and a bedroom count."""
        if income <= 0:
            return 0

        for lower_bound, contributions in TENANT_CONTRIBUTION_BANDS:
            if income >= lower_bound:
                return contributions[bedrooms - 1]

        return LOWEST_PAID_BAND[bedrooms - 1]

    @staticmethod
    def _yearly(member: HouseholdMember, types: list[str]) -> Decimal:
        return Decimal(str(member.calc_gross_income("yearly", types)))
