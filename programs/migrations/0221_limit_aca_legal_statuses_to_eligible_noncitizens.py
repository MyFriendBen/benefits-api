from django.db import migrations


# From taxable years beginning after December 31, 2026, the premium tax credit is limited to citizens,
# nationals and "eligible aliens": lawful permanent residents, Cuban and Haitian entrants, and people
# lawfully residing under a Compact of Free Association (P.L. 119-21 §71301, 26 U.S.C. 36B(e)(2)).
# Refugees, asylees and other lawfully present immigrants no longer qualify. The program-ops ACA base
# spec records the rule (`immigration_status`) and the list a 2027 row carries: `citizen`, `gc_5plus`,
# `gc_5less`.
#
# These five rows are the PolicyEngine ACA programs still offering the credit to those groups. tx_aca
# and nj_aca_ptc already match. Screenings from November 1 are for 2027 coverage, so the limit applies
# to everyone these rows serve. The rows themselves are still on the 2026 PolicyEngine period; moving
# them to 2027 is separate work that waits on the 2027 poverty guidelines.
#
# `il_aca` never carried `otherWithWorkPermission`, so only `refugee` comes off it.
#
# Known gap, not fixed here: Cuban/Haitian entrants and COFA migrants still qualify, but the screener
# has no status for them. The only one they can pick is `otherWithWorkPermission`, which has to come
# off because it also holds the groups the law now excludes (TPS, asylees, parolees, DACA). So these
# two groups stop seeing the credit. Closing it needs a new screener status (`cuban_haitian_cofa_status`
# in the program-ops ACA base spec). The note is for developers; no program description changes.
#
# `ks_aca_ptc_initial_config.json` and `mo_aca_ptc_initial_config.json` drop the same statuses and have
# to: the importer applies `legal_status_required` with `.add()`, so a config still declaring them would
# re-add them on a fresh environment. `il_aca`, `ma_aca` and `nc_aca` have no config in the repo.
#
# Each entry is (name_abbreviated, statuses to remove). `.remove()` on an absent status is a no-op.
CHANGES = [
    ("il_aca", ["refugee"]),
    ("ks_aca_ptc", ["refugee", "otherWithWorkPermission"]),
    ("ma_aca", ["refugee", "otherWithWorkPermission"]),
    ("mo_aca_ptc", ["refugee", "otherWithWorkPermission"]),
    ("nc_aca", ["refugee", "otherWithWorkPermission"]),
]


def limit_statuses(apps, schema_editor) -> None:
    Program = apps.get_model("programs", "Program")

    for name, statuses in CHANGES:
        programs = Program.objects.filter(name_abbreviated=name)
        if not programs:
            print(f"⏭️  {name}: no such program in this environment")
        for program in programs:
            held = list(program.legal_status_required.filter(status__in=statuses))
            program.legal_status_required.remove(*held)
            removed = sorted({status.status for status in held})
            print(f"✅ {program.white_label.code}/{name}: removed {removed or 'nothing (already absent)'}")


def restore_statuses(apps, schema_editor) -> None:
    # Adds back every status in CHANGES, including one a row may not have held before the forward
    # migration (the forward step does not record what it removed).
    Program = apps.get_model("programs", "Program")
    LegalStatus = apps.get_model("programs", "LegalStatus")

    for name, statuses in CHANGES:
        for program in Program.objects.filter(name_abbreviated=name):
            # `status` has no unique constraint, so take the first row rather than `.get()`.
            for status in statuses:
                legal_status = LegalStatus.objects.filter(status=status).first()
                if legal_status is not None:
                    program.legal_status_required.add(legal_status)
            print(f"⏪ {program.white_label.code}/{name}: restored {statuses}")


class Migration(migrations.Migration):
    dependencies = [
        ("programs", "0220_co_il_ma_tax_credits_prior_tax_year"),
    ]

    operations = [
        migrations.RunPython(limit_statuses, restore_statuses),
    ]
