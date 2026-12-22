from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

# Programs moving onto the prior tax year, as (white_label code, abbreviation, from, to).
#
# For a tax credit `Program.year` is the tax year being claimed: the calendar year just ended,
# rolling over on January 1. These Colorado, Illinois and Massachusetts credits were still on
# 2024, two years behind once January comes. They move straight to 2026, the prior tax year
# from January 1, 2027, since values due on January 1 may ship before it. The prior-tax-year
# warning stays hidden on them until then.
#
# PolicyEngine computes every one of them. At 2026 it pays no Colorado Family Affordability
# Tax Credit (C.R.S. 39-22-130(6)(f): the revenue adjustment factor falls below 3%, so the
# credit is unavailable), and the Colorado EITC drops from 50% to 25% of the federal credit.
#
# The CO tax calculator's credits are on 2025 and roll to 2026 with every other 2025 tax
# program in January. KS and WA credits are already on 2026.
CORRECTIONS = [
    ("co", "coctc", "2024", "2026"),
    ("co", "coeitc", "2024", "2026"),
    ("co", "co_expanded_eitc", "2024", "2026"),
    ("co", "fatc", "2024", "2026"),
    ("il", "il_ctc", "2024", "2026"),
    ("il", "il_eitc", "2024", "2026"),
    ("ma", "ma_cfc", "2024", "2026"),
    ("ma", "ma_maeitc", "2024", "2026"),
]


def _repoint(apps: StateApps, corrections: list[tuple[str, str, str]], to_period: str) -> None:
    """Move each program onto the FederalPoveryLimit row for `to_period`.

    Matched on (white label, abbreviation) rather than primary key, since ids differ by
    environment. A row not on its expected period is reported and left alone. The target row
    is required only once something needs moving: migrations also run against an empty
    database, where programs and FederalPoveryLimit rows both arrive through config imports.
    """
    Program = apps.get_model("programs", "Program")
    FederalPoveryLimit = apps.get_model("programs", "FederalPoveryLimit")

    pending = []
    for white_label, abbr, expected in corrections:
        program = (
            Program.objects.filter(white_label__code=white_label, name_abbreviated=abbr)
            .select_related("year")
            .first()
        )

        if program is None:
            print(f"  {white_label}/{abbr}: not in this environment, skipping")
            continue

        current = program.year.period if program.year else None
        if current != expected:
            print(f"  {white_label}/{abbr}: on {current!r}, expected {expected!r} — leaving it alone")
            continue

        pending.append((white_label, abbr, expected, program.pk))

    if not pending:
        print("  nothing to move")
        return

    # Matched on year AND period: production carries a row whose year label and period differ.
    target = FederalPoveryLimit.objects.filter(year=to_period, period=to_period).first()
    if target is None:
        raise RuntimeError(
            f"{len(pending)} program(s) need moving to {to_period!r}, but no FederalPoveryLimit "
            f"row has year=period={to_period!r}. Create it first."
        )

    for white_label, abbr, expected, pk in pending:
        # update() rather than save(): the historical Program model carries no parler metadata.
        Program.objects.filter(pk=pk).update(year=target)
        print(f"  {white_label}/{abbr}: {expected} -> {to_period}")


def forwards(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    print("Moving the CO, IL and MA tax credits onto the prior tax year:")
    _repoint(apps, [(wl, abbr, frm) for wl, abbr, frm, _to in CORRECTIONS], to_period="2026")


def backwards(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    print("Reverting the CO, IL and MA tax credits:")
    _repoint(apps, [(wl, abbr, to) for wl, abbr, _frm, to in CORRECTIONS], to_period="2024")


class Migration(migrations.Migration):
    dependencies = [
        ("programs", "0219_add_reentry_resources_category"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
