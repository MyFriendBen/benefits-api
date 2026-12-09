"""
KS's Emergency Medicaid (``KsEmergencyMedicaid``): one test per Test Scenario in the KS spec
(program-ops ``programs/cross_white_label/medicaid/emergency/ks/emergency_ks_spec.md``).

Each scenario runs KanCare (``KsKanCare``) against a recorded PolicyEngine response, then KS's
Emergency Medicaid on that result, as the screener does. The spec is the source of truth: each
test asserts the spec's outcome. Where KanCare's PolicyEngine answer is known to differ, the test
is a strict ``xfail`` naming the discrepancy, so a cassette refresh shows when PolicyEngine's fix
lands. Nothing here works around them.
"""

from typing import Callable, NamedTuple, Optional

import pytest

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.medicaid.emergency.ks import KsEmergencyMedicaid
from programs.programs.cross_white_label.medicaid.ks import KsKanCare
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
EPISODE_COST = 6_986
KANSAS_CITY = ("66101", "Wyandotte County")
WICHITA = ("67202", "Sedgwick County")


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


HEAD = "headOfHousehold"
RETIRED_70 = Member(1, HEAD, 70, ("sSRetirement", 5_000))

SCENARIOS: dict[int, Scenario] = {
    1: Scenario(KANSAS_CITY, 0, [Member(1, HEAD, 25, ("wages", 1_000), pregnant=True)], {1}),
    2: Scenario(KANSAS_CITY, 0, [Member(1, HEAD, 30, ("wages", 400)), Member(2, "child", 5)], {1, 2}),
    3: Scenario(WICHITA, 0, [Member(1, HEAD, 30, ("wages", 5_000))], set()),
    4: Scenario(WICHITA, 1_000, [Member(1, HEAD, 65, ("sSRetirement", 5_000))], {1}),
    5: Scenario(WICHITA, 1_000, [Member(1, HEAD, 64, ("sSRetirement", 5_000))], set()),
    6: Scenario(KANSAS_CITY, 0, [Member(1, HEAD, 18, ("wages", 5_000))], {1}),
    7: Scenario(KANSAS_CITY, 0, [Member(1, HEAD, 19, ("wages", 5_000))], set()),
    8: Scenario(WICHITA, 1_500, [Member(1, HEAD, 40, ("wages", 5_000), disabled=True)], {1}),
    9: Scenario(WICHITA, 2_000, [RETIRED_70], {1}),
    10: Scenario(WICHITA, 2_001, [RETIRED_70], set()),
    11: Scenario(WICHITA, 3_000, [RETIRED_70, Member(2, "spouse", 68, ("sSRetirement", 1_000))], {1, 2}),
    12: Scenario(WICHITA, 3_001, [RETIRED_70, Member(2, "spouse", 68, ("sSRetirement", 1_000))], set()),
    13: Scenario(KANSAS_CITY, 50_000, [Member(1, HEAD, 20, ("sSDisability", 5_000), disabled=True)], {1}),
    14: Scenario(KANSAS_CITY, 50_000, [Member(1, HEAD, 21, ("sSDisability", 5_000), disabled=True)], set()),
    15: Scenario(WICHITA, 50_000, [Member(1, HEAD, 30, ("wages", 5_000), pregnant=True)], {1}),
    16: Scenario(WICHITA, 1_000, [RETIRED_70, Member(2, "child", 40, ("wages", 5_000))], {1}),
    17: Scenario(WICHITA, 1_500, [Member(1, HEAD, 40, ("wages", 5_000), visually_impaired=True)], {1}),
    18: Scenario(WICHITA, 1_500, [Member(1, HEAD, 40, ("wages", 5_000), long_term_disability=True)], set()),
    19: Scenario(WICHITA, 3_000, [RETIRED_70, Member(2, "domesticPartner", 68, ("sSRetirement", 1_000))], {1, 2}),
    20: Scenario(WICHITA, 1_500, [Member(1, HEAD, 40, ("sSDisability", 5_000))], {1}),
    21: Scenario(WICHITA, 1_500, [Member(1, HEAD, 40, ("sSI", 994))], {1}),
    22: Scenario(
        WICHITA, 2_500, [Member(1, HEAD, 40, ("wages", 5_000)), Member(2, "spouse", 40, ("sSDisability", 1_000))], {2}
    ),
    23: Scenario(WICHITA, 2_001, [RETIRED_70, Member(2, "child", 40, ("wages", 5_000))], set()),
    24: Scenario(WICHITA, 2_500, [RETIRED_70, Member(2, "spouse", 68, ("sSI", 994))], {1, 2}),
    25: Scenario(
        WICHITA,
        2_500,
        [
            Member(1, HEAD, 40, ("wages", 5_000)),
            Member(2, "parent", 70, ("sSRetirement", 5_000)),
            Member(3, "parent", 68, ("sSRetirement", 1_000)),
        ],
        set(),
    ),
}

# Scenarios where KanCare's PolicyEngine answer is known to differ from the spec.
KNOWN_DISCREPANCIES: dict[int, str] = {}


class TestKsEmergencyMedicaidScenarios(PeIntegrationTestCase):
    """The KS spec's Test Scenarios, with KanCare at the suite's PolicyEngine version (``PE_TEST_VERSION``)."""

    def run_scenario(self, number: int) -> Eligibility:
        scenario = SCENARIOS[number]
        zipcode, county = scenario.location
        screen = make_screen(
            screen_id=number,
            white_label_code="ks",
            state_code="KS",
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

        kancare = calc_pe_program(screen, KsKanCare, make_program("ks", "ks_medicaid", YEAR, "KS"))
        program = make_program("ks", "ks_emergency_medicaid", YEAR, "KS")
        return KsEmergencyMedicaid(screen, program, {"ks_medicaid": kancare}, Dependencies()).calc()

    def check(self, number: int) -> None:
        expected = SCENARIOS[number].eligible
        e = self.run_scenario(number)
        eligible = {member_e.member.id for member_e in e.eligible_members if member_e.eligible}
        self.assertEqual(eligible, expected)
        self.assertEqual(e.eligible, bool(expected))
        self.assertEqual(e.value, EPISODE_COST * len(expected))


def _scenario_test(number: int, reason: Optional[str]) -> Callable[[TestKsEmergencyMedicaidScenarios], None]:
    """One scenario's test, a strict xfail where KanCare's PolicyEngine answer is known to differ."""

    def test(self: TestKsEmergencyMedicaidScenarios) -> None:
        self.check(number)

    return pytest.mark.xfail(strict=True, reason=reason)(test) if reason else test


for _number in sorted(SCENARIOS):
    setattr(
        TestKsEmergencyMedicaidScenarios,
        f"test_scenario_{_number}",
        _scenario_test(_number, KNOWN_DISCREPANCIES.get(_number)),
    )
