"""
Guard on the immigration labels of the PolicyEngine ACA rows that have a config in the repo.

From tax year 2027 the premium tax credit is limited to citizens, lawful permanent residents,
Cuban/Haitian entrants and COFA migrants (P.L. 119-21 §71301), so `refugee` and
`otherWithWorkPermission` must not come back. The importer applies `legal_status_required` with
`.add()`, so a config that still declares them re-adds them on any fresh environment. The same
rows are narrowed in live databases by migration 0221.
"""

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
