from functools import cached_property
from typing import Optional

from programs.framework.base import MemberEligibility, ProgramCalculator
from programs.programs.white_labels.federal.pell_grant.calculator import StudentAidIndexEstimate
from screener.models import HouseholdMember

#: Shown for a student who is eligible but whose amount we can't estimate. It is above zero only so
#: the results page keeps the card (it drops a program worth nothing); the `nj_tag_varies`
#: translation override replaces the figure with "Varies".
VARIES_VALUE = 1

#: HESAA's 2026-27 award table, County Colleges column, by the Eligibility Index band that held
#: the largest share of students at each federal Student Aid Index: (upper bound of the index, award).
COUNTY_AWARDS = (
    (1, 3_098),  # under 1 -> Under 1500
    (1_000, 2_546),  # 1-999 -> 1500-2499
    (3_000, 2_206),  # 1,000-2,999 -> 2500-3499
    (6_000, 1_280),  # 3,000-5,999 -> 4500-5499
)
#: An index from the last county band up to here carries an award at some four-year schools.
VARIES_BELOW = 10_500


class NjTag(StudentAidIndexEstimate, ProgramCalculator):
    """
    NJ Tuition Aid Grant (TAG), valued per student for the 2026-27 academic year. Rules and
    figures: program-ops `programs/white_labels/nj/tag/nj_tag_spec.md`.

    A student qualifies when they are in school, not in job training, and enrolled half-time or
    more (the screener's closest question to full-time). HESAA ranks need by the NJ Eligibility
    Index, which it doesn't publish, so need is estimated from the federal Student Aid Index that
    `federal_pell_grant` computes. That index is moved to the Eligibility Index band most
    students with it fell in, and the award is the county college column for that band:

    - under 1: $3,098; 1-999: $2,546; 1,000-2,999: $2,206; 3,000-5,999: $1,280
    - 6,000-10,499, or a dependent student with no parent in the household: eligible, amount
      unknown (value 1, shown as "Varies" by the `nj_tag_varies` override)
    - 10,500 and over: not eligible

    A foster child of the head counts as independent. Where Pell's maximum-award line passes, the
    index is 0, as it is for Pell.

    Data gaps and deviations (spec section 5): the NJ Eligibility Index adjustments for household
    size and number in college; the school a student attends (county college amounts, even though
    four-year awards are higher, and nothing checks the school is in NJ); 12-month residency; full-
    time credit load; prior degrees; and the 2021 EFC-era data behind the band crosswalk.
    """

    program_code = "nj_tag"

    # `student_full_time` and `student_job_training_program` are deliberately not listed: they are
    # follow-ups asked only of students, are not among the fields `HouseholdMember.missing_fields`
    # reports, and an unanswered one reads as "not half-time" / "not in job training".
    dependencies = [
        "age",
        "relationship",
        "student",
        "household_size",
        "income_type",
        "income_amount",
        "income_frequency",
    ]

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member
        e.condition(member.student is True)
        e.condition(member.student_job_training_program is not True)
        e.condition(member.student_full_time is True)
        if e.eligible:
            e.condition(self.award(member) > 0)

    def member_value(self, member: HouseholdMember) -> int:
        return self.award(member)

    def award(self, student: HouseholdMember) -> int:
        """The student's estimated award by need: 0 for none, `VARIES_VALUE` for an unknown amount."""
        if student.id not in self._awards:
            self._awards[student.id] = self._award(student)

        return self._awards[student.id]

    @cached_property
    def _awards(self) -> dict[int, int]:
        return {}

    def _award(self, student: HouseholdMember) -> int:
        sai: Optional[int] = self.estimated_sai(student)
        if sai is None:
            return VARIES_VALUE

        for upper, amount in COUNTY_AWARDS:
            if sai < upper:
                return amount

        return VARIES_VALUE if sai < VARIES_BELOW else 0

    def is_independent_by_foster_care(self, student: HouseholdMember) -> bool:
        """A foster child of the head counts as independent even with the foster-care box unticked."""
        return student.relationship == "fosterChild" or super().is_independent_by_foster_care(student)
