"""Texas Education and Training Voucher (ETV) — subclass of the federal ETV base."""

from typing import ClassVar

from programs.programs.cross_white_label.etv.base import Etv


class TxEtv(Etv):
    """
    Texas's ETV, run by BCFS for the Department of Family and Protective Services (DFPS): up to
    $5,000 a year toward college or job training for Texas youth who were in foster care.

    Everything is inherited from ``Etv`` except Texas's ages: a youth must be at least 16
    (``age_floor``) and younger than 23 (``etv_age_limit``), per the spec. Texas did not adopt the
    federal option to serve youth to 26. A member is eligible when they ticked "Ever in foster
    care", are 16 to 22 and are a student. The value is $5,000 per eligible member, the yearly
    maximum and not a guaranteed award.

    Gaps beyond the base's (none of them evaluated, all recorded in the spec):

    - how and when the youth's foster care ended (in DFPS conservatorship at 16 or older, extended
      foster care, left at 18 or older or emancipated, adopted or in Permanency Care Assistance
      after 16), and the juvenile-justice Title IV-E route. The first widens the result; the
      program record's description in program-ops (``tx_etv_program_record.json``) tells the user
      how care must have ended. The second narrows it, so a youth who qualifies only through it
      and did not tick foster care is screened out
    - the 6-semester-hour minimum (3 for summer or dual-credit students), which the screener cannot
      see: it records only that someone is a student
    - a high school diploma or equivalent, and a direct-deposit account
    - satisfactory progress and the five-year limit, which bind only youth already receiving ETV
    - funding: vouchers come from a capped federal appropriation, so an eligible youth can still
      receive nothing. The value assumes funds remain

    Spec: program-ops ``programs/cross_white_label/etv/tx/etv_tx_spec.md``.
    """

    program_code = "tx_etv"
    etv_age_limit: ClassVar[int] = 23
    age_floor: ClassVar[int] = 16
