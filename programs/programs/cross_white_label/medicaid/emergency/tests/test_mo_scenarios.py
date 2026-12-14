"""
MO's Emergency Medicaid (``MoEmergencyMedicaid``): one test per Test Scenario in the MO spec
(program-ops ``programs/cross_white_label/medicaid/emergency/mo/emergency_mo_spec.md``).

Each scenario runs MO HealthNet (``MoHealthNet``) against a recorded PolicyEngine response, then
MO's Emergency Medicaid on that result, as the screener does. The spec is the source of truth: each
test asserts the spec's outcome. Where MO HealthNet's PolicyEngine answer is known to differ, the
test is a strict ``xfail`` naming the discrepancy, so a cassette refresh shows when PolicyEngine's
fix lands. Nothing here works around them.
"""

from typing import Callable, NamedTuple, Optional

import pytest

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.medicaid.emergency.mo import MoEmergencyMedicaid
from programs.programs.cross_white_label.medicaid.mo import MoHealthNet
from programs.programs.testing_fixtures.households import add_income, add_insurance
from programs.programs.testing_fixtures.pe_integration import (
    PeIntegrationTestCase,
    add_member,
    calc_pe_program,
    make_program,
    make_screen,
)
from programs.util import Dependencies

YEAR = "2026"
EPISODE_COST = 10_622
ST_LOUIS = ("63101", "St. Louis City")
SPRINGFIELD = ("65802", "Greene County")
KANSAS_CITY = ("64106", "Jackson County")


class Member(NamedTuple):
    """One person in a scenario's Steps; ``income`` is (screener income type, monthly amount)."""

    id: int
    relationship: str
    age: int
    income: Optional[tuple[str, int]] = None
    pregnant: bool = False
    disabled: bool = False
    visually_impaired: bool = False
    long_term_disability: bool = False


class Scenario(NamedTuple):
    location: tuple[str, str]
    assets: int
    members: list[Member]
    eligible: set[int]
    # The members MO HealthNet itself admits, so the scenario isolates the route it names.
    mo_healthnet: set[int]


HEAD = "headOfHousehold"

SCENARIOS: dict[int, Scenario] = {
    1: Scenario(ST_LOUIS, 0, [Member(1, HEAD, 25, ("wages", 1_000), pregnant=True)], {1}, {1}),
    2: Scenario(SPRINGFIELD, 0, [Member(1, HEAD, 30, ("wages", 800))], {1}, {1}),
    3: Scenario(KANSAS_CITY, 0, [Member(1, HEAD, 30, ("wages", 6_000))], set(), set()),
    4: Scenario(ST_LOUIS, 0, [Member(1, HEAD, 65, ("sSRetirement", 4_000))], {1}, set()),
    5: Scenario(ST_LOUIS, 0, [Member(1, HEAD, 64, ("wages", 4_000))], set(), set()),
    6: Scenario(SPRINGFIELD, 0, [Member(1, HEAD, 40, ("wages", 4_000), disabled=True)], {1}, set()),
    7: Scenario(KANSAS_CITY, 0, [Member(1, HEAD, 40, ("wages", 4_000), visually_impaired=True)], {1}, set()),
    8: Scenario(ST_LOUIS, 0, [Member(1, HEAD, 40, ("wages", 4_000), long_term_disability=True)], {1}, set()),
    9: Scenario(SPRINGFIELD, 0, [Member(1, HEAD, 30, ("wages", 1_000)), Member(2, "child", 5)], {1, 2}, {1, 2}),
    10: Scenario(
        KANSAS_CITY,
        0,
        [Member(1, HEAD, 70, ("sSRetirement", 3_000)), Member(2, "spouse", 40, ("wages", 5_000))],
        {1},
        set(),
    ),
    11: Scenario(ST_LOUIS, 0, [Member(1, HEAD, 70, ("sSRetirement", 700))], {1}, {1}),
    12: Scenario(
        SPRINGFIELD, 0, [Member(1, HEAD, 40, ("wages", 5_000)), Member(2, "spouse", 45, disabled=True)], {2}, set()
    ),
}

# Scenarios where MO HealthNet's PolicyEngine answer is known to differ from the spec.
KNOWN_DISCREPANCIES: dict[int, str] = {}


class TestMoEmergencyMedicaidScenarios(PeIntegrationTestCase):
    """The MO spec's Test Scenarios, with MO HealthNet at the suite's PolicyEngine version (``PE_TEST_VERSION``)."""

    def run_scenario(self, number: int) -> tuple[Eligibility, Eligibility]:
        """MO HealthNet's result and MO's Emergency Medicaid on it, for one scenario."""
        scenario = SCENARIOS[number]
        zipcode, county = scenario.location
        screen = make_screen(
            screen_id=number,
            white_label_code="mo",
            state_code="MO",
            household_size=len(scenario.members),
            zipcode=zipcode,
            county=county,
            household_assets=scenario.assets,
        )
        for person in scenario.members:
            member = add_member(
                screen,
                member_id=person.id,
                relationship=person.relationship,
                age=person.age,
                pregnant=person.pregnant,
                disabled=person.disabled,
                student=False,
                visually_impaired=person.visually_impaired,
                long_term_disability=person.long_term_disability,
                was_in_foster_care=False,
                has_income=person.income is not None,
            )
            add_insurance(member, none=True)
            if person.income is not None:
                income_type, amount = person.income
                add_income(member, amount, income_type=income_type, frequency="monthly")

        mo_healthnet = calc_pe_program(screen, MoHealthNet, make_program("mo", "mo_medicaid", YEAR, "MO"))
        program = make_program("mo", "mo_emergency_medicaid", YEAR, "MO")
        return mo_healthnet, MoEmergencyMedicaid(screen, program, {"mo_medicaid": mo_healthnet}, Dependencies()).calc()

    def eligible_ids(self, e: Eligibility) -> set[int]:
        return {member_e.member.id for member_e in e.eligible_members if member_e.eligible}

    def check(self, number: int) -> None:
        scenario = SCENARIOS[number]
        expected = scenario.eligible
        mo_healthnet, e = self.run_scenario(number)
        # Which route admits whom is part of each scenario (§8 "Checking"): a member meant for the
        # second route only must be one MO HealthNet turns away, or the scenario stops testing it.
        self.assertEqual(self.eligible_ids(mo_healthnet), scenario.mo_healthnet)
        self.assertEqual(self.eligible_ids(e), expected)
        self.assertEqual(e.eligible, bool(expected))
        self.assertEqual(e.value, EPISODE_COST * len(expected))


def _scenario_test(number: int, reason: Optional[str]) -> Callable[[TestMoEmergencyMedicaidScenarios], None]:
    """One scenario's test, a strict xfail where MO HealthNet's PolicyEngine answer is known to differ."""

    def test(self: TestMoEmergencyMedicaidScenarios) -> None:
        self.check(number)

    return pytest.mark.xfail(strict=True, reason=reason)(test) if reason else test


for _number in sorted(SCENARIOS):
    setattr(
        TestMoEmergencyMedicaidScenarios,
        f"test_scenario_{_number}",
        _scenario_test(_number, KNOWN_DISCREPANCIES.get(_number)),
    )
