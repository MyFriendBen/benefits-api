"""
The Medicaid work requirement (community engagement) stays off in PolicyEngine's answers.

PolicyEngine applies the federal requirement to expansion adults from the 2027 benefit year. The
screener collects none of the hours or exemptions it needs, and the federal Medicaid base spec
leaves ``community_engagement`` unevaluated, so every Medicaid calculator sends
``medicaid_work_requirement_eligible`` as met (``MedicaidWorkRequirementEligibleDependency``).

The household is the one PolicyEngine would turn away: a childless adult with no income, who
fails the requirement's income test (minimum wage times 80 hours a month) and has no exemption
PolicyEngine can see. Each base is run at 2027 twice. Once as shipped, where the adult is
eligible. Once with the input withheld, where PolicyEngine denies them. That second run proves
the first is testing the requirement, and fails if PolicyEngine stops applying it.

2027 is past both programs' vintage, and the 2027 poverty guidelines aren't published, so the
program's year row is created directly: ``FederalPoveryLimit.save`` refuses a period with no
guidelines. Neither calculator reads the guidelines; the row only sets PolicyEngine's period.
"""

from unittest.mock import patch

import pytest
from django.test import SimpleTestCase

import programs.framework.pe_dependencies as dependency
from programs.models import FederalPoveryLimit, Program
from programs.programs.cross_white_label.aca.base import Aca
from programs.programs.cross_white_label.medicaid.base import Medicaid
from programs.programs.cross_white_label.medicaid.federal_base import NEW_ADULT, FederalMedicaid
from programs.programs.cross_white_label.medicaid.mo import MoHealthNet
from programs.programs.cross_white_label.medicaid.nj import NjMedicaid
from programs.programs.testing_fixtures.pe_integration import (
    PeIntegrationTestCase,
    add_member,
    calc_pe_program,
    make_program,
    make_screen,
    screener_value,
)
from screener.models import Screen

YEAR = "2027"
OFF_VINTAGE = "PolicyEngine applies the Medicaid work requirement from the 2027 benefit year"
WORK_REQUIREMENT = dependency.member.MedicaidWorkRequirementEligibleDependency


def program_at_2027(white_label_code: str, name_abbreviated: str) -> Program:
    """A program on a 2027 year row, created without the poverty-guideline check."""
    FederalPoveryLimit.objects.bulk_create([FederalPoveryLimit(year=YEAR, period=YEAR)], ignore_conflicts=True)
    return make_program(white_label_code, name_abbreviated, year=YEAR)


def without_work_requirement_input(calculator: type) -> patch:
    """Patch ``calculator`` to stop sending the work-requirement input."""
    inputs = [i for i in calculator.pe_inputs if i is not WORK_REQUIREMENT]
    return patch.object(calculator, "pe_inputs", inputs)


class TestWorkRequirementInput(SimpleTestCase):
    def test_every_member_meets_the_requirement(self) -> None:
        self.assertIs(WORK_REQUIREMENT(None, None, None).value(), True)

    def test_both_medicaid_bases_send_it(self) -> None:
        self.assertIn(WORK_REQUIREMENT, Medicaid.pe_inputs)
        self.assertIn(WORK_REQUIREMENT, FederalMedicaid.pe_inputs)

    def test_aca_sends_it(self) -> None:
        """PolicyEngine's premium tax credit bars a member who fails the requirement."""
        self.assertIn(WORK_REQUIREMENT, Aca.pe_inputs)


@pytest.mark.integration
class TestWorkRequirementOff(PeIntegrationTestCase):
    def _mo_adult(self, screen_id: int) -> Screen:
        screen = make_screen(
            screen_id=screen_id,
            white_label_code="mo",
            state_code="MO",
            household_size=1,
            zipcode="65101",
            county="Cole County",
        )
        add_member(screen, member_id=1, relationship="headOfHousehold", age=34)
        return screen

    def _nj_adult(self, screen_id: int) -> Screen:
        screen = make_screen(
            screen_id=screen_id,
            white_label_code="nj",
            state_code="NJ",
            household_size=1,
            zipcode="08608",
            county="Mercer County",
        )
        add_member(screen, member_id=1, relationship="headOfHousehold", age=34)
        return screen

    def test_mo_adult_with_no_income_is_eligible_in_2027(self) -> None:
        program = program_at_2027("mo", "mo_medicaid")

        eligibility = calc_pe_program(self._mo_adult(1), MoHealthNet, program, off_vintage=OFF_VINTAGE)

        self.assertTrue(eligibility.eligible)
        self.assertEqual(screener_value(eligibility), MoHealthNet.KFF_EXPANSION_ADULTS)

    def test_mo_adult_is_denied_without_the_input(self) -> None:
        program = program_at_2027("mo", "mo_medicaid")

        with without_work_requirement_input(MoHealthNet):
            eligibility = calc_pe_program(self._mo_adult(2), MoHealthNet, program, off_vintage=OFF_VINTAGE)

        self.assertFalse(eligibility.eligible)

    def test_nj_adult_with_no_income_is_eligible_in_2027(self) -> None:
        program = program_at_2027("nj", "nj_medicaid")

        eligibility = calc_pe_program(self._nj_adult(3), NjMedicaid, program, off_vintage=OFF_VINTAGE)

        self.assertTrue(eligibility.eligible)
        self.assertEqual(screener_value(eligibility), NjMedicaid.annual_value_by_group[NEW_ADULT])

    def test_nj_adult_is_denied_without_the_input(self) -> None:
        program = program_at_2027("nj", "nj_medicaid")

        with without_work_requirement_input(NjMedicaid):
            eligibility = calc_pe_program(self._nj_adult(4), NjMedicaid, program, off_vintage=OFF_VINTAGE)

        self.assertFalse(eligibility.eligible)
