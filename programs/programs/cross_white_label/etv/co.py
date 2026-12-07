"""Colorado Education and Training Voucher (ETV) — subclass of the federal ETV base."""

from typing import ClassVar

from programs.programs.cross_white_label.etv.base import Etv


class CoEtv(Etv):
    """
    Colorado's ETV, run by the Colorado Department of Higher Education: up to $5,000 a year toward
    college or job training for Colorado youth who were in foster care.

    Everything is inherited from ``Etv`` except Colorado's ages: a youth must be at least 17
    (``age_floor``, the only state in the set above the federal 14) and younger than 26
    (``etv_age_limit``). A member is eligible when they ticked "Ever in foster care", are 17 to 25
    and are a student. The value is $5,000 per eligible member, the yearly maximum and not a
    guaranteed award.

    Gaps beyond the base's (none of them evaluated, all recorded in the spec):

    - the adoption/guardianship assistance route (began at 16 or older) and the Division of Youth
      Services community placement route. Neither is collected, so a youth who qualifies only
      through one of them and did not tick foster care is screened out
    - FAFSA completion, and whether a school's satisfactory-progress standard is met
    - qualified non-citizen status. The program record's ``legal_status_required`` applies the one
      status the household picks on the results page to everyone, a proxy
    - funding: Colorado can run out of ETV money for a year and pays first come, first served, so
      an eligible youth can still receive nothing. The description says so and the value assumes
      funds remain

    Spec: program-ops ``programs/cross_white_label/etv/co/etv_co_spec.md``.
    """

    program_code = "co_etv"
    etv_age_limit: ClassVar[int] = 26
    age_floor: ClassVar[int] = 17
