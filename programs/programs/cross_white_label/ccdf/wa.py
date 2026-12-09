"""WA Working Connections Child Care (WCCC)."""

from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

import programs.framework.eligibility_messages as messages
from programs.framework.base import Eligibility, MemberEligibility
from programs.framework.pe_dependencies.receipt import screen_reports_snap
from programs.programs.cross_white_label.ccdf.base import PARTNER_RELATIONSHIPS, WORK_INCOME_TYPES, Ccdf
from programs.programs.shared.age import age_in_months
from screener.models import EARNED_INCOME_TYPES, HouseholdMember

#: Children the head of household, the head's spouse or domestic partner, and (for a grandchild)
#: the head's child or stepchild can be raising.
RAISED_BY_HEAD_RELATIONSHIPS = ("child", "fosterChild", "stepChild", "grandChild")

#: The head's young siblings, raised by the adult head or by the head's parent or stepparent.
SIBLING_RELATIONSHIPS = ("sisterOrBrother", "stepSisterOrBrother")

#: A grandchild's parent, as the head's child or stepchild.
GRANDCHILD_PARENT_RELATIONSHIPS = ("child", "stepChild")

#: A sibling's parent, as the head's parent or stepparent.
SIBLING_PARENT_RELATIONSHIPS = ("parent", "stepParent")

#: Members under 18 whose earnings always count: the head and the head's partners.
MINOR_EARNINGS_COUNTED_RELATIONSHIPS = ("headOfHousehold", "spouse", "domesticPartner", "boyfriendOrGirlfriend")


class CenterRates(NamedTuple):
    """A region's daily licensed center base rates: full day by age group, half day for school age."""

    infant: Decimal
    toddler: Decimal
    preschool: Decimal
    school_age: Decimal


def _rates(infant: str, toddler: str, preschool: str, school_age: str) -> CenterRates:
    return CenterRates(Decimal(infant), Decimal(toddler), Decimal(preschool), Decimal(school_age))


#: WAC 110-15-0200(1), as amended by WSR 26-22-059, effective July 1, 2026.
#: Recheck when a permanent rule replaces this emergency one, and each July 1, when past rate
#: changes have taken effect.
REGION_RATES = {
    "Region 1": _rates("95.45", "68.64", "53.18", "23.30"),
    "Spokane County": _rates("78.18", "65.00", "62.73", "25.00"),
    "Region 2": _rates("76.09", "68.64", "60.91", "28.30"),
    "Region 3": _rates("105.45", "98.18", "86.82", "39.66"),
    "Region 4": _rates("135.23", "120.91", "106.82", "39.40"),
    "Region 5": _rates("86.82", "81.59", "74.77", "33.41"),
    "Region 6": _rates("87.73", "80.36", "72.95", "33.07"),
}

#: Each Washington county's rate region, in the form the WA ZIP map emits.
COUNTY_REGIONS = {
    **dict.fromkeys(
        (
            "Adams County",
            "Asotin County",
            "Chelan County",
            "Douglas County",
            "Ferry County",
            "Garfield County",
            "Grant County",
            "Lincoln County",
            "Okanogan County",
            "Pend Oreille County",
            "Stevens County",
            "Whitman County",
        ),
        "Region 1",
    ),
    "Spokane County": "Spokane County",
    **dict.fromkeys(
        (
            "Benton County",
            "Columbia County",
            "Franklin County",
            "Kittitas County",
            "Walla Walla County",
            "Yakima County",
        ),
        "Region 2",
    ),
    **dict.fromkeys(
        ("Island County", "San Juan County", "Skagit County", "Snohomish County", "Whatcom County"),
        "Region 3",
    ),
    "King County": "Region 4",
    **dict.fromkeys(("Kitsap County", "Pierce County"), "Region 5"),
    **dict.fromkeys(
        (
            "Clallam County",
            "Clark County",
            "Cowlitz County",
            "Grays Harbor County",
            "Jefferson County",
            "Klickitat County",
            "Lewis County",
            "Mason County",
            "Pacific County",
            "Skamania County",
            "Thurston County",
            "Wahkiakum County",
        ),
        "Region 6",
    ),
}

#: 60% of state median income a month, by household size. DCYF Family Copayment for Subsidized
#: Child Care, effective October 1, 2026, the 55%-60% SMI column's upper bound.
#: Recheck by October 1, 2027: the table follows the state median income, so replace it with
#: DCYF's next table, together with ``COPAYMENTS`` and ``COPAYMENT_BANDS``.
MONTHLY_INCOME_LIMITS = {
    1: 3_817,
    2: 4_991,
    3: 6_166,
    4: 7_340,
    5: 8_515,
    6: 9_689,
    7: 9_910,
    8: 10_130,
    9: 10_350,
    10: 10_570,
    11: 10_790,
    12: 11_011,
    13: 11_231,
    14: 11_451,
    15: 11_671,
    16: 11_892,
    17: 12_112,
    18: 12_332,
    19: 12_552,
    20: 12_772,
}

#: The family's monthly copayments, lowest band first after the $0 band. Each is a share of the
#: state median income for a household of two, so it changes with ``MONTHLY_INCOME_LIMITS``.
COPAYMENTS = (Decimal(104), Decimal(160), Decimal(225), Decimal(297))

#: The monthly countable income at which each of ``COPAYMENTS`` starts, by household size. Same
#: DCYF table, effective October 1, 2026; recheck with ``MONTHLY_INCOME_LIMITS``.
COPAYMENT_BANDS = {
    1: (1_591, 2_227, 2_863, 3_500),
    2: (2_080, 2_912, 3_744, 4_576),
    3: (2_570, 3_597, 4_625, 5_653),
    4: (3_059, 4_283, 5_506, 6_730),
    5: (3_549, 4_968, 6_387, 7_806),
    6: (4_038, 5_653, 7_268, 8_883),
    7: (4_130, 5_781, 7_433, 9_085),
    8: (4_221, 5_910, 7_598, 9_287),
    9: (4_313, 6_038, 7_763, 9_488),
    10: (4_405, 6_167, 7_929, 9_690),
    11: (4_497, 6_295, 8_094, 9_892),
    12: (4_589, 6_424, 8_259, 10_094),
    13: (4_680, 6_552, 8_424, 10_296),
    14: (4_772, 6_681, 8_589, 10_498),
    15: (4_864, 6_809, 8_754, 10_700),
    16: (4_956, 6_938, 8_920, 10_902),
    17: (5_047, 7_066, 9_085, 11_103),
    18: (5_139, 7_194, 9_250, 11_305),
    19: (5_231, 7_323, 9_415, 11_507),
    20: (5_323, 7_451, 9_580, 11_709),
}


class WaWccc(Ccdf):
    """
    Washington's Working Connections Child Care, the state's CCDF subsidy. Inherits the federal
    rules from ``Ccdf``; Washington sets these:

    - Children: under 13, listed as the head's child, foster child, stepchild, grandchild,
      sibling or step-sibling, with a caregiver in an approved activity. A child's caregivers
      are the head and the head's spouse or domestic partner, plus the head's child or stepchild
      for a grandchild; for a sibling, the head only at 18 or older, plus the head's parent or
      stepparent.
    - Activity: wages, self-employment, full-time college or work-study. Job training alone and
      a boyfriend or girlfriend's work do not count.
    - Income: everyone's monthly income, less child support paid and the earnings of members
      under 18 other than the head and the head's partners (and the head's child or stepchild
      while a grandchild under 13 is listed), at most 60% of state median income for the
      household size. A household reporting SNAP or state food assistance (FAP) meets the
      income rule whatever its income, but still pays the copayment its income sets.
    - Value: for each qualifying child, the licensed center base rate of the household's
      county region for the child's age group, times 23 full days a month (an infant also gets
      the 300 dollar infant enhancement), or for a child of 5 or older the half-day rate times
      the year's average of 30 half days a month in the school year and 46 in summer; less one
      monthly copayment from the DCYF table.

    Not evaluated: the high school parent, homeless grace period and child welfare routes, a
    child of 13 to 18 with a verified special need or under court supervision, a household's
    other relatives and guardians, and provider type, quality level and schedule. The spec's
    section 5 lists every data gap.

    The spec is ``programs/cross_white_label/ccdf/wa/ccdf_wa_spec.md`` in program-ops.
    """

    program_code = "wa_wccc"

    dependencies = (
        "age",
        "relationship",
        "household_size",
        "county",
        "income_amount",
        "income_frequency",
        "income_type",
        "expense_type",
        "expense_amount",
        "expense_frequency",
    )

    full_day_units = 23
    #: 30 half days a month for nine school-year months and 46 for three summer months, averaged.
    school_age_half_day_units = Decimal(9 * 30 + 3 * 46) / 12
    infant_enhancement = Decimal(300)

    toddler_from_months = 12
    preschool_from_months = 30
    school_age_from_age = 5
    adult_age = 18

    def member_eligible(self, e: MemberEligibility) -> None:
        child = e.member
        age = child.calc_age()
        is_young = age is not None and age < self.max_child_age
        e.condition(is_young and any(self.parent_is_active(caregiver) for caregiver in self.caregivers(child)))

    def household_eligible(self, e: Eligibility) -> None:
        if self.receives_food_assistance():
            e.condition(True, messages.presumed_eligibility())
        else:
            income = self.countable_income()
            income_limit = self.income_limit()
            e.condition(income <= income_limit, messages.income(income, income_limit))

        assets = self.screen.household_assets
        e.condition(assets is None or assets <= self.asset_limit, messages.assets(self.asset_limit))

    def receives_food_assistance(self) -> bool:
        """The household reports SNAP (Basic Food) or the state food assistance program."""
        return screen_reports_snap(self.screen) or self.screen.has_benefit("wa_fap")

    def caregivers(self, child: HouseholdMember) -> list[HouseholdMember]:
        """The members whose activity can qualify this child, inferred from relationships to the head."""
        members = self.screen.household_members.all()

        if child.relationship in RAISED_BY_HEAD_RELATIONSHIPS:
            roles = ("headOfHousehold", *PARTNER_RELATIONSHIPS)
            if child.relationship == "grandChild":
                roles = (*roles, *GRANDCHILD_PARENT_RELATIONSHIPS)
            return [member for member in members if member.relationship in roles]

        if child.relationship in SIBLING_RELATIONSHIPS:
            return [
                member
                for member in members
                if member.relationship in SIBLING_PARENT_RELATIONSHIPS
                or (member.relationship == "headOfHousehold" and self._is_adult(member))
            ]

        return []

    def parent_is_active(self, parent: HouseholdMember) -> bool:
        """Works, is self-employed, studies full time or has work-study."""
        works = any(stream.type in WORK_INCOME_TYPES for stream in parent.income_streams.all())
        return works or parent.student_full_time is True or parent.student_has_work_study is True

    def countable_income(self) -> Decimal:
        """
        Yearly countable income: the monthly figure, to the cent, times 12. The income test and its
        message both compare it with the yearly ``income_limit()``, which matches comparing the
        monthly figures, since both sides are scaled by 12.
        """
        return self.monthly_countable_income() * 12

    def income_limit(self) -> int:
        return MONTHLY_INCOME_LIMITS[self.screen.household_size] * 12

    def monthly_countable_income(self) -> Decimal:
        """
        Everyone's monthly income, less left-out minors' earnings and child support paid, to the cent.

        Summed from each income stream's and expense's own ``monthly()``, which are exact, rather than
        the screen's float totals, so a half-cent income rounds the way the copayment bands expect.
        """
        members = self.screen.household_members.all()
        has_young_grandchild = any(
            member.relationship == "grandChild" and self._is_younger_than(member, self.max_child_age)
            for member in members
        )

        income = Decimal(0)
        for member in members:
            earnings_left_out = self._minor_earnings_left_out(member, has_young_grandchild)
            for stream in member.income_streams.all():
                if earnings_left_out and stream.type in EARNED_INCOME_TYPES:
                    continue
                income += Decimal(stream.monthly())

        for expense in self.screen.expenses.all():
            if expense.type == "childSupport":
                income -= Decimal(expense.monthly())

        return income.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def payment_rate(self, child: HouseholdMember) -> Decimal:
        rates = REGION_RATES[COUNTY_REGIONS[self.screen.county]]
        months = age_in_months(child, self.screen.get_reference_date())

        if months < self.toddler_from_months:
            return rates.infant * self.full_day_units + self.infant_enhancement
        if months < self.preschool_from_months:
            return rates.toddler * self.full_day_units
        if self._is_younger_than(child, self.school_age_from_age):
            return rates.preschool * self.full_day_units
        return rates.school_age * self.school_age_half_day_units

    def family_copayment(self, children: list[HouseholdMember]) -> Decimal:
        income = self.monthly_countable_income()

        copayment = Decimal(0)
        for band_start, band_copayment in zip(COPAYMENT_BANDS[self.screen.household_size], COPAYMENTS):
            if income >= band_start:
                copayment = band_copayment

        return copayment

    def _minor_earnings_left_out(self, member: HouseholdMember, has_young_grandchild: bool) -> bool:
        """
        Whether a member's earnings are a minor child's, which WCCC leaves out. The head and the
        head's partners always count, and so does the head's child or stepchild while a grandchild
        under 13 is listed, taken to be that grandchild's parent.
        """
        if not self._is_younger_than(member, self.adult_age):
            return False
        if member.relationship in MINOR_EARNINGS_COUNTED_RELATIONSHIPS:
            return False
        return not (has_young_grandchild and member.relationship in GRANDCHILD_PARENT_RELATIONSHIPS)

    def _is_adult(self, member: HouseholdMember) -> bool:
        age = member.calc_age()
        return age is not None and age >= self.adult_age

    @staticmethod
    def _is_younger_than(member: HouseholdMember, age_limit: int) -> bool:
        age = member.calc_age()
        return age is not None and age < age_limit
