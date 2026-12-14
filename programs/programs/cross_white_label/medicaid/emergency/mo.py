"""MO Emergency MO HealthNet Care for Ineligible Aliens (EMCIA), on the Emergency Medicaid base."""

from programs.framework.base import MemberEligibility
from programs.programs.cross_white_label.medicaid.emergency.base import EmergencyMedicaid
from screener.models import HouseholdMember


class MoEmergencyMedicaid(EmergencyMedicaid):
    """
    Missouri's Emergency Medicaid, Emergency MO HealthNet Care for Ineligible Aliens (EMCIA,
    DSS Manual 1700). Rules: program-ops
    ``programs/cross_white_label/medicaid/emergency/mo/emergency_mo_spec.md``.

    A member is eligible through either route, and is counted once whichever admits them:

    - ``mo_healthnet_group``: MO HealthNet (``mo_medicaid``) finds them eligible, its result being
      computed without regard to immigration status (the base's test).
    - ``mhabd_spend_down_or_twha``: they are 65 or older, or reported disabled, long-term
      disabled or blind, so Spend Down or Ticket to Work Health Assurance could admit them. No
      income or asset test applies on this route.

    The MO HealthNet gate is strict, as the base requires: if MO HealthNet wasn't calculated, the
    program is left out rather than judged on the second route alone.

    Not evaluated, because the screener doesn't collect them: the emergency itself and its timing,
    organ transplants, whether medical bills meet the spend down, the member's own countable
    resources (the screener has one household total), Ticket to Work's work and income tests, and
    the Medical Review Team's disability standard. A reported disability, long-term disability or
    blindness opens the second route on its own (spec §4 ``mhabd_spend_down_group_mo``).

    Immigration status is the program record's ``legal_status_required``, and residency the
    white label's. The value is §7's MFB estimate of one avoided hospital bill for an
    uncomplicated birth, per eligible member; it is not what MO HealthNet pays.
    """

    program_code = "mo_emergency_medicaid"
    gates_on = ("mo_medicaid",)
    dependencies = ["age", "disabled", "long_term_disability", "visually_impaired"]

    # §7: Mercy Hospital Springfield's discounted cash price for MS-DRG 807, 10,622.29, rounded
    # half up to whole dollars.
    emergency_episode_cost = 10_622

    aged_min_age = 65

    def state_medicaid_eligible(self, member: HouseholdMember) -> bool:
        return self.member_program_eligible("mo_medicaid", member)

    def member_eligible(self, e: MemberEligibility) -> None:
        member = e.member
        e.condition(self.state_medicaid_eligible(member) or self.mhabd_spend_down_group(member))

    def mhabd_spend_down_group(self, member: HouseholdMember) -> bool:
        """``mhabd_spend_down_group_mo``: 65 or older, or reported disabled, long-term disabled or blind."""
        age = member.calc_age()
        return (
            (age is not None and age >= self.aged_min_age)
            or bool(member.disabled)
            or bool(member.long_term_disability)
            or bool(member.visually_impaired)
        )
