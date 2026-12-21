from importlib import import_module
from unittest.mock import patch

from django.apps import apps as django_apps
from django.conf import settings
from django.test import TestCase

from programs.models import UrgentNeed, UrgentNeedFunction, WarningMessage
from screener.models import WhiteLabel
from translations.models import Translation

migration = import_module("programs.migrations.0223_remove_passed_deadline_copy")

FIRST_STEP_SENTENCE = migration.FIRST_STEP_SENTENCE
MYSPARK_SENTENCE = migration.MYSPARK_SENTENCE
OTHER_LANG = "es"


def _text(translation_id: int, lang: str = settings.LANGUAGE_CODE) -> str:
    return Translation.objects.language(lang).get(pk=translation_id).text


class RemoveSentenceTests(TestCase):
    def test_removes_sentence_and_its_full_stop(self):
        text = f"Keep this. {FIRST_STEP_SENTENCE}. And this."
        self.assertEqual(migration.remove_sentence(text, FIRST_STEP_SENTENCE), "Keep this. And this.")

    def test_whole_text_is_the_sentence(self):
        self.assertEqual(migration.remove_sentence(f"{MYSPARK_SENTENCE}.", MYSPARK_SENTENCE), "")

    def test_keeps_paragraph_break(self):
        text = f"First.\n\n{MYSPARK_SENTENCE}.\n\nLast."
        self.assertEqual(migration.remove_sentence(text, MYSPARK_SENTENCE), "First.\n\nLast.")


class RemovePassedDeadlinesTests(TestCase):
    def setUp(self):
        self.co = WhiteLabel.objects.create(name="Colorado", code="co", state_code="CO")

    def _urgent_need(self, function: str, warning_text: str, white_label=None) -> UrgentNeed:
        fields = {
            field: Translation.objects.add_translation(f"test.{function}.{field}", "Plain")
            for field in migration.URGENT_NEED_TEXT_FIELDS
        }
        fields["warning"] = Translation.objects.add_translation(f"test.{function}.warning", warning_text)
        need = UrgentNeed.objects.create(white_label=white_label or self.co, external_name=function, **fields)
        need.functions.add(UrgentNeedFunction.objects.get_or_create(name=function)[0])
        return need

    def _run(self):
        migration.remove_passed_deadlines(django_apps, None)

    def test_blanks_urgent_need_text_in_every_language(self):
        need = self._urgent_need("first_step", f"{FIRST_STEP_SENTENCE}.")
        Translation.objects.edit_translation_by_id(need.warning_id, OTHER_LANG, "Fecha vieja 2025", manual=True)

        self._run()

        self.assertEqual(_text(need.warning_id), "")
        self.assertEqual(_text(need.warning_id, OTHER_LANG), "")
        self.assertEqual(_text(need.name_id), "Plain")

    def test_covers_the_notifiable_urgent_need(self):
        need = self._urgent_need("first_step_notifiable", FIRST_STEP_SENTENCE)
        self._run()
        self.assertEqual(_text(need.warning_id), "")

    def test_leaves_other_urgent_needs_alone(self):
        other = self._urgent_need("some_other_need", FIRST_STEP_SENTENCE)
        self._run()
        self.assertEqual(_text(other.warning_id), FIRST_STEP_SENTENCE)

    def test_myspark_keeps_the_rest_of_the_warning_in_every_language(self):
        warning = WarningMessage.objects.new_warning("co", "_show", "myspark_date")
        Translation.objects.add_translation(warning.message.label, f"Open to Denver students. {MYSPARK_SENTENCE}.")
        translated = {OTHER_LANG: "Abierto a estudiantes de Denver."}
        translated.update({lang: "x" for lang in migration.Translate.languages if lang not in (OTHER_LANG, "en-us")})

        with patch.object(migration.Translate, "bulk_translate", return_value={"Open to Denver students.": translated}):
            self._run()

        self.assertEqual(_text(warning.message_id), "Open to Denver students.")
        self.assertEqual(_text(warning.message_id, OTHER_LANG), "Abierto a estudiantes de Denver.")

    def test_translation_failure_stops_the_migration(self):
        warning = WarningMessage.objects.new_warning("co", "_show", "myspark_date")
        Translation.objects.add_translation(warning.message.label, f"Open to Denver students. {MYSPARK_SENTENCE}.")

        with patch.object(migration.Translate, "bulk_translate", side_effect=RuntimeError("outage")):
            with self.assertRaises(RuntimeError):
                self._run()

    def test_is_a_no_op_when_the_text_is_already_gone(self):
        need = self._urgent_need("first_step", "")
        warning = WarningMessage.objects.new_warning("co", "_show", "myspark_date")
        Translation.objects.add_translation(warning.message.label, "Open to Denver students.")

        with patch.object(migration.Translate, "bulk_translate") as bulk_translate:
            self._run()
            self._run()

        bulk_translate.assert_not_called()
        self.assertEqual(_text(need.warning_id), "")
        self.assertEqual(_text(warning.message_id), "Open to Denver students.")

    def test_is_a_no_op_when_the_rows_do_not_exist(self):
        self._run()
