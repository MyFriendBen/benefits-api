from programs.framework.base import MemberEligibility, ProgramCalculator


class IlDcfsTuitionWaiver(ProgramCalculator):
    """
    Illinois DCFS Tuition and Fee Waiver (20 ILCS 505/8(b), 89 Ill. Adm. Code 312 Subpart C).

    Waives tuition and fees at Illinois public community colleges and universities for youth in
    the care of the Illinois Department of Children and Family Services, youth who aged out of
    its care at 18 or older, and youth who left it through a subsidized adoption or guardianship.
    There is no income test and no age ceiling.

    Spec: program-ops `programs/white_labels/il/dcfs_tuition_waiver/il_dcfs_tuition_waiver_spec.md`.

    Evaluated per member; a member counts when both hold:
      - `dcfs_care`: they ticked the "Ever in foster care, even briefly" tile. The spec reads the
        tile only, not the `fosterChild` relationship, which also covers informal kinship care;
      - `postsecondary_enrollment`: they're a student. Any enrollment passes: `student_full_time`
        asks "half-time or more", not full-time, and job-training students aren't screened out.

    Data gaps (spec §5), surfaced in the description, plus a state-of-care warning shown to
    everyone: the care was with Illinois DCFS; how the member left care; the school is an Illinois
    public college; full-time fall and spring enrollment; a high school diploma; enrolling before
    26; the FAFSA; the five-year limit; a C average.

    Value: the median FY 2026 tuition and fees across Illinois's 51 public campuses (spec §7), per
    eligible member. MAP, which the waiver pays after, isn't subtracted: the screener doesn't
    collect it.
    """

    program_code = "il_dcfs_tuition_waiver"

    # Spec §7: the 26th of 51 sorted FY 2026 campus figures (Illinois Eastern), annual.
    member_amount = 5_130

    dependencies = ["student"]

    def member_eligible(self, e: MemberEligibility) -> None:
        e.condition(e.member.was_in_foster_care is True)
        e.condition(e.member.student is True)
