"""Massachusetts Education and Training Voucher (ETV) — subclass of the federal ETV base."""

from typing import ClassVar

from programs.programs.cross_white_label.etv.base import Etv


class MaEtv(Etv):
    """
    Massachusetts's ETV, run by the Department of Children and Families (DCF): up to $5,000 a year
    toward college or job training for Massachusetts youth who were in foster care.

    Everything is inherited from ``Etv``, including the federal minimum age of 14 (no Massachusetts
    source states a different floor), except Massachusetts's age limit: a youth must be younger
    than 26 (``etv_age_limit``), per the spec. A member is eligible when they ticked "Ever in foster
    care", are 14 to 25 and are a student. Massachusetts accepts full- or part-time enrollment, so
    there is no enrollment-intensity test. The value is $5,000 per eligible member, the yearly
    maximum and not a guaranteed award.

    Gaps beyond the base's (none of them evaluated, all recorded in the spec):

    - how foster care ended (in DCF custody until 18, adopted through DCF after 16, or kinship
      guardianship after 16 and before 18), and a first-time applicant's entry age of 23, so a
      first-time applicant aged 23 to 25 passes. Both widen the result and are surfaced in the
      program record's description
    - a high school diploma or GED/HiSET, no bachelor's degree yet, and FAFSA submission. The
      screener collects none of them, so they are description copy only
    - satisfactory progress and the five-year limit
    - qualified non-citizen status. The program record's ``legal_status_required`` applies the one
      status the household picks on the results page to everyone, a proxy
    - funding: awards depend on demonstrated need and available funds, so an eligible youth can
      receive less than $5,000 or nothing. The value assumes funds remain and counts no tuition
      waiver or Foster Child Grant

    Spec: program-ops ``programs/cross_white_label/etv/ma/etv_ma_spec.md``.
    """

    program_code = "ma_etv"
    etv_age_limit: ClassVar[int] = 26
