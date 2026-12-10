"""
IL Early Head Start's scenarios that turn on PolicyEngine's answer for another IL program (program-ops
``programs/cross_white_label/early_head_start/il/early_head_start_il_spec.md``):

- Scenario 23: a grandmother earning $90,000 and her 10-month-old grandchild, eligible through
  child-only IL TANF (``il_tanf``).
- Scenario 26: a parent earning $30,000 and a 10-month-old, over Early Head Start's line and
  eligible through IL SNAP (``il_snap``).

Each runs the gating program against a recorded PolicyEngine response, then Early Head Start on
that result, as the screener does. Each runs only the program its scenario checks, so its
cassette holds one PolicyEngine call. The rest of the spec's scenarios are in ``test_il.py``.

The spec is the source of truth: each test asserts the spec's outcome. Where PolicyEngine's
answer is known to differ, the test is a strict ``xfail`` naming the discrepancy, so a cassette
refresh shows when PolicyEngine's fix lands.
"""

from datetime import date
from typing import Callable, Optional
from unittest.mock import patch

import pytest

from programs.framework.base import Eligibility
from programs.programs.cross_white_label.early_head_start.il import IlEarlyHeadStart
from programs.programs.cross_white_label.snap.il import IlSnap
from programs.programs.cross_white_label.tanf.il import IlTanf
from programs.programs.testing_fixtures.households import add_income
from programs.programs.testing_fixtures.pe_integration import (
    PeIntegrationTestCase,
    add_member,
    calc_pe_program,
    make_program,
    make_screen,
)
from programs.util import Dependencies

YEAR = "2026"
GROUP_1A_UNDER_2 = 11_558

# Each scenario: the gating program it checks, and its members as
# (id, relationship, age, yearly wages). Both are in Cook County.
Member = tuple[int, str, int, int]
SCENARIOS: dict[int, tuple[type, list[Member]]] = {
    23: (IlTanf, [(1, "headOfHousehold", 60, 90_000), (2, "grandChild", 0, 0)]),
    26: (IlSnap, [(1, "headOfHousehold", 30, 30_000), (2, "child", 0, 0)]),
}

# Scenarios where PolicyEngine's answer for the gating program is known to differ from the spec.
KNOWN_DISCREPANCIES: dict[int, str] = {
    23: (
        "IL TANF finds the grandchild ineligible: PolicyEngine counts the earnings of the tax-unit head "
        "and spouse (il_tanf_countable_gross_earned_income), so the grandmother's $90,000 counts, and "
        "our IlTanfCountableEarnedIncomeDependency overrides that input with the whole household's "
        "earnings. A non-parent caretaker's child-only case needs both to leave her income out."
    ),
}


class TestIlEarlyHeadStartScenarios(PeIntegrationTestCase):
    """The IL spec's PolicyEngine-gated scenarios, at the suite's PolicyEngine version (``PE_TEST_VERSION``)."""

    #: December of the program year, the month the cassettes were recorded at. SNAP reads its
    #: monthly outputs at the screening month, so the date is part of the request body.
    SCREENING_DATE = date(int(YEAR), 12, 1)

    def setUp(self) -> None:
        super().setUp()
        patcher = patch("screener.clock.today", return_value=self.SCREENING_DATE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_scenario(self, number: int) -> tuple[Eligibility, Eligibility]:
        gate_class, members = SCENARIOS[number]
        screen = make_screen(
            screen_id=number,
            white_label_code="il",
            state_code="IL",
            household_size=len(members),
            zipcode="60623",
            county="Cook",
            household_assets=0,
        )
        for member_id, relationship, age, wages in members:
            member = add_member(
                screen,
                member_id=member_id,
                relationship=relationship,
                age=age,
                pregnant=False,
                disabled=False,
                student=False,
                visually_impaired=False,
                long_term_disability=False,
                was_in_foster_care=False,
                has_income=bool(wages),
            )
            if wages:
                add_income(member, wages, income_type="wages", frequency="yearly")

        gate_code = gate_class.program_code
        gate = calc_pe_program(screen, gate_class, make_program("il", gate_code, YEAR, "IL"))
        program = make_program("il", "il_early_head_start", YEAR, "IL")
        early_head_start = IlEarlyHeadStart(screen, program, {gate_code: gate}, Dependencies()).calc()

        return gate, early_head_start

    def check(self, number: int) -> None:
        gate, early_head_start = self.run_scenario(number)

        self.assertTrue(gate.eligible, f"{SCENARIOS[number][0].program_code} should be eligible")
        self.assertTrue(early_head_start.eligible)
        self.assertEqual(early_head_start.value, GROUP_1A_UNDER_2)


def _scenario_test(number: int, reason: Optional[str]) -> Callable[[TestIlEarlyHeadStartScenarios], None]:
    """
    One scenario's test, a strict xfail where PolicyEngine's answer is known to differ.

    Only an assertion failure counts as the known discrepancy, so a cassette miss or a harness error
    still fails the run.
    """

    def test(self: TestIlEarlyHeadStartScenarios) -> None:
        self.check(number)

    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)(test) if reason else test


for _number in sorted(SCENARIOS):
    setattr(
        TestIlEarlyHeadStartScenarios,
        f"test_scenario_{_number}",
        _scenario_test(_number, KNOWN_DISCREPANCIES.get(_number)),
    )
