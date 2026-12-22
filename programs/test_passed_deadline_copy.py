from importlib import import_module
from typing import Optional
from unittest.mock import MagicMock, patch

from django.apps import apps as django_apps
from django.conf import settings
from django.test import SimpleTestCase, TestCase

from programs.models import Program, UrgentNeed, UrgentNeedFunction, WarningMessage
from screener.models import WhiteLabel
from translations.models import Translation

migration = import_module("programs.migrations.0223_remove_passed_deadline_copy")

OTHER_LANG = "es"
ALL_LANGS = [lang for lang in migration.Translate.languages]

# The text as staging holds it
FIRST_STEP_SENTENCE = (
    "Parents or legal guardians who apply by December 31, 2025 may also qualify for matching funds "
    "up to $500/year for the first 5 years."
)
FIRST_STEP_DESCRIPTION = (
    "You can start saving for your child’s college with $0. CollegeInvest will make a free $118 gift deposit "
    "when you sign your child up for the First Step Program. To qualify, your child must be born or adopted in "
    f"Colorado on or after January 1, 2020. {FIRST_STEP_SENTENCE} The account owner and child must each be a "
    "U.S. citizen or green card holder with a social security number or ITIN. Check the program website for "
    "rules and details."
)
FIRST_STEP_REMAINING = FIRST_STEP_DESCRIPTION.replace(f" {FIRST_STEP_SENTENCE}", "")
MYSPARK_TEXT = "Applications open August 1, 2026. Apply before September 30, 2026 for the fall cycle."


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


def _translated(text: str) -> dict:
    return {text: {lang: f"{lang}: {text}" for lang in ALL_LANGS}}


class RemoveSentenceTests(SimpleTestCase):
    first = migration.FIRST_STEP_SENTENCES[0]
    opening, deadline = migration.MYSPARK_SENTENCES

    def test_removes_the_whole_first_step_sentence_whatever_follows_the_date(self) -> None:
        self.assertEqual(migration.remove_sentence(FIRST_STEP_DESCRIPTION, self.first), FIRST_STEP_REMAINING)

    def test_removes_a_sentence_that_has_no_tail(self) -> None:
        text = f"Keep this. {self.first} may also qualify. And this."
        self.assertEqual(migration.remove_sentence(text, self.first), "Keep this. And this.")

    def test_whole_text_is_the_sentence(self) -> None:
        self.assertEqual(migration.remove_sentence(f"{self.deadline}.", self.deadline), "")

    def test_both_myspark_sentences_leave_nothing(self) -> None:
        text = migration.remove_sentence(MYSPARK_TEXT, self.opening)
        self.assertEqual(migration.remove_sentence(text, self.deadline), "")

    def test_keeps_paragraph_break(self) -> None:
        text = f"First.\n\n{self.deadline}.\n\nLast."
        self.assertEqual(migration.remove_sentence(text, self.deadline), "First.\n\nLast.")

    def test_a_stop_inside_a_number_or_abbreviation_does_not_end_the_sentence(self) -> None:
        text = f"Keep. {self.first} may get $500.00/year for the first 5 years, for U.S. citizens only. Next one."
        self.assertEqual(migration.remove_sentence(text, self.first), "Keep. Next one.")

    def test_an_indented_sentence_after_a_non_breaking_space_is_found(self) -> None:
        self.assertTrue(migration.contains_sentence(f"  {self.first} may qualify.", self.first))
        self.assertTrue(migration.contains_sentence(f"Intro.\u00a0{self.first} may qualify.", self.first))

    def test_a_sentence_on_its_own_line_takes_the_line(self) -> None:
        self.assertEqual(migration.remove_sentence(f"A\n{self.deadline}.\nB", self.deadline), "A\nB")

    def test_opening_words_in_the_middle_of_a_sentence_are_not_a_match(self) -> None:
        self.assertFalse(migration.contains_sentence(f"Note that {self.first} may qualify.", self.first))
        self.assertTrue(migration.contains_sentence(f"Hi. {self.first} may qualify.", self.first))


class RemovePassedDeadlinesTests(TestCase):
    def setUp(self) -> None:
        self.co = WhiteLabel.objects.create(name="Colorado", code="co", state_code="CO")

    def _urgent_need(self, function: str, description: str = FIRST_STEP_DESCRIPTION, **overrides: str) -> UrgentNeed:
        texts = {field: "Plain" for field in migration.URGENT_NEED_TEXT_FIELDS}
        texts.update(description=description, **overrides)
        fields = {
            field: Translation.objects.add_translation(f"test.{function}.{field}", text)
            for field, text in texts.items()
        }
        need = UrgentNeed.objects.create(white_label=self.co, external_name=function, **fields)
        need.functions.add(UrgentNeedFunction.objects.get_or_create(name=function)[0])
        return need

    def _myspark(self, text: str, link: str = "") -> WarningMessage:
        warning = WarningMessage.objects.new_warning("co", "_show", "myspark_date")
        Translation.objects.add_translation(warning.message.label, text)
        Translation.objects.add_translation(warning.link_url.label, link)
        return warning

    def _run(self) -> None:
        migration.remove_passed_deadlines(django_apps, None)

    def _run_translating(self, text: str) -> None:
        with patch.object(migration, "Translate", _fake_translate(_translated(text))):
            self._run()

    def test_removes_the_whole_sentence_from_the_description_in_every_language(self) -> None:
        need = self._urgent_need("first_step")

        self._run_translating(FIRST_STEP_REMAINING)

        self.assertEqual(_text(need.description_id), FIRST_STEP_REMAINING)
        self.assertEqual(_text(need.description_id, OTHER_LANG), f"es: {FIRST_STEP_REMAINING}")
        self.assertEqual(_text(need.name_id), "Plain")

    def test_covers_the_notifiable_urgent_need(self) -> None:
        need = self._urgent_need("first_step_notifiable")
        self._run_translating(FIRST_STEP_REMAINING)
        self.assertEqual(_text(need.description_id), FIRST_STEP_REMAINING)

    def test_leaves_other_urgent_needs_alone(self) -> None:
        other = self._urgent_need("some_other_need")
        self._run()
        self.assertEqual(_text(other.description_id), FIRST_STEP_DESCRIPTION)

    def test_a_field_that_is_only_the_sentence_is_blanked_in_every_language(self) -> None:
        need = self._urgent_need("first_step", warning=FIRST_STEP_SENTENCE)
        Translation.objects.edit_translation_by_id(need.warning_id, OTHER_LANG, "Fecha vieja 2025", manual=True)

        self._run_translating(FIRST_STEP_REMAINING)

        self.assertEqual(_text(need.warning_id), "")
        self.assertEqual(_text(need.warning_id, OTHER_LANG), "")

    def test_myspark_warning_with_nothing_left_is_deleted_with_its_translations(self) -> None:
        warning = self._myspark(MYSPARK_TEXT)
        labels = [warning.message.label, warning.link_url.label, warning.link_text.label]

        self._run()

        self.assertFalse(WarningMessage.objects.filter(external_name="myspark_date").exists())
        self.assertFalse(Translation.objects.filter(label__in=labels).exists())

    def test_myspark_warning_with_other_text_keeps_it_in_every_language(self) -> None:
        warning = self._myspark(f"Open to Denver students. {MYSPARK_TEXT}")

        self._run_translating("Open to Denver students.")

        self.assertEqual(_text(warning.message_id), "Open to Denver students.")
        self.assertEqual(_text(warning.message_id, OTHER_LANG), "es: Open to Denver students.")

    def test_myspark_warning_with_a_link_is_not_deleted(self) -> None:
        self._myspark(MYSPARK_TEXT, link="https://example.com/apply")
        with self.assertRaises(RuntimeError):
            self._run()
        self.assertTrue(WarningMessage.objects.filter(external_name="myspark_date").exists())

    def test_translation_failure_stops_the_migration_before_english_changes(self) -> None:
        need = self._urgent_need("first_step")

        with patch.object(migration, "Translate", _fake_translate(error=RuntimeError("outage"))):
            with self.assertRaises(RuntimeError):
                self._run()

        self.assertEqual(_text(need.description_id), FIRST_STEP_DESCRIPTION)

    def test_hand_edited_translation_stops_the_migration_before_english_changes(self) -> None:
        need = self._urgent_need("first_step")
        Translation.objects.edit_translation_by_id(
            need.description_id, OTHER_LANG, "Antes del 31 de diciembre de 2025.", manual=True
        )

        translate = _fake_translate({})
        with patch.object(migration, "Translate", translate):
            with self.assertRaises(RuntimeError):
                self._run()

        translate.return_value.bulk_translate.assert_not_called()
        self.assertEqual(_text(need.description_id), FIRST_STEP_DESCRIPTION)

    def test_protected_translation_without_hand_edits_is_still_retranslated(self) -> None:
        need = self._urgent_need("first_step")
        Translation.objects.filter(pk=need.description_id).update(no_auto=True)

        self._run_translating(FIRST_STEP_REMAINING)

        self.assertEqual(_text(need.description_id, OTHER_LANG), f"es: {FIRST_STEP_REMAINING}")

    def test_text_that_cannot_be_machine_translated_stops_the_migration(self) -> None:
        self._urgent_need("first_step")

        with patch.object(migration, "is_auto_translatable", return_value=False):
            with patch.object(migration, "Translate", _fake_translate({})):
                with self.assertRaises(RuntimeError):
                    self._run()

    def test_opening_words_in_the_middle_of_a_sentence_stop_the_migration(self) -> None:
        self._urgent_need("first_step", description=f"Note that {FIRST_STEP_SENTENCE}")
        with self.assertRaises(RuntimeError):
            self._run()

    def test_old_date_in_a_field_the_sentence_match_missed_stops_the_migration(self) -> None:
        self._urgent_need("first_step", description="Plain", warning="Apply by December 31, 2025 for matching funds.")
        with self.assertRaises(RuntimeError):
            self._run()

    def test_old_date_left_in_another_language_stops_the_migration(self) -> None:
        self._urgent_need("first_step", description="Plain", warning=FIRST_STEP_SENTENCE)
        with patch.object(Translation.objects, "edit_translation_by_id"):
            with self.assertRaises(RuntimeError):
                self._run()

    def test_a_myspark_variant_that_keeps_the_august_date_stops_the_migration(self) -> None:
        self._myspark("Applications open on August 1, 2026. Apply before September 30, 2026 for the fall cycle.")
        with patch.object(migration, "Translate", _fake_translate(_translated("Applications open on August 1, 2026."))):
            with self.assertRaises(RuntimeError):
                self._run()

    def test_myspark_warning_with_only_one_of_the_sentences_keeps_the_other_text(self) -> None:
        warning = self._myspark("Apply before September 30, 2026 for the fall cycle. See the website.")

        self._run_translating("See the website.")

        self.assertEqual(_text(warning.message_id), "See the website.")

    def test_myspark_warning_with_link_text_only_is_not_deleted(self) -> None:
        warning = self._myspark(MYSPARK_TEXT)
        Translation.objects.add_translation(warning.link_text.label, "Apply here")
        with self.assertRaises(RuntimeError):
            self._run()

    def test_a_translation_shared_with_another_warning_is_kept_when_the_warning_is_deleted(self) -> None:
        warning = self._myspark(MYSPARK_TEXT)
        other = WarningMessage.objects.new_warning("co", "_show", "other_warning")
        other.link_url = warning.link_url
        other.save()

        self._run()

        self.assertFalse(WarningMessage.objects.filter(external_name="myspark_date").exists())
        self.assertTrue(Translation.objects.filter(label=warning.link_url.label).exists())

    def test_myspark_warning_on_a_program_is_deleted(self) -> None:
        warning = self._myspark(MYSPARK_TEXT)
        program = Program.objects.new_program(white_label="co", name_abbreviated="myspark")
        warning.programs.add(program)

        self._run()

        self.assertFalse(WarningMessage.objects.filter(external_name="myspark_date").exists())
        self.assertTrue(Program.objects.filter(pk=program.pk).exists())

    def test_is_a_no_op_when_the_text_is_already_gone(self) -> None:
        need = self._urgent_need("first_step", description=FIRST_STEP_REMAINING)
        warning = self._myspark("Open to Denver students.")

        translate = _fake_translate({})
        with patch.object(migration, "Translate", translate):
            self._run()
            self._run()

        translate.return_value.bulk_translate.assert_not_called()
        self.assertEqual(_text(need.description_id), FIRST_STEP_REMAINING)
        self.assertEqual(_text(warning.message_id), "Open to Denver students.")

    def test_is_a_no_op_when_the_rows_do_not_exist(self) -> None:
        self._run()
