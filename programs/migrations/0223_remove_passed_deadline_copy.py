"""
Remove screener text that names a deadline that has already passed.

- The CollegeInvest First Step urgent needs (functions `first_step` and `first_step_notifiable`)
  say, in their description, "Parents or legal guardians who apply by December 31, 2025 may also
  qualify for matching funds up to $500/year for the first 5 years." The whole sentence goes: the
  matching funds are tied to that deadline.
- The Denver MySpark warning (`myspark_date`) says "Applications open August 1, 2026. Apply before
  September 30, 2026 for the fall cycle." Both sentences go. With nothing left, the warning row is
  deleted, because the results page shows every warning on a program, even an empty one.

Neither has a source file to edit, so the text is changed in the database. Rows are found by
function name (any white label) and external name, never by id, since ids differ between
environments. Every translated field of the urgent needs is checked, because which one carries the
sentence isn't recorded anywhere in the repo.

A sentence is matched by its opening words through to the end of that sentence, so a difference in
the tail between environments doesn't matter. The opening words must start a sentence; otherwise
the migration stops and asks for an admin edit.

When nothing else is left in a field, every language is blanked. When other text remains, it is
machine-translated again, as 0207 does for type names. If that fails, or a hand-edited protected
translation would keep the old date, the migration stops rather than leave it showing. Re-running
it, or running it where the text is already gone, changes nothing.
"""

import re
from typing import TYPE_CHECKING, Optional

from django.conf import settings
from django.db import migrations, transaction
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

from integrations.clients.google_translate import Translate, is_auto_translatable

if TYPE_CHECKING:
    from programs.models import WarningMessage
    from translations.models import Translation

# Each sentence is given by its opening words; it runs on to its own full stop.
FIRST_STEP_FUNCTIONS = ("first_step", "first_step_notifiable")
FIRST_STEP_SENTENCES = ("Parents or legal guardians who apply by December 31, 2025",)
URGENT_NEED_TEXT_FIELDS = ("name", "description", "link", "warning", "website_description", "notification_message")

MYSPARK_WARNING = "myspark_date"
MYSPARK_SENTENCES = ("Applications open August 1, 2026", "Apply before September 30, 2026 for the fall cycle")

# What must be gone from every language afterwards, whatever the stored wording was.
FIRST_STEP_MARKERS = ("December 31, 2025",)
MYSPARK_MARKERS = ("September 30, 2026", "August 1, 2026")


_SPACE = r"[^\S\n]"  # whitespace other than a line break, a non-breaking space included
# A stop ends a sentence only when whitespace and then something other than a lowercase letter follows,
# so "$500.00/year" and "U.S. citizen" don't end it. A line end ends one too.
_END = r"(?:[.!?](?=\s+[^a-z\s]|\s*$)|(?=" + _SPACE + r"*(?:\n|$)))"
_START = rf"(?:^{_SPACE}*|(?<=[.!?])\s+)"


def _sentence_body(opening: str) -> str:
    # from the opening words to the stop that ends the sentence
    return re.escape(opening) + r"(?:(?![.!?](?:\s+[^a-z\s]|\s*$))[^\n])*" + _END


def contains_sentence(text: str, opening: str) -> bool:
    """True if a sentence of `text` starts with `opening`."""
    return re.search(rf"(?m){_START}{_sentence_body(opening)}", text) is not None


def remove_sentence(text: str, opening: str) -> str:
    """`text` without the sentence that starts with `opening`, with the gap closed up."""
    body = _sentence_body(opening)
    # a sentence that is a line of its own takes the line with it
    cleaned = re.sub(rf"(?m)^{_SPACE}*{body}{_SPACE}*(?:\n|$)", "", text)
    cleaned = re.sub(rf"(?m){_START}{body}", "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _english_text(translation: "Translation") -> str:
    translation.set_current_language(settings.LANGUAGE_CODE)
    return translation.text or ""


def _remaining_english(translation_id: int, openings: tuple[str, ...]) -> Optional[str]:
    """
    The English text of one Translation without the sentences that start with `openings`, or None if
    none of them is in it. Stops if one starts in the middle of a sentence.
    """
    from translations.models import Translation

    translation = Translation.objects.language(settings.LANGUAGE_CODE).get(pk=translation_id)
    english = _english_text(translation)
    remaining = english
    found = False
    for opening in openings:
        if opening not in remaining:
            continue
        if not contains_sentence(remaining, opening):
            raise RuntimeError(
                f"Translation '{translation.label}' has the passed deadline inside a longer sentence. "
                f"Edit it in the admin instead."
            )
        found = True
        remaining = remove_sentence(remaining, opening)
    return remaining if found else None


def _apply_remaining(translation_id: int, remaining: str) -> None:
    """Write `remaining` as the English text and bring every other language into line."""
    from translations.models import Translation

    translation = Translation.objects.language(settings.LANGUAGE_CODE).get(pk=translation_id)

    if not remaining:
        # Translate.languages leaves out the default language, so it is added back
        for lang in [settings.LANGUAGE_CODE, *Translate.languages]:
            Translation.objects.edit_translation_by_id(translation_id, lang, "", manual=True)
        return

    if not is_auto_translatable(remaining):
        raise RuntimeError(
            f"Translation '{translation.label}' has text besides the passed deadline that can't be machine "
            f"translated. Edit it in the admin instead."
        )
    # The machine write below replaces every other language, so a hand-edited row would lose its edit, and a
    # protected one (no_auto) is skipped and would keep the old date. Stop before anything changes.
    hand_edited = [
        lang for lang in Translate.languages if Translation.objects.language(lang).get(pk=translation_id).edited
    ]
    if hand_edited:
        raise RuntimeError(
            f"Translation '{translation.label}' is hand-edited in {', '.join(hand_edited)}, and re-translating "
            f"it would replace that. Edit it in the admin instead."
        )
    # strict, so a language Google mangles stops the migration instead of keeping the old date
    translated = Translate().bulk_translate(Translate.languages, [remaining]).get(remaining, {})
    Translation.objects.edit_translation_by_id(translation_id, settings.LANGUAGE_CODE, remaining, manual=True)
    for lang in Translate.languages:
        if lang != settings.LANGUAGE_CODE:
            Translation.objects.edit_translation_by_id(translation_id, lang, translated[lang], manual=False)


def _assert_gone(translation_ids: list[int], markers: tuple[str, ...]) -> None:
    """Stop if a marker is still in any language, so a missed or skipped row isn't reported as done."""
    from translations.models import Translation

    still_there = []
    for translation in Translation.objects.filter(pk__in=translation_ids).prefetch_related("translations"):
        for row in translation.translations.all():
            for marker in markers:
                if marker in (row.text or ""):
                    still_there.append(f"'{marker}' in {translation.label} ({row.language_code})")
    if still_there:
        raise RuntimeError(f"The passed deadline is still in: {'; '.join(sorted(still_there))}. Edit it in the admin.")


def _text_of(translation_id: int) -> str:
    from translations.models import Translation

    translation = Translation.objects.language(settings.LANGUAGE_CODE).get(pk=translation_id)
    return _english_text(translation).strip()


def _delete_warning(warning: "WarningMessage") -> None:
    """Delete a warning and the translation rows only it used."""
    from translations.models import Translation

    translation_ids = {warning.message_id, warning.link_url_id, warning.link_text_id}
    warning.delete()

    WarningMessage = type(warning)
    for translation_id in translation_ids:
        in_use = (
            WarningMessage.objects.filter(message_id=translation_id).exists()
            or WarningMessage.objects.filter(link_url_id=translation_id).exists()
            or WarningMessage.objects.filter(link_text_id=translation_id).exists()
        )
        if not in_use:
            Translation.objects.filter(pk=translation_id).delete()


def remove_passed_deadlines(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    from translations.models import _invalidate_translation_cache

    UrgentNeed = apps.get_model("programs", "UrgentNeed")
    WarningMessage = apps.get_model("programs", "WarningMessage")

    first_step_ids: list[int] = []
    urgent_needs = UrgentNeed.objects.filter(functions__name__in=FIRST_STEP_FUNCTIONS)
    for urgent_need in urgent_needs.distinct():
        for field in URGENT_NEED_TEXT_FIELDS:
            translation_id = getattr(urgent_need, f"{field}_id")
            first_step_ids.append(translation_id)
            remaining = _remaining_english(translation_id, FIRST_STEP_SENTENCES)
            if remaining is not None:
                _apply_remaining(translation_id, remaining)

    myspark_ids: list[int] = []
    for warning in WarningMessage.objects.filter(external_name=MYSPARK_WARNING):
        remaining = _remaining_english(warning.message_id, MYSPARK_SENTENCES)
        if remaining is None:
            myspark_ids.append(warning.message_id)
        elif not remaining and (_text_of(warning.link_url_id) or _text_of(warning.link_text_id)):
            # the link would be lost with the row; leave that call to a person
            raise RuntimeError(f"Warning '{warning.external_name}' has a link or link text, so it isn't deleted. Edit it in the admin.")
        elif not remaining:
            _delete_warning(warning)
        else:
            myspark_ids.append(warning.message_id)
            _apply_remaining(warning.message_id, remaining)

    _assert_gone(first_step_ids, FIRST_STEP_MARKERS)
    _assert_gone(myspark_ids, MYSPARK_MARKERS)
    # Each edit cleared the cache before this transaction committed; clear it again once it has
    transaction.on_commit(_invalidate_translation_cache)


class Migration(migrations.Migration):
    dependencies = [
        ("programs", "0222_remove_health_care_statuses_from_ma_nc_aca"),
        ("translations", "0006_move_zh_data"),
    ]

    operations = [
        # noop reverse: the old text names a date that has passed, so it is not put back
        migrations.RunPython(remove_passed_deadlines, migrations.RunPython.noop),
    ]
