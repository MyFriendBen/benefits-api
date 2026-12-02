from decimal import ROUND_HALF_UP, Decimal

import programs.framework.eligibility_messages as messages
from programs.framework.base import Eligibility, MemberEligibility, ProgramCalculator
from screener.models import HouseholdMember

ZERO = Decimal(0)


def _dollars(amount: float) -> Decimal:
    """A screener float as an exact Decimal, so a limit tested at the cent does not drift."""
    return Decimal(str(amount))


class MoSab(ProgramCalculator):
    """
    Missouri Supplemental Aid to the Blind (SAB): a monthly cash grant, with MO HealthNet,
    paid to each blind Missourian. The spec is program-ops
    ``programs/white_labels/mo/sab/mo_sab_spec.md``.

    Each claimant is judged alone: blind (``visually_impaired``), 18 or older, and with
    countable monthly income under the consolidated standard. The household's assets are
    tested once, against the couple limit when an eligible claimant is married. Each eligible
    claimant is paid the maximum grant less the SSI they report.

    Residency is the white label's job and citizenship is enforced by the program record's
    ``legal_status_required``, so neither is read here.

    Data gaps and deviations (the spec's section 5 and 7):

    - Blindness is any self-reported visual impairment, not an examiner's certified acuity
      or field finding.
    - The age floor is 18 for everyone; the nursing-home (21) and State Mental Hospital (65)
      floors need a living arrangement the screener does not collect.
    - Assets are the household total, not only the claimant's and spouse's, and a domestic
      partner gets the couple limit because the screener's married answer includes one.
    - Earnings are reduced by the 10 percent standard and the $85-plus-half exemption only;
      tax withheld, support paid, garnishments, excluded income and income another member
      makes available are not modelled.
    - The $949 maximum applies to everyone, not the different residential-care maximum.
    - A grant that comes to $0 because SSI is at least the maximum is reported eligible at
      $0, as the spec's scenario 9 states. The frontend hides a $0 program.
    """

    program_code = "mo_sab"
    dependencies = [
        "age",
        "relationship",
        "visually_impaired",
        "household_assets",
        "income_type",
        "income_amount",
        "income_frequency",
    ]

    min_age = 18
    # Appendix J, SAB row: effective 2026-07-01 for resources, 2026-01-01 for income.
    individual_resource_limit = Decimal("6220.50")
    couple_resource_limit = Decimal("12441.00")
    income_standard = Decimal(1073)  # monthly consolidated standard
    # Appendix K, SAB row: a monthly grant of $949, less any SSI received.
    max_monthly_grant = Decimal(949)
    minimum_monthly_grant = Decimal(1)  # 13 CSR 40-2.130(2)(C)
    # SAB manual 0410.015.05.20: 10% personal standard, then the first $85 plus half the rest.
    earned_personal_standard = Decimal("0.10")
    earned_exemption = Decimal(85)
    earned_remainder_counted = Decimal("0.5")

    def member_eligible(self, e: MemberEligibility):
        member = e.member

        e.condition(member.visually_impaired is True)
        age = member.calc_age()
        e.condition(age is not None and age >= self.min_age)
        e.condition(self.countable_monthly_income(member) < self.income_standard)

    def household_eligible(self, e: Eligibility):
        assets = _dollars(self.screen.household_assets if self.screen.household_assets is not None else 0)
        limit = self.resource_limit(e)

        e.condition(assets < limit, messages.assets(float(limit)))

    def resource_limit(self, e: Eligibility) -> Decimal:
        """The couple limit when any eligible claimant is married, otherwise the individual one."""
        for member_e in e.eligible_members:
            if member_e.eligible and member_e.member.is_married()["is_married"]:
                return self.couple_resource_limit

        return self.individual_resource_limit

    def countable_monthly_income(self, member: HouseholdMember) -> Decimal:
        """
        The claimant's own countable income: unearned income (SSI excluded) plus earnings
        after the 10 percent standard and the $85-plus-half exemption.
        """
        earned = _dollars(member.calc_gross_income("monthly", ["earned"]))
        unearned = _dollars(member.calc_gross_income("monthly", ["unearned"], exclude=["sSI"]))

        earned_after_standard = earned * (1 - self.earned_personal_standard)
        countable_earned = max(ZERO, (earned_after_standard - self.earned_exemption) * self.earned_remainder_counted)

        return unearned + countable_earned

    def member_value(self, member: HouseholdMember) -> int:
        """Annual grant: the maximum less reported SSI, to the dollar, with a $1 minimum."""
        ssi = _dollars(member.calc_gross_income("monthly", ["sSI"]))
        remainder = self.max_monthly_grant - ssi

        if remainder <= 0:
            return 0

        monthly = max(self.minimum_monthly_grant, remainder.quantize(Decimal(1), rounding=ROUND_HALF_UP))

        return int(monthly * 12)
