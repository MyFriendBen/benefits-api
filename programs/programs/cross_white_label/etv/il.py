"""Illinois Education and Training Voucher (ETV) — subclass of the federal ETV base."""

from typing import ClassVar

from programs.programs.cross_white_label.etv.base import Etv


class IlEtv(Etv):
    """
    Illinois's ETV, run by the DCFS Office of Education and Transition Services: up to $5,000 a
    year toward college or job training for Illinois youth who were in foster care.

    Everything is inherited from ``Etv`` except Illinois's age limit: a youth must be younger than
    26 (``etv_age_limit``), per the spec. The minimum age of 14 is the federal default, inherited on
    the spec's unconfirmed assumption: no Illinois source found states a floor (the DCFS ETV flyer
    gives only 16+ for adoption or guardianship and 18+ for aging out, and the program page gives
    none for youth in care). The spec knowingly left it unconfirmed; DCFS has been asked. A member is
    eligible when they ticked "Ever in foster care", are 14 to 25 and are a student. The value is
    $5,000 per eligible member, the yearly maximum and not a guaranteed award.

    Gaps beyond the base's (none of them evaluated, all recorded in the spec):

    - how foster care ended: still in care, aged out at 18 or older, or adopted or placed in
      guardianship at 16 or older. The screener cannot see it, so this widens the result
    - the five-year participation limit, satisfactory progress, the annual FAFSA and school
      financial aid paperwork, and whether the school is on the federal accreditation list
    - last-dollar payment: ETV pays only costs left after other aid and the DCFS Tuition and Fee
      Waiver, which the screener cannot see, so the value may be overstated up to the full $5,000
    - funding: vouchers are reviewed in the order received and funds can run out for the fiscal
      year, so an eligible youth can still receive nothing. The value assumes funds remain

    Spec: program-ops ``programs/cross_white_label/etv/il/etv_il_spec.md``.
    """

    program_code = "il_etv"
    etv_age_limit: ClassVar[int] = 26
