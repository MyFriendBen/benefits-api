"""Save My Results when Twilio refuses the number itself (MFB-2551).

A landline, an unassigned number or one that replied STOP can't take a text, and
trying again won't change that. These were an unhandled 500 (a Sentry error per
attempt, and the popup's "try again"). Now `MessageUser.send_text` raises
`UntextableNumber` for those Twilio errors only, and the endpoint answers 422 so the
popup can say the number can't receive texts.
"""

import logging
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from twilio.base.exceptions import TwilioRestException

from authentication.models import User
from benefits.tests.cache_override import LOCAL_CACHE
from integrations.services.communications import MessageUser, UntextableNumber
from integrations.services.communications.message import UNTEXTABLE_NUMBER_CODES
from screener.models import Screen, WhiteLabel
from screener.throttles import RateWindow

URL = "/api/messages/"
PHONE = "+13035550100"
STOPPED = 21610
NOT_MOBILE = 21614
# Errors about our side, not the recipient's number.
AUTH_FAILED = 20003
BAD_FROM_NUMBER = 21606
TWILIO_RATE_LIMITED = 20429
# Often our From number lacking SMS, a region our account hasn't enabled, and a
# To/From combination Twilio can't route: each can be ours to fix.
SENDER_CANT_SMS = 21407
REGION_NOT_ENABLED = 21408
TO_FROM_COMBINATION = 21612


def twilio_error(code: int, status_code: int = 400) -> TwilioRestException:
    # Twilio's real messages quote the number, which is why it must not travel on.
    return TwilioRestException(status_code, "/Messages.json", msg=f"The 'To' number {PHONE} is refused.", code=code)


class SendTextTests(TestCase):
    def setUp(self):
        white_label = WhiteLabel.objects.create(name="Test State", code="test", state_code="TS")
        self.screen = Screen.objects.create(white_label=white_label, zipcode="78701", household_size=1, completed=True)
        client = mock.patch.object(MessageUser, "_cell_client")
        self.create = client.start().return_value.messages.create
        self.addCleanup(client.stop)

    def _send(self) -> bool:
        return MessageUser(self.screen, "en-us").send_text(PHONE, send_tests=True)

    def test_a_refused_number_raises_untextable_number(self):
        for code in sorted(UNTEXTABLE_NUMBER_CODES):
            with self.subTest(code=code):
                self.create.side_effect = twilio_error(code)

                with self.assertRaises(UntextableNumber) as raised:
                    self._send()

                self.assertEqual(raised.exception.code, code)

    def test_the_error_carries_the_code_and_not_the_number(self):
        """Twilio's message quotes the number; nothing of it reaches the new error,
        its message or its chained exceptions."""
        self.create.side_effect = twilio_error(STOPPED)

        with self.assertRaises(UntextableNumber) as raised:
            self._send()

        self.assertIn("21610", str(raised.exception))
        self.assertNotIn("3035550100", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_errors_about_our_side_are_not_blamed_on_the_number(self):
        """A bad sender or failed auth is ours to fix and must stay an error."""
        for code, status_code in (
            (AUTH_FAILED, 401),
            (BAD_FROM_NUMBER, 400),
            (TWILIO_RATE_LIMITED, 429),
            (SENDER_CANT_SMS, 400),
            (REGION_NOT_ENABLED, 400),
            (TO_FROM_COMBINATION, 400),
        ):
            with self.subTest(code=code):
                self.create.side_effect = twilio_error(code, status_code)

                with self.assertRaises(TwilioRestException):
                    self._send()

    def test_an_accepted_text_still_returns_true(self):
        self.assertTrue(self._send())


@override_settings(CACHES=LOCAL_CACHE)
class UntextableNumberEndpointTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        rates = mock.patch.object(
            RateWindow,
            "THROTTLE_RATES",
            {
                "message_ip": "100/hour",
                "message_ip_day": "100/day",
                "message_phone": "1/hour",
                "message_phone_day": "1/day",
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
        self.client.raise_request_exception = False

        client = mock.patch.object(MessageUser, "_cell_client")
        self.create = client.start().return_value.messages.create
        self.addCleanup(client.stop)

    def _text(self, ip: str = "203.0.113.1"):
        body = {"screen": str(self.screen.uuid), "type": "textScreen", "phone": PHONE}
        return self.client.post(URL, body, format="json", REMOTE_ADDR=ip)

    def test_a_refused_number_is_a_422_naming_the_reason(self):
        self.create.side_effect = twilio_error(NOT_MOBILE)

        response = self._text()

        self.assertEqual(response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
        self.assertEqual(response.json(), {"code": "untextable_number"})

    def test_a_refused_number_is_not_a_sentry_event(self):
        """It was an error event per attempt; nothing about it is ours to fix. Sentry
        hears of an unhandled exception (Django's integration) or a raised DRF error
        (`drf_exception_handler`), so the view must answer without raising."""
        self.create.side_effect = twilio_error(STOPPED)
        self.client.raise_request_exception = True

        with mock.patch("benefits.views.capture_message") as capture_message:
            response = self._text()

        self.assertEqual(response.status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
        capture_message.assert_not_called()

    def test_a_refused_number_is_logged_by_code_and_not_number(self):
        self.create.side_effect = twilio_error(STOPPED)

        with self.assertLogs("screener.views", level="INFO") as logs:
            self._text()

        logged = "\n".join(logs.output)
        self.assertIn("21610", logged)
        self.assertNotIn("3035550100", logged)

    def test_a_refused_number_does_not_spend_its_budget(self):
        """Nothing was sent, so the number's slot is given back (the phone limit is 1
        here): fixing it on Twilio's side, such as texting START, works at once."""
        self.create.side_effect = twilio_error(STOPPED)
        self.assertEqual(self._text(ip="198.51.100.1").status_code, status.HTTP_422_UNPROCESSABLE_ENTITY)
        self.create.side_effect = None

        self.assertEqual(self._text(ip="198.51.100.2").status_code, status.HTTP_201_CREATED)

    def test_a_refused_number_is_not_logged_as_sent(self):
        self.create.side_effect = twilio_error(STOPPED)

        self._text()

        self.assertFalse(self.screen.messages.exists())

    def test_other_twilio_errors_are_still_a_500(self):
        self.create.side_effect = twilio_error(AUTH_FAILED, 401)

        self.assertEqual(self._text().status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)


class RefusalLogIsEmittedTests(TestCase):
    """`assertLogs` installs its own handler, so it can't tell whether production
    emits these lines. The root logger has no handler, so the loggers need their own."""

    def test_the_refusal_loggers_reach_the_console_at_info(self):
        for name in ("screener.views", "authentication.views"):
            with self.subTest(logger=name):
                logger = logging.getLogger(name)

                self.assertTrue(logger.isEnabledFor(logging.INFO))
                self.assertIn("console", [handler.get_name() for handler in logger.handlers])
