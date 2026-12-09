# MFB-2704: seeds the "reentry resources" UrgentNeedCategory ("Type short").
#
# 0218 created the shared UrgentNeedType (the heading shown on the resource card), but
# results-page matching is driven by a separate field: resource selection filters
# UrgentNeed.type_short__name against NEED_CATEGORY_FIELDS (screener/urgent_needs.py),
# and "reentry resources" didn't exist as an UrgentNeedCategory row.
#
# UrgentNeedCategory has no white_label field (it's a shared, platform-wide list), so
# only superusers can create rows in the admin. Seeding it here avoids that bottleneck
# and guarantees the exact string matches NEED_CATEGORY_FIELDS.

from django.db import migrations

NEW_URGENT_NEED_CATEGORY = "reentry resources"


def add_urgent_need_category(apps, schema_editor):
    UrgentNeedCategory = apps.get_model("programs", "UrgentNeedCategory")
    UrgentNeedCategory.objects.get_or_create(name=NEW_URGENT_NEED_CATEGORY)


class Migration(migrations.Migration):

    dependencies = [
        ("programs", "0218_add_reentry_resources_urgent_need_type"),
    ]

    operations = [
        # Reverse is a no-op: UrgentNeedCategory has no field that distinguishes a row
        # created here from one that already existed or was reused later (the import
        # command's _set_categories also get_or_create()s by this same name).
        migrations.RunPython(add_urgent_need_category, migrations.RunPython.noop),
    ]
