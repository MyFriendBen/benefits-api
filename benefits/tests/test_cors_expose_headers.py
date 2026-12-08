"""The frontend, on another origin, can read Retry-After from a 429 (MFB-2551).

Browsers hide every response header outside the CORS safelist from cross-origin
scripts unless the server exposes it, so without this the popup can't say how long
to wait.
"""

from unittest import mock

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from authentication.models import User
from benefits.tests.cache_override import LOCAL_CACHE
from screener.models import Screen, WhiteLabel
from screener.throttles import RateWindow

FRONTEND_ORIGIN = "https://screener.example.org"


@override_settings(CACHES=LOCAL_CACHE)
@mock.patch("screener.views.MessageUser")
class RetryAfterIsExposedTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        rates = mock.patch.object(
            RateWindow,
            "THROTTLE_RATES",
            {
                "message_ip": "1/hour",
                "message_ip_day": "10/day",
                "message_phone": "5/hour",
                "message_phone_day": "10/day",
            },
        )
        rates.start()
        self.addCleanup(rates.stop)

        white_label = WhiteLabel.objects.create(name="Test State", code="test", state_code="TS")
        self.screen = Screen.objects.create(white_label=white_label, zipcode="78701", household_size=1, completed=True)
        user = User.objects.create_user(email_or_cell="frontend@example.com", password="password")
        user.user_permissions.add(Permission.objects.get(codename="add_message", content_type__app_label="screener"))
        self.client = APIClient()
        self.client.force_authenticate(user=user)

    def _post(self):
        return self.client.post(
            "/api/messages/",
            {"screen": str(self.screen.uuid), "email": "a@example.com"},
            format="json",
            REMOTE_ADDR="203.0.113.1",
            HTTP_ORIGIN=FRONTEND_ORIGIN,
        )

    def test_a_cross_origin_429_exposes_retry_after(self, message_user):
        self._post()

        response = self._post()

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", response)
        exposed = [header.strip().lower() for header in response["Access-Control-Expose-Headers"].split(",")]
        self.assertIn("retry-after", exposed)
