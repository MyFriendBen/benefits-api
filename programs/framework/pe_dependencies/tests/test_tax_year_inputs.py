"""The tax-year inputs every PolicyEngine tax credit sends (`dependency.tax_year_members`).

A tax credit is judged over the tax year it is claimed for: who was in the household at its
end, and how old they were then. Each scenario here is a household screened in March 2027
for a credit on tax year 2026, and each fails under what the credits sent before -- age and
dependents judged on the screening date, and no student or permanent-disability flag at the
tax year's period.
"""

import datetime
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

import programs.framework.pe_dependencies as dependency
from integrations.clients.policyengine.registry import all_calculators
from programs.framework.pe_dependencies import member
from screener.models import HouseholdMember, IncomeStream, Screen, WhiteLabel

TAX_YEAR = 2026
PERIOD = str(TAX_YEAR)
SCREENED = datetime.date(TAX_YEAR + 1, 3, 1)

#: Every PolicyEngine tax credit active in a white label as of December 2026.
TAX_CREDITS = (
    "coctc",
    "coeitc",
    "co_expanded_eitc",
    "fatc",
    "co_tax_credit_care_worker",
    "il_ctc",
    "il_eitc",
    "ma_cfc",
    "ma_maeitc",
    "ks_cdcc",
    "ks_eitc",
    "mo_wftc",
    "wa_wftc",
)


class TaxYearHousehold(TestCase):
    def setUp(self) -> None:
        clock = patch("screener.clock.today", return_value=SCREENED)
        clock.start()
        self.addCleanup(clock.stop)

        white_label = WhiteLabel.objects.create(name="Colorado", code="co", state_code="CO")
        self.screen = Screen.objects.create(
            white_label=white_label, zipcode="80202", county="Denver County", household_size=2, completed=False
        )
        self.parent = self.add("headOfHousehold", datetime.date(1990, 5, 1))

    def add(self, relationship: str, born: datetime.date, **fields: object) -> HouseholdMember:
        return HouseholdMember.objects.create(
            screen=self.screen,
            relationship=relationship,
            age=HouseholdMember.age_from_date(born, SCREENED),
            birth_year_month=born,
            **fields,
        )

    def send(self, dependency_class: type[member.Member], household_member: HouseholdMember) -> object:
        return dependency_class(self.screen, household_member, self.screen.relationship_map(), period=PERIOD).value()


class TestTaxYearAge(TaxYearHousehold):
    def test_sixty_five_now_but_sixty_four_during_the_tax_year(self) -> None:
        """A 65+ rule must not count someone who turned 65 after the year being claimed."""
        head = self.parent
        head.birth_year_month = datetime.date(1962, 1, 1)
        head.save()

        self.assertEqual(self.send(member.AgeDependency, head), 65)
        self.assertEqual(self.send(member.AgeAtEndOfClaimYearDependency, head), 64)

    def test_thirteen_now_but_twelve_during_the_tax_year(self) -> None:
        """Under-13 child care rules count the child for the year being claimed."""
        child = self.add("child", datetime.date(2014, 1, 1))

        self.assertEqual(self.send(member.AgeDependency, child), 13)
        self.assertEqual(self.send(member.AgeAtEndOfClaimYearDependency, child), 12)

    def test_seventeen_now_but_sixteen_during_the_tax_year(self) -> None:
        """Under 17 at the end of the tax year: the full child tax credit, not the $500 one."""
        child = self.add("child", datetime.date(2010, 2, 1))

        self.assertEqual(self.send(member.AgeDependency, child), 17)
        self.assertEqual(self.send(member.AgeAtEndOfClaimYearDependency, child), 16)

    def test_born_after_the_tax_year_is_floored_at_zero(self) -> None:
        baby = self.add("child", datetime.date(TAX_YEAR + 1, 1, 1))

        self.assertEqual(self.send(member.AgeAtEndOfClaimYearDependency, baby), 0)


class TestTaxYearDependents(TaxYearHousehold):
    def test_born_after_the_tax_year_is_not_a_dependent(self) -> None:
        """Probed at PolicyEngine 2.230.2: a member sent as not a dependent changes no tax credit
        we send, so the household is computed as if the baby weren't there."""
        baby = self.add("child", datetime.date(TAX_YEAR + 1, 1, 1))

        self.assertTrue(self.send(member.TaxUnitDependentDependency, baby))
        self.assertFalse(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, baby))

    def test_born_in_december_of_the_tax_year_is_a_dependent(self) -> None:
        baby = self.add("child", datetime.date(TAX_YEAR, 12, 1))

        self.assertTrue(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, baby))
        self.assertEqual(self.send(member.AgeAtEndOfClaimYearDependency, baby), 0)

    def test_the_head_is_never_a_dependent(self) -> None:
        self.assertFalse(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, self.parent))

    def test_pregnancy_adds_no_one(self) -> None:
        """An expected child isn't a member, so no tax-year input counts one."""
        self.parent.pregnant = True
        self.parent.save()

        self.assertEqual(self.screen.household_members.count(), 1)
        self.assertFalse(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, self.parent))
        self.assertFalse(
            [dep for dep in dependency.tax_year_members if "Pregnan" in dep.__name__],
        )

    def test_a_member_outside_the_heads_unit_today_keeps_todays_answer(self) -> None:
        """Tax-unit membership is shared with every program, so it stays on the screening
        date. A 19-year-old with $8,000 of wages was 18 at the end of the tax year, but sits
        in their own unit today, where they are its head rather than anyone's dependent."""
        child = self.add("child", datetime.date(2007, 11, 1))
        IncomeStream.objects.create(
            screen=self.screen, household_member=child, type="wages", amount=8000, frequency="yearly"
        )

        self.assertFalse(child.is_in_tax_unit())
        self.assertFalse(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, child))

    def test_born_after_the_tax_year_outside_the_heads_unit_is_not_a_dependent(self) -> None:
        """The second tax unit's members are all its dependents on the screening date, but a
        baby born after the tax year counts in neither unit for it."""
        roommate = self.add("roommate", datetime.date(1996, 4, 1))
        IncomeStream.objects.create(
            screen=self.screen, household_member=roommate, type="wages", amount=25000, frequency="yearly"
        )
        baby = self.add("roommate", datetime.date(TAX_YEAR + 1, 1, 1))

        self.assertFalse(baby.is_in_tax_unit())
        self.assertTrue(self.send(member.TaxUnitDependentDependency, baby))
        self.assertFalse(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, baby))

    def test_falls_back_to_the_screening_date_without_a_period(self) -> None:
        baby = self.add("child", datetime.date(TAX_YEAR + 1, 1, 1))
        dep = member.TaxUnitDependentAtEndOfClaimYearDependency(self.screen, baby, self.screen.relationship_map())

        self.assertTrue(dep.value())


class TestStudentAndDisabilityFlags(TaxYearHousehold):
    def test_a_twenty_year_old_full_time_student_is_a_qualifying_child(self) -> None:
        """Probed at PolicyEngine 2.230.2: $0 → $4,427 EITC and $675 WA WFTC with the flag sent."""
        child = self.add("child", datetime.date(2006, 6, 1), student=True, student_full_time=True)

        self.assertTrue(self.send(member.FullTimeCollegeStudentDependency, child))
        self.assertTrue(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, child))

    def test_a_permanently_disabled_adult_child_is_a_qualifying_child(self) -> None:
        """PolicyEngine's EITC reads ``is_permanently_and_totally_disabled``, not ``is_disabled``.
        Probed at 2.230.2: $0 → $4,427 EITC and $675 WA WFTC for a disabled 25-year-old."""
        child = self.add("child", datetime.date(2001, 6, 1), disabled=True)

        self.assertTrue(self.send(member.IsPermanentlyAndTotallyDisabledDependency, child))
        self.assertTrue(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, child))

    def test_a_long_term_disability_counts(self) -> None:
        child = self.add("child", datetime.date(2001, 6, 1), long_term_disability=True)

        self.assertTrue(self.send(member.IsPermanentlyAndTotallyDisabledDependency, child))

    def test_a_disabled_parent_is_not_flagged(self) -> None:
        """Only a qualifying-child relationship gets the flag. PolicyEngine would otherwise count
        a disabled mother sent as a dependent as a qualifying child (probed: $0 → $4,427 EITC)."""
        mother = self.add("parent", datetime.date(1958, 6, 1), long_term_disability=True)

        self.assertTrue(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, mother))
        self.assertFalse(self.send(member.IsPermanentlyAndTotallyDisabledDependency, mother))

    def test_a_disabled_other_relative_is_not_flagged(self) -> None:
        """``relatedOther`` mixes nieces and nephews (who can qualify) with aunts, uncles and
        cousins (who can't), so it isn't flagged."""
        relative = self.add("relatedOther", datetime.date(2001, 6, 1), disabled=True)

        self.assertTrue(self.send(member.TaxUnitDependentAtEndOfClaimYearDependency, relative))
        self.assertFalse(self.send(member.IsPermanentlyAndTotallyDisabledDependency, relative))

    def test_a_disabled_head_is_not_flagged(self) -> None:
        self.parent.disabled = True
        self.parent.save()

        self.assertFalse(self.send(member.IsPermanentlyAndTotallyDisabledDependency, self.parent))

    def test_no_disability_reported_is_false(self) -> None:
        self.assertFalse(self.send(member.IsPermanentlyAndTotallyDisabledDependency, self.parent))


class TestEveryTaxCreditSendsTheTaxYearInputs(SimpleTestCase):
    """Credits on one year must all send the same tax-year inputs, so they always share one
    PolicyEngine request, and never the screening-date age or dependents they replace."""

    def test_each_credit_sends_all_four(self) -> None:
        for code in TAX_CREDITS:
            with self.subTest(code):
                inputs = all_calculators[code].pe_inputs
                for tax_year_input in dependency.tax_year_members:
                    self.assertIn(tax_year_input, inputs)

    def test_no_credit_sends_the_screening_date_versions(self) -> None:
        for code in TAX_CREDITS:
            with self.subTest(code):
                inputs = all_calculators[code].pe_inputs
                self.assertNotIn(member.AgeDependency, inputs)
                self.assertNotIn(member.TaxUnitDependentDependency, inputs)

    def test_mo_pts_judges_dependents_at_the_end_of_its_claim_year(self) -> None:
        """MO PTS sends its own inputs (no student or EITC disability test), but counts the
        household on the claim year like the other credits."""
        inputs = all_calculators["mo_pts"].pe_inputs

        self.assertIn(member.AgeAtEndOfClaimYearDependency, inputs)
        self.assertIn(member.TaxUnitDependentAtEndOfClaimYearDependency, inputs)
        self.assertNotIn(member.TaxUnitDependentDependency, inputs)
