"""
Tests for the bulk_add_translations placeholder check: pre-translated text must keep the English
text's placeholders, or nothing is written.
"""

import json
import os
import tempfile
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from translations.management.commands.bulk_add_translations import entry_errors


def _entry(**langs: str) -> dict:
    return {
        "active": True,
        "no_auto": True,
        "langs": {lang.replace("_", "-"): [text, True] for lang, text in langs.items()},
    }


class PlaceholderErrorsTest(SimpleTestCase):
    def test_accepts_translations_that_keep_the_placeholders(self) -> None:
        data = {
            "partner.call": _entry(en_us="Dial {dial211} or call {phone}", es="Llame al {phone} o marque {dial211}"),
            "partner.spaces": _entry(en_us="Call { phone }", es="Llame al {phone}"),
            "partner.plain": _entry(en_us="Free help", es="Ayuda gratis"),
        }
        self.assertEqual(entry_errors(data), [])

    def test_rejects_a_translation_that_drops_renames_or_repeats_a_placeholder(self) -> None:
        for message in ("Llame al 2-1-1", "Llame al {teléfono}", "Llame al {ph one}", "Llame al {\u00a0phone}"):
            with self.subTest(message=message):
                errors = entry_errors({"partner.call": _entry(en_us="Call {phone}", es=message)})
                self.assertEqual(len(errors), 1)
                self.assertIn("partner.call (es)", errors[0])

    def test_skips_empty_translations(self) -> None:
        self.assertEqual(entry_errors({"partner.call": _entry(en_us="Call {phone}", es="")}), [])

    def test_checks_placeholders_inside_plural_branches(self) -> None:
        english = "{count, plural, one {Call {phone}} other {Call {phone} or a navigator}}"
        ok = "{count, plural, other {Llame al {phone}}}"
        dropped = "{count, plural, other {Llame a un navegador}}"
        self.assertEqual(entry_errors({"partner.x": _entry(en_us=english, es=ok)}), [])
        self.assertEqual(len(entry_errors({"partner.x": _entry(en_us=english, es=dropped)})), 1)

    def test_requires_the_english_text(self) -> None:
        data = {"partner.call": {"active": True, "no_auto": True, "langs": {"es": ["Llame al {phone}", True]}}}
        self.assertEqual(entry_errors(data), ["partner.call has no en-us entry; include the English text."])

    def test_accepts_an_entry_whose_english_text_is_null(self) -> None:
        data = {
            "partner.empty": {"active": True, "no_auto": True, "langs": {"en-us": [None, True], "es": ["Hola", True]}}
        }
        self.assertEqual(entry_errors(data), [])


class BulkAddTranslationsCommandTest(SimpleTestCase):
    def _run(self, data: dict) -> None:
        fd, path = tempfile.mkstemp(suffix=".json")
        self.addCleanup(os.unlink, path)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        call_command("bulk_add_translations", path, stdout=StringIO())

    @patch("translations.management.commands.bulk_add_translations.Translation")
    def test_writes_nothing_when_a_translation_breaks_a_placeholder(self, translation: MagicMock) -> None:
        data = {
            "partner.ok": _entry(en_us="Free help", es="Ayuda gratis"),
            "partner.call": _entry(en_us="Call {phone}", es="Llame al 2-1-1"),
        }
        with self.assertRaisesMessage(CommandError, "partner.call (es)"):
            self._run(data)
        translation.objects.add_translation.assert_not_called()
        translation.objects.edit_translation_by_id.assert_not_called()

    @patch("translations.management.commands.bulk_add_translations.Translation")
    def test_writes_every_language_when_placeholders_match(self, translation: MagicMock) -> None:
        self._run({"partner.call": _entry(en_us="Call {phone}", es="Llame al {phone}")})
        translation.objects.add_translation.assert_called_once()
        self.assertEqual(translation.objects.edit_translation_by_id.call_count, 2)
