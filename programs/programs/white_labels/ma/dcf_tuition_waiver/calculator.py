from programs.framework.base import MemberEligibility, ProgramCalculator


class MaDcfTuitionWaiver(ProgramCalculator):
    """
    Massachusetts DCF Foster Child Tuition Waiver and Fee Assistance (M.G.L. c. 15A, § 19).

    Waives 100% of in-state tuition and fees for state-supported courses at Massachusetts public
    colleges and universities for youth who were in Department of Children and Families custody
    at 18, or whose legal guardianship DCF sponsored through 18. There is no income test.

    Spec: program-ops `programs/white_labels/ma/dcf_tuition_waiver/ma_dcf_tuition_waiver_spec.md`.

    Evaluated per member; a member counts when both hold:
      - `dcf_custody_through_18`: they ticked the "Ever in foster care, even briefly" tile and are
        17 or older. 17 is a screening floor so high school seniors still in care find the
        program, not an eligibility threshold. The spec reads the tile only, not the `fosterChild`
        relationship;
      - `age_under_25`: they're 24 or younger on the screening day.

    The `dcf_guardianship` route isn't evaluated: the screener doesn't collect DCF-sponsored
    guardianship, and without it the route would admit every young adult. Immigration status is
    enforced by the program record's `legal_status_required`, not here.

    Data gaps (spec §5), surfaced in the description: custody at 18 rather than ever in care,
    adoption or return home, Massachusetts DCF rather than another state, court-ordered custody,
    age at the start of the academic year, the Massachusetts high-school route for students
    without federal aid status, public Massachusetts undergraduate or noncredit enrollment, no
    prior bachelor's degree, and the yearly FAFSA or MASFA.

    Value: the median FY2026 Massachusetts-resident tuition and mandatory fees across the 28
    public campuses in the state dataset (spec §7), per eligible member. Federal grants, which the
    assistance is awarded after, aren't subtracted: the screener doesn't collect them.
    """

    program_code = "ma_dcf_tuition_waiver"

    # Spec §7: the middle two FY2026 campus figures, ($8,384 + $8,460) / 2, annual.
    member_amount = 8_422

    min_age = 17
    max_age = 24

    dependencies = ["age"]

    def member_eligible(self, e: MemberEligibility) -> None:
        age = e.member.calc_age()
        e.condition(e.member.was_in_foster_care is True)
        e.condition(age is not None and self.min_age <= age <= self.max_age)
