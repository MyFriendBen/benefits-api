"""Throttles on the sign-up step's results text (MFB-2553).

`PUT /api/users/<screen_uuid>/` creates a user and, for a new CMS contact, emails and
texts the submitted address and number their results, behind the same shared
frontend token as Save My Results. These tests assert the throttle engages there,
shares its counters with Save My Results, and, as on that endpoint, that only a text
Twilio accepted spends a number's budget.

The rules themselves (sliding windows, failing open, a rejected request costing
nothing) are covered in `screener/tests/test_message_throttles.py`; this file covers
what is specific to the sign-up endpoint. The cache and rates are pinned the same way.
"""

from typing import Any, Optional
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from authentication.models import User
from benefits.tests.cache_override import LOCAL_CACHE
from integrations.services.communications import UntextableNumber
from integrations.services.communications.benji_sms_hash import InvalidPhoneNumber
from screener.models import Screen, WhiteLabel
from screener.throttles import RateWindow, SaveResultsRateThrottle, SignUpRateThrottle

MESSAGES_URL = "/api/messages/"
PHONE = "+13035550100"
OTHER_PHONE = "+13035550101"
UNKNOWN_SCREEN = "00000000-0000-0000-0000-000000000000"

RATES = {
    "message_ip": "4/hour",
    "message_ip_day": "6/day",
    "message_phone": "2/hour",
    "message_phone_day": "3/day",
}
IP_HOUR, IP_DAY, PHONE_HOUR, PHONE_DAY = (int(rate.split("/")[0]) for rate in RATES.values())

OK = status.HTTP_204_NO_CONTENT
THROTTLED = status.HTTP_429_TOO_MANY_REQUESTS
FAILED = status.HTTP_500_INTERNAL_SERVER_ERROR

# 01:00 UTC, so the tests' waits stay inside one daily window.
ONE_AM_UTC = 20833 * 86400 + 3600
HOUR_CLEARED = 2 * 3600


@override_settings(CACHES=LOCAL_CACHE)
@mock.patch("authentication.views.get_cms_integration")
@mock.patch("authentication.views.MessageUser")
class SignUpThrottleTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

        rates = mock.patch.object(RateWindow, "THROTTLE_RATES", RATES)
        rates.start()
        self.addCleanup(rates.stop)

        self.now = ONE_AM_UTC
        clock = mock.patch.object(RateWindow, "timer", staticmethod(lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)

        self.white_label = WhiteLabel.objects.create(name="Test State", code="test", state_code="TS")

        # The frontend's token user. DjangoModelPermissions maps PUT to change_user and
        # the Save My Results POST to add_message.
        token_user = User.objects.create_user(email_or_cell="frontend@example.com", password="password")
        token_user.user_permissions.add(
            Permission.objects.get(codename="change_user", content_type__app_label="authentication"),
            Permission.objects.get(codename="add_message", content_type__app_label="screener"),
        )
        self.client = APIClient()
        self.client.force_authenticate(user=token_user)
        self.client.raise_request_exception = False

    def _integration(self, get_cms_integration) -> mock.Mock:
        """The CMS contact instance the view creates; a new contact by default."""
        integration = get_cms_integration.return_value.return_value
        integration.should_add.return_value = True
        integration.add.return_value = "contact-1"
        return integration

    def _screen(self, user: Optional[User] = None) -> Screen:
        return Screen.objects.create(
            white_label=self.white_label, zipcode="78701", household_size=1, completed=True, user=user
        )

    def _body(self, cell: Optional[Any] = PHONE, email: Optional[str] = None) -> dict[str, Any]:
        return {
            "email_or_cell": email or cell,
            "cell": cell,
            "email": email,
            "first_name": "Graciela",
            "last_name": "Lopez",
            "explicit_tcpa_consent": True,
            "language_code": "en",
            "send_offers": False,
            "send_updates": True,
        }

    def _sign_up(self, ip: str = "203.0.113.1", screen: Optional[str] = None, **body) -> int:
        """One sign-up step submission, for a fresh screen unless `screen` is given."""
        uuid = screen or str(self._screen().uuid)
        return self.client.put(f"/api/users/{uuid}/", self._body(**body), format="json", REMOTE_ADDR=ip).status_code

    def _sign_ups(self, count: int, phone: str = PHONE, **kwargs) -> list[int]:
        """`count` sign-ups texting one number, each from a different IP: only the
        phone budget is in play."""
        return [self._sign_up(ip=f"198.51.100.{i}", cell=phone, **kwargs) for i in range(count)]

    def _save_my_results(self, ip: str = "203.0.113.1", **payload) -> int:
        body = {"screen": str(self._screen().uuid), "type": "textScreen", **payload}
        with mock.patch("screener.views.MessageUser"):
            return self.client.post(MESSAGES_URL, body, format="json", REMOTE_ADDR=ip).status_code

    def _wait(self, seconds: int) -> None:
        self.now += seconds

    # Per phone

    def test_phone_throttle_returns_429_after_the_hourly_limit_from_any_ip(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)

        self.assertEqual(self._sign_ups(PHONE_HOUR + 1), [OK] * PHONE_HOUR + [THROTTLED])
        self.assertEqual(message_user.return_value.send_text.call_count, PHONE_HOUR)

    def test_phone_daily_ceiling_holds_once_the_hour_has_passed(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)

        self.assertEqual(self._sign_ups(PHONE_HOUR), [OK] * PHONE_HOUR)
        self._wait(HOUR_CLEARED)
        self.assertEqual(self._sign_ups(PHONE_DAY - PHONE_HOUR), [OK] * (PHONE_DAY - PHONE_HOUR))
        self._wait(HOUR_CLEARED)

        self.assertEqual(self._sign_ups(1), [THROTTLED])

    def test_formatting_variants_share_one_budget(self, message_user, get_cms_integration):
        """Reformatting the number must not buy a fresh budget, and the number texted
        is the E.164 form the throttle counted."""
        self._integration(get_cms_integration)
        variants = ["+1 (303) 555-0100", "+1-303-555-0100", "+13035550100"]

        statuses = [self._sign_up(ip=f"198.51.100.{i}", cell=phone) for i, phone in enumerate(variants)]

        self.assertEqual(statuses, [OK] * PHONE_HOUR + [THROTTLED])
        self.assertEqual(message_user.return_value.send_text.call_args_list, [mock.call(PHONE)] * PHONE_HOUR)

    def test_a_typo_fix_is_a_different_budget(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)
        self._sign_ups(PHONE_HOUR)

        self.assertEqual(self._sign_up(ip="198.51.100.200", cell=OTHER_PHONE), OK)

    def test_email_only_sign_ups_have_no_phone_budget(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)

        statuses = [
            self._sign_up(ip=f"198.51.100.{i}", cell=None, email=f"person{i}@example.com") for i in range(PHONE_DAY + 1)
        ]

        self.assertEqual(statuses, [OK] * (PHONE_DAY + 1))
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_blank_cell_is_an_email_only_sign_up(self, message_user, get_cms_integration):
        """`User.save` stores a blank cell as NULL, so it is no number: saved and
        emailed, not texted."""
        self._integration(get_cms_integration)

        for i, cell in enumerate(("", "  ")):
            with self.subTest(cell=cell):
                screen = self._screen()
                email = f"person{i}@example.com"

                self.assertEqual(self._sign_up(screen=str(screen.uuid), cell=cell, email=email), OK)

                message_user.return_value.email.assert_called_with(email)
                screen.refresh_from_db()
                self.assertIsNotNone(screen.user)

        message_user.return_value.send_text.assert_not_called()

    # Shared with Save My Results

    def test_save_my_results_texts_spend_the_sign_up_budget(self, message_user, get_cms_integration):
        """One budget per number across both endpoints, or a script could text a
        number twice its limit by alternating them."""
        self._integration(get_cms_integration)
        for i in range(PHONE_HOUR):
            self.assertEqual(self._save_my_results(ip=f"198.51.100.{i}", phone=PHONE), status.HTTP_201_CREATED)

        self.assertEqual(self._sign_up(ip="198.51.100.200"), THROTTLED)
        message_user.assert_not_called()

    def test_sign_up_texts_spend_the_save_my_results_budget(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)
        self._sign_ups(PHONE_HOUR)

        self.assertEqual(self._save_my_results(ip="198.51.100.200", phone=PHONE), THROTTLED)

    def test_the_ip_budget_is_shared_too(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)
        for i in range(IP_HOUR - 1):
            self._save_my_results(email=f"person{i}@example.com")

        self.assertEqual(self._sign_up(cell=OTHER_PHONE), OK)
        self.assertEqual(self._sign_up(cell=PHONE), THROTTLED)

    # Per IP

    def test_ip_throttle_counts_sign_ups_to_different_numbers(self, message_user, get_cms_integration):
        """The case the ticket is about: one caller, many numbers."""
        self._integration(get_cms_integration)

        statuses = [self._sign_up(cell=f"+1303555{i:04d}") for i in range(IP_HOUR + 1)]

        self.assertEqual(statuses, [OK] * IP_HOUR + [THROTTLED])
        self.assertEqual(message_user.return_value.send_text.call_count, IP_HOUR)

    def test_other_methods_do_not_spend_the_ip_budget(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)
        url = f"/api/users/{self._screen().uuid}/"
        for _ in range(IP_HOUR * 2):
            self.client.get(url, REMOTE_ADDR="203.0.113.1")
            self.client.options(url, REMOTE_ADDR="203.0.113.1")

        self.assertEqual([self._sign_up(cell=f"+1303555{i:04d}") for i in range(IP_HOUR)], [OK] * IP_HOUR)

    def test_patch_is_not_routed(self, message_user, get_cms_integration):
        """The throttle counts PUT only, so PATCH must not reach the sending code."""
        self._integration(get_cms_integration)
        screen = self._screen()

        response = self.client.patch(f"/api/users/{screen.uuid}/", self._body(), format="json")

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        message_user.assert_not_called()
        screen.refresh_from_db()
        self.assertIsNone(screen.user)

    def test_a_throttled_response_says_when_to_retry(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)
        self._sign_ups(PHONE_HOUR)

        response = self.client.put(
            f"/api/users/{self._screen().uuid}/", self._body(), format="json", REMOTE_ADDR="198.51.100.200"
        )

        self.assertEqual(response.status_code, THROTTLED)
        self.assertGreater(int(response["Retry-After"]), 0)

    def test_a_throttled_sign_up_sends_nothing_and_saves_no_user(self, message_user, get_cms_integration):
        integration = self._integration(get_cms_integration)
        self._sign_ups(PHONE_HOUR)
        message_user.reset_mock()
        integration.reset_mock()
        screen = self._screen()

        self.assertEqual(self._sign_up(ip="198.51.100.200", screen=str(screen.uuid)), THROTTLED)

        message_user.assert_not_called()
        integration.add.assert_not_called()
        screen.refresh_from_db()
        self.assertIsNone(screen.user)

    # Only a text Twilio accepted counts against the number

    def test_a_failed_text_does_not_spend_the_phone_budget(self, message_user, get_cms_integration):
        """The view swallows send errors (the contact is kept), so this is a 204, and
        a Twilio outage must not lock the number out once it recovers."""
        self._integration(get_cms_integration)
        message_user.return_value.send_text.side_effect = RuntimeError("Twilio is down")
        failures = self._sign_ups(PHONE_DAY * 2)
        message_user.return_value.send_text.side_effect = None

        self.assertEqual(failures, [OK] * (PHONE_DAY * 2))
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_number_twilio_refuses_is_logged_not_sent_to_sentry(self, message_user, get_cms_integration):
        """The sign-up still succeeds, the number's budget is untouched, and nothing
        about it is ours to fix, so it is an INFO line with the Twilio code only."""
        self._integration(get_cms_integration)
        message_user.return_value.send_text.side_effect = UntextableNumber(21610)

        with mock.patch("authentication.views.capture_exception") as capture_exception, self.assertLogs(
            "authentication.views", level="INFO"
        ) as logs:
            statuses = self._sign_ups(PHONE_DAY * 2)

        self.assertEqual(statuses, [OK] * (PHONE_DAY * 2))
        capture_exception.assert_not_called()
        self.assertIn("21610", "\n".join(logs.output))
        message_user.return_value.send_text.side_effect = None
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_failed_email_does_not_spend_the_phone_budget(self, message_user, get_cms_integration):
        """A failed email skips the text, so nothing was sent to the number."""
        self._integration(get_cms_integration)
        message_user.return_value.email.side_effect = RuntimeError("SendGrid is down")

        self._sign_ups(PHONE_DAY * 2, email="same@example.com")

        message_user.return_value.send_text.assert_not_called()
        message_user.return_value.email.side_effect = None
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_text_not_sent_does_not_spend_the_phone_budget(self, message_user, get_cms_integration):
        """`send_text` sends nothing for a test screen or in DEBUG, and says so."""
        self._integration(get_cms_integration)
        message_user.return_value.send_text.return_value = False

        self.assertEqual(self._sign_ups(PHONE_DAY * 2), [OK] * (PHONE_DAY * 2))
        message_user.return_value.log.assert_not_called()

        message_user.return_value.send_text.return_value = True
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_text_that_was_sent_counts_even_if_logging_it_fails(self, message_user, get_cms_integration):
        """Twilio accepted it, so the person got it."""
        self._integration(get_cms_integration)
        message_user.return_value.log.side_effect = RuntimeError("database write failed")

        self.assertEqual(self._sign_ups(PHONE_HOUR + 1), [OK] * PHONE_HOUR + [THROTTLED])

    def test_a_text_that_was_sent_counts_even_if_the_request_then_fails(self, message_user, get_cms_integration):
        """An error after Twilio accepted the text (here, anonymizing the user) is a
        500, but the text went out and a retry must not send another outside the
        budget."""
        self._integration(get_cms_integration)

        with mock.patch.object(User, "anonomize", side_effect=RuntimeError("database write failed")):
            statuses = self._sign_ups(PHONE_HOUR + 1)

        self.assertEqual(statuses, [FAILED] * PHONE_HOUR + [THROTTLED])
        self.assertEqual(message_user.return_value.send_text.call_count, PHONE_HOUR)

    def test_a_returning_user_does_not_spend_the_phone_budget(self, message_user, get_cms_integration):
        """An existing user's offers update sends nothing."""
        integration = self._integration(get_cms_integration)
        user = User.objects.create_user(email_or_cell="contact-9+abc@myfriendben.org")
        user.external_id = "contact-9"
        user.save()
        screen = str(self._screen(user=user).uuid)

        for i in range(PHONE_DAY * 2):
            self.assertEqual(self._sign_up(ip=f"198.51.100.{i}", screen=screen), OK)

        integration.update.assert_called()
        message_user.return_value.send_text.assert_not_called()
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_an_existing_user_new_to_the_cms_is_not_texted(self, message_user, get_cms_integration):
        """The throttle keyed on the request's `cell`, which an existing user's update
        ignores, so the stored number would be texted outside its budget."""
        integration = self._integration(get_cms_integration)
        user = User.objects.create_user(email_or_cell=OTHER_PHONE)
        user.cell = OTHER_PHONE
        user.send_updates = True
        user.save()
        screen = str(self._screen(user=user).uuid)

        for i in range(PHONE_DAY * 2):
            self.assertEqual(self._sign_up(ip=f"198.51.100.{i}", screen=screen), OK)

        integration.add.assert_called()
        message_user.return_value.send_text.assert_not_called()
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_contact_the_cms_does_not_add_does_not_spend_the_phone_budget(self, message_user, get_cms_integration):
        self._integration(get_cms_integration).should_add.return_value = False

        self.assertEqual(self._sign_ups(PHONE_DAY * 2), [OK] * (PHONE_DAY * 2))
        message_user.return_value.send_text.assert_not_called()

        get_cms_integration.return_value.return_value.should_add.return_value = True
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_an_unknown_screen_is_a_404_and_spends_nothing(self, message_user, get_cms_integration):
        """Nobody can use up a number's day without texting it."""
        self._integration(get_cms_integration)

        for bad in (UNKNOWN_SCREEN, "not-a-uuid"):
            with self.subTest(screen=bad):
                self.assertEqual(self._sign_ups(PHONE_DAY, screen=bad), [status.HTTP_404_NOT_FOUND] * PHONE_DAY)

        message_user.assert_not_called()
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_an_invalid_sign_up_spends_nothing(self, message_user, get_cms_integration):
        self._integration(get_cms_integration)

        statuses = self._sign_ups(PHONE_DAY * 2, email="not-an-email")

        self.assertEqual(statuses, [status.HTTP_400_BAD_REQUEST] * (PHONE_DAY * 2))
        message_user.assert_not_called()
        self.assertEqual(self._sign_up(ip="198.51.100.200"), OK)

    def test_a_cell_the_throttle_cannot_read_is_refused_and_not_saved(self, message_user, get_cms_integration):
        """A number with no phone budget must not be texted, so it isn't accepted."""
        self._integration(get_cms_integration)

        for cell in ("555-0100", 13035550100, [PHONE]):
            with self.subTest(cell=cell):
                screen = self._screen()
                self.assertEqual(self._sign_up(screen=str(screen.uuid), cell=cell), status.HTTP_400_BAD_REQUEST)
                screen.refresh_from_db()
                self.assertIsNone(screen.user)

        message_user.assert_not_called()

    def test_the_view_refuses_a_cell_the_throttle_cannot_read_even_if_the_serializer_would_not(
        self, message_user, get_cms_integration
    ):
        """The serializer happens to refuse every such number today. The view checks
        the throttle's own parse so that a text never depends on the two agreeing."""
        self._integration(get_cms_integration)
        screen = self._screen()

        with mock.patch("authentication.views.save_results_phone", side_effect=InvalidPhoneNumber):
            self.assertEqual(self._sign_up(screen=str(screen.uuid)), status.HTTP_400_BAD_REQUEST)

        message_user.assert_not_called()
        screen.refresh_from_db()
        self.assertIsNone(screen.user)

    def test_a_throttled_sign_up_is_logged_as_one(self, message_user, get_cms_integration):
        """Sign-up and Save My Results share counters; the log line says which
        endpoint refused, and still nothing about who."""
        self._integration(get_cms_integration)
        self._sign_ups(PHONE_HOUR)

        with self.assertLogs("screener.throttles", level="WARNING") as logs:
            self._sign_up(ip="198.51.100.200")

        logged = "\n".join(logs.output)
        self.assertIn("Sign-up throttled by message_phone", logged)
        self.assertNotIn("3035550100", logged)
        self.assertNotIn("198.51.100.200", logged)

    # Sending

    def test_the_normal_flow_still_sends_and_logs(self, message_user, get_cms_integration):
        integration = self._integration(get_cms_integration)
        screen = self._screen()

        self.assertEqual(self._sign_up(screen=str(screen.uuid), email="graciela@example.com"), OK)

        integration.add.assert_called_once()
        message_user.return_value.email.assert_called_once_with("graciela@example.com")
        message_user.return_value.send_text.assert_called_once_with(PHONE)
        message_user.return_value.log.assert_called_once_with("textScreen")
        screen.refresh_from_db()
        self.assertEqual(screen.user.external_id, "contact-1")
        self.assertIsNone(screen.user.cell)


class SignUpThrottleConfigTests(SimpleTestCase):
    def test_shares_the_save_my_results_counters(self):
        self.assertEqual(SignUpRateThrottle.IP_SCOPES, SaveResultsRateThrottle.IP_SCOPES)
        self.assertEqual(SignUpRateThrottle.PHONE_SCOPES, SaveResultsRateThrottle.PHONE_SCOPES)

    def test_keys_the_number_the_sign_up_step_submits(self):
        request = mock.Mock(data={"cell": PHONE, "phone": OTHER_PHONE})

        self.assertEqual(
            SignUpRateThrottle().phone_ident(request),
            SaveResultsRateThrottle().phone_ident(mock.Mock(data={"phone": PHONE})),
        )
