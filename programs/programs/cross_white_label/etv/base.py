"""Chafee Education and Training Vouchers (ETV) — MFB federal base."""

from typing import ClassVar

from programs.framework.base import MemberEligibility, ProgramCalculator

# 42 U.S.C. 677(i)(1): vouchers go to youths "who have attained 14 years of age".
FEDERAL_AGE_FLOOR = 14

# 42 U.S.C. 677(i)(3): a state may keep participants eligible "until they attain 26 years of age".
FEDERAL_AGE_LIMIT = 26

# 42 U.S.C. 677(i)(4)(B): a voucher "shall not exceed the lesser of $5,000 per year or the total cost
# of attendance".
VOUCHER_CAP = 5_000


class Etv(ProgramCalculator, abstract=True):
    """
    Federal Chafee Education and Training Vouchers (42 U.S.C. 677(i)): money toward the cost of
    attending college, university or job training for youth who experienced foster care.

    A member is eligible when all of these hold:

    - ``chafee_foster_care``: they ticked "Ever in foster care, even briefly"
    - ``age_floor``: they are at least ``age_floor`` (14 under federal law)
    - ``age_limit``: they are younger than ``etv_age_limit``
    - ``postsecondary_enrollment``: they are a student

    The foster care tile is not one of the screener's required fields, so a member who left it
    blank reads as never in foster care.

    Not evaluated, because the screener does not collect them (all widen the result):

    - the ages the member was in foster care (``foster_care_age``), and whether it was foster care
      as 45 CFR 1355.20 defines it rather than time in detention (``foster_care_placement``)
    - whether their foster care ended in adoption or kinship guardianship before 16
      (``adoption_guardianship_after_16``)
    - whether their school qualifies under federal student-aid rules
      (``institution_of_higher_education``)
    - a state's lower age limit for first-time applicants (``prior_etv_participation``), so every
      member under ``etv_age_limit`` passes
    - satisfactory progress, the five-year limit and which state or tribe owes the voucher
      (``satisfactory_progress``, ``five_year_limit``, ``responsible_state_agency``)

    There is no federal immigration-status rule. A state that has one sets it in its program
    record's ``legal_status_required``, and state residency is the white label's job.

    Value: the $5,000 federal cap per eligible member per year, the most a voucher can be, not an
    expected award. The actual voucher is capped at the school's cost of attendance less other
    federal education aid, and the screener collects neither.

    Each state sets:

    - ``etv_age_limit``: the age at which the state stops paying vouchers, at most 26
    - ``age_floor``: only where the state's minimum age is above 14

    Spec: program-ops ``programs/cross_white_label/etv/base/etv_base_spec.md``.
    """

    etv_age_limit: ClassVar[int]
    age_floor: ClassVar[int] = FEDERAL_AGE_FLOOR

    member_amount = VOUCHER_CAP

    dependencies = ["age", "student"]

    def __init_subclass__(cls, abstract: bool = False, **kwargs: object) -> None:
        super().__init_subclass__(abstract=abstract, **kwargs)
        if abstract:
            return

        # Checked at import, which the registry does at startup, so a misconfigured state fails
        # the deploy rather than reporting every member ineligible.
        limit = getattr(cls, "etv_age_limit", None)
        if not isinstance(limit, int) or not FEDERAL_AGE_FLOOR < limit <= FEDERAL_AGE_LIMIT:
            raise TypeError(
                f"{cls.__name__} must set etv_age_limit to a whole age above {FEDERAL_AGE_FLOOR} "
                f"and at most {FEDERAL_AGE_LIMIT}"
            )
        if not isinstance(cls.age_floor, int) or not FEDERAL_AGE_FLOOR <= cls.age_floor < limit:
            raise TypeError(
                f"{cls.__name__} must set age_floor to a whole age of at least {FEDERAL_AGE_FLOOR} "
                f"and below etv_age_limit"
            )

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member
        age = member.calc_age()

        e.condition(member.was_in_foster_care is True)
        e.condition(age is not None and age >= self.age_floor)
        e.condition(age is not None and age < self.etv_age_limit)
        e.condition(member.student is True)
