from django.test import TestCase

from programs.models import FederalPoveryLimit, UrgentNeed
from programs.urgent_needs.co.co_legal_services import CoLegalServices
from programs.util import Dependencies
from screener.models import HouseholdMember, IncomeStream, Screen, WhiteLabel
from translations.models import Translation


class TestCoLegalServices(TestCase):
    # 2026 FPL for household_size=3 is $27,320; 125% = $34,150
    FPL_SIZE_3 = 27_320
    INCOME_LIMIT = 34_150

    def setUp(self):
        self.white_label = WhiteLabel.objects.create(name="Colorado", code="co", state_code="CO")
        year, _ = FederalPoveryLimit.objects.get_or_create(year="2026", defaults={"period": "2026"})
        prefix = "test_urgent_need.co_legal_services"
        self.urgent_need = UrgentNeed.objects.create(
            white_label=self.white_label,
            external_name="co_legal_services",
            year=year,
            name=Translation.objects.add_translation(f"{prefix}.name", "Test"),
            description=Translation.objects.add_translation(f"{prefix}.description", "Test"),
            link=Translation.objects.add_translation(f"{prefix}.link", "https://example.com"),
            website_description=Translation.objects.add_translation(f"{prefix}.website_description", "Test"),
            warning=Translation.objects.add_translation(f"{prefix}.warning", ""),
            notification_message=Translation.objects.add_translation(f"{prefix}.notification_message", ""),
        )
        self.screen = Screen.objects.create(
            white_label=self.white_label,
            agree_to_tos=True,
            zipcode="80205",
            county="Denver County",
            household_size=3,
            household_assets=0,
            needs_legal_services=True,
            completed=False,
        )

    def _calc(self, yearly_income, age=35):
        member = HouseholdMember.objects.create(screen=self.screen, relationship="headOfHousehold", age=age)
        IncomeStream.objects.create(
            screen=self.screen, household_member=member, type="wages", amount=yearly_income, frequency="yearly"
        )
        return CoLegalServices(self.screen, self.urgent_need, Dependencies(), {}).eligible()

    def test_eligible_below_poverty_level(self):
        self.assertTrue(self._calc(self.FPL_SIZE_3 - 1))

    def test_eligible_between_100_and_125_percent(self):
        self.assertTrue(self._calc(self.FPL_SIZE_3 + 1))

    def test_eligible_at_income_limit(self):
        self.assertTrue(self._calc(self.INCOME_LIMIT))

    def test_not_eligible_one_dollar_over_limit(self):
        self.assertFalse(self._calc(self.INCOME_LIMIT + 1))

    def test_eligible_at_60_over_income_limit(self):
        self.assertTrue(self._calc(self.INCOME_LIMIT * 2, age=60))

    def test_income_limit_above_eight_people(self):
        self.screen.household_size = 9
        # 55,720 + 5,680 = 61,400; 125% = $76,750
        self.assertTrue(self._calc(76_750))
