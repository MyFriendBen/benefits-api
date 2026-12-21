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

import importlib.util
from pathlib import Path

from django.test import SimpleTestCase

from programs.management.commands.tests.test_five_year_bar_legal_statuses import load_program

ACA_PROGRAMS_WITH_CONFIG = ("ks_aca_ptc", "mo_aca_ptc", "tx_aca")


class AcaLegalStatusesTest(SimpleTestCase):
    def test_no_aca_config_declares_a_status_h_r_1_excludes(self) -> None:
        for name in ACA_PROGRAMS_WITH_CONFIG:
            with self.subTest(program=name):
                declared = set(load_program(name)["program"]["legal_status_required"])
                self.assertFalse(declared & {"refugee", "otherWithWorkPermission", "non_citizen"}, declared)

    def test_kansas_and_missouri_declare_the_2027_list(self) -> None:
        for name in ("ks_aca_ptc", "mo_aca_ptc"):
            with self.subTest(program=name):
                declared = set(load_program(name)["program"]["legal_status_required"])
                self.assertEqual(declared, {"citizen", "gc_5plus", "gc_5less"})


def _migration(number: str, name: str):
    path = Path(__file__).resolve().parents[3] / "migrations" / f"{number}_{name}.py"
    spec = importlib.util.spec_from_file_location(f"m{number}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AcaMigrationsCoverEveryExcludedStatusTest(SimpleTestCase):
    """
    The PolicyEngine ACA rows without a config are narrowed only by migration. The results page
    shows a program when any label on its list matches the household's picked or derived status,
    so one leftover label is enough to show the credit to a household H.R. 1 excludes. 0222 exists
    because `otherHealthCareUnder19` and `otherHealthCarePregnant` were missed by 0221.
    """

    ROWS = ("il_aca", "ks_aca_ptc", "ma_aca", "mo_aca_ptc", "nc_aca")
    # Statuses H.R. 1 excludes from 2027: the user-picked ones, and the derived health-care ones the
    # results page links to them.
    EXCLUDED = {
        "refugee",
        "otherWithWorkPermission",
        "non_citizen",
        "otherHealthCareUnder19",
        "otherHealthCarePregnant",
    }

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.m0221 = _migration("0221", "limit_aca_legal_statuses_to_eligible_noncitizens")
        cls.m0222 = _migration("0222", "remove_health_care_statuses_from_ma_nc_aca")

    def _removed(self) -> dict[str, set[str]]:
        removed: dict[str, set[str]] = {}
        for migration in (self.m0221, self.m0222):
            for name, statuses in migration.CHANGES:
                removed.setdefault(name, set()).update(statuses)
        return removed

    def test_ma_and_nc_lose_the_derived_health_care_labels(self) -> None:
        removed = self._removed()
        for name in ("ma_aca", "nc_aca"):
            with self.subTest(program=name):
                self.assertTrue({"otherHealthCareUnder19", "otherHealthCarePregnant"} <= removed[name])

    def test_every_pe_aca_row_drops_refugee(self) -> None:
        removed = self._removed()
        for name in self.ROWS:
            with self.subTest(program=name):
                self.assertIn("refugee", removed.get(name, set()))

    def test_every_row_but_il_drops_other_with_work_permission(self) -> None:
        removed = self._removed()
        for name in self.ROWS:
            if name == "il_aca":  # never carried it
                continue
            with self.subTest(program=name):
                self.assertIn("otherWithWorkPermission", removed.get(name, set()))

    def test_migrations_remove_only_excluded_statuses(self) -> None:
        for number, migration in (("0221", self.m0221), ("0222", self.m0222)):
            for name, statuses in migration.CHANGES:
                with self.subTest(migration=number, program=name):
                    self.assertTrue(set(statuses) <= self.EXCLUDED, statuses)

    def test_0222_runs_after_0221(self) -> None:
        self.assertIn(
            ("programs", "0221_limit_aca_legal_statuses_to_eligible_noncitizens"),
            self.m0222.Migration.dependencies,
        )
