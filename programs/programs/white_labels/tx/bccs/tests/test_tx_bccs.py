"""Texas BCCS scenarios, one per spec section 8, plus the boundaries and branches they don't reach.

Values are annual and rounded half-up to the dollar, as the API serializes them: the spec's
$36.55 (21 to 39) asserts as 37, $115.36 (40 to 64) as 115 and $108.61 (65 and older) as 109.
A household's total is its exact sum rounded, so two members at $36.55 are 73, not 74.

Section 4's `legal_status` has no test: it is enforced by the program record
(`legal_status_required`), which the calculator never reads. `texas_resident` is the white
label's.
"""

from decimal import Decimal

import programs.framework.eligibility_messages as messages
from programs.framework.base import Eligibility
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.testing_fixtures.households import add_income
from programs.programs.white_labels.tx.bccs.calculator import INCOME_STANDARD, TxBccs
from screener.models import HouseholdMember, Screen
from screener.serializers import _write_current_benefits
from programs.util import DependencyError
from screener.tests.helpers import seed_program

UNDER_40 = 37  # ($89.39 + $20.26) ÷ 3 = $36.55
FROM_40_TO_64 = 115  # ($89.39 + $127.82) ÷ 2 + $20.26 ÷ 3 = $115.36
FROM_65 = 109  # ($89.39 + $127.82) ÷ 2 = $108.61


class TxBccsTestCase(CustomCalculatorTestCase):
    calculator_class = TxBccs
    white_label_code = "tx"
    state_code = "TX"
    default_zipcode = "78701"
    default_county = "Travis"
    # The calculator never reads `self.program`, and reads age only through `calc_age()`.
    needs_program_row = False
    stores_age = False

    def head(self, screen: Screen, age: int, wages: int | Decimal = 0, **flags: object) -> HouseholdMember:
        """The head of household, earning `wages` a month."""
        return self.add_member(screen, "headOfHousehold", age=age, monthly_income=wages, **flags)

    def single(self, age: int, wages: int | Decimal = 0, **flags: object) -> Screen:
        screen = self.make_screen(household_size=1)
        self.head(screen, age, wages, **flags)

        return screen

    def with_child_care(self, head_age: int, wages: int, child_age: int, care: int, **child: object) -> Screen:
        screen = self.make_screen(household_size=2)
        head = self.head(screen, head_age, wages)
        relationship = child.pop("relationship", "child")
        expense_type = child.pop("expense_type", "childCare")
        self.add_member(screen, relationship, age=child_age, **child)
        self.add_expense(head, care, expense_type)

        return screen

    def receive(self, screen: Screen, base_program: str) -> None:
        name = f"test_{base_program}"
        seed_program(self.white_label, name, base_program=base_program)
        _write_current_benefits(screen, [name])
        screen.invalidate_current_benefits_cache()

    def assert_eligible(self, e: Eligibility, value: int) -> None:
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, value)

    def assert_ineligible(self, e: Eligibility) -> None:
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)


class TestRegistration(TxBccsTestCase):
    def test_income_standard_is_appendix_v(self) -> None:
        self.assertEqual(len(INCOME_STANDARD), 12)
        self.assertEqual(INCOME_STANDARD[1], 2_660)
        self.assertEqual(INCOME_STANDARD[12], 13_073)

    def test_declares_every_field_it_reads(self) -> None:
        """A blank answer to any of these drops the program rather than valuing it wrongly."""
        self.assertEqual(
            set(TxBccs.dependencies),
            {
                "age",
                "relationship",
                "pregnant",
                "disabled",
                "visually_impaired",
                "long_term_disability",
                "insurance",
                "household_size",
                "income_type",
                "income_amount",
                "income_frequency",
                "expense_type",
                "expense_amount",
                "expense_frequency",
            },
        )

    def test_an_unanswered_field_skips_the_program(self) -> None:
        with self.assertRaises(DependencyError):
            self.calculate(self.single(25, 3_000), missing=("pregnant",))


class TestScenarios(TxBccsTestCase):
    def test_scenario_1_uninsured_adult_well_under_the_limit(self) -> None:
        self.assert_eligible(self.calculate(self.single(45, 2_000)), FROM_40_TO_64)

    def test_scenario_2_household_of_one_at_the_limit(self) -> None:
        self.assert_eligible(self.calculate(self.single(30, 2_660)), UNDER_40)

    def test_scenario_3_household_of_one_a_dollar_over(self) -> None:
        self.assert_ineligible(self.calculate(self.single(30, 2_661)))

    def household_of_three(self, wages: int) -> Screen:
        screen = self.make_screen(household_size=3)
        self.head(screen, 35, wages)
        self.add_member(screen, "child", age=5)
        self.add_member(screen, "child", age=8)

        return screen

    def test_scenario_4_household_of_three_at_the_limit(self) -> None:
        self.assert_eligible(self.calculate(self.household_of_three(4_553)), UNDER_40)

    def test_scenario_5_household_of_three_a_dollar_over(self) -> None:
        self.assert_ineligible(self.calculate(self.household_of_three(4_554)))

    def test_scenario_6_child_support_paid_brings_income_under_the_limit(self) -> None:
        screen = self.make_screen(household_size=1)
        head = self.head(screen, 40, 2_900)
        self.add_expense(head, 300, "childSupport")

        self.assert_eligible(self.calculate(screen), FROM_40_TO_64)

    def test_scenario_7_child_care_for_an_infant_above_the_200_cap(self) -> None:
        self.assert_ineligible(self.calculate(self.with_child_care(28, 3_850, 1, 300)))

    def test_scenario_8_over_the_limit_but_receiving_snap(self) -> None:
        screen = self.single(50, 4_000)
        self.receive(screen, "snap")

        self.assert_eligible(self.calculate(screen), FROM_40_TO_64)

    def test_scenario_9_over_the_limit_but_receiving_wic(self) -> None:
        screen = self.make_screen(household_size=2)
        self.head(screen, 27, 5_000)
        self.add_member(screen, "child", age=0)
        self.receive(screen, "wic")

        self.assert_eligible(self.calculate(screen), UNDER_40)

    def test_scenario_10_over_the_limit_and_receiving_tanf(self) -> None:
        screen = self.single(33, 4_000)
        self.receive(screen, "tanf")

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_11_employer_insurance(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_insurance(self.head(screen, 45, 2_000), employer=True, none=False)

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_12_on_medicare_at_66(self) -> None:
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, "headOfHousehold", age=66, monthly_income=1_500, income_type="sSRetirement")
        self.add_insurance(head, medicare=True, none=False)

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_13_uninsured_at_65_past_the_cervical_range(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, "headOfHousehold", age=65, monthly_income=1_500, income_type="sSRetirement")

        self.assert_eligible(self.calculate(screen), FROM_65)

    def test_scenario_14_age_21(self) -> None:
        self.assert_eligible(self.calculate(self.single(21, 1_200)), UNDER_40)

    def test_scenario_15_age_20(self) -> None:
        self.assert_ineligible(self.calculate(self.single(20, 1_200)))

    def test_scenario_16_child_care_under_the_cap_brings_income_under_the_limit(self) -> None:
        self.assert_eligible(self.calculate(self.with_child_care(28, 3_700, 1, 150)), UNDER_40)

    def test_scenario_17_pregnant_counted_as_a_household_of_two(self) -> None:
        self.assert_eligible(self.calculate(self.single(25, 3_000, pregnant=True)), UNDER_40)

    def test_scenario_18_child_care_for_a_5_year_old_above_the_175_cap(self) -> None:
        self.assert_ineligible(self.calculate(self.with_child_care(30, 3_783, 5, 250)))

    def test_scenario_19_care_for_a_disabled_adult_child_above_the_175_cap(self) -> None:
        screen = self.with_child_care(39, 3_783, 21, 250, disabled=True, expense_type="dependentCare")

        self.assert_ineligible(self.calculate(screen))

    def test_scenario_20_disabled_adult_child_at_the_cap_two_eligible_members(self) -> None:
        screen = self.with_child_care(39, 3_700, 21, 175, disabled=True, expense_type="dependentCare")

        e = self.calculate(screen)

        self.assert_eligible(e, 73)  # $36.55 × 2 = $73.10
        self.assertEqual([m.value for m in e.eligible_members], [37, 36])

    def test_scenario_21_household_of_one_a_cent_over(self) -> None:
        self.assert_ineligible(self.calculate(self.single(30, Decimal("2660.01"))))

    def test_scenario_22_weekly_pay_converted_at_4_33(self) -> None:
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, "headOfHousehold", age=30)
        add_income(head, 614, frequency="weekly")

        self.assert_eligible(self.calculate(screen), UNDER_40)

    def test_scenario_23_family_planning_limited_medicaid(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_insurance(self.head(screen, 30, 2_000), family_planning=True, none=False)

        self.assert_ineligible(self.calculate(screen))


class TestAge(TxBccsTestCase):
    def test_value_steps_up_at_40(self) -> None:
        self.assert_eligible(self.calculate(self.single(39)), UNDER_40)
        self.assert_eligible(self.calculate(self.single(40)), FROM_40_TO_64)

    def test_pap_test_drops_out_at_65(self) -> None:
        self.assert_eligible(self.calculate(self.single(64)), FROM_40_TO_64)
        self.assert_eligible(self.calculate(self.single(65)), FROM_65)

    def test_no_upper_age_limit(self) -> None:
        self.assert_eligible(self.calculate(self.single(90)), FROM_65)

    def test_members_under_21_are_not_eligible_or_valued(self) -> None:
        screen = self.make_screen(household_size=2)
        self.head(screen, 45)
        self.add_member(screen, "child", age=18)

        e = self.calculate(screen)

        self.assert_eligible(e, FROM_40_TO_64)
        self.assertEqual([m.eligible for m in e.eligible_members], [True, False])
        self.assertEqual(e.eligible_members[1].value, 0)

    def test_unknown_age_is_not_eligible(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_member(screen, "headOfHousehold", age=None)

        self.assert_ineligible(self.calculate(screen))


class TestCoverage(TxBccsTestCase):
    def test_each_full_coverage_type_turns_a_member_away(self) -> None:
        for insurance_type in ("employer", "private", "medicaid", "chp", "va", "family_planning", "medicare"):
            with self.subTest(insurance_type):
                screen = self.make_screen(household_size=1)
                self.add_insurance(self.head(screen, 45), **{insurance_type: True, "none": False})

                self.assert_ineligible(self.calculate(screen))

    def test_unsure_about_coverage_passes(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_insurance(self.head(screen, 45), dont_know=True, none=False)

        self.assert_eligible(self.calculate(screen), FROM_40_TO_64)

    def test_only_the_covered_member_is_turned_away(self) -> None:
        screen = self.make_screen(household_size=2)
        self.head(screen, 45)
        self.add_insurance(self.add_member(screen, "spouse", age=30), employer=True, none=False)

        e = self.calculate(screen)

        self.assert_eligible(e, FROM_40_TO_64)
        self.assertEqual([m.eligible for m in e.eligible_members], [True, False])


class TestIncome(TxBccsTestCase):
    def test_household_over_12_fails(self) -> None:
        screen = self.make_screen(household_size=13)
        self.head(screen, 45)

        e = self.calculate(screen)

        self.assert_ineligible(e)
        self.assertEqual(e.fail_messages, [messages.income_limit_unknown()])

    def test_pregnancy_reaches_the_largest_row(self) -> None:
        screen = self.make_screen(household_size=11)
        self.head(screen, 30, INCOME_STANDARD[12], pregnant=True)

        self.assert_eligible(self.calculate(screen), UNDER_40)

    def test_pregnancy_past_the_largest_row_fails(self) -> None:
        screen = self.make_screen(household_size=12)
        self.head(screen, 30, pregnant=True)

        self.assert_ineligible(self.calculate(screen))

    def income_of(self, amount: int | Decimal, frequency: str, hours: int | None = None) -> Screen:
        screen = self.make_screen(household_size=1)
        head = self.add_member(screen, "headOfHousehold", age=30)
        stream = add_income(head, amount, frequency=frequency)
        if hours is not None:
            stream.hours_worked = hours
            stream.save(update_fields=["hours_worked"])

        return screen

    def test_conversions_follow_the_manual(self) -> None:
        cases = [
            # (amount, frequency, hours, eligible)
            (1_225, "biweekly", None, True),  # ⌈1,225 × 2.17⌉ = 2,659 (2,664.38 at the screener's 2.175)
            (1_226, "biweekly", None, False),  # ⌈1,226 × 2.17⌉ = 2,661
            (1_330, "semimonthly", None, True),  # 2,660
            (1_331, "semimonthly", None, False),  # 2,662
            (31_920, "yearly", None, True),  # 2,660
            (Decimal("31920.01"), "yearly", None, False),  # 2,660.0008 rounds up to 2,661
            (Decimal("15.35"), "hourly", 40, True),  # ⌈15.35 × 40 × 4.33⌉ = ⌈2,658.62⌉ = 2,659
            (Decimal("15.36"), "hourly", 40, False),  # ⌈2,660.35⌉ = 2,661
            (615, "weekly", None, False),  # ⌈615 × 4.33⌉ = 2,663
        ]
        for amount, frequency, hours, eligible in cases:
            with self.subTest(amount=str(amount), frequency=frequency):
                e = self.calculate(self.income_of(amount, frequency, hours))

                self.assertEqual(e.eligible, eligible)

    def test_income_of_every_member_counts(self) -> None:
        screen = self.make_screen(household_size=2)
        self.head(screen, 30, 2_000)
        self.add_member(screen, "spouse", age=30, monthly_income=1_608)

        self.assert_ineligible(self.calculate(screen))  # 3,608 > 3,607

    def test_child_support_received_is_income_not_a_deduction(self) -> None:
        screen = self.make_screen(household_size=1)
        head = self.head(screen, 30, 2_500)
        add_income(head, 161, income_type="childSupport")

        self.assert_ineligible(self.calculate(screen))  # 2,661

    def test_weekly_child_support_at_the_limit(self) -> None:
        """100 dollars a week of child support is 435 a month, to the cent: 3,095 − 435 = 2,660."""
        for wages, eligible in ((3_095, True), (3_096, False)):
            with self.subTest(wages=wages):
                screen = self.make_screen(household_size=1)
                self.add_expense(self.head(screen, 30, wages), 100, "childSupport", frequency="weekly")

                self.assertEqual(self.calculate(screen).eligible, eligible)

    def test_other_expenses_are_not_deducted(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_expense(self.head(screen, 30, 2_700), 500, "rent")

        self.assert_ineligible(self.calculate(screen))

    def test_fail_message_states_annual_income_and_limit(self) -> None:
        e = self.calculate(self.single(30, 2_661))

        self.assertEqual(len(e.fail_messages), 1)
        self.assertIn(" $31932 ", e.fail_messages[0])
        self.assertIn(" $31920", e.fail_messages[0])


class TestDependentCareCap(TxBccsTestCase):
    def test_infant_cap_ends_at_2(self) -> None:
        # 3,782 − min(200, cap) is 3,582 under the $200 infant cap, 3,607 under the $175 one.
        self.assert_eligible(self.calculate(self.with_child_care(28, 3_782, 1, 200)), UNDER_40)
        self.assert_eligible(self.calculate(self.with_child_care(28, 3_782, 2, 200)), UNDER_40)
        self.assert_ineligible(self.calculate(self.with_child_care(28, 3_783, 2, 200)))

    def test_child_cap_ends_at_17(self) -> None:
        self.assert_eligible(self.calculate(self.with_child_care(40, 3_782, 17, 175)), FROM_40_TO_64)
        self.assert_ineligible(self.calculate(self.with_child_care(40, 3_782, 18, 175)))

    def test_caps_add_up_across_children(self) -> None:
        screen = self.make_screen(household_size=3)
        head = self.head(screen, 30, 4_928)
        self.add_member(screen, "child", age=1)
        self.add_member(screen, "child", age=5)
        self.add_expense(head, 500, "childCare")

        self.assert_eligible(self.calculate(screen), UNDER_40)  # 4,928 − 375 = 4,553

    def test_a_disabled_spouse_counts_as_a_dependent_adult(self) -> None:
        screen = self.with_child_care(39, 3_782, 45, 175, relationship="spouse", disabled=True)

        self.assert_eligible(self.calculate(screen), 152)  # $36.55 + $115.36 = $151.91

    def test_any_disability_flag_counts(self) -> None:
        for flag in ("visually_impaired", "long_term_disability"):
            with self.subTest(flag):
                screen = self.with_child_care(39, 3_782, 21, 175, expense_type="dependentCare", **{flag: True})

                self.assertTrue(self.calculate(screen).eligible)

    def test_a_disabled_head_is_not_a_dependent_adult(self) -> None:
        screen = self.make_screen(household_size=1)
        head = self.head(screen, 39, 2_835, disabled=True)
        self.add_expense(head, 175, "dependentCare")

        self.assert_ineligible(self.calculate(screen))  # no cap: 2,835 > 2,660

    def test_care_with_no_one_to_care_for_is_not_deducted(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_expense(self.head(screen, 30, 2_700), 100, "childCare")

        self.assert_ineligible(self.calculate(screen))


class TestAdjunctive(TxBccsTestCase):
    def test_adjunctive_passes_with_a_message(self) -> None:
        screen = self.single(50, 9_000)
        self.receive(screen, "snap")

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(len(e.pass_messages), 1)
        self.assertEqual(e.fail_messages, [])

    def test_adjunctive_does_not_waive_member_rules(self) -> None:
        screen = self.make_screen(household_size=1)
        self.add_insurance(self.head(screen, 50, 9_000), medicare=True, none=False)
        self.receive(screen, "wic")

        self.assert_ineligible(self.calculate(screen))


class TestValueRounding(TxBccsTestCase):
    def test_household_total_is_the_rounded_exact_sum(self) -> None:
        screen = self.make_screen(household_size=3)
        self.head(screen, 45)
        self.add_member(screen, "spouse", age=45)
        self.add_member(screen, "parent", age=70)

        e = self.calculate(screen)

        # $115.36 × 2 + $108.61 = $339.33
        self.assert_eligible(e, 339)
        self.assertEqual(sum(m.value for m in e.eligible_members), 339)
