"""MO SAB scenarios, one per spec section 8 (program-ops ``mo_sab_spec.md``), plus the
branches the scenarios leave open: the couple limit for a domestic partner, the grant's rounding and the claimant-by-claimant income test.

Values are annual, since every program value is: the spec's $949 a month is 11,388. Section
4's ``citizenship_or_qualified_immigrant`` has no test here; it is enforced by the program
record's ``legal_status_required``, which the calculator never reads, and residency is the
white label's.
"""

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.programs.white_labels.mo.sab.calculator import MoSab
from screener.models import HouseholdMember, Screen

FULL_GRANT = 949 * 12


class MoSabTestCase(CustomCalculatorTestCase):
    calculator_class = MoSab
    white_label_code = "mo"
    state_code = "MO"
    fpl_year = "2026"
    needs_program_row = False
    stores_age = False
    default_zipcode = "65101"
    default_county = "Cole"

    def blind_adult(self, assets=0, age=40, size=1, **income) -> tuple[Screen, HouseholdMember]:
        """A household whose head is blind; `income` is `{type: monthly amount}`."""
        screen = self.make_screen(household_size=size, household_assets=assets)
        head = self.add_member(screen, "headOfHousehold", age=age, visually_impaired=True)
        for income_type, amount in income.items():
            self.add_income(head, amount, income_type=income_type)

        return screen, head

    def add_spouse(self, screen: Screen, blind: bool, relationship: str = "spouse", age: int = 50) -> HouseholdMember:
        return self.add_member(screen, relationship, age=age, visually_impaired=blind)

    def assert_eligible(self, e: Eligibility, claimants: int = 1, annual: int = FULL_GRANT) -> None:
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, claimants * annual)

    def assert_ineligible(self, e: Eligibility) -> None:
        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)


class TestRegistration(MoSabTestCase):
    def test_program_code_matches_the_record(self) -> None:
        self.assertEqual(MoSab.program_code, "mo_sab")

    def test_constants_match_the_spec(self) -> None:
        self.assertEqual(MoSab.min_age, 18)
        self.assertEqual(str(MoSab.individual_resource_limit), "6220.50")
        self.assertEqual(str(MoSab.couple_resource_limit), "12441.00")
        self.assertEqual(MoSab.income_standard, 1073)
        self.assertEqual(MoSab.max_monthly_grant, 949)

    def test_value_is_paid_per_member(self) -> None:
        """Scenario 16 pays one grant per eligible claimant, so the unit is the member."""
        self.assertEqual(MoSab.payment_unit, PaymentUnit.MEMBER)

    def test_every_dependency_is_a_field_the_screener_reports(self) -> None:
        self.assertEqual(
            set(MoSab.dependencies),
            {
                "age",
                "relationship",
                "visually_impaired",
                "household_assets",
                "income_type",
                "income_amount",
                "income_frequency",
            },
        )

    def test_missing_blindness_answer_skips_the_program(self) -> None:
        screen, _ = self.blind_adult()
        self.assertFalse(self.make_calculator(screen, missing=("visually_impaired",)).can_calc())

    def test_missing_assets_answer_skips_the_program(self) -> None:
        screen, _ = self.blind_adult()
        self.assertFalse(self.make_calculator(screen, missing=("household_assets",)).can_calc())


class TestSpecScenarios(MoSabTestCase):
    def test_1_single_blind_adult_with_no_income_assets_or_ssi(self) -> None:
        screen, _ = self.blind_adult()
        self.assert_eligible(self.calculate(screen))

    def test_2_blind_adult_exactly_18(self) -> None:
        screen, _ = self.blind_adult(age=18)
        self.assert_eligible(self.calculate(screen))

    def test_3_blind_person_aged_17(self) -> None:
        screen, _ = self.blind_adult(age=17)
        self.assert_ineligible(self.calculate(screen))

    def test_4_adult_who_is_not_visually_impaired(self) -> None:
        screen = self.make_screen()
        self.add_member(screen, "headOfHousehold", age=40, visually_impaired=False)
        self.assert_ineligible(self.calculate(screen))

    def test_5_income_exactly_at_the_limit(self) -> None:
        screen, _ = self.blind_adult(pension=1073)
        self.assert_ineligible(self.calculate(screen))

    def test_6_income_one_dollar_under_the_limit(self) -> None:
        screen, _ = self.blind_adult(pension=1072)
        self.assert_eligible(self.calculate(screen))

    def test_7_earnings_whose_countable_amount_is_just_under_the_limit(self) -> None:
        # (0.90 × 2,478 − 85) / 2 = 1,072.60
        screen, _ = self.blind_adult(wages=2478)
        self.assert_eligible(self.calculate(screen))

    def test_8_earnings_whose_countable_amount_reaches_the_limit(self) -> None:
        # (0.90 × 2,479 − 85) / 2 = 1,073.05
        screen, _ = self.blind_adult(wages=2479)
        self.assert_ineligible(self.calculate(screen))

    def test_9_blind_adult_on_ssi_of_more_than_the_grant(self) -> None:
        """Eligible, and worth $0: SSI is not income, and the remainder is below zero."""
        screen, _ = self.blind_adult(sSI=994)
        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 0)

    def test_10_blind_adult_with_partial_ssi(self) -> None:
        screen, _ = self.blind_adult(sSI=500)
        self.assert_eligible(self.calculate(screen), annual=449 * 12)

    def test_11_remainder_under_fifty_cents_pays_one_dollar(self) -> None:
        # 949 − 948.60 = 0.40
        screen, _ = self.blind_adult(sSI="948.60")
        self.assert_eligible(self.calculate(screen), annual=1 * 12)

    def test_12_assets_exactly_at_the_individual_limit(self) -> None:
        screen, _ = self.blind_adult(assets="6220.50")
        self.assert_ineligible(self.calculate(screen))

    def test_13_one_cent_under_the_individual_limit(self) -> None:
        screen, _ = self.blind_adult(assets="6220.49")
        self.assert_eligible(self.calculate(screen))

    def test_14_sighted_spouse_assets_exactly_at_the_couple_limit(self) -> None:
        screen, _ = self.blind_adult(assets="12441.00", age=50, size=2)
        self.add_spouse(screen, blind=False)
        self.assert_ineligible(self.calculate(screen))

    def test_15_sighted_spouse_one_cent_under_the_couple_limit(self) -> None:
        screen, _ = self.blind_adult(assets="12440.99", age=50, size=2)
        self.add_spouse(screen, blind=False)
        self.assert_eligible(self.calculate(screen))

    def test_16_two_blind_spouses(self) -> None:
        screen, _ = self.blind_adult(assets=5000, age=55, size=2)
        self.add_spouse(screen, blind=True, age=52)
        self.assert_eligible(self.calculate(screen), claimants=2)

    def test_17_blind_spouses_one_over_the_income_limit(self) -> None:
        screen, _ = self.blind_adult(assets=5000, age=55, size=2, pension=1100)
        self.add_spouse(screen, blind=True, age=52)
        e = self.calculate(screen)

        self.assert_eligible(e, claimants=1)
        head, spouse = e.eligible_members
        self.assertFalse(head.eligible)
        self.assertTrue(spouse.eligible)

    def test_18_blind_adult_living_with_a_relative_who_has_savings(self) -> None:
        screen, _ = self.blind_adult(assets=7000, size=2)
        self.add_member(screen, "child", age=25, visually_impaired=False)
        self.assert_ineligible(self.calculate(screen))


class TestBranchesBeyondTheScenarios(MoSabTestCase):
    def test_single_blind_adult_in_a_couple_household_is_not_a_couple_without_a_spouse(self) -> None:
        """A blind adult living with a non-spouse relative gets the individual limit
        (scenario 18's household, one step under)."""
        screen, _ = self.blind_adult(assets="6220.49", size=2)
        self.add_member(screen, "child", age=25, visually_impaired=False)
        self.assert_eligible(self.calculate(screen))

    def test_domestic_partner_gets_the_couple_limit(self) -> None:
        """The screener's married answer includes a domestic partner (gap `domestic_partner_couple_limit`)."""
        screen, _ = self.blind_adult(assets=10_000, age=50, size=2)
        self.add_spouse(screen, blind=False, relationship="domesticPartner")
        self.assert_eligible(self.calculate(screen))

    def test_blind_spouse_alone_gets_the_couple_limit(self) -> None:
        """The couple limit follows an eligible *claimant* who is married, whichever spouse is blind."""
        screen = self.make_screen(household_size=2, household_assets=10_000)
        self.add_member(screen, "headOfHousehold", age=50, visually_impaired=False)
        self.add_member(screen, "spouse", age=50, visually_impaired=True)
        self.assert_eligible(self.calculate(screen))

    def test_ineligible_married_member_does_not_raise_the_limit(self) -> None:
        """The couple limit follows an eligible claimant, not any married member: a blind adult
        child in a sighted couple's household is judged against the individual limit."""
        screen = self.make_screen(household_size=3, household_assets=10_000)
        self.add_member(screen, "headOfHousehold", age=50, visually_impaired=False)
        self.add_member(screen, "spouse", age=50, visually_impaired=False)
        self.add_member(screen, "child", age=25, visually_impaired=True)
        self.assert_ineligible(self.calculate(screen))

    def test_ssi_does_not_count_toward_the_income_test(self) -> None:
        screen, _ = self.blind_adult(sSI=1500)
        e = self.calculate(screen)
        self.assertTrue(e.eligible)

    def test_spouses_income_is_not_pooled(self) -> None:
        """The income test is each claimant's own: the sighted spouse's wages do not count."""
        screen, _ = self.blind_adult(assets=0, age=50, size=2)
        spouse = self.add_spouse(screen, blind=False)
        self.add_income(spouse, 5000)
        self.assert_eligible(self.calculate(screen))

    def test_unearned_and_earned_income_combine(self) -> None:
        # unearned 600 + (0.9 × 1,000 − 85) / 2 = 600 + 407.5 = 1,007.5 → under
        screen, _ = self.blind_adult(pension=600, wages=1000)
        self.assert_eligible(self.calculate(screen))
        # unearned 700 + 407.5 = 1,107.5 → over
        screen, _ = self.blind_adult(pension=700, wages=1000)
        self.assert_ineligible(self.calculate(screen))

    def test_self_employment_counts_as_earned_income(self) -> None:
        screen, _ = self.blind_adult(selfEmployment=2479)
        self.assert_ineligible(self.calculate(screen))

    def test_small_earnings_are_fully_exempt(self) -> None:
        """Under the $85 exemption the countable earnings floor at zero rather than going negative."""
        screen, _ = self.blind_adult(wages=50, pension=1072)
        self.assert_eligible(self.calculate(screen))

    def test_yearly_income_is_converted_to_a_monthly_figure(self) -> None:
        screen = self.make_screen()
        head = self.add_member(screen, "headOfHousehold", age=40, visually_impaired=True)
        self.add_income(head, 12_900, income_type="pension", frequency="yearly")  # 1,075 a month
        self.assert_ineligible(self.calculate(screen))

    def test_remainder_rounds_half_up_to_the_dollar(self) -> None:
        screen, _ = self.blind_adult(sSI="500.50")  # 448.50 → 449
        self.assert_eligible(self.calculate(screen), annual=449 * 12)
        screen, _ = self.blind_adult(sSI="500.51")  # 448.49 → 448
        self.assert_eligible(self.calculate(screen), annual=448 * 12)

    def test_ssi_exactly_the_grant_pays_zero(self) -> None:
        screen, _ = self.blind_adult(sSI=949)
        e = self.calculate(screen)
        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 0)

    def test_remainder_of_exactly_fifty_cents_rounds_to_one_dollar(self) -> None:
        screen, _ = self.blind_adult(sSI="948.50")
        self.assert_eligible(self.calculate(screen), annual=12)

    def test_each_claimant_is_paid_their_own_ssi_adjusted_grant(self) -> None:
        screen, _ = self.blind_adult(assets=0, age=55, size=2, sSI=500)
        spouse = self.add_spouse(screen, blind=True, age=52)
        self.add_income(spouse, 100, income_type="sSI")
        e = self.calculate(screen)

        self.assertEqual([m.value for m in e.eligible_members], [449 * 12, 849 * 12])

    def test_member_with_no_age_is_not_eligible(self) -> None:
        screen = self.make_screen()
        head = self.add_member(screen, "headOfHousehold", age=40, visually_impaired=True)
        HouseholdMember.objects.filter(pk=head.pk).update(birth_year_month=None, age=None)
        self.assert_ineligible(self.calculate(Screen.objects.get(pk=screen.pk)))
