"""North Carolina Education and Training Voucher (ETV) — subclass of the federal ETV base."""

from typing import ClassVar

from programs.programs.cross_white_label.etv.base import VOUCHER_CAP, Etv
from screener.models import HouseholdMember

# NC State Compliance Supplement 93.599 (April 2026), §III.E: students attending part time
# "qualify for up to $2,500 per year".
PART_TIME_CAP = 2_500


class NcEtv(Etv):
    """
    North Carolina's ETV, run by the NC Department of Health and Human Services (NCDHHS): up to
    $5,000 a year toward college or job training for North Carolina youth who were in foster care.

    Everything is inherited from ``Etv`` except North Carolina's ages and its value. A youth must
    be at least 18 (``age_floor``, the only state with an application age above 14) and younger
    than 26 (``etv_age_limit``), per the spec. A member is eligible when they ticked "Ever in foster
    care", are 18 to 25 and are a student.

    The value is per eligible member and is the yearly maximum, not a guaranteed award: $5,000 for
    a full-time student and $2,500 for one enrolled less than half-time (``student_full_time`` is
    ``False``). The screener asks "half-time or more", so a half-time student is given the
    full-time maximum. That question names only colleges, so a job-training student
    (``student_job_training_program`` is ``True``) who answers "no" is not shown to be part time
    and also gets the full-time maximum. A blank half-time answer reads as full time, because a
    screen saved before the question was required can reach the calculator without it, and a blank
    job-training answer reads as not job training. Neither field is therefore a declared
    dependency.

    Gaps beyond the base's (none of them evaluated, all recorded in the spec):

    - how and when foster care ended: in care on or after the 17th birthday, or adopted or placed
      in kinship or legal guardianship from care at 16 or older. The tile records only "ever in
      foster care", so this widens the result; the description tells the user to check
    - ``prior_etv_participation_nc``: a youth aged 21 to 25 qualifies only if they received ETV
      before turning 21. Not collected, so every member under 26 passes
    - a youth accepted into a program but not yet enrolled, which the ``student`` answer cannot
      show, so they are screened out
    - qualified non-citizen status. The program record's ``legal_status_required`` also accepts
      ``otherWithWorkPermission``, a proxy
    - funding: vouchers are first come, first served and capped at cost of attendance less other
      federal aid, so an eligible youth can receive less than the value or nothing

    Spec: program-ops ``programs/cross_white_label/etv/nc/etv_nc_spec.md``.
    """

    program_code = "nc_etv"
    etv_age_limit: ClassVar[int] = 26
    age_floor: ClassVar[int] = 18
    part_time_amount: ClassVar[int] = PART_TIME_CAP

    def member_value(self, member: HouseholdMember) -> int:
        if member.student_full_time is False and member.student_job_training_program is not True:
            return self.part_time_amount
        return VOUCHER_CAP
