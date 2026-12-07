"""
Unit tests for the ETV base (``Etv``).

Exercised through test-only subclasses that supply what each state sets. The base spec has no
scenarios of its own (each state's spec carries them), so each rule in its sections 3, 4 and 7
gets a test here, and each approximation in section 4 a test showing what the calculator accepts.

Most tests use mock members. ``TestWithSavedHousehold`` runs the calculator on saved screens, for
what a mock can't show: the real model's field names, ages derived from a birth month, and a
blank answer dropping the program.
"""

from datetime import date
from typing import Any, Optional
from unittest.mock import Mock

from django.test import SimpleTestCase

from programs.framework.base import Eligibility, PaymentUnit
from programs.programs.cross_white_label.etv.base import (
    FEDERAL_AGE_FLOOR,
    FEDERAL_AGE_LIMIT,
    VOUCHER_CAP,
    Etv,
)
from programs.programs.testing_fixtures.custom_calculator import CustomCalculatorTestCase
from programs.util import DependencyError, Dependencies
from screener.models import Screen


class StateEtv(Etv):
    """A state on the federal floor and the federal maximum age, as IL and MA are."""

    program_code = "test_etv"
    etv_age_limit = 26


class StricterStateEtv(Etv):
    """A state with a higher minimum age and a lower age limit, as TX is (16 and 23)."""

    program_code = "test_stricter_etv"
    age_floor = 16
    etv_age_limit = 23


def make_member(age: Optional[int] = 19, foster: Optional[bool] = True, student: Optional[bool] = True) -> Mock:
    member = Mock()
    member.calc_age.return_value = age
    member.was_in_foster_care = foster
    member.student = student
    return member


def run(members: list, cls: type = StateEtv) -> Eligibility:
    screen = Mock()
    screen.household_members.all.return_value = members
    calculator = cls(screen, Mock(), {}, Dependencies())
    eligibility = calculator.eligible()
    calculator.value(eligibility)
    return eligibility


def member_eligible(member: Mock, cls: type = StateEtv) -> bool:
    return run([member], cls).eligible_members[0].eligible


class TestClassAttributes(SimpleTestCase):
    def test_base_is_abstract_and_states_are_not(self) -> None:
        self.assertTrue(Etv._abstract)
        self.assertFalse(StateEtv._abstract)
        self.assertFalse(StricterStateEtv._abstract)

    def test_federal_constants(self) -> None:
        """42 U.S.C. 677(i)(1), (i)(3) and (i)(4)(B)."""
        self.assertEqual(FEDERAL_AGE_FLOOR, 14)
        self.assertEqual(FEDERAL_AGE_LIMIT, 26)
        self.assertEqual(VOUCHER_CAP, 5_000)

    def test_age_floor_defaults_to_the_federal_floor(self) -> None:
        self.assertEqual(StateEtv.age_floor, 14)

    def test_paid_per_member_at_the_voucher_cap(self) -> None:
        self.assertEqual(Etv.payment_unit, PaymentUnit.MEMBER)
        self.assertEqual(Etv.member_amount, 5_000)
        self.assertEqual(Etv.amount, 0)

    def test_dependencies(self) -> None:
        """The foster care tile isn't a required screener field, so it isn't declared."""
        self.assertEqual(Etv.dependencies, ["age", "student"])


class TestSubclassGuards(SimpleTestCase):
    """A misconfigured state fails at import, not by reporting every member ineligible."""

    def _define(self, **attrs: Any) -> type:
        return type("GuardedEtv", (Etv,), {"program_code": "test_guard", **attrs})

    def test_a_complete_state_defines(self) -> None:
        self.assertFalse(self._define(etv_age_limit=21)._abstract)

    def test_missing_age_limit_raises(self) -> None:
        with self.assertRaises(TypeError):
            self._define()

    def test_age_limit_above_federal_maximum_raises(self) -> None:
        with self.assertRaises(TypeError):
            self._define(etv_age_limit=27)

    def test_age_limit_at_federal_floor_raises(self) -> None:
        with self.assertRaises(TypeError):
            self._define(etv_age_limit=14)

    def test_fractional_age_limit_raises(self) -> None:
        with self.assertRaises(TypeError):
            self._define(etv_age_limit=25.5)

    def test_age_floor_below_federal_floor_raises(self) -> None:
        with self.assertRaises(TypeError):
            self._define(etv_age_limit=26, age_floor=13)

    def test_age_floor_at_age_limit_raises(self) -> None:
        """No age would qualify."""
        with self.assertRaises(TypeError):
            self._define(etv_age_limit=21, age_floor=21)

    def test_an_abstract_intermediate_is_not_checked(self) -> None:
        intermediate = type("Intermediate", (Etv,), {}, abstract=True)
        self.assertTrue(intermediate._abstract)


class TestChafeeFosterCare(SimpleTestCase):
    """``chafee_foster_care``: ``member.was_in_foster_care`` is true."""

    def test_ever_in_foster_care_is_eligible(self) -> None:
        self.assertTrue(member_eligible(make_member(foster=True)))

    def test_never_in_foster_care_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(foster=False)))

    def test_blank_foster_care_tile_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(foster=None)))


class TestAgeFloor(SimpleTestCase):
    """``age_floor``: ``member.calc_age()`` >= 14, or the state's higher floor."""

    def test_13_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(age=13)))

    def test_14_is_eligible(self) -> None:
        self.assertTrue(member_eligible(make_member(age=14)))

    def test_state_floor_one_below_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(age=15), StricterStateEtv))

    def test_state_floor_is_eligible(self) -> None:
        self.assertTrue(member_eligible(make_member(age=16), StricterStateEtv))

    def test_unknown_age_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(age=None)))


class TestAgeLimit(SimpleTestCase):
    """``age_limit``: ``member.calc_age()`` < ``etv_age_limit``."""

    def test_one_below_limit_is_eligible(self) -> None:
        self.assertTrue(member_eligible(make_member(age=25)))

    def test_at_limit_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(age=26)))

    def test_state_limit_one_below_is_eligible(self) -> None:
        self.assertTrue(member_eligible(make_member(age=22), StricterStateEtv))

    def test_state_limit_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(age=23), StricterStateEtv))

    def test_age_above_initial_entry_age_is_still_eligible(self) -> None:
        """
        ``prior_etv_participation`` is a gap: a state's lower entry age for first-time applicants
        isn't applied, so a 24-year-old who has never had a voucher passes.
        """
        self.assertTrue(member_eligible(make_member(age=24)))


class TestPostsecondaryEnrollment(SimpleTestCase):
    """``postsecondary_enrollment``: ``member.student`` is true."""

    def test_student_is_eligible(self) -> None:
        self.assertTrue(member_eligible(make_member(student=True)))

    def test_non_student_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(student=False)))

    def test_unknown_student_status_is_not_eligible(self) -> None:
        self.assertFalse(member_eligible(make_member(student=None)))


class TestVoucherValue(SimpleTestCase):
    """Section 7: voucher_cap, $5,000 a year per eligible member."""

    def test_eligible_member_gets_the_voucher_cap(self) -> None:
        e = run([make_member()])

        self.assertTrue(e.eligible)
        self.assertEqual(e.eligible_members[0].value, 5_000)
        self.assertEqual(e.value, 5_000)

    def test_each_eligible_member_gets_a_voucher(self) -> None:
        e = run([make_member(age=19), make_member(age=22)])

        self.assertEqual([m.value for m in e.eligible_members], [5_000, 5_000])
        self.assertEqual(e.value, 10_000)

    def test_only_eligible_members_are_valued(self) -> None:
        """A foster youth in school and their parent who wasn't in foster care."""
        e = run([make_member(age=45, foster=False, student=False), make_member(age=19)])

        self.assertTrue(e.eligible)
        self.assertEqual([m.eligible for m in e.eligible_members], [False, True])
        self.assertEqual(e.value, 5_000)

    def test_no_eligible_member_is_not_eligible(self) -> None:
        e = run([make_member(foster=False)])

        self.assertFalse(e.eligible)
        self.assertEqual(e.value, 0)


class TestWithSavedHousehold(CustomCalculatorTestCase):
    """The calculator run end to end, through ``calc()``, on saved screens."""

    calculator_class = StateEtv
    needs_program_row = False
    reference_date = date(2026, 12, 1)

    def add_youth(self, screen: Screen, **kwargs: Any) -> None:
        kwargs.setdefault("age", 19)
        self.add_member(screen, "headOfHousehold", was_in_foster_care=True, student=True, **kwargs)

    def test_former_foster_youth_in_school_gets_the_voucher_cap(self) -> None:
        screen = self.make_screen(1)
        self.add_youth(screen)

        e = self.calculate(screen)

        self.assertTrue(e.eligible)
        self.assertEqual(e.value, 5_000)

    def test_screener_defaults_are_not_eligible(self) -> None:
        """No tile ticked: the screener sends ``was_in_foster_care`` and ``student`` as false."""
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19)

        self.assertFalse(self.calculate(screen).eligible)

    def test_turning_26_next_month_is_eligible(self) -> None:
        """Born January 2001: 25 on 2026-12-01."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2001, 1, 1))

        self.assertTrue(self.calculate(screen).eligible)

    def test_turning_26_this_month_is_not_eligible(self) -> None:
        """Born December 2000: 26 on 2026-12-01, since the screener collects no day of birth."""
        screen = self.make_screen(1)
        self.add_youth(screen, age=None, birth_year_month=date(2000, 12, 1))

        self.assertFalse(self.calculate(screen).eligible)

    def test_blank_student_answer_drops_the_program(self) -> None:
        """
        ``student`` is a declared dependency, so a blank answer anywhere in the household drops
        ETV from the results (``missing_programs``) rather than reporting it ineligible.
        """
        screen = self.make_screen(2)
        self.add_youth(screen)
        self.add_member(screen, "spouse", age=20, student=None)

        missing = screen.missing_fields()
        self.assertEqual(set(missing) & set(Etv.dependencies), {"student"})
        with self.assertRaises(DependencyError):
            self.calculate(screen, missing=missing)

    def test_blank_foster_care_answer_is_not_eligible(self) -> None:
        """The foster care tile isn't a required field, so a blank one reads as never in care."""
        screen = self.make_screen(1)
        self.add_member(screen, "headOfHousehold", age=19, student=True, was_in_foster_care=None)

        missing = screen.missing_fields()
        self.assertEqual(set(missing) & set(Etv.dependencies), set())
        self.assertFalse(self.calculate(screen, missing=missing).eligible)
