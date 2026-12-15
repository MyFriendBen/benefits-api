from typing import ClassVar

from programs.framework.base import MemberEligibility, PaymentUnit, ProgramCalculator


class WaCaresFund(ProgramCalculator):
    """
    WA Cares Fund — Washington's public long-term care insurance.

    Workers pay into the fund through payroll. A qualified person who needs help with daily
    activities gets a lifetime balance to spend on long-term care: an in-home caregiver, other
    care services, or changes that make a home safer. WA Cares pays providers directly.

    Spec: program-ops `programs/white_labels/wa/cares_fund/wa_cares_fund_spec.md`.

    Eligibility, per member (a person qualifies through one of three contribution routes):
    - 18 or older.
    - Needs help with daily activities: approximated by `has_disability()` (disabled,
      visually impaired, or a long-term disability). The rule itself is an assessed need for
      help with at least three of seven activities of daily living, expected to last 90+ days;
      the screener doesn't collect which activities a person needs help with.
    - Lives in Washington: the white label's job, so never checked here.

    Data gaps, assumed met (each widens results; the program description carries them):
    - Contribution history: 3 of the last 6 years, 500+ hours each (`temporary` route). The
      screener doesn't collect years of Washington work history.
    - No approved exemption from paying into WA Cares.
    - The lifetime benefit hasn't already been used up.

    The `permanent` (10 premium years) and `transition` (born before 1968, 1 premium year)
    routes aren't evaluated: their contribution tests aren't collected either, so neither
    admits anyone `temporary` doesn't. That's also why the spec's `born_before_1968` check is
    left out: on an unevaluated route it can't change who is eligible or what they're shown.

    Value: $36,500 per eligible member, the full lifetime benefit WA Cares publishes for the
    `temporary` route, shown as a one-time amount (`value_format: lump_sum` on the program
    row). A person who qualifies only through `transition` gets a tenth of that per year paid
    in; that path isn't evaluated, so everyone eligible is shown the full amount. The figure is
    adjusted for inflation each January 1.
    """

    program_code = "wa_cares_fund"

    payment_unit = PaymentUnit.MEMBER

    #: The lifetime benefit: 365 benefit units of up to $100, as WA Cares publishes it.
    member_amount = 36_500

    min_age = 18

    dependencies: ClassVar[list[str]] = ["age", "disabled", "visually_impaired", "long_term_disability"]

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member

        age = member.calc_age()
        e.condition(age is not None and age >= self.min_age)

        # Stand-in for the assessed need for help with 3+ activities of daily living.
        e.condition(bool(member.has_disability()))
