from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from functools import cached_property

import programs.framework.eligibility_messages as messages
from programs.framework.base import Eligibility, MemberEligibility, ProgramCalculator
from screener.models import HouseholdMember, IncomeStream

#: BCCS's monthly income standard, 200% of the 2026 FPL, by household size (Policy Manual
#: Appendix V, effective March 1, 2026). The table stops at 12; a larger household fails.
INCOME_STANDARD = {
    1: 2_660,
    2: 3_607,
    3: 4_553,
    4: 5_500,
    5: 6_447,
    6: 7_393,
    7: 8_340,
    8: 9_287,
    9: 10_233,
    10: 11_180,
    11: 12_127,
    12: 13_073,
}

#: The manual's factors for turning a pay period into a month. They differ from the
#: screener's own (4.35 weekly, 2.175 biweekly), so the calculator converts income itself.
WEEKS_PER_MONTH = Decimal("4.33")
MONTHLY_FACTORS = {
    "monthly": Decimal(1),
    "weekly": WEEKS_PER_MONTH,
    "biweekly": Decimal("2.17"),
    "semimonthly": Decimal(2),
}

#: Coverage that pays for the same screenings, so BCCS, the payer of last resort, doesn't.
#: Family planning is Healthy Texas Women, whose benefits include these screenings.
FULL_COVERAGE_TYPES = ("employer", "private", "medicaid", "chp", "va", "family_planning")

#: What BCCS pays a clinic per service (Billing Guideline, effective September 2025).
VISIT_RATE = Decimal("89.39")
MAMMOGRAM_RATE = Decimal("127.82")
PAP_RATE = Decimal("20.26")
MAMMOGRAM_INTERVAL_YEARS = 2
PAP_INTERVAL_YEARS = 3


class TxBccs(ProgramCalculator):
    """
    Texas Breast and Cervical Cancer Services (BCCS): free breast and cervical cancer
    screening at Texas clinics for people with low income and no coverage for it. Rules and
    figures: program-ops `programs/white_labels/tx/bccs/tx_bccs_spec.md`.

    A member qualifies through breast screening (40 or older) or cervical screening (21 to 64),
    with no coverage that pays for the screenings and no Medicare. The household qualifies
    when anyone in it gets WIC or SNAP, or when its monthly income, cents rounded up, less
    child support paid and capped dependent care, is within the income standard for its size,
    counting one more person per pregnant member.

    Value is per eligible member: what BCCS pays for an office visit with each screening, a
    mammogram every two years from 40 and a Pap test every three years from 21 to 64.

    Data gaps (spec section 5): sex and anatomy, cancer risk, screening results and symptoms
    aren't collected, so every adult who meets the other rules counts; every reported income
    type counts; care costs are capped for the household as a whole; the whole screener
    household is the BCCS household; any Medicare, employer, private or Medicaid coverage
    turns a member away, underinsured or not. Residency is the white label's, and
    citizenship is the program's `legal_status_required`.
    """

    program_code = "tx_bccs"

    min_cervical_age = 21
    max_cervical_age = 64
    min_mammogram_age = 40

    infant_max_age = 1
    child_max_age = 17
    adult_min_age = 18
    infant_care_cap = 200
    child_care_cap = 175
    adult_care_cap = 175

    dependencies = [
        "age",
        "relationship",
        "pregnant",
        "disabled",
        "visually_impaired",
        "long_term_disability",
        "insurance",
        "household_size",
        "income_type",
        "income_amount",
        "income_frequency",
        "expense_type",
        "expense_amount",
        "expense_frequency",
    ]

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member
        age = member.calc_age()

        # Breast screening from 40, cervical screening from 21 to 64: together, 21 and older.
        e.condition(age is not None and age >= self.min_cervical_age)
        e.condition(not member.has_insurance_types(FULL_COVERAGE_TYPES))
        e.condition(not member.has_insurance_types(["medicare"]))

    def household_eligible(self, e: Eligibility) -> None:
        if self.screen.has_base_benefit("wic") or self.screen.has_base_benefit("snap"):
            e.condition(True, messages.presumed_eligibility())
            return

        limit = INCOME_STANDARD.get(self.bccs_household_size)
        if limit is None:
            # No published standard for 13 or more, so there is no limit to quote.
            e.condition(False, messages.income_limit_unknown())
            return

        e.condition(self.countable_income <= limit, messages.income(self.countable_income * 12, limit * 12))

    # Household and income

    @cached_property
    def members(self) -> list[HouseholdMember]:
        return list(self.screen.household_members.all())

    @cached_property
    def bccs_household_size(self) -> int:
        """`household_size` plus one unborn child per pregnant member."""
        return self.screen.household_size + sum(1 for member in self.members if member.pregnant is True)

    @cached_property
    def countable_income(self) -> Decimal:
        """Monthly income with cents rounded up, less child support paid and capped dependent care."""
        gross = sum(
            (self._monthly(stream) for member in self.members for stream in member.income_streams.all()),
            Decimal(0),
        )
        gross = gross.quantize(Decimal(1), rounding=ROUND_CEILING)

        child_support = self._monthly_expenses(["childSupport"])
        care = self._monthly_expenses(["childCare", "dependentCare"])

        return gross - child_support - min(care, self.dependent_care_cap)

    def _monthly_expenses(self, types: list[str]) -> Decimal:
        """Each expense's monthly amount, rounded to the cent. `Expense.monthly()` multiplies by
        a float-built `Decimal(4.35)`, so 100 dollars a week comes back a hair under 435 and,
        unrounded, would turn away a household exactly at the limit."""
        return sum(
            (
                Decimal(expense.monthly()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                for expense in self.screen.expenses.all()
                if expense.type in types
            ),
            Decimal(0),
        )

    @cached_property
    def dependent_care_cap(self) -> Decimal:
        """The per-person care caps, summed over the household: the screener doesn't say who
        each care cost is for."""
        cap = 0
        for member in self.members:
            age = member.calc_age()
            if age is None:
                continue
            if age <= self.infant_max_age:
                cap += self.infant_care_cap
            elif age <= self.child_max_age:
                cap += self.child_care_cap
            elif age >= self.adult_min_age and member.has_disability() and not member.is_head():
                cap += self.adult_care_cap

        return Decimal(cap)

    @staticmethod
    def _monthly(stream: IncomeStream) -> Decimal:
        amount = Decimal(stream.amount)
        if stream.frequency == "yearly":
            return amount / 12
        if stream.frequency == "hourly":
            return amount * stream.hours_worked * WEEKS_PER_MONTH

        return amount * MONTHLY_FACTORS[stream.frequency]

    # Value

    def value(self, e: Eligibility) -> None:
        """
        Each eligible member's value, so the household total is the exact sum rounded half-up
        to the dollar: each member takes the change in the rounded running total, rather than
        rounding members one by one and letting the cents add up to an extra dollar.

        So a member's value isn't that member's own worth: two identical members can carry
        37 and 36. Nothing reads member values one by one today (the screener sums them);
        revisit this if something starts to.
        """
        if not e.eligible:
            return

        running = Decimal(0)
        paid = 0
        for member_e in e.eligible_members:
            if not member_e.eligible:
                continue
            running += self.annual_value(member_e.member)
            total = int(running.quantize(Decimal(1), rounding=ROUND_HALF_UP))
            member_e.value = total - paid
            paid = total

    def annual_value(self, member: HouseholdMember) -> Decimal:
        """A year's share of a visit with each screening, a mammogram every two years from 40
        and a Pap test every three years from 21 to 64."""
        age = member.calc_age()
        if age is None or age < self.min_cervical_age:
            return Decimal(0)

        if age < self.min_mammogram_age:
            return (VISIT_RATE + PAP_RATE) / PAP_INTERVAL_YEARS

        breast = (VISIT_RATE + MAMMOGRAM_RATE) / MAMMOGRAM_INTERVAL_YEARS
        if age <= self.max_cervical_age:
            return breast + PAP_RATE / PAP_INTERVAL_YEARS

        return breast
