"""
Lifeline doesn't lose its Medicaid route to PolicyEngine's Medicaid work requirement.

PolicyEngine counts a household categorically eligible for Lifeline when a member is enrolled in
Medicaid, and from the 2027 benefit year its Medicaid eligibility applies the work requirement.
The screener collects none of the requirement's inputs and the federal Medicaid base spec leaves
it unevaluated, so Lifeline sends it as met too (``MedicaidWorkRequirementEligibleDependency``).

Two roommates: one earns $5,000 a month, which puts the household over Lifeline's income limit;
the other has no income and isn't in the earner's tax unit, so on their own income they are an
expansion adult. Medicaid is the household's only way into Lifeline, and the adult with no income
is exactly the one the requirement would deny. Run at 2027 as shipped (eligible) and with the
input withheld (not eligible), so the test fails if PolicyEngine stops applying the requirement.

2027 has no published poverty guidelines, so the program's year row is created directly:
``FederalPoveryLimit.save`` refuses a period with no guidelines. Lifeline doesn't read the
guidelines from it; the row only sets PolicyEngine's period.
"""

from unittest.mock import patch

import pytest
from django.test import SimpleTestCase

import programs.framework.pe_dependencies as dependency
from programs.models import FederalPoveryLimit, Program
from programs.programs.cross_white_label.lifeline.base import Lifeline
from programs.programs.cross_white_label.lifeline.mo import MoLifeline
from programs.programs.testing_fixtures.pe_integration import (
    PeIntegrationTestCase,
    add_member,
    calc_pe_program,
    make_program,
    make_screen,
)
from screener.models import Screen

YEAR = "2027"
WORK_REQUIREMENT = dependency.member.MedicaidWorkRequirementEligibleDependency


def program_at_2027() -> Program:
    """MO Lifeline on a 2027 year row, created without the poverty-guideline check."""
    FederalPoveryLimit.objects.bulk_create([FederalPoveryLimit(year=YEAR, period=YEAR)], ignore_conflicts=True)
    return make_program("mo", "mo_lifeline", year=YEAR)


class TestLifelineSendsWorkRequirement(SimpleTestCase):
    def test_lifeline_sends_it(self) -> None:
        self.assertIn(WORK_REQUIREMENT, Lifeline.pe_inputs)


@pytest.mark.integration
class TestLifelineMedicaidRoute(PeIntegrationTestCase):
    def _roommates(self, screen_id: int) -> Screen:
        screen = make_screen(
            screen_id=screen_id,
            white_label_code="mo",
            state_code="MO",
            household_size=2,
            zipcode="65101",
            county="Cole County",
        )
        add_member(screen, member_id=1, relationship="headOfHousehold", age=40, monthly_income=5_000)
        add_member(screen, member_id=2, relationship="roommate", age=30)
        return screen

    def test_household_qualifies_through_medicaid_in_2027(self) -> None:
        eligibility = calc_pe_program(self._roommates(1), MoLifeline, program_at_2027())

        self.assertTrue(eligibility.eligible)

    def test_household_loses_lifeline_without_the_input(self) -> None:
        inputs = [i for i in MoLifeline.pe_inputs if i is not WORK_REQUIREMENT]

        with patch.object(MoLifeline, "pe_inputs", inputs):
            eligibility = calc_pe_program(self._roommates(2), MoLifeline, program_at_2027())

        self.assertFalse(eligibility.eligible)
