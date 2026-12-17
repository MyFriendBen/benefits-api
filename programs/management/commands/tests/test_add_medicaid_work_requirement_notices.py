from io import StringIO
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from programs.management.commands.add_medicaid_work_requirement_notices import (
    DESCRIPTION_EDITS,
    WORK_REQUIREMENT_MESSAGE,
    WORK_REQUIREMENT_WARNINGS,
)
from programs.models import Program, WarningMessage
from programs.programs.testing_fixtures.households import make_white_label
from translations.models import Translation

COMMAND = "add_medicaid_work_requirement_notices"
TRANSLATE = "programs.management.commands.add_medicaid_work_requirement_notices.Translate"

OTHER_LANGUAGES = [lang["code"] for lang in settings.PARLER_LANGUAGES[None] if lang["code"] != settings.LANGUAGE_CODE]

NC_DESCRIPTION = (
    "Free or low-cost public health insurance. You can request that your Medicaid coverage be retroactive for up "
    "to three months before the month you applied. If you receive North Carolina Medicaid, you will have to enroll."
)
NC_SPANISH = (
    "Seguro de salud público gratuito o de bajo costo. Puede pedir que su cobertura de Medicaid sea retroactiva "
    "hasta tres meses antes del mes en que presentó la solicitud. Si recibe Medicaid de Carolina del Norte, "
    "deberá inscribirse."
)
WA_DESCRIPTION = (
    "Coverage starts the first day of the month you applied. It can also cover up to three months before that."
)
WA_KIDS_DESCRIPTION = (
    "There is no limit on savings. You can also ask for coverage going back up to three months for past medical "
    "needs.\n\nYou can apply in several ways."
)

DESCRIPTIONS = {
    "nc_medicaid": NC_DESCRIPTION,
    "wa_apple_health_medicaid": WA_DESCRIPTION,
    "wa_apple_health_for_kids": WA_KIDS_DESCRIPTION,
}


def fake_translate() -> MagicMock:
    """A Translate whose bulk_translate returns "[lang] <text>" for every language."""
    translate = MagicMock()
    translate.bulk_translate.side_effect = lambda langs, texts, strict=True: {
        text: {lang: f"[{lang}] {text}" for lang in OTHER_LANGUAGES} for text in texts
    }
    return translate


def text_of(translation: Translation, lang: str) -> str | None:
    row = translation.translations.filter(language_code=lang).first()
    return None if row is None else row.text


def make_programs() -> dict[str, Program]:
    """Every program the command touches, with the descriptions it edits."""
    programs = {}
    names = {name for warning in WORK_REQUIREMENT_WARNINGS for name in warning.programs}
    names |= {edit.program for edit in DESCRIPTION_EDITS}
    for name in sorted(names):
        white_label = name.split("_")[0]
        make_white_label(white_label, white_label.upper())
        program = Program.objects.new_program(white_label=white_label, name_abbreviated=name, external_name=name)
        if name in DESCRIPTIONS:
            Translation.objects.edit_translation_by_id(
                program.description.id, settings.LANGUAGE_CODE, DESCRIPTIONS[name]
            )
            for lang in OTHER_LANGUAGES:
                Translation.objects.edit_translation_by_id(
                    program.description.id, lang, f"old {lang} description", manual=False
                )
        programs[name] = program
    return programs


class AddMedicaidWorkRequirementNoticesTest(TestCase):
    def setUp(self) -> None:
        self.programs = make_programs()

        # NC's Spanish description was edited by hand.
        Translation.objects.edit_translation_by_id(self.programs["nc_medicaid"].description.id, "es", NC_SPANISH)

    def run_command(self, *args: str) -> str:
        out = StringIO()
        call_command(COMMAND, *args, stdout=out)
        return out.getvalue()

    def description(self, name: str) -> Translation:
        return Program.objects.get(external_name=name).description

    @patch(TRANSLATE)
    def test_adds_one_warning_per_state_on_its_programs(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()

        self.run_command()

        for expected in WORK_REQUIREMENT_WARNINGS:
            warning = WarningMessage.objects.get(external_name=expected.external_name)
            self.assertEqual(warning.white_label.code, expected.white_label)
            self.assertEqual(warning.calculator, "_show")
            self.assertEqual(
                sorted(warning.programs.values_list("external_name", flat=True)), sorted(expected.programs)
            )
            self.assertEqual(text_of(warning.message, settings.LANGUAGE_CODE), WORK_REQUIREMENT_MESSAGE)
            self.assertEqual(text_of(warning.message, "es"), f"[es] {WORK_REQUIREMENT_MESSAGE}")
            self.assertEqual(text_of(warning.link_url, settings.LANGUAGE_CODE), "")

    @patch(TRANSLATE)
    def test_illinois_warning_is_on_both_medicaid_cards(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()

        self.run_command()

        warning = WarningMessage.objects.get(external_name="il_medicaid_work_requirements_2027")
        self.assertEqual(
            sorted(warning.programs.values_list("external_name", flat=True)), ["il_aca_adults", "il_medicaid"]
        )

    @patch(TRANSLATE)
    def test_adds_the_january_2027_sentence_after_the_three_month_sentence(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()

        self.run_command()

        self.assertEqual(
            text_of(self.description("nc_medicaid"), settings.LANGUAGE_CODE),
            "Free or low-cost public health insurance. You can request that your Medicaid coverage be retroactive "
            "for up to three months before the month you applied. From January 2027, this is 1 month for some "
            "adults 19 to 64 and 2 months for everyone else. If you receive North Carolina Medicaid, you will have "
            "to enroll.",
        )
        self.assertEqual(
            text_of(self.description("wa_apple_health_medicaid"), settings.LANGUAGE_CODE),
            "Coverage starts the first day of the month you applied. It can also cover up to three months before "
            "that. From January 2027, this is 1 month for some adults 19 to 64 and 2 months for everyone else.",
        )
        self.assertEqual(
            text_of(self.description("wa_apple_health_for_kids"), settings.LANGUAGE_CODE),
            "There is no limit on savings. You can also ask for coverage going back up to three months for past "
            "medical needs. From January 2027, this is 2 months.\n\nYou can apply in several ways.",
        )

    @patch(TRANSLATE)
    def test_machine_translates_languages_nobody_edited(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()

        self.run_command()

        wa = self.description("wa_apple_health_medicaid")
        english = text_of(wa, settings.LANGUAGE_CODE)
        for lang in OTHER_LANGUAGES:
            self.assertEqual(text_of(wa, lang), f"[{lang}] {english}")

    @patch(TRANSLATE)
    def test_keeps_a_hand_edited_translation_and_adds_the_reviewed_sentence(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()

        self.run_command()

        nc = self.description("nc_medicaid")
        self.assertEqual(
            text_of(nc, "es"),
            "Seguro de salud público gratuito o de bajo costo. Puede pedir que su cobertura de Medicaid sea "
            "retroactiva hasta tres meses antes del mes en que presentó la solicitud. A partir de enero de 2027, "
            "esto será 1 mes para algunos adultos de 19 a 64 años y 2 meses para todos los demás. Si recibe "
            "Medicaid de Carolina del Norte, deberá inscribirse.",
        )
        self.assertTrue(nc.translations.get(language_code="es").edited)
        self.assertEqual(text_of(nc, "vi"), f"[vi] {text_of(nc, settings.LANGUAGE_CODE)}")

    @patch(TRANSLATE)
    def test_leaves_a_hand_edited_translation_without_a_reviewed_sentence_unchanged(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()
        wa = self.description("wa_apple_health_medicaid")
        Translation.objects.edit_translation_by_id(wa.id, "fr", "texte révisé")

        out = self.run_command()

        self.assertEqual(text_of(wa, "fr"), "texte révisé")
        self.assertIn("[fr] edited by hand, no reviewed sentence: left unchanged", out)

    @patch(TRANSLATE)
    def test_a_language_left_out_of_the_translation_falls_back_to_english(self, translate: MagicMock) -> None:
        def without_arabic(langs: list[str], texts: list[str], strict: bool = True) -> dict[str, dict[str, str]]:
            return {text: {lang: f"[{lang}] {text}" for lang in OTHER_LANGUAGES if lang != "ar"} for text in texts}

        translate.return_value.bulk_translate.side_effect = without_arabic

        self.run_command()

        self.assertIsNone(text_of(self.description("wa_apple_health_medicaid"), "ar"))
        warning = WarningMessage.objects.get(external_name="co_medicaid_work_requirements_2027")
        self.assertIsNone(text_of(warning.message, "ar"))

    @patch(TRANSLATE)
    def test_running_again_changes_nothing(self, translate: MagicMock) -> None:
        translate.return_value = fake_translate()
        self.run_command()
        before = text_of(self.description("nc_medicaid"), settings.LANGUAGE_CODE)

        out = self.run_command()

        self.assertIn("Nothing to do", out)
        self.assertEqual(translate.return_value.bulk_translate.call_count, 1)
        self.assertEqual(WarningMessage.objects.filter(external_name__endswith="_work_requirements_2027").count(), 6)
        self.assertEqual(text_of(self.description("nc_medicaid"), settings.LANGUAGE_CODE), before)

    @patch(TRANSLATE)
    def test_dry_run_writes_nothing(self, translate: MagicMock) -> None:
        out = self.run_command("--dry-run")

        self.assertIn("+ warning co_medicaid_work_requirements_2027 on co_medicaid", out)
        self.assertIn("[es] edited by hand: keeps its text, gets the reviewed sentence", out)
        self.assertFalse(WarningMessage.objects.exists())
        self.assertEqual(text_of(self.description("nc_medicaid"), settings.LANGUAGE_CODE), NC_DESCRIPTION)
        translate.assert_not_called()

    @patch(TRANSLATE)
    def test_stops_before_writing_when_a_description_lost_its_sentence(self, translate: MagicMock) -> None:
        Translation.objects.edit_translation_by_id(
            self.description("wa_apple_health_for_kids").id, settings.LANGUAGE_CODE, "Rewritten description."
        )

        with self.assertRaisesMessage(CommandError, "found it 0 times"):
            self.run_command()

        self.assertFalse(WarningMessage.objects.exists())
        translate.assert_not_called()

    @patch(TRANSLATE)
    def test_stops_when_a_leftover_temporary_warning_label_would_be_reused(self, translate: MagicMock) -> None:
        Translation.objects.add_translation("warning._show_temporary_key-message", "Another warning's text")

        with self.assertRaisesMessage(CommandError, "warning._show_temporary_key-message"):
            self.run_command()

        self.assertFalse(WarningMessage.objects.exists())
        translate.assert_not_called()

    @patch(TRANSLATE)
    def test_stops_when_a_program_is_missing(self, translate: MagicMock) -> None:
        self.programs["mo_medicaid"].delete()

        with self.assertRaisesMessage(CommandError, "Program 'mo_medicaid' doesn't exist."):
            self.run_command()

        self.assertFalse(WarningMessage.objects.exists())

    @patch(TRANSLATE)
    def test_a_translation_failure_rolls_everything_back(self, translate: MagicMock) -> None:
        translate.return_value.bulk_translate.side_effect = RuntimeError("quota")

        with self.assertRaisesMessage(CommandError, "nothing was written"):
            self.run_command()

        self.assertFalse(WarningMessage.objects.exists())
        self.assertEqual(text_of(self.description("nc_medicaid"), settings.LANGUAGE_CODE), NC_DESCRIPTION)
