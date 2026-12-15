"""
Unit tests for MO's Emergency Medicaid (``MoEmergencyMedicaid``).

MO HealthNet's answer is supplied here, so these pin what MO's class does on its own: the
Spend Down / Ticket to Work route, the either-route rule and the value. The spec's Test Scenarios
run against MO HealthNet's real PolicyEngine answer in ``test_mo_scenarios.py``.
"""

from programs.framework.base import Eligibility, MemberEligibility
from programs.programs.cross_white_label.medicaid.emergency.base import EmergencyMedicaid
from programs.programs.cross_white_label.medicaid.emergency.mo import MoEmergencyMedicaid
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.testing_fixtures.households import add_income
from programs.util import UpstreamAbsentError
from screener.models import HouseholdMember, Screen

EPISODE_COST = 10_622


def mo_healthnet_covers(*members: HouseholdMember) -> dict[str, Eligibility]:
    """MO HealthNet's result, finding exactly ``members`` eligible."""
    result = Eligibility()
    for member in members:
        result.add_member_eligibility(MemberEligibility(member))
    return {"mo_medicaid": result}


class MoEmergencyMedicaidTestCase(CustomCalculatorTestCase):
    calculator_class = MoEmergencyMedicaid
    white_label_code = "mo"
    state_code = "MO"
    default_zipcode = "65802"
    default_county = "Greene County"
    needs_program_row = False

    def eligible_ids(self, e: Eligibility) -> set[int]:
        return {member_e.member.id for member_e in e.eligible_members if member_e.eligible}

    def one_member(self, assets: int = 0, **member: object) -> tuple[Screen, HouseholdMember]:
        screen = self.make_screen(household_assets=assets)
        return screen, self.add_member(screen, **member)

    def second_route(self, **member: object) -> bool:
        """Whether the Spend Down / Ticket to Work route alone admits a household of one."""
        screen, _ = self.one_member(**member)
        return self.calculate(screen, data=mo_healthnet_covers()).eligible


class TestMoEmergencyMedicaidClass(MoEmergencyMedicaidTestCase):
    def test_program_code(self) -> None:
        self.assertEqual(MoEmergencyMedicaid.program_code, "mo_emergency_medicaid")

    def test_is_the_base_gated_on_mo_healthnet(self) -> None:
        self.assertTrue(issubclass(MoEmergencyMedicaid, EmergencyMedicaid))
        self.assertFalse(MoEmergencyMedicaid._abstract)
        self.assertEqual(MoEmergencyMedicaid.gates_on, ("mo_medicaid",))

    def test_episode_cost_is_the_spec_figure_to_the_dollar(self) -> None:
        """§7: 10,622.29 rounded half up to whole dollars."""
        self.assertEqual(MoEmergencyMedicaid.emergency_episode_cost, EPISODE_COST)

    def test_reads_the_fields_the_second_route_uses(self) -> None:
        for field in ("age", "disabled", "long_term_disability", "visually_impaired"):
            self.assertIn(field, MoEmergencyMedicaid.all_dependencies())

    def test_does_not_read_assets(self) -> None:
        """§5 ``mhabd_resources_mo`` is unchecked: the household total can't show a member's own resources."""
        self.assertNotIn("household_assets", MoEmergencyMedicaid.dependencies)


class TestMoHealthNetRoute(MoEmergencyMedicaidTestCase):
    """``state_medicaid_eligible_but_for_status_mo``: MO HealthNet's answer, per member."""

    def test_mo_healthnet_admits_an_adult_in_no_other_group(self) -> None:
        screen, head = self.one_member(age=30)
        e = self.calculate(screen, data=mo_healthnet_covers(head))
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, EPISODE_COST)

    def test_each_member_is_read_on_their_own(self) -> None:
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=30)
        spouse = self.add_member(screen, relationship="spouse", age=29)
        e = self.calculate(screen, data=mo_healthnet_covers(spouse))
        self.assertEqual(self.eligible_ids(e), {spouse.id})
        self.assertNotIn(head.id, self.eligible_ids(e))

    def test_health_insurance_does_not_matter(self) -> None:
        screen, head = self.one_member(age=35)
        self.add_insurance(head, employer=True)
        self.assertTrue(self.calculate(screen, data=mo_healthnet_covers(head)).eligible)

    def test_left_out_when_mo_healthnet_was_not_calculated(self) -> None:
        screen, _ = self.one_member(age=70)
        with self.assertRaises(UpstreamAbsentError):
            self.calculate(screen, data={})


class TestSpendDownGroup(MoEmergencyMedicaidTestCase):
    """``mhabd_spend_down_group_mo``: 65 or older, or reported disabled, long-term disabled or blind."""

    def test_an_adult_in_no_group_is_not_eligible(self) -> None:
        self.assertFalse(self.second_route(age=40))

    def test_65_is_aged(self) -> None:
        self.assertTrue(self.second_route(age=65))

    def test_64_is_not(self) -> None:
        self.assertFalse(self.second_route(age=64))

    def test_reported_disabled(self) -> None:
        self.assertTrue(self.second_route(age=40, disabled=True))

    def test_reported_blind(self) -> None:
        self.assertTrue(self.second_route(age=40, visually_impaired=True))

    def test_reported_long_term_disability(self) -> None:
        self.assertTrue(self.second_route(age=40, long_term_disability=True))

    def test_a_disabled_child(self) -> None:
        self.assertTrue(self.second_route(age=8, disabled=True))

    def test_pregnancy_alone_does_not_open_the_group(self) -> None:
        self.assertFalse(self.second_route(age=30, pregnant=True))

    def test_no_income_limit(self) -> None:
        screen, head = self.one_member(age=70)
        add_income(head, 10_000, income_type="sSRetirement")
        self.assertTrue(self.calculate(screen, data=mo_healthnet_covers()).eligible)

    def test_no_asset_limit(self) -> None:
        self.assertTrue(self.second_route(age=70, assets=500_000))

    def test_unknown_age_does_not_open_the_group(self) -> None:
        screen, head = self.one_member(age=40)
        self.set_age(head, None)
        self.assertFalse(self.calculate(screen, data=mo_healthnet_covers()).eligible)

    def test_a_spouse_s_disability_does_not_count_for_the_head(self) -> None:
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=40)
        spouse = self.add_member(screen, relationship="spouse", age=45, disabled=True)
        e = self.calculate(screen, data=mo_healthnet_covers())
        self.assertEqual(self.eligible_ids(e), {spouse.id})
        self.assertNotIn(head.id, self.eligible_ids(e))


class TestBothRoutesAndValue(MoEmergencyMedicaidTestCase):
    def test_a_member_both_routes_admit_is_counted_once(self) -> None:
        screen, head = self.one_member(age=70)
        e = self.calculate(screen, data=mo_healthnet_covers(head))
        self.assertEqual(self.eligible_ids(e), {head.id})
        self.assertEqual(e.value, EPISODE_COST)

    def test_value_is_per_eligible_member(self) -> None:
        screen = self.make_screen(household_size=2)
        parent = self.add_member(screen, age=30)
        child = self.add_member(screen, relationship="child", age=5)
        e = self.calculate(screen, data=mo_healthnet_covers(parent, child))
        self.assertEqual(self.eligible_ids(e), {parent.id, child.id})
        self.assertEqual(e.value, 2 * EPISODE_COST)

    def test_no_one_eligible_is_worth_nothing(self) -> None:
        screen, _ = self.one_member(age=40)
        e = self.calculate(screen, data=mo_healthnet_covers())
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_a_missing_field_drops_the_program(self) -> None:
        screen, _ = self.one_member(age=40)
        for field in ("disabled", "long_term_disability", "visually_impaired"):
            with self.subTest(field=field):
                self.assertFalse(self.make_calculator(screen, missing=(field,)).can_calc())
