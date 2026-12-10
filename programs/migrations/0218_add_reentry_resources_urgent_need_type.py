# MFB-2704: adds the shared "Reentry resources" urgent need type.
#
# Like 0207 and 0209, the type is a shared row (white_label = NULL) so other states can
# use it later. Only Illinois offers the matching immediate-needs tile for now. The
# English name is machine-translated here, with an outage-safe fallback.
#
# The icon name "reentry_resources" matches the key in the frontend's ICON_NAME_MAP
# (benefits-calculator/src/Components/Results/helpers.ts).

from typing import TYPE_CHECKING

from django.conf import settings
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

from integrations.clients.google_translate import Translate, is_auto_translatable

if TYPE_CHECKING:
    from programs.models import UrgentNeedType

EXTERNAL_NAME = "reentry_resources"
ICON_NAME = "reentry_resources"
DISPLAY_NAME = "Reentry resources"


def forward(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    # Real models rather than apps.get_model: new_urgent_need_type and
    # add_translation need parler internals unavailable on historical models.
    from programs.models import CategoryIconName, UrgentNeedType

    if UrgentNeedType.objects.filter(external_name=EXTERNAL_NAME).exists():
        return

    if not CategoryIconName.objects.filter(name=ICON_NAME).exists():
        CategoryIconName.objects.create(name=ICON_NAME)

    urgent_need_type = UrgentNeedType.objects.new_urgent_need_type(None, EXTERNAL_NAME, ICON_NAME)
    _set_name(urgent_need_type, DISPLAY_NAME)


def _set_name(urgent_need_type: "UrgentNeedType", text: str) -> None:
    """Set the English name and machine-translate the rest (same approach as 0207)."""
    from translations.models import Translation

    translation = Translation.objects.add_translation(label=urgent_need_type.name.label, default_message=text)

    if not is_auto_translatable(text):
        return

    try:
        translated = Translate().bulk_translate(Translate.languages, [text], strict=False).get(text, {})
    except Exception:
        # A translation outage must not fail the migration; English is already
        # saved and the rest can be filled in from the admin.
        return

    for lang, translated_text in translated.items():
        if lang == settings.LANGUAGE_CODE:
            continue
        Translation.objects.edit_translation_by_id(translation.id, lang, translated_text, manual=False)


def backward(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Delete the type and its name Translation if nothing else references it."""
    from django.db import transaction
    from django.db.models import ProtectedError

    from programs.models import UrgentNeedType
    from translations.models import Translation

    urgent_need_type = UrgentNeedType.objects.filter(external_name=EXTERNAL_NAME).first()
    if urgent_need_type is None:
        return

    translation_id = urgent_need_type.name_id
    urgent_need_type.delete()

    try:
        with transaction.atomic():
            Translation.objects.filter(id=translation_id).delete()
    except ProtectedError:
        pass


class Migration(migrations.Migration):

    dependencies = [
        ("programs", "0217_alter_program_base_program_etv"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
