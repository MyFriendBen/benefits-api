from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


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
# people, which suit Medicaid and CHIP, not the premium tax credit.
#
# Prod `ma_aca` and `nc_aca` also still carried `refugee` and `otherWithWorkPermission` (staging had
# been cleaned up), and prod `nc_aca` carried `lawfulHealthCareUnder19` and `lawfulHealthCarePregnant`,
# so removing a named pair would leave the gap open. Instead this narrows each row to an allowlist:
# every status outside ALLOWED_STATUSES comes off, whatever it is. The green-card labels
# `gc_18plus_no5` and `gc_under18_no5` stay: they only match a household that picked `gc_5less`, a
# green card holder.
#
# Known gap, not fixed here (same as 0221): Cuban/Haitian entrants and COFA migrants still qualify,
# but the screener has no status for them, so they stop seeing the credit until one exists.
#
# The reverse is a no-op: the forward step does not record what it removed, and what it removed is the
# state this change corrects.
ROWS = ("ma_aca", "nc_aca")
ALLOWED_STATUSES = frozenset({"citizen", "gc_5plus", "gc_5less", "gc_18plus_no5", "gc_under18_no5"})


def limit_statuses(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    Program = apps.get_model("programs", "Program")

    for name in ROWS:
        programs = Program.objects.filter(name_abbreviated=name)
        if not programs:
            print(f"⏭️  {name}: no such program in this environment")
        for program in programs:
            excess = list(program.legal_status_required.exclude(status__in=ALLOWED_STATUSES))
            program.legal_status_required.remove(*excess)
            removed = sorted({status.status for status in excess})
            print(f"✅ {program.white_label.code}/{name}: removed {removed or 'nothing (already narrowed)'}")


class Migration(migrations.Migration):
    dependencies = [
        ("programs", "0221_limit_aca_legal_statuses_to_eligible_noncitizens"),
    ]

    operations = [
        migrations.RunPython(limit_statuses, migrations.RunPython.noop),
    ]
