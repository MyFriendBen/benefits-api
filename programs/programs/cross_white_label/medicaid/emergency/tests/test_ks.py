"""
Unit tests for KS's Emergency Medicaid (``KsEmergencyMedicaid``).

KanCare's answer is supplied here, so these pin what KS's class does on its own: the medically
needy route, the either-route rule and the value. The spec's Test Scenarios run against KanCare's
real PolicyEngine answer in ``test_ks_scenarios.py``.
"""

from datetime import date
from typing import Optional

from programs.framework.base import Eligibility, MemberEligibility
from programs.programs.cross_white_label.medicaid.emergency.base import EmergencyMedicaid
from programs.programs.cross_white_label.medicaid.emergency.ks import KsEmergencyMedicaid
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.testing_fixtures.households import add_income
from programs.util import UpstreamAbsentError
from screener.models import HouseholdMember, Screen

EPISODE_COST = 6_986


def kancare_covers(*members: HouseholdMember) -> dict[str, Eligibility]:
    """KanCare's result, finding exactly ``members`` eligible."""
    result = Eligibility()
    for member in members:
        result.add_member_eligibility(MemberEligibility(member))
    return {"ks_medicaid": result}


class KsEmergencyMedicaidTestCase(CustomCalculatorTestCase):
    calculator_class = KsEmergencyMedicaid
    white_label_code = "ks"
    state_code = "KS"
    fpl_year = "2026"
    default_zipcode = "67202"
    default_county = "Sedgwick County"
    reference_date = date(2026, 12, 9)
    needs_program_row = False

    def eligible_ids(self, e: Eligibility) -> set[int]:
        return {member_e.member.id for member_e in e.eligible_members if member_e.eligible}

    def one_member(self, assets: Optional[int] = 0, **member: object) -> tuple[Screen, HouseholdMember]:
        """A household of one whom KanCare turns away, so only the medically needy route can admit them."""
        screen = self.make_screen(household_assets=assets)
        return screen, self.add_member(screen, **member)

    def needy(self, assets: Optional[int] = 0, **member: object) -> bool:
        """Whether the medically needy route alone admits a household of one."""
        screen, _ = self.one_member(assets, **member)
        return self.calculate(screen, data=kancare_covers()).eligible


class TestKsEmergencyMedicaidClass(KsEmergencyMedicaidTestCase):
    def test_program_code(self) -> None:
        self.assertEqual(KsEmergencyMedicaid.program_code, "ks_emergency_medicaid")

    def test_is_the_base_gated_on_kancare(self) -> None:
        self.assertTrue(issubclass(KsEmergencyMedicaid, EmergencyMedicaid))
        self.assertFalse(KsEmergencyMedicaid._abstract)
        self.assertEqual(KsEmergencyMedicaid.gates_on, ("ks_medicaid",))

    def test_episode_cost_is_the_spec_figure_to_the_dollar(self) -> None:
        """§7: 26,362.22 × (1 − 0.735) = 6,985.99, rounded to whole dollars."""
        self.assertEqual(KsEmergencyMedicaid.emergency_episode_cost, EPISODE_COST)

    def test_limits(self) -> None:
        self.assertEqual(KsEmergencyMedicaid.single_resource_limit, 2_000)
        self.assertEqual(KsEmergencyMedicaid.couple_resource_limit, 3_000)

    def test_reads_the_fields_the_medically_needy_route_uses(self) -> None:
        for field in ("age", "pregnant", "disabled", "visually_impaired", "relationship", "household_assets"):
            self.assertIn(field, KsEmergencyMedicaid.all_dependencies())

    def test_does_not_read_long_term_disability_itself(self) -> None:
        self.assertNotIn("long_term_disability", KsEmergencyMedicaid.dependencies)


class TestKanCareRoute(KsEmergencyMedicaidTestCase):
    """``state_medicaid_eligible_but_for_status_ks``: KanCare's answer, per member."""

    def test_a_member_kancare_finds_eligible_qualifies(self) -> None:
        screen, head = self.one_member(age=30, assets=50_000)
        e = self.calculate(screen, data=kancare_covers(head))
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, EPISODE_COST)

    def test_kancare_admits_without_the_asset_test(self) -> None:
        """A 40-year-old in no medically needy group, over every asset limit, still qualifies through KanCare."""
        screen, head = self.one_member(age=40, assets=50_000)
        self.assertTrue(self.calculate(screen, data=kancare_covers(head)).eligible)

    def test_each_member_is_read_on_their_own(self) -> None:
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=30)
        spouse = self.add_member(screen, relationship="spouse", age=29)
        e = self.calculate(screen, data=kancare_covers(spouse))
        self.assertEqual(self.eligible_ids(e), {spouse.id})
        self.assertNotIn(head.id, self.eligible_ids(e))

    def test_health_insurance_does_not_matter(self) -> None:
        screen, head = self.one_member(age=35)
        self.add_insurance(head, employer=True)
        self.assertTrue(self.calculate(screen, data=kancare_covers(head)).eligible)

    def test_left_out_when_kancare_was_not_calculated(self) -> None:
        screen, _ = self.one_member(age=35)
        with self.assertRaises(UpstreamAbsentError):
            self.calculate(screen, data={})


class TestMedicallyNeedyGroup(KsEmergencyMedicaidTestCase):
    """``medically_needy_group_ks``: pregnant, under 19, 65+, disabled, blind, or on own SSI/SSDI."""

    def test_an_adult_in_no_group_is_not_eligible(self) -> None:
        self.assertFalse(self.needy(age=40))

    def test_pregnant(self) -> None:
        self.assertTrue(self.needy(age=30, pregnant=True))

    def test_unanswered_pregnancy_is_not_pregnant(self) -> None:
        self.assertFalse(self.needy(age=30, pregnant=None))

    def test_18_is_a_child(self) -> None:
        self.assertTrue(self.needy(age=18))

    def test_19_is_not(self) -> None:
        self.assertFalse(self.needy(age=19))

    def test_65_is_aged(self) -> None:
        self.assertTrue(self.needy(age=65))

    def test_64_is_not(self) -> None:
        self.assertFalse(self.needy(age=64))

    def test_reported_disabled(self) -> None:
        self.assertTrue(self.needy(age=40, disabled=True))

    def test_reported_blind(self) -> None:
        self.assertTrue(self.needy(age=40, visually_impaired=True))

    def test_long_term_condition_alone_does_not_open_the_group(self) -> None:
        self.assertFalse(self.needy(age=40, long_term_disability=True))

    def test_own_ssdi(self) -> None:
        screen, head = self.one_member(age=40)
        add_income(head, 1_000, income_type="sSDisability")
        self.assertTrue(self.calculate(screen, data=kancare_covers()).eligible)

    def test_own_ssi(self) -> None:
        screen, head = self.one_member(age=40)
        add_income(head, 994, income_type="sSI")
        self.assertTrue(self.calculate(screen, data=kancare_covers()).eligible)

    def test_other_income_does_not_open_the_group(self) -> None:
        screen, head = self.one_member(age=40)
        add_income(head, 1_000, income_type="sSRetirement")
        self.assertFalse(self.calculate(screen, data=kancare_covers()).eligible)

    def test_a_spouse_s_ssdi_does_not_count_for_the_head(self) -> None:
        screen = self.make_screen(household_size=2)
        head = self.add_member(screen, age=40)
        spouse = self.add_member(screen, relationship="spouse", age=40)
        add_income(spouse, 1_000, income_type="sSDisability")
        e = self.calculate(screen, data=kancare_covers())
        self.assertEqual(self.eligible_ids(e), {spouse.id})
        self.assertNotIn(head.id, self.eligible_ids(e))

    def test_unknown_age_in_no_other_group_is_not_eligible(self) -> None:
        screen, head = self.one_member()
        self.set_age(head, None)
        self.assertFalse(self.calculate(screen, data=kancare_covers()).eligible)


class TestMedicallyNeedyResources(KsEmergencyMedicaidTestCase):
    """``medically_needy_resources_ks``: 2,000, or 3,000 with a spouse or partner; none if pregnant or under 21."""

    def test_single_at_the_limit(self) -> None:
        self.assertTrue(self.needy(age=70, assets=2_000))

    def test_single_one_over(self) -> None:
        self.assertFalse(self.needy(age=70, assets=2_001))

    def couple(self, assets: int, relationship: str = "spouse") -> Eligibility:
        screen = self.make_screen(household_size=2, household_assets=assets)
        self.add_member(screen, age=70)
        self.add_member(screen, relationship=relationship, age=68)
        return self.calculate(screen, data=kancare_covers())

    def test_couple_at_the_limit(self) -> None:
        e = self.couple(3_000)
        self.assertEqual(len(self.eligible_ids(e)), 2)
        self.assertEqual(e.value, 2 * EPISODE_COST)

    def test_couple_one_over(self) -> None:
        self.assertFalse(self.couple(3_001).eligible)

    def test_domestic_partner_counts_as_a_couple(self) -> None:
        self.assertTrue(self.couple(3_000, relationship="domesticPartner").eligible)

    def test_other_relatives_get_the_single_limit(self) -> None:
        """Only the head and a spouse or partner are married; a parent couple living with their son is not."""
        screen = self.make_screen(household_size=2, household_assets=2_500)
        self.add_member(screen, age=40)
        self.add_member(screen, relationship="parent", age=70)
        self.assertFalse(self.calculate(screen, data=kancare_covers()).eligible)

    def test_pregnant_has_no_asset_test(self) -> None:
        self.assertTrue(self.needy(age=30, pregnant=True, assets=50_000))

    def test_20_has_no_asset_test(self) -> None:
        self.assertTrue(self.needy(age=20, disabled=True, assets=50_000))

    def test_21_has_the_asset_test(self) -> None:
        self.assertFalse(self.needy(age=21, disabled=True, assets=50_000))

    def test_unanswered_assets_count_as_none(self) -> None:
        screen, _ = self.one_member(age=70, assets=None)
        self.assertTrue(self.calculate(screen, data=kancare_covers()).eligible)


class TestBothRoutesAndValue(KsEmergencyMedicaidTestCase):
    def test_a_member_both_routes_admit_is_counted_once(self) -> None:
        screen = self.make_screen(household_size=2)
        parent = self.add_member(screen, age=30)
        child = self.add_member(screen, relationship="child", age=5)
        e = self.calculate(screen, data=kancare_covers(parent, child))
        self.assertEqual(self.eligible_ids(e), {parent.id, child.id})
        self.assertEqual(e.value, 2 * EPISODE_COST)

    def test_no_one_eligible_is_worth_nothing(self) -> None:
        screen, _ = self.one_member(age=40)
        e = self.calculate(screen, data=kancare_covers())
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_a_missing_field_drops_the_program(self) -> None:
        screen, _ = self.one_member(age=40)
        for field in ("pregnant", "disabled", "visually_impaired", "household_assets"):
            with self.subTest(field=field):
                self.assertFalse(self.make_calculator(screen, missing=(field,)).can_calc())
