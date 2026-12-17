"""
Add the H.R. 1 Medicaid notices for 2027 to the expansion states whose programs have no
program-ops record: a work-requirement warning, and the January 2027 limit on retroactive
coverage in three program descriptions.

These rows live only in each environment's database, so the command runs once per
environment after it deploys. It is safe to re-run: a warning that already exists and a
description that already has the new sentence are left alone.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from integrations.clients.google_translate import Translate
from programs.models import Program, WarningMessage
from translations.models import Translation, _invalidate_translation_cache

# The same state-neutral wording in every state. Each state's start date and its own
# information page are left to that state's Medicaid research.
WORK_REQUIREMENT_MESSAGE = (
    "Starting as early as January 1, 2027, some adults 19 to 64 may need to meet new work rules to get or "
    "keep Medicaid. Work, volunteering, school, job training, or enough income can count. Some people are "
    "exempt. Your state will tell you if this applies to you."
)


@dataclass(frozen=True)
class WorkRequirementWarning:
    white_label: str
    external_name: str
    programs: tuple[str, ...]


# Illinois shows expansion adults on two cards: ACA Adults, and the Medicaid card, whose
# PolicyEngine ADULT category is the same expansion group.
WORK_REQUIREMENT_WARNINGS: tuple[WorkRequirementWarning, ...] = (
    WorkRequirementWarning("co", "co_medicaid_work_requirements_2027", ("co_medicaid",)),
    WorkRequirementWarning("il", "il_medicaid_work_requirements_2027", ("il_medicaid", "il_aca_adults")),
    WorkRequirementWarning("ma", "ma_mass_health_work_requirements_2027", ("ma_mass_health",)),
    WorkRequirementWarning("mo", "mo_medicaid_work_requirements_2027", ("mo_medicaid",)),
    WorkRequirementWarning("nc", "nc_medicaid_work_requirements_2027", ("nc_medicaid",)),
    WorkRequirementWarning("wa", "wa_apple_health_medicaid_work_requirements_2027", ("wa_apple_health_medicaid",)),
)

TEMPORARY_WARNING_LABEL = "warning._show_temporary_key-"

ADULT_AND_OTHERS_LIMIT = "From January 2027, this is 1 month for some adults 19 to 64 and 2 months for everyone else."


@dataclass(frozen=True)
class SentenceInsert:
    """A sentence to add right after `anchor`, which must appear exactly once."""

    anchor: str
    sentence: str


@dataclass(frozen=True)
class DescriptionEdit:
    program: str
    english: SentenceInsert
    # Reviewed sentences for languages whose current text a person edited. Those rows keep
    # their text and get only this sentence; a hand-edited row with no entry here is left
    # unchanged and reported.
    reviewed: dict[str, SentenceInsert] = field(default_factory=dict)


# Retroactive coverage reaches back three months before applying; for applications from
# January 1, 2027 it is the month before for expansion adults and the second month before for
# everyone else (P.L. 119-21 section 71112, 42 CFR 435.915). Apple Health for Kids covers
# children, so only the two-month limit applies.
DESCRIPTION_EDITS: tuple[DescriptionEdit, ...] = (
    DescriptionEdit(
        "nc_medicaid",
        SentenceInsert(
            "You can request that your Medicaid coverage be retroactive for up to three months before the month "
            "you applied.",
            ADULT_AND_OTHERS_LIMIT,
        ),
        reviewed={
            "es": SentenceInsert(
                "Puede pedir que su cobertura de Medicaid sea retroactiva hasta tres meses antes del mes en que "
                "presentó la solicitud.",
                "A partir de enero de 2027, esto será 1 mes para algunos adultos de 19 a 64 años y 2 meses para "
                "todos los demás.",
            ),
        },
    ),
    DescriptionEdit(
        "wa_apple_health_medicaid",
        SentenceInsert("It can also cover up to three months before that.", ADULT_AND_OTHERS_LIMIT),
    ),
    DescriptionEdit(
        "wa_apple_health_for_kids",
        SentenceInsert(
            "You can also ask for coverage going back up to three months for past medical needs.",
            "From January 2027, this is 2 months.",
        ),
    ),
)


def insert_after(text: str, insert: SentenceInsert) -> str:
    """`text` with `insert.sentence` added right after its anchor sentence."""
    count = text.count(insert.anchor)
    if count != 1:
        raise CommandError(f"Expected the sentence {insert.anchor!r} once, found it {count} times.")

    return text.replace(insert.anchor, f"{insert.anchor} {insert.sentence}", 1)


def target_languages() -> list[str]:
    return [lang["code"] for lang in settings.PARLER_LANGUAGES[None] if lang["code"] != settings.LANGUAGE_CODE]


def language_text(translation: Translation, lang: str) -> tuple[str, bool] | None:
    """The row's text and whether a person edited it, or None when the language has no row."""
    row = translation.translations.filter(language_code=lang).first()
    if row is None:
        return None

    return row.text, row.edited


@dataclass
class DescriptionPlan:
    edit: DescriptionEdit
    translation: Translation
    english: str
    # Hand-edited languages: their new text, or None when there is no reviewed sentence.
    reviewed: dict[str, str | None]


class Command(BaseCommand):
    help = """
    Add the 2027 Medicaid work-requirement warning in CO, IL, MA, MO, NC and WA, and the January
    2027 retroactive-coverage limit to the NC Medicaid, Apple Health and Apple Health for Kids
    descriptions, auto-translated into every language. Hand-edited translations are kept.

    Run with --dry-run first. Everything is written in one transaction, so a failure part way
    leaves the database unchanged.
    """

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without writing anything or calling the translation API.",
        )

    def handle(self, *args: str, **options: bool) -> None:
        dry_run = options["dry_run"]

        # Every check runs before anything is written, so a dry run fails exactly where a real
        # run would.
        warnings = self._plan_warnings()
        descriptions = self._plan_descriptions()

        if not warnings and not descriptions:
            self.stdout.write(self.style.SUCCESS("Nothing to do: every notice is already in place."))
            return

        if dry_run:
            self.stdout.write(self.style.NOTICE("\nDry run: nothing written, no translation API calls made."))
            return

        with transaction.atomic():
            self._apply(warnings, descriptions)

        _invalidate_translation_cache()
        self.stdout.write(self.style.SUCCESS("\nDone."))

    def _plan_warnings(self) -> list[tuple[WorkRequirementWarning, list[Program]]]:
        # `new_warning` gets-or-creates its translations under a temporary label before renaming
        # them, so a leftover row with that label would be reused, and if another warning still
        # points at it, that warning's text would be overwritten.
        leftover = list(
            Translation.objects.filter(label__startswith=TEMPORARY_WARNING_LABEL).values_list("label", flat=True)
        )
        if leftover:
            raise CommandError(f"Leftover temporary warning translations would be reused: {', '.join(leftover)}")

        planned = []
        for warning in WORK_REQUIREMENT_WARNINGS:
            programs = []
            for external_name in warning.programs:
                program = Program.objects.filter(external_name=external_name).select_related("white_label").first()
                if program is None:
                    raise CommandError(f"Program {external_name!r} doesn't exist.")
                if program.white_label.code != warning.white_label:
                    raise CommandError(
                        f"Program {external_name!r} is in white label {program.white_label.code!r}, "
                        f"not {warning.white_label!r}."
                    )
                programs.append(program)

            if WarningMessage.objects.filter(external_name=warning.external_name).exists():
                self.stdout.write(f"  = warning {warning.external_name} already exists")
                continue

            self.stdout.write(
                self.style.SUCCESS(f"  + warning {warning.external_name} on {', '.join(warning.programs)}")
            )
            planned.append((warning, programs))

        return planned

    def _plan_descriptions(self) -> list[DescriptionPlan]:
        planned = []
        for edit in DESCRIPTION_EDITS:
            program = Program.objects.filter(external_name=edit.program).select_related("description").first()
            if program is None:
                raise CommandError(f"Program {edit.program!r} doesn't exist.")

            translation = program.description
            current = language_text(translation, settings.LANGUAGE_CODE)
            english = current[0] if current else ""
            if edit.english.sentence in english:
                self.stdout.write(f"  = {edit.program} description already has the January 2027 sentence")
                continue

            new_english = insert_after(english, edit.english)

            reviewed: dict[str, str | None] = {}
            for lang in target_languages():
                existing = language_text(translation, lang)
                if existing is None or not existing[1] or not existing[0]:
                    continue

                insert = edit.reviewed.get(lang)
                reviewed[lang] = insert_after(existing[0], insert) if insert else None

            self.stdout.write(self.style.WARNING(f"  ~ {edit.program} description ({translation.label})"))
            for lang, text in reviewed.items():
                if text is None:
                    self.stdout.write(
                        self.style.WARNING(f"      [{lang}] edited by hand, no reviewed sentence: left unchanged")
                    )
                else:
                    self.stdout.write(f"      [{lang}] edited by hand: keeps its text, gets the reviewed sentence")

            planned.append(DescriptionPlan(edit, translation, new_english, reviewed))

        return planned

    def _apply(
        self,
        warnings: list[tuple[WorkRequirementWarning, list[Program]]],
        descriptions: list[DescriptionPlan],
    ) -> None:
        # Each translation object paired with the English it should be machine-translated from,
        # and the languages to leave alone.
        to_translate: list[tuple[Translation, str, set[str]]] = []

        for warning, programs in warnings:
            created = WarningMessage.objects.new_warning(warning.white_label, "_show", warning.external_name)
            created.programs.set(programs)
            Translation.objects.edit_translation_by_id(
                created.message.id, settings.LANGUAGE_CODE, WORK_REQUIREMENT_MESSAGE
            )
            to_translate.append((created.message, WORK_REQUIREMENT_MESSAGE, set()))

        for plan in descriptions:
            Translation.objects.edit_translation_by_id(plan.translation.id, settings.LANGUAGE_CODE, plan.english)
            for lang, text in plan.reviewed.items():
                if text is not None:
                    Translation.objects.edit_translation_by_id(plan.translation.id, lang, text)
            to_translate.append((plan.translation, plan.english, set(plan.reviewed)))

        texts = sorted({text for _, text, _ in to_translate})
        try:
            results = Translate().bulk_translate(["__all__"], texts, strict=False)
        except Exception as e:
            raise CommandError(f"Translation API call failed; nothing was written. Re-run to retry. Error: {e}")

        written = 0
        for translation, text, skip in to_translate:
            translated = results.get(text, {})
            for lang in target_languages():
                if lang in skip:
                    continue
                if lang in translated:
                    Translation.objects.edit_translation_by_id(translation.id, lang, translated[lang], manual=False)
                    written += 1
                    continue

                # A blank row is served as empty text, not as an English fallback, so a
                # language the translation left out loses its row. An old description row
                # also goes: it still promises three months with no limit.
                self.stdout.write(self.style.WARNING(f"  ! {translation.label} [{lang}] not translated: English shown"))
                translation.translations.filter(language_code=lang).delete()

        self.stdout.write(f"\nWrote {written} machine-translated row(s).")
