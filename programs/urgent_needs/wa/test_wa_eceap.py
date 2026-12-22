from django.test import TestCase

from programs.models import UrgentNeed
from programs.urgent_needs.wa.wa_eceap import WaEceap
from programs.util import Dependencies
from screener.models import HouseholdMember, Screen, WhiteLabel
from translations.models import Translation


def make_urgent_need(white_label):
    prefix = "test_urgent_need.wa_eceap"
    return UrgentNeed.objects.create(
        white_label=white_label,
        external_name="wa_eceap",
        name=Translation.objects.add_translation(f"{prefix}.name", "ECEAP"),
        description=Translation.objects.add_translation(f"{prefix}.description", "Test"),
        link=Translation.objects.add_translation(f"{prefix}.link", "https://example.com"),
        website_description=Translation.objects.add_translation(f"{prefix}.website_description", "Test"),
        warning=Translation.objects.add_translation(f"{prefix}.warning", ""),
        notification_message=Translation.objects.add_translation(f"{prefix}.notification_message", ""),
    )


class TestWaEceap(TestCase):
    def setUp(self):
        self.white_label = WhiteLabel.objects.create(name="Washington", code="wa", state_code="WA")
        self.urgent_need = make_urgent_need(self.white_label)
        self.screen = Screen.objects.create(
            white_label=self.white_label,
            agree_to_tos=True,
            zipcode="98101",
            county="King County",
            household_size=2,
            household_assets=0,
            completed=False,
        )
        HouseholdMember.objects.create(screen=self.screen, relationship="headOfHousehold", age=32)

    def _child(self, age):
        return HouseholdMember.objects.create(screen=self.screen, relationship="child", age=age)

    def _eligible(self, missing=None):
        return WaEceap(self.screen, self.urgent_need, missing or Dependencies(), {}).calc()

    def test_shown_for_a_child_aged_two(self):
        self._child(2)
        self.assertTrue(self._eligible())

    def test_shown_for_a_child_aged_four(self):
        self._child(4)
        self.assertTrue(self._eligible())

    def test_not_shown_for_a_child_aged_one(self):
        self._child(1)
        self.assertFalse(self._eligible())

    def test_not_shown_for_a_child_aged_five(self):
        self._child(5)
        self.assertFalse(self._eligible())

    def test_not_shown_without_children(self):
        self.assertFalse(self._eligible())

    def test_shown_at_any_income(self):
        self._child(3)
        HouseholdMember.objects.filter(screen=self.screen, relationship="headOfHousehold").update(has_income=True)
        self.assertTrue(self._eligible())

    def test_not_calculated_when_age_is_missing(self):
        self._child(3)
        self.assertFalse(self._eligible(Dependencies(["age"])))
