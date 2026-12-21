"""
Guard on the immigration labels of the PolicyEngine ACA rows that have a config in the repo.

From tax year 2027 the premium tax credit is limited to citizens, lawful permanent residents,
Cuban/Haitian entrants and COFA migrants (P.L. 119-21 §71301), so `refugee` and
`otherWithWorkPermission` must not come back. The importer applies `legal_status_required` with
`.add()`, so a config that still declares them re-adds them on any fresh environment. The same
rows are narrowed in live databases by migrations 0221 and 0222.

`ma_aca`, `nc_aca` and `il_aca` have no config, so the migrations are their only declaration and
the migration tests below assert against those.
"""

from importlib import import_module

from django.apps import apps as global_apps
from django.test import SimpleTestCase, TestCase

from programs.management.commands.tests.test_five_year_bar_legal_statuses import load_program
from programs.models import LegalStatus, Program
from screener.models import WhiteLabel

ACA_PROGRAMS_WITH_CONFIG = ("ks_aca_ptc", "mo_aca_ptc", "tx_aca")
# Statuses H.R. 1 excludes from 2027: the user-picked ones, and the derived health-care ones the
# results page links to them.
EXCLUDED_STATUSES = {
    "refugee",
    "otherWithWorkPermission",
    "non_citizen",
    "otherHealthCareUnder19",
    "otherHealthCarePregnant",
    "lawfulHealthCareUnder19",
    "lawfulHealthCarePregnant",
    "otherHealthCareUnder21",
}


class AcaLegalStatusesTest(SimpleTestCase):
    def test_no_aca_config_declares_a_status_h_r_1_excludes(self) -> None:
        for name in ACA_PROGRAMS_WITH_CONFIG:
            with self.subTest(program=name):
                declared = set(load_program(name)["program"]["legal_status_required"])
                self.assertFalse(declared & EXCLUDED_STATUSES, declared)

    def test_kansas_and_missouri_declare_the_2027_list(self) -> None:
        for name in ("ks_aca_ptc", "mo_aca_ptc"):
            with self.subTest(program=name):
                declared = set(load_program(name)["program"]["legal_status_required"])
                self.assertEqual(declared, {"citizen", "gc_5plus", "gc_5less"})


class Migration0222LimitsStatusesTest(TestCase):
    """Covers migration 0222's RunPython, which --nomigrations skips."""

    ALLOWED = {"citizen", "gc_5plus", "gc_5less", "gc_18plus_no5", "gc_under18_no5"}

    def setUp(self) -> None:
        self.migration = import_module("programs.migrations.0222_remove_health_care_statuses_from_ma_nc_aca")
        self.ma = WhiteLabel.objects.create(name="Massachusetts", code="ma", state_code="MA")
        self.nc = WhiteLabel.objects.create(name="North Carolina", code="nc", state_code="NC")

    def _program(self, white_label: WhiteLabel, name: str, statuses: set[str]) -> Program:
        program = Program.objects.new_program(white_label.code, name)
        program.legal_status_required.set([LegalStatus.for_label(s) for s in statuses])
        return program

    def _held(self, program: Program) -> set[str]:
        return set(program.legal_status_required.values_list("status", flat=True))

    def test_the_allowed_list_matches_the_migration(self) -> None:
        self.assertEqual(set(self.migration.ALLOWED_STATUSES), self.ALLOWED)
        self.assertFalse(self.ALLOWED & EXCLUDED_STATUSES)

    def test_narrows_rows_to_the_allowed_list(self) -> None:
        ma = self._program(self.ma, "ma_aca", self.ALLOWED - {"gc_5less"} | EXCLUDED_STATUSES)
        nc = self._program(self.nc, "nc_aca", self.ALLOWED | EXCLUDED_STATUSES)

        self.migration.limit_statuses(global_apps, None)

        self.assertEqual(self._held(ma), self.ALLOWED - {"gc_5less"})
        self.assertEqual(self._held(nc), self.ALLOWED)

    def test_does_not_add_statuses_a_row_lacked(self) -> None:
        nc = self._program(self.nc, "nc_aca", {"citizen", "refugee"})

        self.migration.limit_statuses(global_apps, None)

        self.assertEqual(self._held(nc), {"citizen"})

    def test_second_run_changes_nothing(self) -> None:
        nc = self._program(self.nc, "nc_aca", self.ALLOWED | EXCLUDED_STATUSES)
        self.migration.limit_statuses(global_apps, None)

        self.migration.limit_statuses(global_apps, None)

        self.assertEqual(self._held(nc), self.ALLOWED)

    def test_leaves_other_programs_alone(self) -> None:
        other = self._program(self.nc, "tx_aca", {"citizen", "refugee"})

        self.migration.limit_statuses(global_apps, None)

        self.assertEqual(self._held(other), {"citizen", "refugee"})

    def test_missing_programs_are_skipped(self) -> None:
        self.migration.limit_statuses(global_apps, None)  # no ma_aca or nc_aca: must not raise
