"""WA Cares Fund: one test per spec scenario, then the edges the scenarios don't reach.

The spec is program-ops `programs/white_labels/wa/cares_fund/wa_cares_fund_spec.md`, section 8.
"""

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.wa.cares_fund.calculator import WaCaresFund
from programs.util import DependencyError
from screener.models import HouseholdMember, Screen


class TestWaCaresFund(CustomCalculatorTestCase):
    calculator_class = WaCaresFund
    white_label_code = "wa"
    state_code = "WA"
    default_zipcode = "98501"
    default_county = "Thurston County"
    needs_program_row = False
    stores_age = False

    def member(
        self, screen: Screen, age: float, relationship: str = "headOfHousehold", **kwargs: bool | int
    ) -> HouseholdMember:
        return self.add_member(screen, relationship=relationship, age=age, **kwargs)

    def member_values(self, e: Eligibility) -> list[int]:
        return [m.value for m in e.eligible_members]

    # Registration

    def test_program_code(self) -> None:
        self.assertEqual(WaCaresFund.program_code, "wa_cares_fund")

    def test_constants(self) -> None:
        self.assertEqual(WaCaresFund.member_amount, 36_500)
        self.assertEqual(WaCaresFund.min_age, 18)
        self.assertEqual(WaCaresFund.payment_unit, PaymentUnit.MEMBER)
        self.assertEqual(
            sorted(WaCaresFund.dependencies), ["age", "disabled", "long_term_disability", "visually_impaired"]
        )

    # Spec scenarios

    def test_scenario_1_adult_with_long_term_condition(self) -> None:
        screen = self.make_screen()
        self.member(screen, 62, long_term_disability=True, monthly_income=2_500)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 36_500)

    def test_scenario_2_adult_turning_18_with_disability(self) -> None:
        screen = self.make_screen()
        self.member(screen, 18, disabled=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 36_500)

    def test_scenario_3_seventeen_year_old_with_disability(self) -> None:
        screen = self.make_screen(household_size=2)
        self.member(screen, 40)
        self.member(screen, 17, relationship="child", disabled=True)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_4_older_adult_reporting_no_disability(self) -> None:
        screen = self.make_screen()
        self.member(screen, 75, disabled=False, long_term_disability=False, visually_impaired=False)

        e = self.calculate(screen)

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)

    def test_scenario_5_adult_who_is_visually_impaired_only(self) -> None:
        screen = self.make_screen()
        self.member(screen, 50, visually_impaired=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 36_500)

    def test_scenario_6_couple_where_only_one_reports_a_disability(self) -> None:
        screen = self.make_screen(household_size=2)
        self.member(screen, 68, disabled=True)
        self.member(screen, 66, relationship="spouse")

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 36_500)
        self.assertEqual(self.member_values(e), [36_500, 0])

    def test_scenario_7_parent_and_adult_child_both_with_disability(self) -> None:
        screen = self.make_screen(household_size=2)
        self.member(screen, 70, disabled=True)
        self.member(screen, 40, relationship="child", disabled=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 73_000)
        self.assertEqual(self.member_values(e), [36_500, 36_500])

    # Edges

    def test_each_disability_answer_alone_passes(self) -> None:
        for field in ("disabled", "visually_impaired", "long_term_disability"):
            with self.subTest(field=field):
                screen = self.make_screen()
                self.member(screen, 30, **{field: True})

                self.assertTrue(self.calculate(screen).eligible)

    def test_eligible_with_no_income(self) -> None:
        # No income or work test: contribution history isn't collected, so it's assumed met.
        screen = self.make_screen()
        self.member(screen, 45, disabled=True)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 36_500)

    def test_no_age_and_no_birth_date_is_not_eligible(self) -> None:
        # Covers the calculator's `age is not None` guard only. Through the eligibility
        # endpoint, a member with neither reports `age` missing and the program is dropped
        # before `member_eligible` runs (see `test_missing_dependency_drops_the_program`).
        screen = self.make_screen()
        member = self.member(screen, 40, disabled=True)
        member.birth_year_month = None
        member.age = None
        member.save()

        self.assertFalse(self.calculate(screen).eligible)

    def test_stored_age_alone_is_read_when_no_birth_date(self) -> None:
        # Older screens carry an age but no birth date; `calc_age()` falls back to it.
        screen = self.make_screen()
        member = self.member(screen, 40, disabled=True)
        member.birth_year_month = None
        member.age = 18
        member.save()

        self.assertTrue(self.calculate(screen).eligible)

    def test_missing_dependency_drops_the_program(self) -> None:
        for field in ("disabled", "visually_impaired", "long_term_disability", "age"):
            with self.subTest(field=field):
                screen = self.make_screen()
                self.member(screen, 40, disabled=True)

                with self.assertRaises(DependencyError):
                    self.calculate(screen, missing=(field,))
