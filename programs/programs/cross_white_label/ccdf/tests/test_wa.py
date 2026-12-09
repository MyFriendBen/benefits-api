"""
Unit tests for WA Working Connections Child Care (``WaWccc``).

One test per scenario in ``programs/cross_white_label/ccdf/wa/ccdf_wa_spec.md`` section 8 (in
program-ops), then tests for the branches and tables the scenarios do not reach. The base's own
rules are tested in ``test_base.py``.

The spec states monthly values to the cent. The calculator returns whole dollars a year, so each
scenario asserts the spec's monthly figure times 12, rounded half up.

Scenarios set at "a December 2026 reference date" run at ``reference_date`` below; the rest
state whole ages, which hold on any date.

Not tested, because nothing in the calculator evaluates them: residency (the white label), the
child's citizenship (the program record), and the high school parent, homeless grace period and
child welfare routes, which the spec marks not evaluated.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from programs.framework.base import PaymentUnit, ProgramCalculator
from programs.framework.registry import build
from programs.programs.cross_white_label.ccdf.base import Ccdf
from programs.programs.cross_white_label.ccdf.wa import (
    COPAYMENT_BANDS,
    COUNTY_REGIONS,
    MONTHLY_INCOME_LIMITS,
    REGION_RATES,
    WaWccc,
)
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from screener.models import HouseholdMember, Screen
from screener.serializers import _write_current_benefits
from screener.tests.helpers import seed_program

KING = ("98002", "King County")
PIERCE = ("98402", "Pierce County")
SNOHOMISH = ("98201", "Snohomish County")
YAKIMA = ("98902", "Yakima County")
SPOKANE = ("99201", "Spokane County")
THURSTON = ("98501", "Thurston County")
CHELAN = ("98801", "Chelan County")
KITSAP = ("98310", "Kitsap County")

NO_ACTIVITY = {"student": False, "student_full_time": False, "student_has_work_study": False}


def annual(monthly: str) -> int:
    """The spec's monthly value as the whole dollars a year the calculator returns."""
    return int((Decimal(monthly) * 12).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


class WaWcccTestCase(CustomCalculatorTestCase):
    calculator_class = WaWccc
    white_label_code = "wa"
    state_code = "WA"
    default_zipcode, default_county = KING
    needs_program_row = False
    stores_age = False
    reference_date = date(2026, 12, 15)

    def home(self, household_size: int, place: tuple[str, str] = KING, **kwargs) -> Screen:
        zipcode, county = place
        return self.make_screen(household_size=household_size, zipcode=zipcode, county=county, **kwargs)

    def person(
        self,
        screen: Screen,
        relationship: str,
        age: Optional[float],
        wages: int = 0,
        income_type: str = "wages",
        **kwargs,
    ) -> HouseholdMember:
        return self.add_member(screen, relationship, age, monthly_income=wages, income_type=income_type, **kwargs)

    def born(self, screen: Screen, relationship: str, year: int, month: int) -> HouseholdMember:
        return self.add_member(screen, relationship, None, birth_year_month=date(year, month, 1))

    def receives(self, screen: Screen, name: str, base_program: Optional[str] = None) -> None:
        seed_program(screen.white_label, name, base_program=base_program)
        _write_current_benefits(screen, [name])
        screen.invalidate_current_benefits_cache()

    def worker_with_child(self, child_age: float, wages: int = 3_000, place: tuple[str, str] = KING) -> Screen:
        screen = self.home(2, place)
        self.person(screen, "headOfHousehold", 30, wages)
        self.person(screen, "child", child_age)
        return screen

    def assert_eligible(self, screen: Screen, monthly: str) -> None:
        e = self.calculate(screen)
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, annual(monthly))

    def assert_ineligible(self, screen: Screen) -> None:
        e = self.calculate(screen)
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)


class TestClassAttributes(WaWcccTestCase):
    def test_registered_under_wa_wccc(self) -> None:
        self.assertIs(build("programs.programs", ProgramCalculator).get("wa_wccc"), WaWccc)

    def test_on_the_federal_base(self) -> None:
        self.assertTrue(issubclass(WaWccc, Ccdf))

    def test_paid_to_the_household(self) -> None:
        self.assertEqual(WaWccc.payment_unit, PaymentUnit.HOUSEHOLD)

    def test_does_not_read_the_college_student_answer(self) -> None:
        # The activity rule reads `student_full_time` and `student_has_work_study`, so a blank
        # `student` must not drop the program.
        self.assertNotIn("student", WaWccc.dependencies)

    def test_reads_county_and_child_support_paid(self) -> None:
        for dependency in ("county", "expense_type", "expense_amount", "expense_frequency"):
            self.assertIn(dependency, WaWccc.dependencies)

    def test_school_age_units_average_the_school_year_and_summer(self) -> None:
        self.assertEqual(WaWccc.school_age_half_day_units, Decimal(34))


class TestTables(WaWcccTestCase):
    def test_every_washington_county_has_a_region(self) -> None:
        self.assertEqual(len(COUNTY_REGIONS), 39)
        self.assertEqual(set(COUNTY_REGIONS.values()), set(REGION_RATES))

    def test_tables_cover_household_sizes_one_to_twenty(self) -> None:
        self.assertEqual(set(MONTHLY_INCOME_LIMITS), set(range(1, 21)))
        self.assertEqual(set(COPAYMENT_BANDS), set(range(1, 21)))

    def test_every_copayment_band_starts_below_the_income_limit(self) -> None:
        for size, bands in COPAYMENT_BANDS.items():
            self.assertEqual(list(bands), sorted(bands))
            self.assertLess(bands[-1], MONTHLY_INCOME_LIMITS[size])


class TestSpecScenarios(WaWcccTestCase):
    def test_scenario_1_single_parent_working_one_preschooler(self) -> None:
        screen = self.home(2, household_assets=2_000)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)

        self.assert_eligible(screen, "2296.86")

    def test_scenario_2_family_of_three_exactly_at_the_limit(self) -> None:
        screen = self.home(3, PIERCE)
        self.person(screen, "headOfHousehold", 34, 6_166)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "2558.65")

    def test_scenario_3_family_of_three_one_dollar_over_the_limit(self) -> None:
        screen = self.home(3, PIERCE)
        self.person(screen, "headOfHousehold", 34, 6_167)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)

        self.assert_ineligible(screen)

    def test_scenario_4_family_of_four_at_the_limit_with_three_children(self) -> None:
        screen = self.home(4, SNOHOMISH)
        self.person(screen, "headOfHousehold", 29, 7_340)
        self.person(screen, "child", 0.5)
        self.person(screen, "child", 1.5)
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "6034.93")

    def test_scenario_5_family_of_four_one_dollar_over_the_limit(self) -> None:
        screen = self.home(4, SNOHOMISH)
        self.person(screen, "headOfHousehold", 29, 7_341)
        self.person(screen, "child", 0.5)
        self.person(screen, "child", 1.5)
        self.person(screen, "child", 7)

        self.assert_ineligible(screen)

    def eight(self, wages: int) -> Screen:
        screen = self.home(8, PIERCE)
        self.person(screen, "headOfHousehold", 40, wages)
        self.person(screen, "spouse", 39)
        for age in range(7, 13):
            self.person(screen, "child", age)
        return screen

    def test_scenario_6_family_of_eight_exactly_at_the_limit(self) -> None:
        self.assert_eligible(self.eight(10_130), "6518.64")

    def test_scenario_7_family_of_eight_one_dollar_over_the_limit(self) -> None:
        self.assert_ineligible(self.eight(10_131))

    def test_scenario_8_family_of_two_exactly_at_the_limit(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=4_991), "2159.86")

    def test_scenario_9_family_of_two_one_dollar_over_the_limit(self) -> None:
        self.assert_ineligible(self.worker_with_child(3, wages=4_992))

    def test_scenario_10_child_support_paid_brings_income_under_the_limit(self) -> None:
        screen = self.home(3, YAKIMA)
        head = self.person(screen, "headOfHousehold", 36, 6_400)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)
        self.add_expense(head, 300, "childSupport")

        self.assert_eligible(screen, "2066.13")

    def test_scenario_11_child_care_costs_do_not_come_off_income(self) -> None:
        screen = self.home(3, PIERCE)
        head = self.person(screen, "headOfHousehold", 34, 6_300)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)
        self.add_expense(head, 300, "childCare")

        self.assert_ineligible(screen)

    def test_scenario_12_a_17_year_olds_wages_are_left_out(self) -> None:
        screen = self.home(3, SPOKANE)
        self.person(screen, "headOfHousehold", 40, 5_900)
        self.person(screen, "child", 17, 800)
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "553.00")

    def test_scenario_13_an_18_year_olds_wages_count(self) -> None:
        screen = self.home(3, SPOKANE)
        self.person(screen, "headOfHousehold", 40, 5_900)
        self.person(screen, "child", 18, 800)
        self.person(screen, "child", 7)

        self.assert_ineligible(screen)

    def test_scenario_14_a_teenagers_benefits_still_count(self) -> None:
        screen = self.home(3, SPOKANE)
        self.person(screen, "headOfHousehold", 40, 5_900)
        self.person(screen, "child", 16, 400, income_type="sSDependent")
        self.person(screen, "child", 7)

        self.assert_ineligible(screen)

    def test_scenario_15_a_17_year_old_parents_own_wages_count(self) -> None:
        screen = self.home(2, THURSTON)
        self.person(screen, "headOfHousehold", 17, 3_000)
        self.person(screen, "child", 0.5)

        self.assert_eligible(screen, "2157.79")

    def test_scenario_16_teen_mother_living_with_her_own_mother(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 45, **NO_ACTIVITY)
        self.person(screen, "child", 17, 7_000)
        self.born(screen, "grandChild", 2026, 6)

        self.assert_ineligible(screen)

    def test_scenario_17_a_17_year_old_spouses_wages_count(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 20, 4_000)
        self.person(screen, "spouse", 17, 2_500)
        self.person(screen, "child", 1)

        self.assert_ineligible(screen)

    def test_scenario_18_a_17_year_old_domestic_partners_wages_count(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 20, 4_000)
        self.person(screen, "domesticPartner", 17, 2_500)
        self.person(screen, "child", 1)

        self.assert_ineligible(screen)

    def test_scenario_19_a_17_year_old_siblings_wages_are_left_out(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 40, 5_900)
        self.person(screen, "sisterOrBrother", 17, 800)
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "1042.60")

    def over_the_limit_with_two_children(self) -> Screen:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 33, 7_000)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)
        return screen

    def test_scenario_20_over_the_limit_but_receiving_snap(self) -> None:
        screen = self.over_the_limit_with_two_children()
        self.receives(screen, "wa_snap", base_program="snap")

        self.assert_eligible(screen, "3499.46")

    def test_scenario_21_over_the_limit_but_receiving_fap(self) -> None:
        screen = self.over_the_limit_with_two_children()
        self.receives(screen, "wa_fap")

        self.assert_eligible(screen, "3499.46")

    def test_scenario_22_only_a_roommates_assistance_unit_receives_fap(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, 7_000)
        self.person(screen, "child", 4)
        self.person(screen, "roommate", 35)
        self.receives(screen, "wa_fap")

        self.assert_eligible(screen, "2159.86")

    def test_scenario_23_receiving_fap_but_no_parent_has_an_activity(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 29, **NO_ACTIVITY)
        self.person(screen, "roommate", 35, 7_000)
        self.person(screen, "child", 3)
        self.receives(screen, "wa_fap")

        self.assert_ineligible(screen)

    def test_scenario_24_over_the_limit_and_receiving_tanf_not_snap_or_fap(self) -> None:
        screen = self.over_the_limit_with_two_children()
        self.receives(screen, "wa_tanf", base_program="tanf")

        self.assert_ineligible(screen)

    def test_scenario_25_two_jobs_both_counted_set_the_copayment(self) -> None:
        screen = self.home(3)
        head = self.person(screen, "headOfHousehold", 31, 4_000)
        self.add_income(head, 700)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "3571.46")

    def test_scenario_26_last_dollar_with_no_copayment(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=2_079), "2456.86")

    def test_scenario_27_first_dollar_of_the_104_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=2_080), "2352.86")

    def test_scenario_28_last_dollar_of_the_104_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=2_911), "2352.86")

    def test_scenario_29_first_dollar_of_the_160_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=2_912), "2296.86")

    def test_scenario_30_last_dollar_of_the_160_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=3_743), "2296.86")

    def test_scenario_31_first_dollar_of_the_225_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=3_744), "2231.86")

    def test_scenario_32_last_dollar_of_the_225_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=4_575), "2231.86")

    def test_scenario_33_first_dollar_of_the_297_copayment_band(self) -> None:
        self.assert_eligible(self.worker_with_child(3, wages=4_576), "2159.86")

    def test_scenario_34_a_roommates_income_pushes_the_household_over(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 27, 3_500)
        self.person(screen, "roommate", 28, 3_000)
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_scenario_35_a_roommate_with_no_income_raises_the_limit(self) -> None:
        screen = self.home(3, CHELAN)
        self.person(screen, "headOfHousehold", 30, 5_500)
        self.person(screen, "roommate", 30)
        self.person(screen, "child", 3)

        self.assert_eligible(screen, "998.14")

    def test_scenario_36_a_grandparents_wages_count_against_a_smaller_limit(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 58, 5_200)
        self.person(screen, "grandChild", 5)

        self.assert_ineligible(screen)

    def test_scenario_37_a_grandchilds_own_benefits_counted_with_the_grandparents(self) -> None:
        screen = self.home(2, KITSAP)
        self.person(screen, "headOfHousehold", 60, 500)
        self.person(screen, "grandChild", 9, 4_000, income_type="sSDependent")

        self.assert_eligible(screen, "910.94")

    def working_mother_with_grandmother(self, mother_relationship: str) -> Screen:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 64, 1_500, income_type="sSRetirement", **NO_ACTIVITY)
        self.person(screen, mother_relationship, 26, 2_800)
        self.person(screen, "grandChild", 3)
        return screen

    def test_scenario_38_a_working_mother_living_with_her_own_mother(self) -> None:
        self.assert_eligible(self.working_mother_with_grandmother("child"), "2296.86")

    def test_scenario_39_a_working_mother_listed_as_the_heads_stepchild(self) -> None:
        self.assert_eligible(self.working_mother_with_grandmother("stepChild"), "2296.86")

    def test_scenario_40_one_parent_works_the_other_has_no_activity(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 32, 4_000)
        self.person(screen, "spouse", 31, **NO_ACTIVITY)
        self.person(screen, "child", 1.5)

        self.assert_eligible(screen, "2620.93")

    def only_the_partner_works(self, partner: str, child: str = "child", child_age: float = 3) -> Screen:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, **NO_ACTIVITY)
        self.person(screen, partner, 31, 3_000)
        self.person(screen, child, child_age)
        return screen

    def test_scenario_41_only_the_heads_domestic_partner_works(self) -> None:
        self.assert_eligible(self.only_the_partner_works("domesticPartner"), "2352.86")

    def test_scenario_42_only_the_heads_spouse_works(self) -> None:
        self.assert_eligible(self.only_the_partner_works("spouse"), "2352.86")

    def test_scenario_43_only_the_heads_boyfriend_or_girlfriend_works(self) -> None:
        self.assert_ineligible(self.only_the_partner_works("boyfriendOrGirlfriend"))

    def test_scenario_44_self_employed_parent(self) -> None:
        screen = self.home(2, PIERCE)
        self.person(screen, "headOfHousehold", 38, 2_500, income_type="selfEmployment")
        self.person(screen, "child", 3)

        self.assert_eligible(screen, "1615.71")

    def test_scenario_45_self_employed_parent_receiving_tanf(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 30, 2_500, income_type="selfEmployment")
        self.person(screen, "child", 3)
        self.receives(screen, "wa_tanf", base_program="tanf")

        self.assert_eligible(screen, "2352.86")

    def student(self, full_time: bool, work_study: bool, job_training: bool) -> dict:
        return {
            "student": True,
            "student_full_time": full_time,
            "student_has_work_study": work_study,
            "student_job_training_program": job_training,
            "student_works_20_plus_hrs": False,
        }

    def test_scenario_46_parent_in_college_with_no_income(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 22, **self.student(True, False, False))
        self.person(screen, "child", 0.5)

        self.assert_eligible(screen, "3410.29")

    def test_scenario_47_parent_with_work_study_and_no_other_income(self) -> None:
        screen = self.home(2, SPOKANE)
        self.person(screen, "headOfHousehold", 24, **self.student(False, True, False))
        self.person(screen, "child", 1.5)

        self.assert_eligible(screen, "1495.00")

    def test_scenario_48_parent_in_part_time_job_training_only(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 26, **self.student(False, False, True))
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_scenario_49_parent_on_unemployment_with_no_activity(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 19, 1_200, income_type="unemployment", **NO_ACTIVITY)
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_scenario_50_parent_with_no_activity_whose_child_is_in_head_start(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 28, **NO_ACTIVITY)
        self.person(screen, "child", 2)
        self.receives(screen, "wa_head_start", base_program="head_start")

        self.assert_ineligible(screen)

    def test_scenario_51_only_a_roommate_works(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 29, **NO_ACTIVITY)
        self.person(screen, "roommate", 35, 2_000)
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_scenario_52_grandmother_and_mother_both_without_an_activity(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 64, 1_500, income_type="sSRetirement", **NO_ACTIVITY)
        self.person(screen, "child", 26, **NO_ACTIVITY)
        self.person(screen, "grandChild", 3)

        self.assert_ineligible(screen)

    def test_scenario_53_grandmother_with_her_own_child_and_a_grandchild(self) -> None:
        screen = self.home(4)
        self.person(screen, "headOfHousehold", 60, **NO_ACTIVITY)
        self.person(screen, "child", 8)
        self.person(screen, "child", 25, 3_000)
        self.born(screen, "grandChild", 2025, 4)

        self.assert_eligible(screen, "2780.93")

    def young_adult_head_with_sibling(
        self, parent: str, sibling: str = "sisterOrBrother", head_age: int = 22
    ) -> Screen:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", head_age, **NO_ACTIVITY)
        self.person(screen, parent, 48, 3_200)
        self.person(screen, sibling, 8)
        return screen

    def test_scenario_54_working_mother_cares_for_the_heads_younger_sibling(self) -> None:
        self.assert_eligible(self.young_adult_head_with_sibling("parent"), "1235.60")

    def test_scenario_55_working_stepparent_cares_for_the_heads_younger_sibling(self) -> None:
        self.assert_eligible(self.young_adult_head_with_sibling("stepParent"), "1235.60")

    def test_scenario_56_the_heads_working_parent_and_the_heads_own_child(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 25, **NO_ACTIVITY)
        self.person(screen, "parent", 50, 3_000)
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_scenario_57_working_head_raising_a_child_listed_as_another_relative(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 45, 3_000)
        self.person(screen, "relatedOther", 4)

        self.assert_ineligible(screen)

    def test_scenario_58_working_head_with_an_adult_child_and_a_young_relative(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 45, 3_000)
        self.person(screen, "child", 20)
        self.person(screen, "relatedOther", 5)

        self.assert_ineligible(screen)

    def test_scenario_59_adult_step_sibling_raising_a_school_age_child(self) -> None:
        screen = self.home(2, PIERCE)
        self.person(screen, "headOfHousehold", 24, 3_000)
        self.person(screen, "stepSisterOrBrother", 7)

        self.assert_eligible(screen, "975.94")

    def working_parent_with(self, relationship: str) -> Screen:
        screen = self.home(2, household_assets=2_000)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, relationship, 3)
        return screen

    def test_scenario_60_working_parent_with_a_foster_child(self) -> None:
        self.assert_eligible(self.working_parent_with("fosterChild"), "2296.86")

    def test_scenario_61_working_parent_with_a_stepchild(self) -> None:
        self.assert_eligible(self.working_parent_with("stepChild"), "2296.86")

    def test_scenario_62_working_adult_raising_a_young_sibling(self) -> None:
        self.assert_eligible(self.working_parent_with("sisterOrBrother"), "2296.86")

    def test_scenario_63_child_aged_12(self) -> None:
        self.assert_eligible(self.worker_with_child(12), "1179.60")

    def test_scenario_64_child_aged_13(self) -> None:
        self.assert_ineligible(self.worker_with_child(13))

    def test_scenario_65_a_13_year_old_and_a_3_year_old(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 13)
        self.person(screen, "child", 3)

        self.assert_eligible(screen, "2352.86")

    def worker_with_child_born(self, year: int, month: int) -> Screen:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.born(screen, "child", year, month)
        return screen

    def test_scenario_66_infant_at_11_months_since_the_birth_month(self) -> None:
        self.assert_eligible(self.worker_with_child_born(2026, 1), "3250.29")

    def test_scenario_67_toddler_at_12_months_since_the_birth_month(self) -> None:
        self.assert_eligible(self.worker_with_child_born(2025, 12), "2620.93")

    def test_scenario_68_toddler_at_29_months_since_the_birth_month(self) -> None:
        self.assert_eligible(self.worker_with_child_born(2024, 7), "2620.93")

    def test_scenario_69_preschooler_at_30_months_since_the_birth_month(self) -> None:
        self.assert_eligible(self.worker_with_child_born(2024, 6), "2296.86")

    def test_scenario_70_a_4_year_old_and_a_5_year_old(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 4)
        self.person(screen, "child", 5)

        self.assert_eligible(screen, "3692.46")

    def test_scenario_71_assets_exactly_one_million(self) -> None:
        screen = self.home(2, household_assets=1_000_000)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)

        self.assert_eligible(screen, "2296.86")

    def test_scenario_72_assets_one_million_and_one(self) -> None:
        screen = self.home(2, household_assets=1_000_001)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_scenario_73_two_infants_each_with_the_infant_enhancement(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.born(screen, "child", 2026, 6)
        self.born(screen, "child", 2026, 6)

        self.assert_eligible(screen, "6716.58")

    def test_scenario_74_teen_mother_listed_as_the_heads_stepchild(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 45, **NO_ACTIVITY)
        self.person(screen, "stepChild", 17, 7_000)
        self.born(screen, "grandChild", 2026, 6)

        self.assert_ineligible(screen)

    def test_scenario_75_working_stepparent_cares_for_a_younger_step_sibling(self) -> None:
        screen = self.young_adult_head_with_sibling("stepParent", sibling="stepSisterOrBrother")

        self.assert_eligible(screen, "1235.60")

    def test_scenario_76_a_17_year_old_boyfriends_wages_count(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 19, 4_500)
        self.person(screen, "boyfriendOrGirlfriend", 17, 2_000)
        self.person(screen, "child", 1)

        self.assert_ineligible(screen)

    def minor_or_adult_head_with_sibling(self, head_age: int, sibling: str = "sisterOrBrother") -> Screen:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", head_age, 1_500)
        self.person(screen, sibling, 6)
        return screen

    def test_scenario_77_a_17_year_old_head_is_not_a_younger_siblings_caregiver(self) -> None:
        self.assert_ineligible(self.minor_or_adult_head_with_sibling(17))

    def test_scenario_78_an_18_year_old_head_is_a_younger_siblings_caregiver(self) -> None:
        self.assert_eligible(self.minor_or_adult_head_with_sibling(18), "1339.60")

    def test_scenario_79_only_the_spouse_works_and_the_only_child_is_the_heads_sibling(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, **NO_ACTIVITY)
        self.person(screen, "spouse", 31, 3_000)
        self.person(screen, "sisterOrBrother", 5)

        self.assert_ineligible(screen)

    def test_scenario_80_a_15_year_olds_wages_are_left_out_when_the_only_grandchild_is_13(self) -> None:
        screen = self.home(4)
        self.person(screen, "headOfHousehold", 55, 7_000)
        self.person(screen, "child", 15, 800)
        self.person(screen, "grandChild", 13)
        self.person(screen, "child", 10)

        self.assert_eligible(screen, "1042.60")

    def test_scenario_81_a_minor_heads_working_parent_is_a_younger_siblings_caregiver(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 17, **NO_ACTIVITY)
        self.person(screen, "parent", 45, 3_000)
        self.person(screen, "sisterOrBrother", 6)

        self.assert_eligible(screen, "1235.60")

    def test_scenario_82_only_the_domestic_partner_works_and_the_only_child_is_the_heads_sibling(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, **NO_ACTIVITY)
        self.person(screen, "domesticPartner", 30, 2_000)
        self.person(screen, "sisterOrBrother", 6)

        self.assert_ineligible(screen)

    def test_scenario_83_a_17_year_old_head_is_not_a_younger_step_siblings_caregiver(self) -> None:
        self.assert_ineligible(self.minor_or_adult_head_with_sibling(17, sibling="stepSisterOrBrother"))

    def test_scenario_84_only_the_spouse_works_and_the_only_child_is_the_heads_grandchild(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 60, **NO_ACTIVITY)
        self.person(screen, "spouse", 58, 2_500)
        self.person(screen, "grandChild", 6)

        self.assert_eligible(screen, "1339.60")


class TestBranches(WaWcccTestCase):
    """What the scenarios do not reach on their own."""

    def test_every_region_prices_a_preschooler_at_its_own_rate(self) -> None:
        for county, region in COUNTY_REGIONS.items():
            with self.subTest(county=county):
                screen = self.home(2, ("", county))
                self.person(screen, "headOfHousehold", 30, 1_000)
                self.person(screen, "child", 3)

                expected = REGION_RATES[region].preschool * 23
                self.assertEqual(self.calculate(screen).value, annual(str(expected)))

    def test_yearly_income_is_compared_monthly_to_the_cent(self) -> None:
        # 74,000 a year is 6,166.67 a month, 67 cents over the limit for 3.
        screen = self.home(3, PIERCE)
        self.add_member(screen, "headOfHousehold", 34, yearly_income=74_000)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)

        self.assert_ineligible(screen)

    def test_yearly_income_at_the_limit_qualifies(self) -> None:
        screen = self.home(3, PIERCE)
        self.add_member(screen, "headOfHousehold", 34, yearly_income=6_166 * 12)
        self.person(screen, "child", 3)
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "2558.65")

    def test_snap_meets_the_income_rule_but_still_sets_the_top_copayment(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 30, 20_000)
        self.person(screen, "child", 3)
        self.receives(screen, "wa_snap", base_program="snap")

        self.assert_eligible(screen, "2159.86")

    def test_snap_does_not_waive_the_asset_limit(self) -> None:
        screen = self.home(2, household_assets=1_000_001)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)
        self.receives(screen, "wa_snap", base_program="snap")

        self.assert_ineligible(screen)

    def test_unanswered_assets_pass(self) -> None:
        screen = self.home(2, household_assets=None)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)

        self.assert_eligible(screen, "2296.86")

    def test_child_support_received_counts_as_income(self) -> None:
        screen = self.home(2)
        head = self.person(screen, "headOfHousehold", 30, 4_900)
        self.add_income(head, 100, "childSupport")
        self.person(screen, "child", 3)

        self.assert_ineligible(screen)

    def test_deductions_are_subtracted_before_rounding_to_the_cent(self) -> None:
        # 4,096.19 - 4,226.34 / 12 is exactly 3,743.995, which rounds to 3,744.00: the first
        # dollar of the 225 band for 2. Subtracting the float totals gives 3,743.9949..., which
        # would round down into the 160 band.
        screen = self.home(2)
        head = self.add_member(screen, "headOfHousehold", 30)
        self.add_income(head, Decimal("4096.19"))
        self.add_expense(head, Decimal("4226.34"), "childSupport", frequency="yearly")
        self.person(screen, "child", 3)

        self.assertEqual(self.make_calculator(screen).monthly_countable_income(), Decimal("3744.00"))
        self.assert_eligible(screen, "2231.86")

    def test_member_incomes_are_summed_before_rounding_to_the_cent(self) -> None:
        # 55,499.94 / 12 is exactly 4,624.995, which rounds to 4,625.00: the first dollar of the
        # 225 band for 3. Summing the head's float total with the left-out minor's earnings
        # gives 4,624.9949..., which would round down into the 160 band.
        screen = self.home(3)
        self.add_member(screen, "headOfHousehold", 30, yearly_income=Decimal("55499.94"))
        self.person(screen, "child", 16, Decimal("749.19"))
        self.person(screen, "child", 3)

        self.assertEqual(self.make_calculator(screen).monthly_countable_income(), Decimal("4625.00"))
        self.assert_eligible(screen, "2231.86")

    def test_a_minors_self_employment_is_left_out_like_wages(self) -> None:
        screen = self.home(3, SPOKANE)
        self.person(screen, "headOfHousehold", 40, 5_900)
        self.person(screen, "child", 17, 800, income_type="selfEmployment")
        self.person(screen, "child", 7)

        self.assert_eligible(screen, "553.00")

    def test_a_grandchilds_parent_counts_only_while_the_grandchild_is_under_13(self) -> None:
        # The 16-year-old is the head's child; with a grandchild of 12 listed, she is taken to
        # be the grandchild's parent and her 800 dollars count, putting the family of 3 over.
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 55, 5_500)
        self.person(screen, "child", 16, 800)
        self.person(screen, "grandChild", 12)

        self.assert_ineligible(screen)

    def test_a_child_with_no_relationship_to_the_head_is_not_priced(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)
        self.person(screen, "roommate", 4)

        self.assert_eligible(screen, "2352.86")

    def test_a_grandchilds_working_parent_does_not_qualify_the_heads_other_child(self) -> None:
        # The head's own young child has only the head as caregiver, not the head's older child.
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 50, **NO_ACTIVITY)
        self.person(screen, "child", 25, 3_000)
        self.person(screen, "child", 6)

        self.assert_ineligible(screen)

    def test_a_birth_month_left_blank_falls_back_to_the_stored_age(self) -> None:
        screen = self.home(2)
        self.person(screen, "headOfHousehold", 30, 3_000)
        child = self.person(screen, "child", 2)
        child.birth_year_month = None
        child.age = 2
        child.save(update_fields=["birth_year_month", "age"])

        # 2 x 12 = 24 months: the toddler rate.
        self.assert_eligible(screen, "2620.93")

    def test_a_child_with_no_age_is_not_priced(self) -> None:
        screen = self.home(3)
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)
        child = self.person(screen, "child", 7)
        child.birth_year_month = None
        child.age = None
        child.save(update_fields=["birth_year_month", "age"])

        self.assert_eligible(screen, "2352.86")

    def test_an_unknown_county_raises(self) -> None:
        screen = self.home(2, ("", "Multnomah County"))
        self.person(screen, "headOfHousehold", 30, 3_000)
        self.person(screen, "child", 3)

        with self.assertRaises(KeyError):
            self.calculate(screen)

    def test_missing_county_drops_the_program(self) -> None:
        screen = self.worker_with_child(3)
        self.assertFalse(self.make_calculator(screen, missing=("county",)).can_calc())

    def test_income_and_limit_are_yearly(self) -> None:
        calculator = self.make_calculator(self.worker_with_child(3, wages=3_000))

        self.assertEqual(calculator.countable_income(), Decimal("36000.00"))
        self.assertEqual(calculator.income_limit(), 4_991 * 12)
