"""
WA Medicare Savings Programs (``WaMedicareSavings``): one test per Test Scenario in the WA spec
(``programs/cross_white_label/msp/wa/msp_wa_spec.md`` in program-ops), run end to end through
real screener rows, then the rules no scenario reaches.

Values are annual and rounded half-up to whole dollars. The calculator carries only the 2027
Part B premium ($209.40/month, $2,513 a year), because the program goes live after January 1,
2027. Scenarios screened in December 2026 expect $202.90 in the spec; their eligibility and group
are asserted as written and their value at the 2027 premium. Scenario 1 exists only to assert the
2026 value, so it is an expected failure.

Each test also asserts the group the member qualified through, so the QMB/SLMB and SLMB/QI
boundaries are covered even though every group pays the same.
"""

import unittest
from datetime import date
from decimal import Decimal
from typing import Optional

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.msp.federal_base import MspRoute
from programs.programs.cross_white_label.msp.wa import WaMedicareSavings
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from screener.models import HouseholdMember, Screen

PART_B = 2_513  # $209.40 × 12, rounded
PART_B_2026 = 2_435  # $202.90 × 12, rounded


class WaMspTestCase(CustomCalculatorTestCase):
    calculator_class = WaMedicareSavings
    white_label_code = "wa"
    state_code = "WA"
    fpl_year = "2026"
    default_zipcode = "98501"
    default_county = "Thurston County"
    reference_date = date(2026, 12, 15)

    def screen(self, size: int = 1, assets: Optional[int] = None) -> Screen:
        return self.make_screen(household_size=size, household_assets=assets)

    def person(
        self,
        screen: Screen,
        relationship: str = "headOfHousehold",
        age: int = 70,
        medicare: bool = True,
        medicaid: bool = False,
        incomes: Optional[dict[str, float]] = None,
        **member_fields: Optional[bool],
    ) -> HouseholdMember:
        member = self.add_member(screen, relationship, age, **member_fields)
        for income_type, amount in (incomes or {}).items():
            self.add_income(member, amount, income_type=income_type)
        if medicare or medicaid:
            self.add_insurance(member, none=False, medicare=medicare, medicaid=medicaid)
        return member

    def run_calc(self, screen: Screen) -> tuple[WaMedicareSavings, Eligibility]:
        calculator = self.make_calculator(screen)
        return calculator, calculator.calc()

    def assert_result(
        self, screen: Screen, routes: dict[HouseholdMember, Optional[MspRoute]], value: int = PART_B
    ) -> None:
        calculator, e = self.run_calc(screen)
        for member, route in routes.items():
            self.assertEqual(calculator.member_routes.get(member.id), route, member.relationship)

        count = sum(1 for route in routes.values() if route)
        self.assertEqual(e.eligible, count > 0)
        self.assertEqual(e.value, count * value)


class TestWaMspScenarios(WaMspTestCase):
    def test_registration(self) -> None:
        self.assertEqual(WaMedicareSavings.program_code, "wa_medicare_savings_program")
        self.assertFalse(WaMedicareSavings.evaluate_qdwi)
        self.assertNotIn("household_assets", WaMedicareSavings.dependencies)

    @unittest.expectedFailure
    def test_scenario_1_qmb_golden_path_screened_in_december_2026(self) -> None:
        # The spec values this at the 2026 premium; the calculator carries only 2027's.
        screen = self.screen()
        member = self.person(screen, incomes={"sSRetirement": 1_000})
        self.assert_result(screen, {member: MspRoute.QMB}, value=PART_B_2026)

    def test_scenario_1_eligibility_at_the_2027_premium(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_000}): MspRoute.QMB})

    def test_scenario_3_single_person_at_the_qmb_limit(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_483}): MspRoute.QMB})

    def test_scenario_4_single_person_1_over_the_qmb_limit_lands_on_slmb(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_484}): MspRoute.SLMB})

    def test_scenario_5_single_person_at_slmbs_inclusive_120_percent_limit(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_616}): MspRoute.SLMB})

    def test_scenario_6_single_person_1_over_slmb_lands_on_qi(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_617}): MspRoute.QI})

    def test_scenario_7_single_person_at_qis_138_percent_limit(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_855}): MspRoute.QI})

    def test_scenario_8_single_person_1_over_qi(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_856}): None})

    def test_scenario_9_couple_both_on_medicare_at_the_two_person_qmb_limit(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, age=72, incomes={"sSRetirement": 1_200})
        spouse = self.person(screen, "spouse", incomes={"sSRetirement": 804})
        self.assert_result(screen, {head: MspRoute.QMB, spouse: MspRoute.QMB})

    def test_scenario_10_family_size_method_gives_the_higher_coverage(self) -> None:
        screen = self.screen(size=3)
        head = self.person(screen, age=68, incomes={"sSRetirement": 1_200})
        spouse = self.person(screen, "spouse", age=50, medicare=False, incomes={"wages": 1_905})
        child = self.person(screen, "child", age=10, medicare=False)
        self.assert_result(screen, {head: MspRoute.QMB, spouse: None, child: None})

    def test_scenario_11_nonapplying_spouses_income_deemed_pushes_the_couple_over(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, incomes={"sSRetirement": 1_400})
        spouse = self.person(screen, "spouse", age=63, medicare=False, incomes={"sSRetirement": 1_200})
        self.assert_result(screen, {head: None, spouse: None})

    def test_scenario_12_older_adult_without_medicare(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, medicare=False, incomes={"sSRetirement": 1_000}): None})

    def test_scenario_13_qi_band_applicant_who_has_apple_health(self) -> None:
        screen = self.screen()
        member = self.person(screen, medicaid=True, incomes={"sSRetirement": 1_720})
        self.assert_result(screen, {member: None})

    def test_scenario_14_qmb_band_applicant_who_has_apple_health_keeps_qmb(self) -> None:
        screen = self.screen()
        member = self.person(screen, medicaid=True, incomes={"sSRetirement": 1_000})
        self.assert_result(screen, {member: MspRoute.QMB})

    def test_scenario_16_pregnancy_counts_one_unborn_child_in_family_size(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, age=40, disabled=True, pregnant=True, incomes={"sSDisability": 1_000})
        spouse = self.person(screen, "spouse", age=42, medicare=False, incomes={"wages": 2_905})
        self.assert_result(screen, {head: MspRoute.QMB, spouse: None})

    def test_scenario_17_student_aged_20_earnings_excluded(self) -> None:
        screen = self.screen()
        member = self.person(screen, age=20, disabled=True, student=True, incomes={"sSDisability": 1_400, "wages": 800})
        self.assert_result(screen, {member: MspRoute.QMB})

    def test_scenario_18_ssi_is_not_counted_as_income(self) -> None:
        screen = self.screen()
        member = self.person(screen, incomes={"sSRetirement": 1_400, "sSI": 200})
        self.assert_result(screen, {member: MspRoute.QMB})

    def test_scenario_19_spouses_court_ordered_child_support_not_deducted(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, incomes={"sSRetirement": 1_700})
        spouse = self.person(screen, "spouse", age=63, medicare=False, incomes={"sSRetirement": 900})
        self.add_expense(spouse, 450, expense_type="childSupport")
        self.assert_result(screen, {head: None, spouse: None})

    def test_scenario_20_domestic_partner_held_out_as_married_is_not_deemed(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, incomes={"sSRetirement": 1_400})
        partner = self.person(screen, "domesticPartner", age=66, medicare=False, incomes={"sSRetirement": 1_200})
        self.assert_result(screen, {head: MspRoute.QMB, partner: None})

    def test_scenario_21_a_gift_for_groceries_is_not_counted(self) -> None:
        screen = self.screen()
        member = self.person(screen, incomes={"sSRetirement": 1_400, "gifts": 150})
        self.assert_result(screen, {member: MspRoute.QMB})

    def test_scenario_22_spouse_on_tanf_income_not_deemed(self) -> None:
        screen = self.screen(size=3)
        head = self.person(screen, age=66, incomes={"sSRetirement": 1_500})
        spouse = self.person(screen, "spouse", age=40, medicare=False, incomes={"wages": 2_400, "cashAssistance": 200})
        child = self.person(screen, "child", age=8, medicare=False)
        self.assert_result(screen, {head: MspRoute.QMB, spouse: None, child: None})

    def test_scenario_23_parents_child_support_for_a_child_at_home_is_not_counted(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, age=60, incomes={"sSDisability": 2_100, "childSupport": 500})
        child = self.person(screen, "child", age=15, medicare=False)
        self.assert_result(screen, {head: MspRoute.SLMB, child: None})

    def test_scenario_24_child_applicants_own_child_support_is_counted(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, age=40, medicare=False)
        child = self.person(screen, "child", age=12, incomes={"childSupport": 2_000})
        self.assert_result(screen, {head: None, child: None})

    def test_scenario_25_spouse_on_ssi_other_income_not_deemed(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, age=67, incomes={"sSRetirement": 1_800})
        spouse = self.person(screen, "spouse", age=60, medicare=False, incomes={"sSI": 214, "pension": 800})
        self.assert_result(screen, {head: MspRoute.QMB, spouse: None})


class TestWaMspScenariosScreenedIn2027(WaMspTestCase):
    reference_date = date(2027, 1, 15)

    def test_scenario_2_qmb_golden_path_screened_in_january_2027(self) -> None:
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_000}): MspRoute.QMB})

    def test_scenario_15_cola_raise_counted_before_april(self) -> None:
        # Policy places this person in QMB (the raise isn't counted until April); the screener
        # can't see the raise, so it counts the reported benefit and lands on SLMB.
        screen = self.screen()
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_520}): MspRoute.SLMB})


class TestWaMspRules(WaMspTestCase):
    """The rules and branches no spec scenario reaches on its own."""

    def calculator(self, screen: Screen) -> WaMedicareSavings:
        return self.make_calculator(screen)

    def test_income_limits_match_hcas_table_less_the_disregard(self) -> None:
        calculator = self.calculator(self.screen())
        expected = {
            (Decimal("1.10"), 1): 1_463,
            (Decimal("1.20"), 1): 1_596,
            (Decimal("1.38"), 1): 1_835,
            (Decimal("1.10"), 2): 1_984,
            (Decimal("1.20"), 2): 2_165,
            (Decimal("1.38"), 2): 2_490,
            (Decimal("1.10"), 3): 2_505,
        }
        for (percent, size), limit in expected.items():
            with self.subTest(percent=str(percent), size=size):
                self.assertEqual(calculator.income_limit(percent, size), limit)

    def test_income_limit_above_ten_people_adds_hcas_fixed_step(self) -> None:
        calculator = self.calculator(self.screen())
        for percent, step in WaMedicareSavings.additional_person_step.items():
            with self.subTest(percent=str(percent)):
                ten = calculator.income_limit(percent, 10)
                self.assertEqual(calculator.income_limit(percent, 12), ten + 2 * step)

    def test_no_resource_test(self) -> None:
        screen = self.screen(assets=1_000_000)
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_000}): MspRoute.QMB})

    def test_unanswered_assets_do_not_drop_the_program(self) -> None:
        screen = self.screen(assets=None)
        self.assert_result(screen, {self.person(screen, incomes={"sSRetirement": 1_000}): MspRoute.QMB})

    def spouse_at(self, spouse_income: float) -> Optional[MspRoute]:
        # Head alone: countable $1,480, over the one-person QMB limit and within SLMB's.
        screen = self.screen(size=2)
        head = self.person(screen, incomes={"sSRetirement": 1_500})
        self.person(screen, "spouse", age=60, medicare=False, incomes={"pension": spouse_income})
        calculator, _ = self.run_calc(screen)
        return calculator.member_routes.get(head.id)

    def test_spouse_income_at_half_the_benefit_rate_is_not_deemed(self) -> None:
        # Not deemed: the head is judged alone, and the two-person family-size limit puts $1,480 in QMB.
        self.assertEqual(self.spouse_at(514.50), MspRoute.QMB)

    def test_spouse_income_over_half_the_benefit_rate_is_deemed(self) -> None:
        # Deemed: $1,500 + $515 less $20 = $1,995, over the two-person QMB limit ($1,984).
        self.assertEqual(self.spouse_at(515), MspRoute.SLMB)

    def test_spouse_on_medicare_is_pooled_whatever_their_income(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, incomes={"sSRetirement": 1_400})
        spouse = self.person(screen, "spouse", incomes={"sSRetirement": 100})
        calculator, _ = self.run_calc(screen)
        self.assertEqual(calculator.unit(head), [head, spouse])

    def test_parent_type_couple_is_pooled(self) -> None:
        screen = self.screen(size=3)
        self.person(screen, age=45, medicare=False)
        grandpa = self.person(screen, "grandParent", age=75, incomes={"sSRetirement": 1_200})
        grandma = self.person(screen, "grandParent", age=73, incomes={"sSRetirement": 804})
        self.assert_result(screen, {grandpa: MspRoute.QMB, grandma: MspRoute.QMB})

    def test_student_over_21_keeps_their_earnings(self) -> None:
        # Age 22: wages $800 count, ($800 - $65) / 2 = $367.50 on top of $1,380.
        screen = self.screen()
        member = self.person(screen, age=22, disabled=True, student=True, incomes={"sSDisability": 1_400, "wages": 800})
        self.assert_result(screen, {member: MspRoute.QI})

    def test_student_answer_missing_counts_earnings(self) -> None:
        screen = self.screen()
        member = self.person(screen, age=20, disabled=True, student=None, incomes={"sSDisability": 1_400, "wages": 800})
        self.assert_result(screen, {member: MspRoute.QI})

    def test_pregnancy_answer_missing_adds_no_unborn_child(self) -> None:
        screen = self.screen(size=2)
        head = self.person(screen, age=40, disabled=True, pregnant=None, incomes={"sSDisability": 1_000})
        self.person(screen, "spouse", age=42, medicare=False, incomes={"wages": 2_905})
        self.assert_result(screen, {head: MspRoute.QI})

    def test_child_support_counted_when_no_child_lives_in_the_home(self) -> None:
        # $2,600 less $20 = $2,580, over the one-person QI limit.
        screen = self.screen()
        member = self.person(screen, age=60, incomes={"sSDisability": 2_100, "childSupport": 500})
        self.assert_result(screen, {member: None})

    def test_grandparent_receives_support_for_a_child_head(self) -> None:
        # The head is 16; the grandparent's $500 is support for them and is left out.
        screen = self.screen(size=2)
        head = self.person(screen, age=16, medicare=False)
        grandparent = self.person(screen, "grandParent", age=70, incomes={"sSRetirement": 1_400, "childSupport": 500})
        self.assert_result(screen, {head: None, grandparent: MspRoute.QMB})

    def test_non_head_member_counts_no_dependents(self) -> None:
        # A parent of the head with a grandchild in the home: the family-size method counts
        # dependents only for the head or the head's spouse.
        screen = self.screen(size=3)
        self.person(screen, age=40, medicare=False)
        self.person(screen, "child", age=10, medicare=False)
        parent = self.person(screen, "parent", age=70, incomes={"sSRetirement": 1_500})
        calculator, _ = self.run_calc(screen)
        self.assertEqual(calculator.family_size(parent), 1)
        self.assertEqual(calculator.member_routes.get(parent.id), MspRoute.SLMB)

    def test_slmb_band_applicant_with_medicaid_keeps_slmb(self) -> None:
        screen = self.screen()
        member = self.person(screen, medicaid=True, incomes={"sSRetirement": 1_500})
        self.assert_result(screen, {member: MspRoute.SLMB})

    def test_qdwi_is_held(self) -> None:
        screen = self.screen()
        member = self.person(screen, age=50, medicare=False, disabled=True, incomes={"wages": 2_000})
        self.assert_result(screen, {member: None})
