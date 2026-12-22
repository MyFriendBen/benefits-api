"""
Remove screener text that names a deadline that has already passed.

- The CollegeInvest First Step urgent needs (functions `first_step` and `first_step_notifiable`)
  say "Parents or legal guardians who apply by December 31, 2025 may also qualify for matching
  funds".
- The Denver MySpark warning (`myspark_date`) says "Apply before September 30, 2026 for the fall
  cycle".

Neither has a source file to edit, so the text is changed in the database. Rows are found by
function name (any white label) and external name, never by id, since ids differ between environments. Every
translated field of the urgent needs is checked, because which one carries the sentence isn't
recorded anywhere in the repo.

Only the sentence goes. When nothing else is left in the field, every language is blanked. When
other text remains, it is machine-translated again, as 0207 does for type names. If that fails
the migration stops rather than leave the old date in the other languages. Re-running it, or
running it where the text is already gone, changes nothing.
"""

import re
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import migrations, transaction
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

from integrations.clients.google_translate import Translate, is_auto_translatable

if TYPE_CHECKING:
    from translations.models import Translation

FIRST_STEP_FUNCTIONS = ("first_step", "first_step_notifiable")
FIRST_STEP_SENTENCE = "Parents or legal guardians who apply by December 31, 2025 may also qualify for matching funds"
URGENT_NEED_TEXT_FIELDS = ("name", "description", "link", "warning", "website_description", "notification_message")

MYSPARK_WARNING = "myspark_date"
MYSPARK_SENTENCE = "Apply before September 30, 2026 for the fall cycle"

# What must be gone from every language afterwards, whatever the stored wording was.
FIRST_STEP_MARKER = "December 31, 2025"
MYSPARK_MARKER = "September 30, 2026"


def _sentence_pattern(sentence: str) -> str:
    # The sentence must end a sentence: a stop, a line end or the end of the text.
    return re.escape(sentence) + r"(?:[.!?]|(?=[ \t]*(?:\n|$)))"


def contains_sentence(text: str, sentence: str) -> bool:
    return re.search(_sentence_pattern(sentence), text) is not None


def remove_sentence(text: str, sentence: str) -> str:
    """`text` without `sentence` (and the stop that ends it), with the gap closed up."""
    pattern = _sentence_pattern(sentence)
    # a sentence that is a line of its own takes the line with it
    cleaned = re.sub(rf"(?m)^[ \t]*{pattern}[ \t]*(?:\n|$)", "", text)
    cleaned = re.sub(pattern, "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _english_text(translation: "Translation") -> str:
    translation.set_current_language(settings.LANGUAGE_CODE)
    return translation.text or ""


def _strip_from_translation(translation_id: int, sentence: str) -> bool:
    """Take `sentence` out of one Translation in every language. True if it changed anything."""
    from translations.models import Translation

    translation = Translation.objects.language(settings.LANGUAGE_CODE).get(pk=translation_id)
    english = _english_text(translation)
    if sentence not in english:
        return False
    if not contains_sentence(english, sentence):
        raise RuntimeError(
            f"Translation '{translation.label}' has the passed deadline inside a longer sentence. "
            f"Edit it in the admin instead."
        )

    remaining = remove_sentence(english, sentence)

    if not remaining:
        # Translate.languages leaves out the default language, so it is added back
        for lang in [settings.LANGUAGE_CODE, *Translate.languages]:
            Translation.objects.edit_translation_by_id(translation_id, lang, "", manual=True)
        return True

    if not is_auto_translatable(remaining):
        raise RuntimeError(
            f"Translation '{translation.label}' has text besides the passed deadline that can't be machine "
            f"translated. Edit it in the admin instead."
        )
    # A protected row (no_auto and hand-edited) is skipped by the machine write below, and would keep the
    # old date in its own language. Stop before anything changes rather than report success.
    if translation.no_auto:
        protected = [
            lang
            for lang in Translate.languages
            if Translation.objects.language(lang).get(pk=translation_id).edited
        ]
        if protected:
            raise RuntimeError(
                f"Translation '{translation.label}' is protected from machine translation and hand-edited in "
                f"{', '.join(protected)}, so the passed deadline would stay there. Edit it in the admin instead."
            )
    # strict, so a language Google mangles stops the migration instead of keeping the old date
    translated = Translate().bulk_translate(Translate.languages, [remaining]).get(remaining, {})
    Translation.objects.edit_translation_by_id(translation_id, settings.LANGUAGE_CODE, remaining, manual=True)
    for lang in Translate.languages:
        if lang != settings.LANGUAGE_CODE:
            Translation.objects.edit_translation_by_id(translation_id, lang, translated[lang], manual=False)
    return True


def _assert_gone(translation_ids: list[int], marker: str) -> None:
    """Stop if `marker` is still in any language, so a missed or skipped row isn't reported as done."""
    from translations.models import Translation, _invalidate_translation_cache

    still_there = []
    for translation in Translation.objects.filter(pk__in=translation_ids).prefetch_related("translations"):
        for row in translation.translations.all():
            if marker in (row.text or ""):
                still_there.append(f"{translation.label} ({row.language_code})")
    if still_there:
        raise RuntimeError(f"'{marker}' is still in: {', '.join(sorted(still_there))}. Edit it in the admin instead.")
    # Each edit cleared the cache before this transaction committed; clear it again once it has
    transaction.on_commit(_invalidate_translation_cache)


def remove_passed_deadlines(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    UrgentNeed = apps.get_model("programs", "UrgentNeed")
    WarningMessage = apps.get_model("programs", "WarningMessage")

    first_step_ids: list[int] = []
    urgent_needs = UrgentNeed.objects.filter(functions__name__in=FIRST_STEP_FUNCTIONS)
    for urgent_need in urgent_needs.distinct():
        for field in URGENT_NEED_TEXT_FIELDS:
            translation_id = getattr(urgent_need, f"{field}_id")
            first_step_ids.append(translation_id)
            _strip_from_translation(translation_id, FIRST_STEP_SENTENCE)

    myspark_ids: list[int] = []
    for warning in WarningMessage.objects.filter(external_name=MYSPARK_WARNING):
        myspark_ids.append(warning.message_id)
        _strip_from_translation(warning.message_id, MYSPARK_SENTENCE)

    _assert_gone(first_step_ids, FIRST_STEP_MARKER)
    _assert_gone(myspark_ids, MYSPARK_MARKER)


class Migration(migrations.Migration):
    dependencies = [
        ("programs", "0222_remove_health_care_statuses_from_ma_nc_aca"),
        ("translations", "0006_move_zh_data"),
    ]

    operations = [
        # noop reverse: the old text names a date that has passed, so it is not put back
        migrations.RunPython(remove_passed_deadlines, migrations.RunPython.noop),
    ]
