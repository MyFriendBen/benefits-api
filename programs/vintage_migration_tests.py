"""The edition-correcting migrations agree with the vintage map, and actually move the rows.

`vintage_tests.py` keeps the map coherent without touching the database. These cover the
other half: that 0179-0181 and 0220 move each program to the edition the map records, and that no
PolicyEngine CSFP calculator is left without an entry -- CO's `ede` (Everyday Eats) was, for
no reason but an abbreviation that doesn't say "csfp".
"""

import importlib

from django.apps import apps as django_apps
from django.test import SimpleTestCase, TestCase

from programs.models import FederalPoveryLimit, Program
from programs.vintage import PROGRAM_VINTAGE
from screener.models import WhiteLabel

CORRECTING_MIGRATIONS = (
    "programs.migrations.0179_correct_aca_coverage_year",
    "programs.migrations.0180_ssi_msp_csfp_current_edition",
    "programs.migrations.0181_mo_tax_credits_prior_tax_year",
    "programs.migrations.0220_co_il_ma_tax_credits_prior_tax_year",
)


def _migration(name):
    # Migration module names start with a digit, so they can only be imported by string.
    return importlib.import_module(name)


class TestCorrectionsMatchTheMap(SimpleTestCase):
    def test_every_correction_lands_on_the_recorded_edition(self):
        mismatches = []
        for name in CORRECTING_MIGRATIONS:
            for white_label, abbr, _from, to in _migration(name).CORRECTIONS:
                intent = PROGRAM_VINTAGE.get((white_label, abbr))
                if intent is None or intent.edition != to:
                    recorded = intent.edition if intent else "no entry"
                    mismatches.append(f"{name}: {white_label}/{abbr} -> {to}, map says {recorded}")

        self.assertEqual(mismatches, [], "\n  ".join(mismatches))

    def test_every_policyengine_csfp_calculator_has_a_vintage_entry(self):
        from integrations.clients.policyengine.registry import all_calculators
        from programs.programs.cross_white_label.csfp.base import CommoditySupplementalFoodProgram

        family = {
            code
            for code, cls in all_calculators.items()
            if issubclass(cls, CommoditySupplementalFoodProgram) and cls is not CommoditySupplementalFoodProgram
        }
        recorded = {abbr for _white_label, abbr in PROGRAM_VINTAGE}

        self.assertIn("ede", family, "Everyday Eats should be discovered as a CSFP calculator")
        self.assertEqual(family - recorded, set(), "CSFP calculators with no recorded edition")


class TestCsfpMigrationMovesEveryDayEats(TestCase):
    """Run 0180's forwards/backwards against real rows, matched the way it matches them."""

    def setUp(self):
        self.fpl_2025 = FederalPoveryLimit.objects.create(year="2025", period="2025")
        self.fpl_2026 = FederalPoveryLimit.objects.create(year="2026", period="2026")
        WhiteLabel.objects.create(name="Colorado", code="co", state_code="CO")
        self.migration = _migration("programs.migrations.0180_ssi_msp_csfp_current_edition")

    def _program(self, abbr, fpl):
        program = Program.objects.new_program(white_label="co", name_abbreviated=abbr)
        program.year = fpl
        program.save()
        return program

    def test_forwards_moves_ede_to_2026_and_backwards_restores_2025(self):
        ede = self._program("ede", self.fpl_2025)

        self.migration.forwards(django_apps, None)
        ede.refresh_from_db()
        self.assertEqual(ede.year.period, "2026")

        self.migration.backwards(django_apps, None)
        ede.refresh_from_db()
        self.assertEqual(ede.year.period, "2025")

    def test_forwards_leaves_ede_alone_when_it_is_not_on_2025(self):
        # Already corrected by hand, or moved somewhere unexpected: reported, not forced.
        ede = self._program("ede", self.fpl_2026)
        fpl_2024 = FederalPoveryLimit.objects.create(year="2024", period="2024")

        self.migration.forwards(django_apps, None)
        ede.refresh_from_db()
        self.assertEqual(ede.year.period, "2026")

        ede.year = fpl_2024
        ede.save()
        self.migration.forwards(django_apps, None)
        ede.refresh_from_db()
        self.assertEqual(ede.year.period, "2024")


class TestMoTaxCreditsMigrationMovesToPriorTaxYear(TestCase):
    """Run 0181's forwards/backwards against real rows."""

    def setUp(self):
        self.fpl_2025 = FederalPoveryLimit.objects.create(year="2025", period="2025")
        self.fpl_2026 = FederalPoveryLimit.objects.create(year="2026", period="2026")
        WhiteLabel.objects.create(name="Missouri", code="mo", state_code="MO")
        self.migration = _migration("programs.migrations.0181_mo_tax_credits_prior_tax_year")

    def _program(self, fpl, abbr="mo_wftc"):
        program = Program.objects.new_program(white_label="mo", name_abbreviated=abbr)
        program.year = fpl
        program.save()
        return program

    def test_forwards_moves_both_to_2025_and_backwards_restores_2026(self):
        programs = [self._program(self.fpl_2026, abbr) for abbr in ("mo_wftc", "mo_pts")]

        self.migration.forwards(django_apps, None)
        for program in programs:
            program.refresh_from_db()
            self.assertEqual(program.year.period, "2025", program.name_abbreviated)

        self.migration.backwards(django_apps, None)
        for program in programs:
            program.refresh_from_db()
            self.assertEqual(program.year.period, "2026", program.name_abbreviated)

    def test_forwards_leaves_a_later_year_alone(self):
        # Rolled forward to 2026's successor by hand before this ran: reported, not pulled back.
        # period="2026" because 2027 FPL data is not yet in _FPL_DEFAULTS; the year key is what matters.
        # bulk_create bypasses FederalPoveryLimit.save()'s validation that
        # `period` has real FPL data (MFB-564 #5): 2027 isn't in _FPL_DEFAULTS yet, same
        # reason test_bbce_fpg_vintage.py uses it.
        [fpl_2027] = FederalPoveryLimit.objects.bulk_create([FederalPoveryLimit(year="2027", period="2027")])
        wftc = self._program(fpl_2027)

        self.migration.forwards(django_apps, None)
        wftc.refresh_from_db()
        self.assertEqual(wftc.year.period, "2027")


class TestCoIlMaTaxCreditsMigrationMovesToPriorTaxYear(TestCase):
    """Run 0220's forwards/backwards against real rows."""

    def setUp(self) -> None:
        self.fpl_2024 = FederalPoveryLimit.objects.create(year="2024", period="2024")
        self.fpl_2026 = FederalPoveryLimit.objects.create(year="2026", period="2026")
        for name, code, state in (("Colorado", "co", "CO"), ("Illinois", "il", "IL"), ("Massachusetts", "ma", "MA")):
            WhiteLabel.objects.create(name=name, code=code, state_code=state)
        self.migration = _migration("programs.migrations.0220_co_il_ma_tax_credits_prior_tax_year")

    def _program(self, white_label: str, abbr: str, fpl: FederalPoveryLimit) -> Program:
        program = Program.objects.new_program(white_label=white_label, name_abbreviated=abbr)
        program.year = fpl
        program.save()
        return program

    def test_forwards_moves_every_credit_to_2026_and_backwards_restores_2024(self) -> None:
        programs = [self._program(wl, abbr, self.fpl_2024) for wl, abbr, _from, _to in self.migration.CORRECTIONS]

        self.migration.forwards(django_apps, None)
        for program in programs:
            program.refresh_from_db()
            self.assertEqual(program.year.period, "2026", program.name_abbreviated)

        self.migration.backwards(django_apps, None)
        for program in programs:
            program.refresh_from_db()
            self.assertEqual(program.year.period, "2024", program.name_abbreviated)

    def test_forwards_leaves_a_credit_on_another_year_alone(self) -> None:
        # The CO tax calculator's credits share abbreviations but are on 2025 in another white
        # label; a co credit already moved by hand is reported, not forced.
        fpl_2025 = FederalPoveryLimit.objects.create(year="2025", period="2025")
        WhiteLabel.objects.create(name="CO tax calculator", code="co_tax_calculator", state_code="CO")
        tax_calculator_coctc = self._program("co_tax_calculator", "coctc", fpl_2025)
        hand_moved = self._program("co", "coeitc", fpl_2025)

        self.migration.forwards(django_apps, None)
        tax_calculator_coctc.refresh_from_db()
        hand_moved.refresh_from_db()
        self.assertEqual(tax_calculator_coctc.year.period, "2025")
        self.assertEqual(hand_moved.year.period, "2025")
