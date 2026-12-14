"""WA Medicare Savings Programs."""

from decimal import ROUND_HALF_UP, Decimal
from math import ceil
from typing import ClassVar, Optional

from programs.programs.cross_white_label.msp.federal_base import (
    PARENT_TYPE_RELATIONSHIPS,
    MspFederalBase,
    Route,
    _exact,
)
from screener.models import HouseholdMember

CHILD_RELATIONSHIPS = frozenset({"child", "stepChild", "fosterChild", "grandChild"})


class WaMedicareSavings(MspFederalBase):
    """
    Washington's Medicare Savings Programs: QMB, SLMB and QI-1. QDWI is held, as in the base.

    WA departs from the federal base wherever WAC 182-517-0100 and its SSI-related income rules
    do, so this class replaces the base's income test rather than configuring it:

    - Medicare Part A or Extra Help qualifies. The screener has one Medicare option, so anyone
      reporting Medicare passes.
    - Limits are 110% (QMB), 120% (SLMB) and 138% (QI-1) of the poverty line, each top
      inclusive, at HCA's monthly figures: the percentage of the rounded-up monthly poverty line,
      rounded to the dollar, plus HCA's fixed per-person step above ten people.
    - No resource test.
    - Each member is compared twice, with the one- or two-person standard and with the standard
      for the family's size (the person, a spouse, the head's or spouse's dependents and one
      unborn child per pregnancy), and placed in the better group.
    - A nonapplying spouse's income is deemed only above half the SSI federal benefit rate, and
      not at all when the spouse receives SSI or TANF. A spouse who reports Medicare is treated
      as applying, so the couple's income is pooled.
    - SSI, cash assistance, investment income and gifts are left out; so are the earnings of a
      student 21 or younger, and child support an adult receives where their child lives in the
      home.

    The Part B premium and the benefit rate are the 2027 figures. The spec gives the 2026 ones
    through December 31, 2026; this program goes live after that, so only 2027's would ever apply.

    Data gaps (spec §5): Medicare part and Extra Help, the COLA months, in-kind income, irregular
    income, work expenses, PASS, which VA payment a benefit is, rental and self-employment
    expenses, child support paid by a spouse, domestic partners held out as married, parent-to-
    child deeming, sponsor deeming, long-term care participation, which program a payment comes
    from, and Medicaid eligibility as opposed to enrollment.

    Not in ``Insurance.insurance_map()`` on purpose: no screener insurance answer means MSP, and
    mapping it to Medicare would mark every Medicare enrollee as already having it.

    The spec is ``programs/cross_white_label/msp/wa/msp_wa_spec.md`` in program-ops.
    """

    program_code = "wa_medicare_savings_program"

    # The base requires one; WA's own family_size() below replaces the method it selects.
    family_size_method = "extra_help"

    qmb_percent = Decimal("1.10")
    slmb_percent = Decimal("1.20")
    qi_percent = Decimal("1.38")

    # HCA 19-0096's MSP table adds a fixed amount for each person past ten.
    additional_person_step: ClassVar[dict[Decimal, int]] = {
        Decimal("1.10"): 521,
        Decimal("1.20"): 569,
        Decimal("1.38"): 654,
        Decimal("2.00"): 948,
    }

    # 2027 figures: the CMS 2027 Medicare premium fact sheet, and SSA's 2027 federal benefit rate.
    part_b_premium = Decimal("209.40")
    half_federal_benefit_rate: ClassVar[Decimal] = Decimal(1_029) / 2

    excluded_unearned_types: ClassVar[tuple[str, ...]] = (
        "investment",
        "sSI",
        "cashAssistance",
        "cashAssistanceOther",
        "gifts",
    )
    spouse_exempting_income_types: ClassVar[tuple[str, ...]] = ("cashAssistance", "sSI")
    max_student_age: ClassVar[int] = 21
    max_child_age: ClassVar[int] = 17

    dependencies: ClassVar[tuple[str, ...]] = (
        "relationship",
        "insurance",
        "income_type",
        "income_amount",
        "income_frequency",
    )

    # ---------- who is who ----------

    def _is_head_or_head_spouse(self, member: HouseholdMember) -> bool:
        if member.is_head():
            return True
        head = self.screen.get_head()
        spouse_of_head = self.spouse_of(head) if head is not None else None
        return spouse_of_head is not None and spouse_of_head.id == member.id

    def _is_student(self, member: HouseholdMember) -> bool:
        age = member.calc_age()
        return member.student is True and age is not None and age <= self.max_student_age

    def _is_child(self, member: HouseholdMember) -> bool:
        age = member.calc_age()
        return age is not None and (age <= self.max_child_age or self._is_student(member))

    def _receives_support_for_child(self, member: HouseholdMember) -> bool:
        """Whether child support reported on this adult is for a child of theirs in the home."""
        if self._is_child(member):
            return False

        members = self.screen.household_members.all()
        if self._is_head_or_head_spouse(member):
            return any(
                other.id != member.id and other.relationship in CHILD_RELATIONSHIPS and self._is_child(other)
                for other in members
            )

        head = self.screen.get_head()
        return member.relationship in PARENT_TYPE_RELATIONSHIPS and head is not None and self._is_child(head)

    # ---------- income ----------

    def own_unearned(self, member: HouseholdMember) -> Decimal:
        exclude = list(self.excluded_unearned_types)
        if self._receives_support_for_child(member):
            exclude.append("childSupport")
        return _exact(member.calc_gross_income("monthly", ["unearned"], exclude=exclude))

    def own_earned(self, member: HouseholdMember) -> Decimal:
        if self._is_student(member):
            return Decimal(0)
        return _exact(member.calc_gross_income("monthly", ["earned"]))

    def unit(self, member: HouseholdMember) -> list[HouseholdMember]:
        """The member, and their spouse when the spouse applies too or has income to deem."""
        spouse = self.spouse_of(member)
        if spouse is None:
            return [member]

        if spouse.has_insurance_types(("medicare",)):
            return [member, spouse]

        if spouse.calc_gross_income("monthly", self.spouse_exempting_income_types) > 0:
            return [member]

        spouse_income = self.own_unearned(spouse) + self.own_earned(spouse)
        return [member, spouse] if spouse_income > self.half_federal_benefit_rate else [member]

    def countable_income(self, member: HouseholdMember) -> Decimal:
        """Monthly countable income of the member and any spouse in their unit, by SSI rules."""
        unit = self.unit(member)
        unearned = sum((self.own_unearned(m) for m in unit), Decimal(0))
        earned = sum((self.own_earned(m) for m in unit), Decimal(0))

        general_used = min(self.general_income_disregard, unearned)
        countable_unearned = unearned - general_used
        remaining_disregard = self.general_income_disregard - general_used
        countable_earned = max(Decimal(0), earned - remaining_disregard - self.earned_income_disregard) / 2

        return countable_unearned + countable_earned

    # ---------- family size and limits ----------

    def family_size(self, member: HouseholdMember) -> int:
        """The family-size method's count: the person, a spouse, dependents and unborn children."""
        spouse = self.spouse_of(member)
        couple = [member] if spouse is None else [member, spouse]
        couple_ids = {m.id for m in couple}

        dependents = 0
        if self._is_head_or_head_spouse(member):
            dependents = sum(
                1 for m in self.screen.household_members.all() if m.id not in couple_ids and m.is_dependent()
            )

        unborn = sum(1 for m in couple if m.pregnant is True)
        return len(couple) + dependents + unborn

    def income_limit(self, percent: Decimal, family_size: int) -> int:
        """HCA's monthly MSP standard at ``percent`` of the poverty line, before the $20 disregard."""
        if family_size > 10:
            return self.income_limit(percent, 10) + (family_size - 10) * self.additional_person_step[percent]

        monthly_fpl = ceil(Decimal(self.program.year.get_limit(family_size)) / 12)
        return int((percent * monthly_fpl).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def _within(self, percent: Decimal, countable: Decimal, ssi_size: int, fpl_size: int) -> bool:
        return countable <= self.income_limit(percent, ssi_size) or countable <= self.income_limit(percent, fpl_size)

    # ---------- eligibility ----------

    def route(self, member: HouseholdMember) -> Optional[Route]:
        if not member.has_insurance_types(("medicare",)):
            return None

        countable = self.countable_income(member)
        ssi_size = len(self.unit(member))
        fpl_size = self.family_size(member)

        if self._within(self.qmb_percent, countable, ssi_size, fpl_size):
            return "qmb"
        if self._within(self.slmb_percent, countable, ssi_size, fpl_size):
            return "slmb"
        if self._within(self.qi_percent, countable, ssi_size, fpl_size) and not member.has_insurance_types(
            ("medicaid",)
        ):
            return "qi"
        return None
