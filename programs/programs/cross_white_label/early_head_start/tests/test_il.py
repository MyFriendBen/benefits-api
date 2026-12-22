"""
IL Early Head Start (``IlEarlyHeadStart``): IL's values, and one test per Test Scenario in the IL
spec (``programs/cross_white_label/early_head_start/il/early_head_start_il_spec.md`` in
program-ops).

The federal rules are tested against stand-in states in ``test_mfb_base.py``; these run the
spec's households end to end through real screener rows.

Each value is the county group's full-day rate × 1,380 ÷ 8, rounded half-up to whole dollars, as
the spec states: $11,558 (from $11,557.50), $8,798 ($8,797.50) and $9,833 ($9,832.50).

No test here passes IL SNAP or IL TANF results unless it says so, so every scenario runs at the
calculator level, as the spec's "calculator only" scenarios (2 to 6, 21 and 22) require. Scenarios
23 and 26 turn on PolicyEngine's IL TANF and IL SNAP answers and run in ``test_il_scenarios.py``.

Scenarios 7, 24 and 25 report SSI, TANF or SNAP as a current benefit, and scenario 10 WIC. The
tests seed a stand-in row with the right ``base_program``.
"""

from datetime import date
from decimal import Decimal

import programs.framework.eligibility_messages as messages
from programs.framework.base import Eligibility
from programs.programs.cross_white_label.early_head_start.il import IlEarlyHeadStart
from programs.programs.cross_white_label.early_head_start.mfb_base import MfbEarlyHeadStart
from programs.programs.testing_fixtures.custom_calculator import (
    CustomCalculatorTestCase,
    eligible_result,
    ineligible_result,
)
from programs.programs.white_labels.il.ccap_county_groups import GROUP_1A, GROUP_1B, GROUP_2
from screener.models import Screen
from screener.serializers import _write_current_benefits
from screener.tests.helpers import seed_program

# Group 1A (Cook, DeKalb ...), Group 1B (Will ...) and Group 2 (Macon ...), under 2 and age 2.
GROUP_1A_UNDER_2 = 11_558
GROUP_1A_AGE_2 = 9_315
GROUP_1B_UNDER_2 = 11_040
GROUP_1B_AGE_2 = 8_798
GROUP_2_UNDER_2 = 9_833
GROUP_2_AGE_2 = 7_935

WILL = {"zipcode": "60432", "county": "Will"}
MACON = {"zipcode": "62521", "county": "Macon"}
DEKALB = {"zipcode": "60115", "county": "DeKalb"}


def months(n: int) -> float:
    return n / 12


class IlEarlyHeadStartTestCase(CustomCalculatorTestCase):
    calculator_class = IlEarlyHeadStart
    white_label_code = "il"
    state_code = "IL"
    fpl_year = "2026"
    default_zipcode = "60623"
    default_county = "Cook"
    # Pinned so a child's age in months, and so their rate band, can't shift with the calendar.
    reference_date = date(2026, 11, 2)

    def household(
        self,
        size: int,
        head_wages: int = 0,
        head_age: int = 30,
        pregnant: bool = False,
        location: dict[str, str] | None = None,
    ) -> Screen:
        """A screen of `size` whose head earns `head_wages` a year. The test adds the rest."""
        screen = self.make_screen(household_size=size, **(location or {}))
        self.add_member(screen, "headOfHousehold", head_age, yearly_income=head_wages, pregnant=pregnant)

        return screen

    def parent_and_child(
        self, child_age: float, head_wages: int = 12_000, location: dict[str, str] | None = None
    ) -> Screen:
        screen = self.household(2, head_wages=head_wages, location=location)
        self.add_member(screen, "child", child_age)

        return screen

    def derive_current_benefits(self, screen: Screen) -> None:
        """Write the join table as the screener does on save, so an `sSI` income stream derives the
        household's SSI current benefit with no tile ticked."""
        seed_program(self.white_label, "il_ssi_stand_in", base_program="ssi", active=True)
        _write_current_benefits(screen, [])
        screen.invalidate_current_benefits_cache()

    def receive(self, screen: Screen, base_program: str) -> None:
        name = f"il_{base_program}_stand_in"
        seed_program(self.white_label, name, base_program=base_program)
        _write_current_benefits(screen, [name])
        screen.invalidate_current_benefits_cache()

    def assert_eligible(self, eligibility: Eligibility, value: int = GROUP_1A_UNDER_2) -> None:
        self.assertTrue(eligibility.eligible)
        self.assertEqual(eligibility.value, value)

    def assert_ineligible(self, eligibility: Eligibility) -> None:
        self.assertFalse(eligibility.eligible)
        self.assertEqual(eligibility.value, 0)


class TestIlValues(IlEarlyHeadStartTestCase):
    def test_extends_the_mfb_base(self) -> None:
        self.assertTrue(issubclass(IlEarlyHeadStart, MfbEarlyHeadStart))

    def test_program_code(self) -> None:
        self.assertEqual(IlEarlyHeadStart.program_code, "il_early_head_start")

    def test_value_terms(self) -> None:
        """IDEC's licensed-center full-day rates (under 2, age 2), over 1,380 hours of 8-hour days."""
        self.assertEqual(
            IlEarlyHeadStart.daily_rates,
            {
                GROUP_1A: (Decimal("67.00"), Decimal("54.00")),
                GROUP_1B: (Decimal("64.00"), Decimal("51.00")),
                GROUP_2: (Decimal("57.00"), Decimal("46.00")),
            },
        )
        self.assertEqual(IlEarlyHeadStart.annual_hours, 1_380)
        self.assertEqual(IlEarlyHeadStart.program_day_hours, 8)
        self.assertEqual(IlEarlyHeadStart.age_2_first_month, 24)

    def test_gates_on_federal_ssi_il_snap_and_il_tanf(self) -> None:
        self.assertEqual(IlEarlyHeadStart.gates_on_any, ("federal_ssi", "il_snap", "il_tanf"))
        self.assertEqual(IlEarlyHeadStart.gates_on, ())

    def test_county_is_a_dependency(self) -> None:
        """The value needs the county group, so a screen with no county drops the program."""
        calculator = self.make_calculator(self.parent_and_child(months(10)), missing=("county",))

        self.assertFalse(calculator.can_calc())


class TestIncomePovertyLine(IlEarlyHeadStartTestCase):
    def test_scenario_1_parent_and_a_10_month_old_well_under_the_line(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(10))))

    def test_scenario_2_household_of_2_at_the_poverty_guideline(self) -> None:
        eligibility = self.calculate(self.parent_and_child(months(10), head_wages=21_640))

        self.assert_eligible(eligibility)
        self.assertEqual(eligibility.pass_messages, [messages.income(21_640, 21_640)])

    def test_scenario_3_household_of_2_one_dollar_over(self) -> None:
        eligibility = self.calculate(self.parent_and_child(months(10), head_wages=21_641))

        self.assert_ineligible(eligibility)
        self.assertEqual(eligibility.fail_messages, [messages.income(21_641, 21_640)])

    def test_scenario_4_household_of_4_at_the_poverty_guideline(self) -> None:
        screen = self.household(4, head_wages=33_000, head_age=32)
        self.add_member(screen, "spouse", 31)
        self.add_member(screen, "child", 6)
        self.add_member(screen, "child", months(10))

        self.assert_eligible(self.calculate(screen))

    def test_scenario_5_household_of_4_one_dollar_over(self) -> None:
        screen = self.household(4, head_wages=33_001, head_age=32)
        self.add_member(screen, "spouse", 31)
        self.add_member(screen, "child", 6)
        self.add_member(screen, "child", months(10))

        eligibility = self.calculate(screen)

        self.assert_ineligible(eligibility)
        self.assertEqual(eligibility.fail_messages, [messages.income(33_001, 33_000)])

    def test_scenario_6_high_rent_brings_counted_income_under_the_line(self) -> None:
        """$24,000 - ($9,600 - 0.30 x $24,000) = $21,600, under $21,640."""
        screen = self.parent_and_child(months(10), head_wages=24_000)
        self.add_expense(screen.get_head(), 800, "rent")

        eligibility = self.calculate(screen)

        self.assert_eligible(eligibility)
        self.assertEqual(eligibility.pass_messages, [messages.income(21_600, 21_640)])


class TestPublicAssistance(IlEarlyHeadStartTestCase):
    def over_income_household(self) -> Screen:
        return self.parent_and_child(months(10), head_wages=60_000)

    def test_scenario_7_ssi_reported_as_a_current_benefit(self) -> None:
        screen = self.over_income_household()
        self.receive(screen, "ssi")

        eligibility = self.calculate(screen)

        self.assert_eligible(eligibility)
        self.assertEqual(eligibility.pass_messages, [messages.presumed_eligibility()])

    def test_scenario_8_tanf_cash_assistance_income_with_no_benefit_ticked(self) -> None:
        """IL's "Cash Assistance - TANF" income option is the `cashAssistance` type."""
        screen = self.over_income_household()
        self.add_income(screen.get_head(), 3_000, "cashAssistance", frequency="yearly")

        self.assert_eligible(self.calculate(screen))

    def test_cash_assistance_other_income_does_not_count_as_tanf(self) -> None:
        """IL's "Cash Assistance - Other" option is not TANF."""
        screen = self.over_income_household()
        self.add_income(screen.get_head(), 3_000, "cashAssistanceOther", frequency="yearly")

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_9_ssi_income_with_no_benefit_ticked(self) -> None:
        screen = self.over_income_household()
        self.add_income(screen.get_head(), 10_000, "sSI", frequency="yearly")

        self.assert_eligible(self.calculate(screen))

    def test_scenario_10_wic_reported_income_over_the_line(self) -> None:
        screen = self.over_income_household()
        self.receive(screen, "wic")

        eligibility = self.calculate(screen)

        self.assert_ineligible(eligibility)
        self.assertEqual(eligibility.fail_messages, [messages.income(60_000, 21_640)])

    def test_scenario_20_roommate_on_ssi_family_income_over_the_line(self) -> None:
        """A roommate's SSI is not the family's (`public_assistance_family_unit`)."""
        screen = self.household(3, head_wages=50_000)
        self.add_member(screen, "child", months(10))
        self.add_member(screen, "roommate", 50, yearly_income=10_000, income_type="sSI")
        self.derive_current_benefits(screen)

        self.assert_ineligible(self.calculate(screen))

    def test_boyfriend_or_girlfriend_on_ssi_stays_in_the_family(self) -> None:
        """They may be the child's other parent, so their SSI counts."""
        screen = self.household(3, head_wages=50_000)
        self.add_member(screen, "child", months(10))
        self.add_member(screen, "boyfriendOrGirlfriend", 50, yearly_income=10_000, income_type="sSI")
        self.derive_current_benefits(screen)

        self.assert_eligible(self.calculate(screen))

    def test_scenario_24_tanf_reported_as_a_current_benefit(self) -> None:
        screen = self.over_income_household()
        self.receive(screen, "tanf")

        self.assert_eligible(self.calculate(screen))

    def test_scenario_25_snap_reported_as_a_current_benefit(self) -> None:
        screen = self.over_income_household()
        self.receive(screen, "snap")

        self.assert_eligible(self.calculate(screen))

    def test_eligible_for_federal_ssi_qualifies(self) -> None:
        self.assert_eligible(self.calculate(self.over_income_household(), data={"federal_ssi": eligible_result()}))

    def test_ineligible_for_federal_ssi_does_not_qualify(self) -> None:
        self.assert_ineligible(self.calculate(self.over_income_household(), data={"federal_ssi": ineligible_result()}))

    def test_eligible_for_il_snap_qualifies(self) -> None:
        eligibility = self.calculate(self.over_income_household(), data={"il_snap": eligible_result()})

        self.assert_eligible(eligibility)
        self.assertEqual(eligibility.pass_messages, [messages.presumed_eligibility()])

    def test_ineligible_for_il_snap_does_not_qualify(self) -> None:
        self.assert_ineligible(self.calculate(self.over_income_household(), data={"il_snap": ineligible_result()}))

    def test_eligible_for_il_tanf_qualifies(self) -> None:
        self.assert_eligible(self.calculate(self.over_income_household(), data={"il_tanf": eligible_result()}))

    def test_ineligible_for_il_tanf_does_not_qualify(self) -> None:
        self.assert_ineligible(self.calculate(self.over_income_household(), data={"il_tanf": ineligible_result()}))


class TestFosterCare(IlEarlyHeadStartTestCase):
    def test_scenario_11_foster_child_household_income_over_the_line(self) -> None:
        screen = self.household(2, head_wages=90_000, head_age=45)
        self.add_member(screen, "fosterChild", months(24))

        self.assert_eligible(self.calculate(screen), value=GROUP_1A_AGE_2)

    def test_scenario_12_own_child_not_in_foster_care(self) -> None:
        screen = self.household(2, head_wages=90_000, head_age=45)
        self.add_member(screen, "child", months(24))

        eligibility = self.calculate(screen)

        self.assert_ineligible(eligibility)
        self.assertEqual(eligibility.fail_messages, [messages.income(90_000, 21_640)])


class TestAgeAndBands(IlEarlyHeadStartTestCase):
    def test_scenario_13_child_of_35_months(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(35))), value=GROUP_1A_AGE_2)

    def test_scenario_14_child_of_3(self) -> None:
        self.assert_ineligible(self.calculate(self.parent_and_child(3)))

    def test_scenario_15_child_of_24_months(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(24))), value=GROUP_1A_AGE_2)

    def test_scenario_16_child_of_23_months(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(23))), value=GROUP_1A_UNDER_2)


class TestPregnant(IlEarlyHeadStartTestCase):
    def test_scenario_17_pregnant_woman_with_no_children(self) -> None:
        screen = self.household(1, head_wages=12_000, head_age=26, pregnant=True)

        self.assert_eligible(self.calculate(screen))

    def test_scenario_18_adult_who_is_not_pregnant(self) -> None:
        screen = self.household(1, head_wages=12_000, head_age=26)

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_19_pregnant_mother_and_a_10_month_old(self) -> None:
        screen = self.household(2, head_wages=12_000, head_age=28, pregnant=True)
        self.add_member(screen, "child", months(10))

        self.assert_eligible(self.calculate(screen), value=2 * GROUP_1A_UNDER_2)

    def test_scenario_21_pregnant_woman_alone_at_the_1_person_guideline(self) -> None:
        screen = self.household(1, head_wages=15_960, head_age=26, pregnant=True)

        eligibility = self.calculate(screen)

        self.assert_eligible(eligibility)
        self.assertEqual(eligibility.pass_messages, [messages.income(15_960, 15_960)])

    def test_scenario_22_pregnant_woman_alone_one_dollar_over(self) -> None:
        screen = self.household(1, head_wages=15_961, head_age=26, pregnant=True)

        eligibility = self.calculate(screen)

        self.assert_ineligible(eligibility)
        self.assertEqual(eligibility.fail_messages, [messages.income(15_961, 15_960)])

    def test_a_pregnant_woman_in_a_group_2_county_is_priced_as_an_infant(self) -> None:
        screen = self.household(1, head_wages=12_000, head_age=26, pregnant=True, location=MACON)

        self.assert_eligible(self.calculate(screen), value=GROUP_2_UNDER_2)

    def test_an_unanswered_pregnancy_drops_the_program(self) -> None:
        """`pregnant` is a dependency: a screen that never asked can't answer the route."""
        calculator = self.make_calculator(self.household(1, head_wages=12_000, head_age=26), missing=("pregnant",))

        self.assertFalse(calculator.can_calc())


class TestCountyGroups(IlEarlyHeadStartTestCase):
    def test_scenario_27_infant_in_will_county_group_1b(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(10), location=WILL)), value=GROUP_1B_UNDER_2)

    def test_scenario_28_child_of_24_months_in_will_county(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(24), location=WILL)), value=GROUP_1B_AGE_2)

    def test_scenario_29_infant_in_macon_county_group_2(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(10), location=MACON)), value=GROUP_2_UNDER_2)

    def test_scenario_30_child_of_24_months_in_macon_county(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(24), location=MACON)), value=GROUP_2_AGE_2)

    def test_scenario_31_infant_in_dekalb_county_group_1a_outside_cook(self) -> None:
        self.assert_eligible(self.calculate(self.parent_and_child(months(10), location=DEKALB)), value=GROUP_1A_UNDER_2)

    def test_a_household_with_two_children_in_different_bands(self) -> None:
        """Each child is priced at their own band, and the household's value is the sum."""
        screen = self.household(3, head_wages=12_000, location=WILL)
        self.add_member(screen, "child", months(10))
        self.add_member(screen, "child", months(30))

        self.assert_eligible(self.calculate(screen), value=GROUP_1B_UNDER_2 + GROUP_1B_AGE_2)
