"""
What payload assembly does when two programs want different values for the same input.

One PolicyEngine request carries every program on a screen, so a slot -- a field, at a
period, for a member -- holds one value. Two programs disagreeing about it used to raise out
of `pe_input` uncaught and 500 the whole eligibility response, losing 34 programs' results
over one program's disagreement.

Now the disagreement splits the screen: the value most programs asked for goes in the union
payload, and the programs that wanted something else are answered by a second request
carrying the same payload with only the contradicted slot rewritten. The two properties that
matter are that the union payload is exactly what an agreeing screen would have sent, and
that a program on the losing side still sees every other input the screen produced.
"""

import datetime

from django.test import TestCase, override_settings

import programs.framework.pe_dependencies as dependency
from benefits.tests.cache_override import LOCAL_CACHE
from programs.framework.pe_dependencies.base import ConflictingDependencyError, Household, Member
from programs.framework.pe_dependencies.payload import (
    Contribution,
    PayloadPlan,
    Slot,
    _values_for,
    bucket_payload,
    build_pe_input,
    pe_input,
)
from screener.models import HouseholdMember, IncomeStream, Screen, WhiteLabel

PERIOD = "2026"


class FortyYearOld(Member):
    field = "age"

    def value(self):
        return 40


class FortyOneYearOld(Member):
    field = "age"

    def value(self):
        return 41


class FortyTwoYearOld(Member):
    field = "age"

    def value(self):
        return 42


class Pregnant(Member):
    field = "is_pregnant"

    def value(self):
        return True


class StateCode(Household):
    field = "state_code"

    def value(self):
        return "TX"


def fake_program(code, inputs, period=PERIOD):
    """A calculator-shaped stand-in.

    A class rather than an instance, as the other payload tests use: `pe_period` is a
    property that needs a configured ``Program.year``, and these tests are about which value
    reaches a slot, not about where the period came from.
    """
    return type(
        code,
        (),
        {
            "program_code": code,
            "pe_inputs": list(inputs),
            "pe_outputs": [],
            "pe_monthly_outputs": [],
            "pe_period": period,
        },
    )


@override_settings(CACHES=LOCAL_CACHE)
class PayloadConflictTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.white_label = WhiteLabel.objects.create(name="Texas", code="tx", state_code="TX")

    def setUp(self):
        self.screen = Screen.objects.create(
            white_label=self.white_label,
            zipcode="78701",
            county="Travis County",
            household_size=1,
            completed=False,
        )
        self.head = HouseholdMember.objects.create(screen=self.screen, relationship="headOfHousehold", age=40)
        self.head_id = str(self.head.id)

    def ages(self, payload):
        return payload["household"]["people"][self.head_id]["age"]


class TestProgramsThatAgree(PayloadConflictTestBase):
    """The overwhelming majority of screens: nothing to resolve, nothing to split."""

    def test_one_bucket_holding_every_program(self):
        plan = build_pe_input(
            self.screen,
            [fake_program("a", [FortyYearOld]), fake_program("b", [FortyYearOld, Pregnant])],
        )

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0, 1]])
        self.assertEqual(plan.conflicts, [])
        self.assertEqual(plan.dropped_program_indexes, [])

    def test_the_payload_is_what_the_programs_asked_for(self):
        plan = build_pe_input(self.screen, [fake_program("a", [FortyYearOld, Pregnant])])

        person = plan.payload["household"]["people"][self.head_id]
        self.assertEqual(person["age"], {PERIOD: 40})
        self.assertEqual(person["is_pregnant"], {PERIOD: True})

    def test_a_program_repeating_a_dependency_is_not_a_disagreement(self):
        """`pe_inputs` lists are assembled from shared groups, so the same class can appear
        more than once in one program. It agrees with itself."""
        plan = build_pe_input(self.screen, [fake_program("a", [FortyYearOld, FortyYearOld])])

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0]])
        self.assertEqual(self.ages(plan.payload), {PERIOD: 40})

    def test_bucket_payload_is_the_union_payload_itself(self):
        """No copy when there is nothing to override — the same object goes to the wire."""
        plan = build_pe_input(self.screen, [fake_program("a", [FortyYearOld])])

        self.assertIs(bucket_payload(plan, plan.buckets[0]), plan.payload)


class TestTheMajorityValueWins(PayloadConflictTestBase):
    def setUp(self):
        super().setUp()
        self.programs = [
            fake_program("agrees_one", [FortyYearOld]),
            fake_program("disagrees", [FortyOneYearOld]),
            fake_program("agrees_two", [FortyYearOld]),
        ]
        self.plan = build_pe_input(self.screen, self.programs)

    def test_the_union_payload_holds_the_value_most_programs_wanted(self):
        self.assertEqual(self.ages(self.plan.payload), {PERIOD: 40})

    def test_the_disagreeing_program_is_deferred_to_its_own_request(self):
        self.assertEqual([bucket.program_indexes for bucket in self.plan.buckets], [[0, 2], [1]])

    def test_the_second_request_carries_the_value_that_program_wanted(self):
        payload = bucket_payload(self.plan, self.plan.buckets[1])

        self.assertEqual(self.ages(payload), {PERIOD: 41})

    def test_the_first_request_is_unaffected_by_the_second(self):
        bucket_payload(self.plan, self.plan.buckets[1])

        self.assertEqual(self.ages(self.plan.payload), {PERIOD: 40})

    def test_nothing_is_dropped(self):
        self.assertEqual(self.plan.dropped_program_indexes, [])


class TestTheSecondRequestSeesTheWholeHousehold(PayloadConflictTestBase):
    """The point of splitting rather than rebuilding: a program that disagrees about one
    field is not thereby cut off from every input the rest of the screen produced."""

    def test_it_keeps_inputs_it_never_declared(self):
        plan = build_pe_input(
            self.screen,
            [
                fake_program("a", [FortyYearOld, Pregnant, StateCode]),
                fake_program("b", [FortyYearOld]),
                fake_program("disagrees", [FortyOneYearOld]),
            ],
        )
        payload = bucket_payload(plan, plan.buckets[1])

        self.assertEqual(payload["household"]["people"][self.head_id]["is_pregnant"], {PERIOD: True})
        self.assertEqual(payload["household"]["households"]["household"]["state_code"], {PERIOD: "TX"})

    def test_only_the_contradicted_slot_differs(self):
        plan = build_pe_input(
            self.screen,
            [
                fake_program("a", [FortyYearOld, Pregnant]),
                fake_program("b", [FortyYearOld]),
                fake_program("disagrees", [FortyOneYearOld, Pregnant]),
            ],
        )

        self.assertEqual(
            list(plan.buckets[1].overrides),
            [Slot("people", self.head_id, "age", PERIOD)],
        )

    def test_an_input_only_the_second_request_asked_for_reaches_both(self):
        """A slot nobody disagreed about is written from whichever program contributed it,
        even one deferred to a later request — PolicyEngine ignores inputs the programs in
        front of it don't read."""
        plan = build_pe_input(
            self.screen,
            [
                fake_program("a", [FortyYearOld]),
                fake_program("b", [FortyYearOld]),
                fake_program("disagrees", [FortyOneYearOld, Pregnant]),
            ],
        )

        self.assertEqual(plan.payload["household"]["people"][self.head_id]["is_pregnant"], {PERIOD: True})
        self.assertEqual(
            bucket_payload(plan, plan.buckets[1])["household"]["people"][self.head_id]["is_pregnant"],
            {PERIOD: True},
        )


class TestTies(PayloadConflictTestBase):
    def test_a_tie_goes_to_the_program_iterated_first(self):
        """Two programs, two values, no majority. Registry order decides, which is only
        acceptable because it is the tie — any rule has to pick something."""
        plan = build_pe_input(
            self.screen,
            [fake_program("first", [FortyOneYearOld]), fake_program("second", [FortyYearOld])],
        )

        self.assertEqual(self.ages(plan.payload), {PERIOD: 41})
        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0], [1]])


class TestThreeWayDisagreement(PayloadConflictTestBase):
    def test_each_distinct_value_gets_a_request(self):
        plan = build_pe_input(
            self.screen,
            [
                fake_program("a", [FortyYearOld]),
                fake_program("b", [FortyYearOld]),
                fake_program("c", [FortyOneYearOld]),
                fake_program("d", [FortyTwoYearOld]),
            ],
        )

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0, 1], [2], [3]])
        self.assertEqual(
            [self.ages(bucket_payload(plan, bucket)) for bucket in plan.buckets],
            [{PERIOD: 40}, {PERIOD: 41}, {PERIOD: 42}],
        )
        self.assertEqual(plan.dropped_program_indexes, [])


class TestTheRequestLimit(PayloadConflictTestBase):
    def test_programs_past_the_limit_are_dropped_not_served(self):
        """Splitting is bounded: each bucket is an HTTP round trip. Past the limit the
        remaining programs get no result, which the caller reports as missing rather than
        answering them with a value their rule doesn't mean."""
        plan = build_pe_input(
            self.screen,
            [
                fake_program("a", [FortyYearOld]),
                fake_program("b", [FortyOneYearOld]),
                fake_program("c", [FortyTwoYearOld]),
            ],
            max_buckets=2,
        )

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0], [1]])
        self.assertEqual(plan.dropped_program_indexes, [2])

    def test_a_dropped_program_is_named_in_the_report(self):
        plan = build_pe_input(
            self.screen,
            [fake_program("kept", [FortyYearOld]), fake_program("dropped", [FortyOneYearOld])],
            max_buckets=1,
        )

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0]])
        self.assertEqual(plan.dropped_program_indexes, [1])
        self.assertTrue(plan.conflicts)


class TestTheConflictReport(PayloadConflictTestBase):
    def test_it_names_the_slot_and_the_programs_on_each_side(self):
        plan = build_pe_input(
            self.screen,
            [fake_program("wants_forty", [FortyYearOld]), fake_program("wants_forty_one", [FortyOneYearOld])],
        )

        self.assertEqual(len(plan.conflicts), 1)
        report = plan.conflicts[0]
        for expected in ("age", PERIOD, self.head_id, "2 distinct values", "wants_forty", "wants_forty_one"):
            self.assertIn(expected, report)

    def test_it_leaves_the_values_out(self):
        """These lines reach Sentry and the application log. The slot and the two sides say
        what disagreed; the household's own numbers stay in the payload, which is admin-only.
        """
        plan = build_pe_input(
            self.screen,
            [fake_program("wants_forty", [FortyYearOld]), fake_program("wants_forty_one", [FortyOneYearOld])],
        )

        report = plan.conflicts[0]
        # Word-boundary match, not a substring: the report names the entity as
        # people/<pk>, and a primary key like 404 contains "40". A bare
        # assertNotIn passes or fails on whatever id the sequence happened to
        # hand out, which varies with how xdist distributes the suite -- so it
        # would fail for a reason that has nothing to do with a leaked age.
        self.assertNotRegex(report, r"\b40\b")
        self.assertNotRegex(report, r"\b41\b")

    def test_an_id_containing_the_age_does_not_look_like_a_leak(self):
        """Regression: the privacy check must key on values, not on digits anywhere.

        The report names the entity as people/<pk>. A member whose pk contains 40
        -- 404, 1400, 40 itself -- used to trip the substring assertion, so the
        test failed or passed depending on what the sequence handed out, which
        shifts whenever xdist redistributes the suite.
        """
        self.head.delete()
        self.head = HouseholdMember.objects.create(id=404, screen=self.screen, relationship="headOfHousehold", age=40)
        self.head_id = str(self.head.id)

        plan = build_pe_input(
            self.screen,
            [fake_program("wants_forty", [FortyYearOld]), fake_program("wants_forty_one", [FortyOneYearOld])],
        )

        report = plan.conflicts[0]
        self.assertIn("people/404", report, "precondition: the id must be in the report")
        self.assertNotRegex(report, r"\b40\b")
        self.assertNotRegex(report, r"\b41\b")

    def test_the_privacy_check_would_catch_a_real_leak(self):
        """Guards the guard: \b40\b has to still match an age printed as a value."""
        self.assertRegex("age at 2026 for people/7: 40 vs 41", r"\b40\b")
        self.assertRegex("age at 2026 for people/7: 40 vs 41", r"\b41\b")

    def test_an_agreeing_screen_reports_nothing(self):
        plan = build_pe_input(self.screen, [fake_program("a", [FortyYearOld])])

        self.assertEqual(plan.conflicts, [])


class TestAProgramThatContradictsItself(PayloadConflictTestBase):
    """A program declaring two dependencies that write one field with different values.

    Nothing declares that today, but `pe_inputs` lists are assembled from shared dependency
    groups, so adding a group carrying `AgeDependency` to a program already listing
    `AgeAtEndOfClaimYearDependency` produces one. Partitioning cannot serve it: it loses that
    slot in every pass, is forced back in alone to keep the loop moving, and writing its
    values then raises -- which costs every PolicyEngine program on the screen its result,
    the exact failure splitting exists to prevent. So it is dropped before partitioning.
    """

    def setUp(self):
        super().setUp()
        self.plan = build_pe_input(
            self.screen,
            [
                fake_program("a", [FortyYearOld]),
                fake_program("contradicts_itself", [FortyYearOld, FortyOneYearOld]),
                fake_program("b", [FortyYearOld]),
            ],
        )

    def test_the_other_programs_are_still_served_by_one_request(self):
        self.assertEqual([bucket.program_indexes for bucket in self.plan.buckets], [[0, 2]])

    def test_it_is_dropped_and_the_reason_is_kept_apart(self):
        self.assertEqual(self.plan.dropped_program_indexes, [1])
        self.assertEqual(self.plan.self_conflicting_program_indexes, [1])

    def test_the_payload_holds_what_the_served_programs_agreed_on(self):
        self.assertEqual(self.ages(self.plan.payload), {PERIOD: 40})

    def test_it_is_named_in_the_report_as_a_surprise(self):
        self.assertTrue(any("contradicts_itself" in report for report in self.plan.conflicts))
        self.assertEqual(self.plan.unexpected_conflicts, self.plan.conflicts)

    def test_alone_on_a_screen_it_sends_nothing_rather_than_a_guess(self):
        """Its contributions are dropped with it instead of one of the two values being
        picked arbitrarily -- no program left in the request reads that slot."""
        plan = build_pe_input(self.screen, [fake_program("only", [FortyYearOld, FortyOneYearOld])])

        self.assertEqual(plan.buckets, [])
        self.assertEqual(plan.dropped_program_indexes, [0])
        self.assertNotIn("age", plan.payload["household"]["people"][self.head_id])


class TestWhichDisagreementsAreASurprise(PayloadConflictTestBase):
    """Age on the screening date against age at the end of the claim year is why splitting
    exists, and it recurs on a large share of Missouri screens. That pairing is reported as
    expected so the caller can log it instead of raising; anything else stays a surprise."""

    CLAIM_YEAR = "2030"

    def setUp(self):
        super().setUp()
        # A claim year years ahead of the screening date makes the two age bases disagree
        # whichever month the suite runs in: one is measured against 2030, the other against
        # today. Pinning the birth month instead would agree every December.
        self.head.birth_year_month = datetime.date(1961, 6, 1)
        self.head.save()

    def age_plan(self, screening_date_input, claim_year_input):
        return build_pe_input(
            self.screen,
            [
                fake_program("screening_date_age", [screening_date_input], period=self.CLAIM_YEAR),
                fake_program("claim_year_age", [claim_year_input], period=self.CLAIM_YEAR),
            ],
        )

    def test_the_two_age_bases_are_a_known_pairing(self):
        plan = self.age_plan(dependency.member.AgeDependency, dependency.member.AgeAtEndOfClaimYearDependency)

        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.unexpected_conflicts, [])

    def test_any_other_pairing_is_not(self):
        plan = self.age_plan(FortyYearOld, FortyOneYearOld)

        self.assertEqual(plan.unexpected_conflicts, plan.conflicts)
        self.assertTrue(plan.unexpected_conflicts)


class TestTaxYearDependentsAreAKnownPairing(PayloadConflictTestBase):
    """A tax credit judges dependents at the end of its tax year; a non-tax program on the same
    year judges them today. A child born after the tax year is a dependent to one and not the
    other, so the screen splits, and that pairing is expected, as the age bases are."""

    TAX_YEAR = "2020"

    def setUp(self) -> None:
        super().setUp()
        # Born after a tax year years in the past, whichever date the suite runs on.
        self.baby = HouseholdMember.objects.create(
            screen=self.screen, relationship="child", age=0, birth_year_month=datetime.date(2023, 1, 1)
        )

    def test_the_two_dependent_bases_split_and_are_expected(self) -> None:
        plan = build_pe_input(
            self.screen,
            [
                fake_program("non_tax", [dependency.member.TaxUnitDependentDependency], period=self.TAX_YEAR),
                fake_program(
                    "tax_credit", [dependency.member.TaxUnitDependentAtEndOfClaimYearDependency], period=self.TAX_YEAR
                ),
            ],
        )

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0], [1]])
        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.unexpected_conflicts, [])


class ThirtySixYearOld(Member):
    field = "age"

    def value(self) -> int:
        return 36


class ThirtySevenYearOld(Member):
    field = "age"

    def value(self) -> int:
        return 37


class Dependent(Member):
    field = "is_tax_unit_dependent"

    def value(self) -> bool:
        return True


class NotDependent(Member):
    field = "is_tax_unit_dependent"

    def value(self) -> bool:
        return False


class TestOneGroupLosingTwoSlotsTakesOneExtraRequest(PayloadConflictTestBase):
    """Tax credits disagree with today's-age programs on ``age`` and with the one program also
    sending today's dependents on ``is_tax_unit_dependent``. Outnumbered on the first, the
    credits would win the second by majority and push that program into a third request.
    Losing the wider slot takes them out of the narrower one, so two requests serve all."""

    def test_two_requests(self) -> None:
        plan = build_pe_input(
            self.screen,
            [
                fake_program("credit_a", [ThirtySixYearOld, NotDependent]),
                fake_program("credit_b", [ThirtySixYearOld, NotDependent]),
                fake_program("snap", [ThirtySevenYearOld]),
                fake_program("wic", [ThirtySevenYearOld]),
                fake_program("aca", [ThirtySevenYearOld, Dependent]),
            ],
        )

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[2, 3, 4], [0, 1]])
        self.assertEqual(plan.dropped_program_indexes, [])


class TestSchoolMealsAndCsfpIncome(PayloadConflictTestBase):
    """NSLP and CSFP both fill ``school_meal_countable_income``, under different income
    definitions. When a household has income only CSFP counts, CSFP is served by its own
    request carrying its total, and the disagreement is expected rather than a surprise."""

    def setUp(self):
        super().setUp()
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="wages", amount=1800, frequency="monthly"
        )

    def plan(self):
        return build_pe_input(
            self.screen,
            [
                fake_program("nslp", [dependency.spm.SchoolMealCountableIncomeDependency]),
                fake_program("csfp", [dependency.spm.CsfpCountableIncomeDependency]),
            ],
        )

    def income(self, payload):
        return payload["household"]["spm_units"]["spm_unit"]["school_meal_countable_income"]

    def test_agreeing_totals_share_one_request(self):
        plan = self.plan()

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0, 1]])
        self.assertEqual(self.income(plan.payload), {PERIOD: 21600})

    def test_income_only_csfp_counts_splits_csfp_out(self):
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="workersComp", amount=250, frequency="monthly"
        )

        plan = self.plan()

        self.assertEqual(len(plan.buckets), 2)
        self.assertEqual(plan.dropped_program_indexes, [])
        csfp_bucket = next(bucket for bucket in plan.buckets if 1 in bucket.program_indexes)
        self.assertEqual(self.income(bucket_payload(plan, csfp_bucket)), {PERIOD: 24600})

    def test_the_split_is_a_known_pairing(self):
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="alimony", amount=250, frequency="monthly"
        )

        plan = self.plan()

        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.unexpected_conflicts, [])


class TestSelfEmploymentWithRentalIncome(PayloadConflictTestBase):
    """NC Work First counts rental, boarder and roomer income as earned, so it sends them in
    ``self_employment_income`` while every other program sends self-employment alone. When a
    household has such income, Work First is served by its own request carrying the larger
    total, and the disagreement is expected rather than a surprise."""

    def setUp(self) -> None:
        super().setUp()
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="selfEmployment", amount=1000, frequency="monthly"
        )

    def plan(self) -> PayloadPlan:
        return build_pe_input(
            self.screen,
            [
                fake_program("nc_medicaid", [dependency.member.SelfEmploymentIncomeDependency]),
                fake_program("nc_tanf", [dependency.member.SelfEmploymentWithRentalAndBoarderIncomeDependency]),
            ],
        )

    def self_employment(self, payload: dict) -> dict:
        return payload["household"]["people"][self.head_id]["self_employment_income"]

    def test_without_rental_income_both_share_one_request(self) -> None:
        plan = self.plan()

        self.assertEqual([bucket.program_indexes for bucket in plan.buckets], [[0, 1]])
        self.assertEqual(plan.conflicts, [])
        self.assertEqual(self.self_employment(plan.payload), {PERIOD: 12000})

    def test_rental_income_splits_work_first_out_with_rent_counted(self) -> None:
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="rental", amount=500, frequency="monthly"
        )

        plan = self.plan()

        self.assertEqual(len(plan.buckets), 2)
        self.assertEqual(plan.dropped_program_indexes, [])
        other_bucket = next(bucket for bucket in plan.buckets if 0 in bucket.program_indexes)
        work_first_bucket = next(bucket for bucket in plan.buckets if 1 in bucket.program_indexes)
        self.assertEqual(self.self_employment(bucket_payload(plan, other_bucket)), {PERIOD: 12000})
        self.assertEqual(self.self_employment(bucket_payload(plan, work_first_bucket)), {PERIOD: 18000})

    def test_the_split_is_a_known_pairing(self) -> None:
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="boarder", amount=300, frequency="monthly"
        )

        plan = self.plan()

        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.unexpected_conflicts, [])


class TestCsfpNewIncomeVariablesAreVersionGated(PayloadConflictTestBase):
    """PE 2.145.6 reads CSFP income from `csfp_countable_income` (TX: `tx_dta_...`). They are
    sent from that version with the old field's value, and never below it, where an unknown
    variable would 400 the request."""

    def setUp(self):
        super().setUp()
        IncomeStream.objects.create(
            screen=self.screen, household_member=self.head, type="workersComp", amount=250, frequency="monthly"
        )

    def spm_unit(self, comparable_version):
        plan = build_pe_input(
            self.screen,
            [
                fake_program(
                    "tx_csfp",
                    [
                        dependency.spm.CsfpCountableIncomeDependency,
                        dependency.spm.CsfpCountableIncomeV2Dependency,
                        dependency.spm.TxDtaCsfpCountableIncomeDependency,
                    ],
                )
            ],
            resolved_version=("current", comparable_version),
        )
        self.assertEqual(plan.unexpected_conflicts, [])
        self.assertEqual(len(plan.buckets), 1)
        return plan.payload["household"]["spm_units"]["spm_unit"]

    def test_not_sent_below_2_145_6(self):
        unit = self.spm_unit((2, 116, 16))

        self.assertNotIn("csfp_countable_income", unit)
        self.assertNotIn("tx_dta_csfp_countable_income", unit)
        self.assertEqual(unit["school_meal_countable_income"], {PERIOD: 3000})

    def test_not_sent_when_the_version_is_unresolvable(self):
        unit = self.spm_unit(None)

        self.assertNotIn("csfp_countable_income", unit)
        self.assertNotIn("tx_dta_csfp_countable_income", unit)

    def test_sent_from_2_145_6_with_the_old_fields_value(self):
        unit = self.spm_unit((2, 145, 6))

        self.assertEqual(unit["csfp_countable_income"], {PERIOD: 3000})
        self.assertEqual(unit["tx_dta_csfp_countable_income"], {PERIOD: 3000})
        self.assertEqual(unit["school_meal_countable_income"], {PERIOD: 3000})


class TestTheWriteInvariant(PayloadConflictTestBase):
    """`_values_for` is the assertion that partitioning worked. It is unreachable through
    `build_pe_input`; a raise from it would mean the partition handed one request two values
    for one slot, which is a bug in the partition rather than a fact about the screen."""

    def test_disagreement_inside_one_bucket_raises(self):
        slot = Slot("people", self.head_id, "age", PERIOD)
        contributions = [Contribution(slot, 40, 0), Contribution(slot, 41, 1)]

        with self.assertRaises(ConflictingDependencyError) as raised:
            _values_for(contributions, [0, 1])

        self.assertEqual(raised.exception.field, "age")
        self.assertEqual({raised.exception.value_1, raised.exception.value_2}, {40, 41})
        self.assertEqual(raised.exception.period, PERIOD)
        self.assertEqual(raised.exception.member, self.head_id)

    def test_the_message_distinguishes_it_from_a_missing_dependency(self):
        error = ConflictingDependencyError("age", 1, 0, period=PERIOD, member="7")

        self.assertIn("Conflicting", str(error))
        self.assertIn("age at 2026 for member 7", str(error))


class TestPeInputStillReturnsThePayload(PayloadConflictTestBase):
    """`pe_input` is what a hundred payload tests and the spec-scenario harness call. It
    keeps returning the union payload, so splitting is invisible to callers that only ever
    send one request."""

    def test_it_returns_the_union_payload(self):
        programs = [fake_program("a", [FortyYearOld]), fake_program("b", [FortyOneYearOld])]

        self.assertEqual(pe_input(self.screen, programs), build_pe_input(self.screen, programs).payload)
