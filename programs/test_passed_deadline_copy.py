from importlib import import_module
from typing import Optional
from unittest.mock import MagicMock, patch

from django.apps import apps as django_apps
from django.conf import settings
from django.test import SimpleTestCase, TestCase

from programs.models import UrgentNeed, UrgentNeedFunction, WarningMessage
from screener.models import WhiteLabel
from translations.models import Translation

migration = import_module("programs.migrations.0223_remove_passed_deadline_copy")

FIRST_STEP_SENTENCE = migration.FIRST_STEP_SENTENCE
MYSPARK_SENTENCE = migration.MYSPARK_SENTENCE
OTHER_LANG = "es"
ALL_LANGS = [lang for lang in migration.Translate.languages]


def _text(translation_id: int, lang: str = settings.LANGUAGE_CODE) -> str:
    return Translation.objects.language(lang).get(pk=translation_id).text


def _fake_translate(result: Optional[dict] = None, error: Optional[Exception] = None) -> MagicMock:
    """A stand-in for the Translate class, so no test needs Google credentials."""
    translate = MagicMock()
    translate.languages = ALL_LANGS
    if error is not None:
        translate.return_value.bulk_translate.side_effect = error
    else:
        translate.return_value.bulk_translate.return_value = result
    return translate


class RemoveSentenceTests(SimpleTestCase):
    def test_removes_sentence_and_its_full_stop(self) -> None:
        text = f"Keep this. {FIRST_STEP_SENTENCE}. And this."
        self.assertEqual(migration.remove_sentence(text, FIRST_STEP_SENTENCE), "Keep this. And this.")

    def test_whole_text_is_the_sentence(self) -> None:
        self.assertEqual(migration.remove_sentence(f"{MYSPARK_SENTENCE}.", MYSPARK_SENTENCE), "")

    def test_keeps_paragraph_break(self) -> None:
        text = f"First.\n\n{MYSPARK_SENTENCE}.\n\nLast."
        self.assertEqual(migration.remove_sentence(text, MYSPARK_SENTENCE), "First.\n\nLast.")

    def test_a_sentence_on_its_own_line_takes_the_line(self) -> None:
        self.assertEqual(migration.remove_sentence(f"A\n{MYSPARK_SENTENCE}.\nB", MYSPARK_SENTENCE), "A\nB")

    def test_sentence_inside_a_longer_one_is_not_a_match(self) -> None:
        self.assertFalse(migration.contains_sentence(f"{FIRST_STEP_SENTENCE}, up to $400.", FIRST_STEP_SENTENCE))
        self.assertTrue(migration.contains_sentence(f"Hi. {FIRST_STEP_SENTENCE}", FIRST_STEP_SENTENCE))


class RemovePassedDeadlinesTests(TestCase):
    def setUp(self) -> None:
        self.co = WhiteLabel.objects.create(name="Colorado", code="co", state_code="CO")

    def _urgent_need(self, function: str, warning_text: str, description: str = "Plain") -> UrgentNeed:
        fields = {
            field: Translation.objects.add_translation(f"test.{function}.{field}", "Plain")
            for field in migration.URGENT_NEED_TEXT_FIELDS
        }
        fields["warning"] = Translation.objects.add_translation(f"test.{function}.warning", warning_text)
        fields["description"] = Translation.objects.add_translation(f"test.{function}.description", description)
        need = UrgentNeed.objects.create(white_label=self.co, external_name=function, **fields)
        need.functions.add(UrgentNeedFunction.objects.get_or_create(name=function)[0])
        return need

    def _myspark(self, text: str) -> WarningMessage:
        warning = WarningMessage.objects.new_warning("co", "_show", "myspark_date")
        Translation.objects.add_translation(warning.message.label, text)
        return warning

    def _run(self) -> None:
        migration.remove_passed_deadlines(django_apps, None)

    def test_blanks_urgent_need_text_in_every_language(self) -> None:
        need = self._urgent_need("first_step", f"{FIRST_STEP_SENTENCE}.")
        Translation.objects.edit_translation_by_id(need.warning_id, OTHER_LANG, "Fecha vieja 2025", manual=True)

        self._run()

        self.assertEqual(_text(need.warning_id), "")
        self.assertEqual(_text(need.warning_id, OTHER_LANG), "")
        self.assertEqual(_text(need.name_id), "Plain")

    def test_covers_the_notifiable_urgent_need(self) -> None:
        need = self._urgent_need("first_step_notifiable", FIRST_STEP_SENTENCE)
        self._run()
        self.assertEqual(_text(need.warning_id), "")

    def test_leaves_other_urgent_needs_alone(self) -> None:
        other = self._urgent_need("some_other_need", FIRST_STEP_SENTENCE)
        self._run()
        self.assertEqual(_text(other.warning_id), FIRST_STEP_SENTENCE)

    def test_urgent_need_that_keeps_other_text_is_retranslated(self) -> None:
        need = self._urgent_need("first_step", "", description=f"Save early. {FIRST_STEP_SENTENCE}.")
        translated = {lang: f"{lang}: Save early." for lang in ALL_LANGS}

        with patch.object(migration, "Translate", _fake_translate({"Save early.": translated})):
            self._run()

        self.assertEqual(_text(need.description_id), "Save early.")
        self.assertEqual(_text(need.description_id, OTHER_LANG), "es: Save early.")

    def test_myspark_keeps_the_rest_of_the_warning_in_every_language(self) -> None:
        warning = self._myspark(f"Open to Denver students. {MYSPARK_SENTENCE}.")
        translated = {lang: f"{lang}: Open to Denver students." for lang in ALL_LANGS}

        with patch.object(migration, "Translate", _fake_translate({"Open to Denver students.": translated})):
            self._run()

        self.assertEqual(_text(warning.message_id), "Open to Denver students.")
        self.assertEqual(_text(warning.message_id, OTHER_LANG), "es: Open to Denver students.")

    def test_translation_failure_stops_the_migration_before_english_changes(self) -> None:
        text = f"Open to Denver students. {MYSPARK_SENTENCE}."
        warning = self._myspark(text)

        with patch.object(migration, "Translate", _fake_translate(error=RuntimeError("outage"))):
            with self.assertRaises(RuntimeError):
                self._run()

        self.assertEqual(_text(warning.message_id), text)

    def test_hand_edited_protected_translation_stops_the_migration_before_english_changes(self) -> None:
        text = f"Open to Denver students. {MYSPARK_SENTENCE}."
        warning = self._myspark(text)
        Translation.objects.filter(pk=warning.message_id).update(no_auto=True)
        Translation.objects.edit_translation_by_id(
            warning.message_id, OTHER_LANG, "Abierto. Antes del 30 de septiembre de 2026.", manual=True
        )

        translate = _fake_translate({})
        with patch.object(migration, "Translate", translate):
            with self.assertRaises(RuntimeError):
                self._run()

        translate.return_value.bulk_translate.assert_not_called()
        self.assertEqual(_text(warning.message_id), text)

    def test_protected_translation_without_hand_edits_is_still_retranslated(self) -> None:
        warning = self._myspark(f"Open to Denver students. {MYSPARK_SENTENCE}.")
        Translation.objects.filter(pk=warning.message_id).update(no_auto=True)
        translated = {lang: f"{lang}: Open to Denver students." for lang in ALL_LANGS}

        with patch.object(migration, "Translate", _fake_translate({"Open to Denver students.": translated})):
            self._run()

        self.assertEqual(_text(warning.message_id, OTHER_LANG), "es: Open to Denver students.")

    def test_text_that_cannot_be_machine_translated_stops_the_migration(self) -> None:
        self._myspark(f"Open to Denver students. {MYSPARK_SENTENCE}.")

        with patch.object(migration, "is_auto_translatable", return_value=False):
            with patch.object(migration, "Translate", _fake_translate({})):
                with self.assertRaises(RuntimeError):
                    self._run()

    def test_sentence_inside_a_longer_one_stops_the_migration(self) -> None:
        self._urgent_need("first_step", f"{FIRST_STEP_SENTENCE}, up to $400.")
        with self.assertRaises(RuntimeError):
            self._run()

    def test_old_date_left_in_a_row_the_sentence_match_missed_stops_the_migration(self) -> None:
        self._urgent_need("first_step", "Apply by December 31, 2025 for matching funds.")
        with self.assertRaises(RuntimeError):
            self._run()

    def test_old_date_left_in_another_language_stops_the_migration(self) -> None:
        need = self._urgent_need("first_step", FIRST_STEP_SENTENCE)
        with patch.object(Translation.objects, "edit_translation_by_id"):
            with self.assertRaises(RuntimeError):
                self._run()
        # the stand-in changed nothing, so English still has the date; the error names it
        self.assertEqual(_text(need.warning_id), FIRST_STEP_SENTENCE)

    def test_is_a_no_op_when_the_text_is_already_gone(self) -> None:
        need = self._urgent_need("first_step", "")
        warning = self._myspark("Open to Denver students.")

        translate = _fake_translate({})
        with patch.object(migration, "Translate", translate):
            self._run()
            self._run()

        translate.return_value.bulk_translate.assert_not_called()
        self.assertEqual(_text(need.warning_id), "")
        self.assertEqual(_text(warning.message_id), "Open to Denver students.")

    def test_is_a_no_op_when_the_rows_do_not_exist(self) -> None:
        self._run()
