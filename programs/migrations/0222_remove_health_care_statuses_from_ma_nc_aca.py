from django.db import migrations


# Follow-up to 0221. From taxable years beginning after December 31, 2026, the premium tax credit is
# limited to citizens, nationals and "eligible aliens": lawful permanent residents, Cuban and Haitian
# entrants, and people lawfully residing under a Compact of Free Association (P.L. 119-21 §71301,
# 26 U.S.C. 36B(e)(2)). The program-ops ACA base spec records the list a 2027 row carries:
# `citizen`, `gc_5plus`, `gc_5less`.
#
# 0221 took `refugee` and `otherWithWorkPermission` off the five PolicyEngine ACA rows, but `ma_aca`
# and `nc_aca` also carry `otherHealthCareUnder19` and `otherHealthCarePregnant`. The screener works
# those two out from the household (a member under 19, a pregnant member), and the results page
# links both to `non_citizen`, `refugee`, `otherWithWorkPermission`, `gc_5plus` and `gc_5less`
# (citizenshipFilterConfig.tsx). The page shows a program when any label on its list matches the
# household's picked status or a derived one, so a refugee or undocumented household with a child
# or a pregnant member still saw the credit in MA and NC. Confirmed on staging in MA on 2026-12-21.
#
# They are health-care-coverage labels for lawfully present and undocumented children and pregnant
# people, which suit Medicaid and CHIP, not the premium tax credit. Only these two ACA rows carry
# them; `il_aca`, `ks_aca_ptc` and `mo_aca_ptc` never did. The green-card labels `gc_18plus_no5` and
# `gc_under18_no5` stay: they only match a household that picked `gc_5less`, a green card holder.
#
# Known gap, not fixed here (same as 0221): Cuban/Haitian entrants and COFA migrants still qualify,
# but the screener has no status for them, so they stop seeing the credit until one exists.
#
# Each entry is (name_abbreviated, statuses to remove). `.remove()` on an absent status is a no-op,
# so the migration is safe on an environment where a row never carried them.
CHANGES = [
    ("ma_aca", ["otherHealthCareUnder19", "otherHealthCarePregnant"]),
    ("nc_aca", ["otherHealthCareUnder19", "otherHealthCarePregnant"]),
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
        ("programs", "0221_limit_aca_legal_statuses_to_eligible_noncitizens"),
    ]

    operations = [
        migrations.RunPython(limit_statuses, restore_statuses),
    ]
