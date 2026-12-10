"""
Tests for the MFB-2704 migrations that add the "Reentry resources" urgent need type
and category.

pytest runs with --nomigrations, so the migration functions are called directly.
"""

import importlib
from unittest.mock import patch

from django.apps import apps as django_apps
from django.conf import settings
from django.test import TestCase

from programs.models import UrgentNeedCategory, UrgentNeedType
from screener.urgent_needs import NEED_CATEGORY_FIELDS

type_migration = importlib.import_module("programs.migrations.0218_add_reentry_resources_urgent_need_type")
category_migration = importlib.import_module("programs.migrations.0219_add_reentry_resources_category")


class TestAddReentryResourcesUrgentNeedType(TestCase):
    def setUp(self) -> None:
        # The migration machine-translates the name; keep tests off the network.
        translate = patch.object(type_migration, "Translate")
        self.translate = translate.start()
        self.translate.return_value.bulk_translate.return_value = {}
        self.addCleanup(translate.stop)

    def test_creates_a_shared_type_with_icon_and_english_name(self) -> None:
        type_migration.forward(None, None)

        urgent_need_type = UrgentNeedType.objects.get(external_name="reentry_resources")
        self.assertIsNone(urgent_need_type.white_label)
        self.assertEqual(urgent_need_type.icon_name, "reentry_resources")
        self.assertEqual(urgent_need_type.name.get_lang(settings.LANGUAGE_CODE).text, "Reentry resources")

    def test_stores_machine_translations(self) -> None:
        self.translate.return_value.bulk_translate.return_value = {
            "Reentry resources": {"es": "Recursos para la reintegración"}
        }

        type_migration.forward(None, None)

        urgent_need_type = UrgentNeedType.objects.get(external_name="reentry_resources")
        self.assertEqual(urgent_need_type.name.get_lang("es").text, "Recursos para la reintegración")

    def test_a_translation_outage_does_not_fail_the_migration(self) -> None:
        self.translate.return_value.bulk_translate.side_effect = RuntimeError("translate is down")

        type_migration.forward(None, None)

        self.assertTrue(UrgentNeedType.objects.filter(external_name="reentry_resources").exists())

    def test_running_twice_does_not_duplicate(self) -> None:
        type_migration.forward(None, None)
        type_migration.forward(None, None)

        self.assertEqual(UrgentNeedType.objects.filter(external_name="reentry_resources").count(), 1)

    def test_backward_removes_the_type(self) -> None:
        type_migration.forward(None, None)

        type_migration.backward(None, None)

        self.assertFalse(UrgentNeedType.objects.filter(external_name="reentry_resources").exists())


class TestAddReentryResourcesCategory(TestCase):
    def test_seeds_a_category_the_screener_recognizes(self) -> None:
        category_migration.add_urgent_need_category(django_apps, None)

        self.assertTrue(UrgentNeedCategory.objects.filter(name="reentry resources").exists())
        self.assertIn("reentry resources", NEED_CATEGORY_FIELDS)

    def test_running_twice_does_not_duplicate(self) -> None:
        category_migration.add_urgent_need_category(django_apps, None)
        category_migration.add_urgent_need_category(django_apps, None)

        self.assertEqual(UrgentNeedCategory.objects.filter(name="reentry resources").count(), 1)
