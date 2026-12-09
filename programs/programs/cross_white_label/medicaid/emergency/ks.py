"""KS Emergency Medical Care for Non-Citizens (SOBRA), on the Emergency Medicaid base."""

from programs.framework.base import MemberEligibility
from programs.programs.cross_white_label.medicaid.emergency.base import EmergencyMedicaid
from screener.models import HouseholdMember


class KsEmergencyMedicaid(EmergencyMedicaid):
    """
    Kansas's Emergency Medicaid, still called SOBRA in Kansas (Medical KEESM 2691). Rules:
    program-ops ``programs/cross_white_label/medicaid/emergency/ks/emergency_ks_spec.md``.

    A member is eligible through either route, and is counted once whichever admits them:

    - ``kancare_group``: KanCare (``ks_medicaid``) finds them eligible, its result being
      computed without regard to immigration status (the base's test).
    - ``medically_needy_spenddown``: they are in a medically needy group (pregnant, under 19,
      65 or older, reported disabled or blind, or receiving SSI or SSDI of their own) and, unless
      pregnant or under 21, the household's assets are within the member's limit: 3,000 dollars
      for the head and their spouse or domestic partner, 2,000 for everyone else.

    The KanCare gate is strict, as the base requires: if KanCare wasn't calculated, the program is
    left out rather than judged on the medically needy route alone.

    Not evaluated, because the screener doesn't collect them: whether medical bills meet the
    spenddown, the emergency itself, organ transplants, Kansas's cooperation requirements,
    incarceration, SSA's disability standard, postpartum months, which assets Kansas counts, and
    who is in the family group. A reported long-term condition alone does not open the
    medically needy route (spec §4 ``medically_needy_group_ks``).

    Immigration status is the program record's ``legal_status_required``, and residency the
    white label's. The value is §7's MFB estimate of one avoided hospital bill for an
    uncomplicated birth, per eligible member; it is not what KanCare pays.
    """

    program_code = "ks_emergency_medicaid"
    gates_on = ("ks_medicaid",)
    dependencies = [
        "age",
        "pregnant",
        "disabled",
        "visually_impaired",
        "relationship",
        "household_assets",
        "income_type",
        "income_amount",
        "income_frequency",
    ]

    # §7: 26,362.22 × (1 − 0.735) = 6,985.99, rounded to whole dollars.
    emergency_episode_cost = 6_986

    child_max_age = 18
    aged_min_age = 65
    resource_test_min_age = 21
    single_resource_limit = 2_000
    couple_resource_limit = 3_000

    def state_medicaid_eligible(self, member: HouseholdMember) -> bool:
        return self.member_program_eligible("ks_medicaid", member)

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member
        e.condition(
            self.state_medicaid_eligible(member)
            or (self.medically_needy_group(member) and self.medically_needy_resources(member))
        )

    def medically_needy_group(self, member: HouseholdMember) -> bool:
        """``medically_needy_group_ks``: pregnant, under 19, 65+, disabled, blind, or on SSI/SSDI."""
        age = member.calc_age()
        return (
            member.pregnant is True
            or (age is not None and (age <= self.child_max_age or age >= self.aged_min_age))
            or bool(member.disabled)
            or bool(member.visually_impaired)
            or member.calc_gross_income("yearly", ["sSI", "sSDisability"]) > 0
        )

    def medically_needy_resources(self, member: HouseholdMember) -> bool:
        """``medically_needy_resources_ks``: no test if pregnant or under 21, else 2,000 or 3,000."""
        age = member.calc_age()
        if member.pregnant is True or (age is not None and age < self.resource_test_min_age):
            return True
        assets = self.screen.household_assets if self.screen.household_assets is not None else 0
        limit = self.couple_resource_limit if member.is_married()["is_married"] else self.single_resource_limit
        return assets <= limit
