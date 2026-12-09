from programs.framework.base import MemberEligibility, ProgramCalculator


class CoFostered(ProgramCalculator):
    """
    Colorado FosterEd (SB 22-008, C.R.S. 23-3.3-1401): pays a Colorado student's remaining cost of
    attendance, after every other aid, at a Colorado public college. Run by the Colorado
    Department of Higher Education.

    A member is eligible when they ticked "Ever in foster care, even briefly" and are a student.
    There is no age limit, so none is checked. State residency is the white label's job.

    The value is "Varies": the award is the student's cost of attendance less other aid, and the
    screener collects neither. ``member_amount = 1`` keeps an eligible member above zero so the
    frontend shows the program; the program record's ``estimated_value`` text ("Varies") is what
    the household sees instead of a dollar figure.

    Not evaluated, because the screener does not collect them (all widen the result):

    - that the care continued on or after the 13th birthday, took place in Colorado, was a formal
      county or state placement, or was the Unaccompanied Refugee Minor program
    - the kinship care route (non-certified kinship care at 13 or older plus a Colorado court
      finding of neglect or dependency). A kinship youth who does not tick foster care is screened
      out, and a "Foster Child / Kinship Care" relationship alone is not foster care
    - that the school is a Colorado public, local district or area technical college, that the
      courses lead to a degree or certificate, and that the degree is not in theology
    - 12 months of Colorado domicile, academic standing and the 132 semester credit-hour cap
    - FAFSA or CASFA completion and the ETV application that comes first

    The foster care tile is not a required screener field, so it is not declared as a dependency;
    a member who left it blank reads as never in foster care.

    Spec: program-ops ``programs/white_labels/co/fostered/co_fostered_spec.md``.
    """

    program_code = "co_fostered"
    member_amount = 1
    dependencies = ["student"]

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member

        e.condition(member.student is True)
        e.condition(member.was_in_foster_care is True)
