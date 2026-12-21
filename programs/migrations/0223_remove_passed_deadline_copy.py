"""
Remove screener text that names a deadline that has already passed.

- The CollegeInvest First Step urgent needs (functions `first_step` and `first_step_notifiable`)
  say "Parents or legal guardians who apply by December 31, 2025 may also qualify for matching
  funds".
- The Denver MySpark warning (`myspark_date`) says "Apply before September 30, 2026 for the fall
  cycle".

Neither has a source file to edit, so the text is changed in the database. Rows are found by
function name and external name, never by id, since ids differ between environments. Every
translated field of the urgent needs is checked, because which one carries the sentence isn't
recorded anywhere in the repo.

Only the sentence goes. When nothing else is left in the field, every language is blanked. When
other text remains, it is machine-translated again, as 0207 does for type names. If that fails
the migration stops rather than leave the old date in the other languages. Re-running it, or
running it where the text is already gone, changes nothing.
"""

import re

from django.conf import settings
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

from integrations.clients.google_translate import Translate, is_auto_translatable

FIRST_STEP_FUNCTIONS = ("first_step", "first_step_notifiable")
FIRST_STEP_SENTENCE = "Parents or legal guardians who apply by December 31, 2025 may also qualify for matching funds"
URGENT_NEED_TEXT_FIELDS = ("name", "description", "link", "warning", "website_description", "notification_message")

MYSPARK_WARNING = "myspark_date"
MYSPARK_SENTENCE = "Apply before September 30, 2026 for the fall cycle"


def remove_sentence(text: str, sentence: str) -> str:
    """`text` without `sentence` (and the full stop that ends it), with the gap closed up."""
    cleaned = re.sub(re.escape(sentence) + r"\.?", "", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _english_text(translation) -> str:
    translation.set_current_language(settings.LANGUAGE_CODE)
    return translation.text or ""


def _strip_from_translation(translation_id: int, sentence: str) -> bool:
    """Take `sentence` out of one Translation in every language. True if it changed anything."""
    from translations.models import Translation

    translation = Translation.objects.language(settings.LANGUAGE_CODE).get(pk=translation_id)
    english = _english_text(translation)
    if sentence not in english:
        return False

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
    # strict, so a language Google mangles stops the migration instead of keeping the old date
    translated = Translate().bulk_translate(Translate.languages, [remaining]).get(remaining, {})
    Translation.objects.edit_translation_by_id(translation_id, settings.LANGUAGE_CODE, remaining, manual=True)
    for lang in Translate.languages:
        if lang != settings.LANGUAGE_CODE:
            Translation.objects.edit_translation_by_id(translation_id, lang, translated[lang], manual=False)
    return True


def remove_passed_deadlines(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    UrgentNeed = apps.get_model("programs", "UrgentNeed")
    WarningMessage = apps.get_model("programs", "WarningMessage")

    urgent_needs = UrgentNeed.objects.filter(white_label__code="co", functions__name__in=FIRST_STEP_FUNCTIONS)
    for urgent_need in urgent_needs.distinct():
        for field in URGENT_NEED_TEXT_FIELDS:
            _strip_from_translation(getattr(urgent_need, f"{field}_id"), FIRST_STEP_SENTENCE)

    for warning in WarningMessage.objects.filter(external_name=MYSPARK_WARNING):
        _strip_from_translation(warning.message_id, MYSPARK_SENTENCE)


class Migration(migrations.Migration):
    dependencies = [
        ("programs", "0222_remove_health_care_statuses_from_ma_nc_aca"),
        ("translations", "0006_move_zh_data"),
    ]

    operations = [
        # noop reverse: the old text names a date that has passed, so it is not put back
        migrations.RunPython(remove_passed_deadlines, migrations.RunPython.noop),
    ]
