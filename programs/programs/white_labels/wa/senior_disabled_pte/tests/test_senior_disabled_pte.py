from django.test import TestCase
from datetime import date
from unittest.mock import Mock

from programs.programs.white_labels.wa.senior_disabled_pte.calculator import WaSeniorDisabledPte
from programs.framework.base import ProgramCalculator, Eligibility, MemberEligibility
from screener.models import HouseholdMember


def make_member(age=70, long_term_disability=False, disabled=False, veteran=False, birth_year=None):
    member = Mock()
    member.calc_age = Mock(return_value=age)
    member.birth_year = birth_year
    member.age_at_end_of_year = lambda year: HouseholdMember.age_at_end_of_year(member, year)
    member.born_after = lambda year: HouseholdMember.born_after(member, year)
    member.long_term_disability = long_term_disability
    member.disabled = disabled
    member.veteran = veteran
    return member


def make_calculator(
    county="King County", household_income=14_400, property_tax_expense=1_200, reference_date=date(2026, 9, 15)
):
    mock_screen = Mock()
    mock_screen.county = county
    mock_screen.get_reference_date = Mock(return_value=reference_date)
    mock_screen.calc_gross_income = Mock(return_value=household_income)
    mock_screen.calc_expenses = Mock(return_value=property_tax_expense)

    mock_program = Mock()
    mock_missing_deps = Mock()
    mock_missing_deps.has.return_value = False

    return WaSeniorDisabledPte(mock_screen, mock_program, {}, mock_missing_deps)


class TestClassAttributes(TestCase):
    def test_is_subclass_of_program_calculator(self):
        self.assertTrue(issubclass(WaSeniorDisabledPte, ProgramCalculator))

    def test_min_age_is_61(self):
        self.assertEqual(WaSeniorDisabledPte.min_age, 61)

    def test_king_county_threshold_3(self):
        self.assertEqual(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2024_2026["King County"][2], 84_000)

    def test_spokane_county_threshold_3(self):
        self.assertEqual(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2024_2026["Spokane County"][2], 50_000)

    def test_chelan_county_threshold_3(self):
        self.assertEqual(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2024_2026["Chelan County"][2], 48_000)

    def test_all_39_counties_present(self):
        self.assertEqual(len(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2024_2026), 39)


class TestMemberEligibility(TestCase):
    def _run(self, member):
        calc = make_calculator()
        e = MemberEligibility(member)
        calc.member_eligible(e)
        return e.eligible

    # Age pathway
    def test_age_67_eligible(self):
        self.assertTrue(self._run(make_member(age=67)))

    def test_age_61_boundary_eligible(self):
        self.assertTrue(self._run(make_member(age=61)))

    def test_age_60_ineligible(self):
        self.assertFalse(self._run(make_member(age=60)))

    def test_turns_61_later_in_claim_year_eligible(self):
        # Born Nov 1965, screened Sept 2026: 60 today, 61 by December 31.
        self.assertTrue(self._run(make_member(age=60, birth_year=1965)))

    def test_turns_61_next_year_ineligible(self):
        self.assertFalse(self._run(make_member(age=60, birth_year=1966)))

    def test_age_none_ineligible(self):
        self.assertFalse(self._run(make_member(age=None)))

    # Disability-retirement pathway
    def test_under_61_long_term_disability_eligible(self):
        self.assertTrue(self._run(make_member(age=45, long_term_disability=True)))

    def test_under_61_disabled_only_ineligible(self):
        self.assertFalse(self._run(make_member(age=45, disabled=True)))

    # Disabled-veteran pathway
    def test_veteran_with_long_term_disability_eligible(self):
        self.assertTrue(self._run(make_member(age=45, veteran=True, long_term_disability=True)))

    def test_veteran_with_disabled_eligible(self):
        self.assertTrue(self._run(make_member(age=45, veteran=True, disabled=True)))

    def test_veteran_without_disability_ineligible(self):
        self.assertFalse(self._run(make_member(age=45, veteran=True)))

    # No pathway
    def test_age_45_no_pathway_ineligible(self):
        self.assertFalse(self._run(make_member(age=45)))


class TestHouseholdEligibility(TestCase):
    def _run(self, county, household_income):
        calc = make_calculator(county=county, household_income=household_income)
        member = make_member(age=67)
        e = Eligibility()
        me = MemberEligibility(member)
        me.eligible = True
        e.add_member_eligibility(me)
        calc.household_eligible(e)
        return e.eligible

    def test_king_county_below_threshold_eligible(self):
        self.assertTrue(self._run("King County", 14_400))

    def test_king_county_at_threshold_3_eligible(self):
        self.assertTrue(self._run("King County", 84_000))

    def test_king_county_above_threshold_3_ineligible(self):
        self.assertFalse(self._run("King County", 84_001))

    def test_spokane_county_below_threshold_eligible(self):
        self.assertTrue(self._run("Spokane County", 30_000))

    def test_spokane_county_above_threshold_3_ineligible(self):
        self.assertFalse(self._run("Spokane County", 50_001))

    def test_unknown_county_uses_default_threshold(self):
        self.assertTrue(self._run("Unknown County", 40_000))
        self.assertFalse(self._run("Unknown County", 40_001))


class TestThresholds2027(TestCase):
    """The 2027-2029 DOR table applies from 2027-01-01 and not before."""

    LAST_DAY_OF_2026 = date(2026, 12, 31)
    FIRST_DAY_OF_2027 = date(2027, 1, 1)

    def _run(self, county, household_income, reference_date):
        calc = make_calculator(county=county, household_income=household_income, reference_date=reference_date)
        e = Eligibility()
        me = MemberEligibility(make_member(age=67))
        me.eligible = True
        e.add_member_eligibility(me)
        calc.household_eligible(e)
        return e.eligible

    def test_all_39_counties_present(self):
        self.assertEqual(len(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2027_2029), 39)
        self.assertEqual(
            set(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2027_2029), set(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2024_2026)
        )

    def test_thresholds_rise_with_each_tier_and_never_fall_below_2026(self):
        old = WaSeniorDisabledPte.COUNTY_THRESHOLDS_2024_2026
        for county, (t1, t2, t3) in WaSeniorDisabledPte.COUNTY_THRESHOLDS_2027_2029.items():
            self.assertLess(t1, t2, county)
            self.assertLess(t2, t3, county)
            self.assertGreaterEqual(t3, old[county][2], county)

    def test_2027_default_is_the_lowest_county_threshold_3(self):
        lowest = min(t[2] for t in WaSeniorDisabledPte.COUNTY_THRESHOLDS_2027_2029.values())
        self.assertEqual(WaSeniorDisabledPte.default_threshold_3_2027_2029, lowest)

    def test_king_county_2027_threshold_3(self):
        self.assertEqual(WaSeniorDisabledPte.COUNTY_THRESHOLDS_2027_2029["King County"], (76_000, 89_000, 101_000))

    def test_king_county_between_old_and_new_cutoff_is_ineligible_through_december_31_2026(self):
        self.assertFalse(self._run("King County", 95_000, self.LAST_DAY_OF_2026))

    def test_king_county_between_old_and_new_cutoff_is_eligible_from_january_1_2027(self):
        self.assertTrue(self._run("King County", 95_000, self.FIRST_DAY_OF_2027))

    def test_old_cutoff_still_applies_on_december_31_2026(self):
        self.assertTrue(self._run("King County", 84_000, self.LAST_DAY_OF_2026))
        self.assertFalse(self._run("King County", 84_001, self.LAST_DAY_OF_2026))

    def test_2027_cutoff_is_inclusive_and_enforced(self):
        self.assertTrue(self._run("King County", 101_000, self.FIRST_DAY_OF_2027))
        self.assertFalse(self._run("King County", 101_001, self.FIRST_DAY_OF_2027))

    def test_unknown_county_uses_2027_default_from_january_1_2027(self):
        self.assertTrue(self._run("Unknown County", 49_000, self.FIRST_DAY_OF_2027))
        self.assertFalse(self._run("Unknown County", 49_001, self.FIRST_DAY_OF_2027))


class TestBenefitValue(TestCase):
    def test_household_value_returns_property_tax_expense(self):
        calc = make_calculator(property_tax_expense=1_200)
        self.assertEqual(calc.household_value(), 1_200)

    def test_household_value_zero_when_no_property_tax(self):
        calc = make_calculator(property_tax_expense=0)
        self.assertEqual(calc.household_value(), 0)

    def test_member_value_always_zero(self):
        calc = make_calculator()
        member = make_member(age=67)
        self.assertEqual(calc.member_value(member), 0)


class TestEndToEnd(TestCase):
    def _make_full_calc(self, members, county="King County", household_income=14_400, property_tax=1_200):
        mock_screen = Mock()
        mock_screen.county = county
        mock_screen.get_reference_date = Mock(return_value=date(2026, 9, 15))
        mock_screen.calc_gross_income = Mock(return_value=household_income)
        mock_screen.calc_expenses = Mock(return_value=property_tax)
        mock_screen.household_members.all = Mock(return_value=members)

        mock_program = Mock()
        mock_missing_deps = Mock()
        mock_missing_deps.has.return_value = False

        return WaSeniorDisabledPte(mock_screen, mock_program, {}, mock_missing_deps)

    def test_eligible_senior_golden_path(self):
        calc = self._make_full_calc([make_member(age=67)], household_income=14_400, property_tax=1_200)
        result = calc.calc()
        self.assertTrue(result.eligible)
        self.assertEqual(result.value, 1_200)

    def test_ineligible_age_60_no_pathway(self):
        calc = self._make_full_calc([make_member(age=60)], household_income=14_400)
        result = calc.calc()
        self.assertFalse(result.eligible)

    def test_eligible_veteran_with_disability(self):
        calc = self._make_full_calc(
            [make_member(age=45, veteran=True, long_term_disability=True)],
            county="Spokane County",
            household_income=30_000,
            property_tax=1_200,
        )
        result = calc.calc()
        self.assertTrue(result.eligible)
        self.assertEqual(result.value, 1_200)

    def test_ineligible_income_above_threshold(self):
        calc = self._make_full_calc([make_member(age=68)], household_income=85_000)
        result = calc.calc()
        self.assertFalse(result.eligible)

    def test_eligible_multi_member_household(self):
        members = [make_member(age=67), make_member(age=64)]
        calc = self._make_full_calc(members, household_income=57_600, property_tax=2_400)
        result = calc.calc()
        self.assertTrue(result.eligible)
        self.assertEqual(result.value, 2_400)
