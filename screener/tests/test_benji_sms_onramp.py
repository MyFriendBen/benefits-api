"""The Benji SMS on-ramp (MFB-3059): `POST /api/assistant/sms/onramp/`.

Twilio and ai-service are mocked. The fake ai-service writes conversation rows the way
the real one does: idempotent per (screen, channel), returning the active conversation
if the screen has one. Throttle history is cache-backed, so the cache is a per-process
LocMemCache cleared around every test, and the rates are pinned.
"""

import uuid
from datetime import timedelta
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from twilio.base.exceptions import TwilioRestException

from authentication.models import User
from benefits.sentry_scrub import scrub_event
from benefits.tests.cache_override import LOCAL_CACHE
from integrations.services.communications import benji_sms
from integrations.services.communications import benji_sms_onramp as service
from integrations.services.communications.benji_sms_hash import phone_hash
from screener import benji_sms_onramp as view
from screener.models import (
    AssistantChannel,
    AssistantConversation,
    AssistantConversationStatus,
    BenjiSmsBinding,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsPhone,
    Screen,
    WhiteLabel,
)
from screener.tests.assistant_helpers import make_conversation, make_message
from screener.throttles import RateWindow

URL = "/api/assistant/sms/onramp/"
PHONE = "+13035550100"
OTHER_PHONE = "+13035550101"
INVITATION = "Reply to this text to ask Benji"

SETTINGS: dict[str, Any] = {
    "DEBUG": False,
    "TWILIO_SID": "AC" + "0" * 32,
    "TWILIO_TOKEN": "token",
    "TWILIO_PHONE_NUMBER": "+13035559999",
    "BACKEND_DOMAIN": "https://api.example.org",
    "FRONTEND_DOMAIN": "https://screener.example.org",
    "BENJI_SMS_HASH_KEY": "k" * 64,
    "BENJI_SMS_OUTBOUND_ENABLED": "true",
    "BENJI_SMS_ONRAMP_DAILY_CAP": "500",
    "BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS": "",
    "CACHES": LOCAL_CACHE,
}

RATES = {
    "benji_onramp_ip": "100/hour",
    "benji_onramp_ip_day": "100/day",
    "benji_onramp_phone": "100/hour",
    "benji_onramp_phone_day": "100/day",
}


class FakeAiService:
    """ai-service's `POST /v1/conversations`: return the screen's active conversation on
    the channel, or create one, as the real service does (app/main.py)."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []
        self.fail: Optional[Exception] = None

    def __call__(self, method: str, path: str, *, json_body: dict, **_kwargs: Any) -> MagicMock:
        assert (method, path) == ("POST", "/v1/conversations")
        self.payloads.append(json_body)
        if self.fail is not None:
            raise self.fail
        conversation = AssistantConversation.objects.filter(
            screen_uuid=json_body["screen_uuid"], channel=json_body["channel"], status="active"
        ).first()
        if conversation is None:
            conversation = make_conversation(
                screen_uuid=json_body["screen_uuid"],
                white_label=json_body["white_label"],
                locale=json_body["locale"],
                channel=json_body["channel"],
                context=json_body["context"],
            )
        response = MagicMock(status_code=200)
        response.json.return_value = {"conversation_id": str(conversation.pk)}
        return response


@override_settings(**SETTINGS)
class OnrampTestCase(APITestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        rates = patch.object(RateWindow, "THROTTLE_RATES", RATES)
        rates.start()
        self.addCleanup(rates.stop)

        client_patch = patch.object(benji_sms, "twilio_client")
        self.create = client_patch.start().return_value.messages.create
        self.addCleanup(client_patch.stop)
        self._outbound = 0
        self.create.side_effect = self._accept

        self.ai = FakeAiService()
        ai_patch = patch("screener.assistant.ai_service_request", side_effect=self.ai)
        ai_patch.start()
        self.addCleanup(ai_patch.stop)
        context_patch = patch.object(view, "_build_context", return_value={"household": {"size": 1}})
        self.build_context = context_patch.start()
        self.addCleanup(context_patch.stop)
        wait_patch = patch.object(view, "_wait_like_a_send")
        self.wait = wait_patch.start()
        self.addCleanup(wait_patch.stop)

        self.white_label = WhiteLabel.objects.create(
            name="Test", code="test_sms", state_code="TS", feature_flags={benji_sms.FLAG: True}
        )
        self.screen = self.make_screen()

        user = User.objects.create_user(email_or_cell="frontend@example.com", password="password")
        self.client = APIClient()
        self.client.force_authenticate(user=user)

    def _accept(self, **_kwargs: Any) -> MagicMock:
        self._outbound += 1
        return MagicMock(sid=f"SM{self._outbound:032x}", num_segments="2")

    def make_screen(self, **overrides: Any) -> Screen:
        defaults = {"white_label": self.white_label, "zipcode": "78701", "household_size": 1, "completed": True}
        return Screen.objects.create(**{**defaults, **overrides})

    def post(
        self, phone: str = PHONE, screen: Optional[Screen] = None, ip: str = "203.0.113.1", **overrides: Any
    ) -> Any:
        body = {"screen": str((screen or self.screen).uuid), "phone": phone, "consent": True, **overrides}
        return self.client.post(URL, body, format="json", REMOTE_ADDR=ip)

    def bind(self, number: str = PHONE, screen: Optional[Screen] = None, **overrides: Any) -> BenjiSmsBinding:
        phone, _ = BenjiSmsPhone.objects.get_or_create(phone_hash=phone_hash(number))
        conversation = make_conversation(
            screen_uuid=(screen or self.screen).uuid, white_label=self.white_label.code, channel=AssistantChannel.SMS
        )
        defaults = {
            "phone": phone,
            "white_label": self.white_label,
            "conversation": conversation,
            "consented_at": timezone.now(),
            "consent_version": service.CONSENT_VERSION,
        }
        return BenjiSmsBinding.objects.create(**{**defaults, **overrides})

    def bodies(self) -> list[str]:
        return [call.kwargs["body"] for call in self.create.call_args_list]

    def results_link(self, screen: Optional[Screen] = None) -> str:
        return f"/{self.white_label.code}/{(screen or self.screen).uuid}/results/benefits"

    def assert_refused(self, response: Any, code: str, http_status: int) -> None:
        self.assertEqual(response.status_code, http_status, response.content)
        self.assertEqual(response.json(), {"code": code})


class HappyPathTests(OnrampTestCase):
    def test_new_number_gets_a_binding_and_the_invitation(self) -> None:
        response = self.post(language="es")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        self.assertEqual(response.json(), {"outcome": "invited", "invited": True})

        binding = BenjiSmsBinding.objects.get()
        self.assertEqual(binding.status, AssistantConversationStatus.ACTIVE)
        self.assertEqual(binding.white_label, self.white_label)
        self.assertEqual(binding.consent_version, service.CONSENT_VERSION)
        self.assertIsNotNone(binding.consented_at)
        self.assertEqual(binding.conversation.screen_uuid, self.screen.uuid)
        self.assertEqual(binding.conversation.channel, AssistantChannel.SMS)
        # The hash, never the number.
        self.assertEqual(binding.phone.phone_hash, phone_hash(PHONE))
        self.assertNotIn("3035550100", binding.phone.phone_hash)

        [payload] = self.ai.payloads
        self.assertEqual(payload["channel"], "sms")
        self.assertEqual(payload["locale"], "es")
        self.assertEqual(payload["white_label"], self.white_label.code)
        self.assertEqual(payload["context"], {"household": {"size": 1}})

        [call] = self.create.call_args_list
        self.assertEqual(call.kwargs["to"], PHONE)
        self.assertEqual(call.kwargs["from_"], SETTINGS["TWILIO_PHONE_NUMBER"])
        self.assertEqual(call.kwargs["status_callback"], "https://api.example.org/api/assistant/sms/status/")
        results, invitation = call.kwargs["body"].split("\n\n")
        self.assertIn(self.results_link(), results)
        self.assertIn(INVITATION, invitation)
        self.assertIn("STOP", invitation)

        delivery = BenjiSmsDelivery.objects.get()
        self.assertEqual(delivery.kind, BenjiSmsDeliveryKind.ONRAMP)
        self.assertEqual(delivery.binding, binding)
        self.assertEqual(delivery.outbound_sid, f"SM{1:032x}")
        self.assertEqual(delivery.segments, 2)
        self.assertIsNotNone(delivery.sent_at)

    def test_results_text_is_save_my_results_text(self) -> None:
        """The text starts exactly as today's Save My Results text does."""
        from integrations.services.communications.message import MessageUser

        self.post()

        expected = MessageUser(self.screen, "en-us").text_body()
        self.assertTrue(self.bodies()[0].startswith(expected + "\n\n"))

    def test_same_screen_again_resends_on_the_same_binding(self) -> None:
        binding = self.bind()

        response = self.post()

        self.assertEqual(response.json(), {"outcome": "resent", "invited": True})
        self.assertEqual(BenjiSmsBinding.objects.get(), binding)
        self.assertIn(INVITATION, self.bodies()[0])
        self.assertEqual(BenjiSmsDelivery.objects.get().binding, binding)
        # The context goes again, so Benji answers from today's results.
        self.assertEqual(len(self.ai.payloads), 1)
        self.build_context.assert_called_once()
        self.assertEqual(self.ai.payloads[0]["context"], self.build_context.return_value)
        self.assertEqual(self.ai.payloads[0]["screen_uuid"], str(self.screen.uuid))
        self.assertEqual(AssistantConversation.objects.filter(screen_uuid=self.screen.uuid).count(), 1)

    def test_resend_still_texts_when_the_context_cannot_be_built(self) -> None:
        self.bind()
        self.build_context.side_effect = RuntimeError("programs stack")

        self.assertEqual(self.post().json(), {"outcome": "resent", "invited": True})
        self.create.assert_called_once()

    def test_start_call_leaves_room_for_the_send_within_the_router_timeout(self) -> None:
        with patch("screener.assistant.ai_service_request", side_effect=self.ai) as start:
            self.post()
        self.assertLessEqual(start.call_args.kwargs["timeout"] + 10, 25)

    def test_a_resend_restarts_the_quiet_clock(self) -> None:
        """Re-sent at day 89 and answered at day 91: Benji answers, not "ended"."""
        binding = self.bind()
        BenjiSmsBinding.objects.filter(pk=binding.pk).update(created_at=timezone.now() - timedelta(days=89))

        self.assertEqual(self.post().json(), {"outcome": "resent", "invited": True})

        binding.refresh_from_db()
        self.assertTrue(binding.record_inbound(timezone.now() + timedelta(days=2)))
        self.assertEqual(binding.status, AssistantConversationStatus.ACTIVE)

    def test_a_resend_in_another_language_moves_the_conversation(self) -> None:
        binding = self.bind()

        self.post(language="es")

        binding.conversation.refresh_from_db()
        self.assertEqual(binding.conversation.locale, "es")

    def test_a_failed_resend_leaves_the_clock_alone(self) -> None:
        binding = self.bind()
        self.create.side_effect = TwilioRestException(500, "uri", "Twilio is down", code=20500)

        self.post()

        binding.refresh_from_db()
        self.assertIsNone(binding.last_inbound_at)

    def test_resend_still_texts_when_ai_service_is_down(self) -> None:
        binding = self.bind()
        self.ai.fail = requests.ConnectionError()

        response = self.post()

        self.assertEqual(response.json(), {"outcome": "resent", "invited": True})
        binding.refresh_from_db()
        self.assertEqual(binding.status, AssistantConversationStatus.ACTIVE)
        self.create.assert_called_once()

    def test_a_quiet_binding_here_is_expired_and_replaced(self) -> None:
        """No reply in 90 days: re-sending on it would invite a reply that gets "This
        conversation has ended"."""
        quiet = self.bind()
        BenjiSmsBinding.objects.filter(pk=quiet.pk).update(created_at=timezone.now() - timedelta(days=95))

        response = self.post()

        self.assertEqual(response.json(), {"outcome": "invited", "invited": True})
        quiet.refresh_from_db()
        self.assertEqual(quiet.status, AssistantConversationStatus.EXPIRED)
        fresh = BenjiSmsBinding.objects.get(status=AssistantConversationStatus.ACTIVE)
        self.assertNotEqual(fresh.conversation_id, quiet.conversation_id)
        self.assertTrue(fresh.record_inbound())

    def test_bound_to_another_screen_closes_that_binding_unseeded(self) -> None:
        other_screen = self.make_screen()
        old = self.bind(screen=other_screen)
        make_message(old.conversation, 1, text="old household question")

        response = self.post()

        self.assertEqual(response.json()["outcome"], "invited")
        old.refresh_from_db()
        old.conversation.refresh_from_db()
        self.assertEqual(old.status, AssistantConversationStatus.CLOSED)
        self.assertEqual(old.conversation.status, AssistantConversationStatus.CLOSED)
        new = BenjiSmsBinding.objects.get(status=AssistantConversationStatus.ACTIVE)
        self.assertEqual(new.phone, old.phone)
        self.assertEqual(new.conversation.screen_uuid, self.screen.uuid)
        self.assertNotEqual(new.conversation_id, old.conversation_id)
        self.assertFalse(new.conversation.messages.exists())

    def test_second_phone_on_a_screen_wins_with_a_new_conversation(self) -> None:
        first = self.bind(OTHER_PHONE)

        response = self.post(PHONE)

        self.assertEqual(response.json()["outcome"], "invited")
        first.refresh_from_db()
        first.conversation.refresh_from_db()
        self.assertEqual(first.status, AssistantConversationStatus.CLOSED)
        self.assertEqual(first.conversation.status, AssistantConversationStatus.CLOSED)
        new = BenjiSmsBinding.objects.get(status=AssistantConversationStatus.ACTIVE)
        self.assertEqual(new.phone.phone_hash, phone_hash(PHONE))
        self.assertNotEqual(new.conversation_id, first.conversation_id)

    def test_test_screen_allowed_where_configured(self) -> None:
        Screen.objects.filter(pk=self.screen.pk).update(is_test_data=True)

        with override_settings(BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS="true"):
            response = self.post()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


class RefusalTests(OnrampTestCase):
    def assert_nothing_happened(self) -> None:
        self.create.assert_not_called()
        self.assertFalse(BenjiSmsBinding.objects.exists())
        self.assertFalse(BenjiSmsDelivery.objects.exists())
        self.assertEqual(self.ai.payloads, [])

    def test_consent_must_be_true(self) -> None:
        for consent in (False, "true", 1, None):
            with self.subTest(consent=consent):
                self.assert_refused(self.post(consent=consent), view.CONSENT_REQUIRED, status.HTTP_400_BAD_REQUEST)
        self.assert_nothing_happened()
        self.assertFalse(BenjiSmsPhone.objects.exists())

    def test_number_must_be_a_us_number(self) -> None:
        for phone in ("not a number", "555-0100", "+442071838750", 3035550100):
            with self.subTest(phone=phone):
                self.assert_refused(self.post(phone=phone), view.INVALID_PHONE, status.HTTP_400_BAD_REQUEST)
        self.assert_nothing_happened()

    def test_unknown_or_malformed_screen_is_404(self) -> None:
        for screen in (str(uuid.uuid4()), "nope", None):
            with self.subTest(screen=screen):
                body = {"screen": screen, "phone": PHONE, "consent": True}
                response = self.client.post(URL, body, format="json")
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assert_nothing_happened()

    def test_refused_when_the_flag_is_off(self) -> None:
        self.white_label.feature_flags = {benji_sms.FLAG: False}
        self.white_label.save()

        self.assert_refused(self.post(), service.DISABLED, status.HTTP_403_FORBIDDEN)
        self.assert_nothing_happened()

    def test_refused_when_the_kill_switch_is_off(self) -> None:
        with override_settings(BENJI_SMS_OUTBOUND_ENABLED=""):
            self.assert_refused(self.post(), service.DISABLED, status.HTTP_403_FORBIDDEN)
        self.assert_nothing_happened()

    def test_test_screens_refused_by_default(self) -> None:
        Screen.objects.filter(pk=self.screen.pk).update(is_test_data=True)
        for allow in ("", "false", "maybe"):
            with self.subTest(allow=allow), override_settings(BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS=allow):
                self.assert_refused(self.post(), view.TEST_SCREEN, status.HTTP_403_FORBIDDEN)
        self.assert_nothing_happened()

    def test_revoked_number_refused_until_start(self) -> None:
        binding = self.bind()
        binding.phone.revoke()

        self.assert_refused(self.post(), service.UNTEXTABLE, status.HTTP_422_UNPROCESSABLE_ENTITY)
        self.create.assert_not_called()
        self.assertEqual(BenjiSmsBinding.objects.count(), 1)

        binding.phone.clear_revocation()
        self.assertEqual(self.post().status_code, status.HTTP_201_CREATED)

    def test_revoked_answers_exactly_as_an_untextable_number(self) -> None:
        """No probing which numbers opted out: same status and same body."""
        BenjiSmsPhone.objects.create(phone_hash=phone_hash(PHONE)).revoke()
        revoked = self.post()
        self.create.side_effect = TwilioRestException(400, "uri", "Not a mobile number", code=21614)
        untextable = self.post(OTHER_PHONE)

        self.assertEqual(self.wait.call_count, 1)  # the revoked answer only
        self.assertEqual(revoked.status_code, untextable.status_code)
        self.assertEqual(revoked.json(), untextable.json())
        self.assertEqual(dict(revoked.headers).keys(), dict(untextable.headers).keys())

    def test_shared_number_gets_results_only_and_no_binding(self) -> None:
        phone = BenjiSmsPhone.objects.create(phone_hash=phone_hash(PHONE))
        phone.mark_shared(timezone.now() + timedelta(days=5))

        response = self.post()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.json(), {"outcome": "results_only", "invited": False})
        self.assertFalse(BenjiSmsBinding.objects.exists())
        self.assertEqual(self.ai.payloads, [])
        [body] = self.bodies()
        self.assertIn(self.results_link(), body)
        self.assertNotIn(INVITATION, body)
        delivery = BenjiSmsDelivery.objects.get()
        self.assertIsNone(delivery.binding)
        self.assertIsNotNone(delivery.outbound_sid)

    def test_third_screen_in_thirty_days_marks_the_phone_shared(self) -> None:
        first = self.bind(screen=self.make_screen(), status=AssistantConversationStatus.CLOSED)
        first.conversation.status = AssistantConversationStatus.CLOSED
        first.conversation.save()
        second = self.bind(screen=self.make_screen())

        response = self.post()

        self.assertEqual(response.json(), {"outcome": "results_only", "invited": False})
        phone = BenjiSmsPhone.objects.get()
        self.assertTrue(phone.is_shared())
        self.assertIsNotNone(phone.shared_at)
        second.refresh_from_db()
        self.assertEqual(second.status, AssistantConversationStatus.CLOSED)
        self.assertFalse(BenjiSmsBinding.objects.filter(status=AssistantConversationStatus.ACTIVE).exists())
        self.assertNotIn(INVITATION, self.bodies()[0])

    def test_screens_outside_thirty_days_do_not_count(self) -> None:
        old = timezone.now() - service.SHARED_WINDOW - timedelta(days=1)
        self.bind(screen=self.make_screen(), status=AssistantConversationStatus.CLOSED, created_at=old)
        self.bind(screen=self.make_screen())

        response = self.post()

        self.assertEqual(response.json()["outcome"], "invited")
        self.assertFalse(BenjiSmsPhone.objects.get().is_shared())


@patch.object(view.logger, "error")
class DailyCapTests(OnrampTestCase):
    def sent(self, count: int, at: Optional[Any] = None) -> None:
        at = at or timezone.now()
        for _ in range(count):
            BenjiSmsDelivery.objects.create(
                kind=BenjiSmsDeliveryKind.ONRAMP, outbound_sid=f"SM{uuid.uuid4().hex}", sent_at=at, created_at=at
            )

    @override_settings(BENJI_SMS_ONRAMP_DAILY_CAP="2")
    def test_cap_refuses_and_alarms(self, alarm: MagicMock) -> None:
        self.sent(2)

        self.assert_refused(self.post(), view.DAILY_CAP, status.HTTP_429_TOO_MANY_REQUESTS)

        self.create.assert_not_called()
        self.assertFalse(BenjiSmsBinding.objects.exists())
        [call] = alarm.call_args_list
        self.assertTrue(call.args[0].startswith(view.ALARM_PREFIX))
        self.assertNotIn(PHONE, str(call))

    @override_settings(BENJI_SMS_ONRAMP_DAILY_CAP="3")
    def test_cap_counts_todays_sent_onramp_texts(self, alarm: MagicMock) -> None:
        yesterday = timezone.now().replace(hour=0, minute=0) - timedelta(minutes=1)
        self.sent(5, at=yesterday)
        self.sent(1)
        # An unknown outcome may have gone out, and one in flight is about to: both count.
        BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.ONRAMP, sent_at=timezone.now())
        # Not an on-ramp text: does not count.
        BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.FIXED, outbound_sid=f"SM{9999:032x}", sent_at=timezone.now()
        )

        self.assertEqual(self.post().status_code, status.HTTP_201_CREATED)
        self.assert_refused(self.post(), view.DAILY_CAP, status.HTTP_429_TOO_MANY_REQUESTS)

    @override_settings(BENJI_SMS_ONRAMP_DAILY_CAP="1")
    def test_a_text_in_flight_counts(self, alarm: MagicMock) -> None:
        BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.ONRAMP)

        self.assert_refused(self.post(), view.DAILY_CAP, status.HTTP_429_TOO_MANY_REQUESTS)
        alarm.assert_called_once()

    def test_unreadable_cap_falls_back_to_the_default(self, alarm: MagicMock) -> None:
        for raw in ("", "lots", "-3", "1.5"):
            with self.subTest(raw=raw), override_settings(BENJI_SMS_ONRAMP_DAILY_CAP=raw):
                self.assertEqual(service.daily_cap(), service.DEFAULT_DAILY_CAP)
        with override_settings(BENJI_SMS_ONRAMP_DAILY_CAP="0"):
            self.assertEqual(service.daily_cap(), 0)


class FailureTests(OnrampTestCase):
    def test_untextable_number_takes_everything_back(self) -> None:
        self.create.side_effect = TwilioRestException(400, "uri", "The 'To' number is not valid", code=21211)

        self.assert_refused(self.post(), service.UNTEXTABLE, status.HTTP_422_UNPROCESSABLE_ENTITY)

        self.assertFalse(BenjiSmsBinding.objects.exists())
        self.assertFalse(AssistantConversation.objects.exists())
        self.assertFalse(BenjiSmsDelivery.objects.exists())
        # A hash kept for a number we never texted would be retention with no purpose.
        self.assertFalse(BenjiSmsPhone.objects.exists())

    def test_failed_send_keeps_a_phone_row_that_existed(self) -> None:
        old = self.bind(screen=self.make_screen())
        self.create.side_effect = TwilioRestException(500, "uri", "Twilio is down", code=20500)

        self.assert_refused(self.post(), service.SEND_FAILED, status.HTTP_502_BAD_GATEWAY)

        self.assertTrue(BenjiSmsPhone.objects.exists())
        self.assertEqual(list(BenjiSmsBinding.objects.all()), [old])
        self.assertFalse(AssistantConversation.objects.filter(screen_uuid=self.screen.uuid).exists())
        # The binding it closed on the way is reopened: nothing was sent.
        old.refresh_from_db()
        old.conversation.refresh_from_db()
        self.assertEqual(old.status, AssistantConversationStatus.ACTIVE)
        self.assertEqual(old.conversation.status, AssistantConversationStatus.ACTIVE)

    def test_untextable_second_phone_leaves_the_first_phones_conversation(self) -> None:
        """A mistyped number on the form must not end someone else's conversation."""
        first = self.bind(OTHER_PHONE)
        self.create.side_effect = TwilioRestException(400, "uri", "Not a mobile number", code=21614)

        self.assert_refused(self.post(PHONE), service.UNTEXTABLE, status.HTTP_422_UNPROCESSABLE_ENTITY)

        first.refresh_from_db()
        first.conversation.refresh_from_db()
        self.assertEqual(first.status, AssistantConversationStatus.ACTIVE)
        self.assertEqual(first.conversation.status, AssistantConversationStatus.ACTIVE)
        self.assertEqual(BenjiSmsBinding.objects.count(), 1)
        self.assertFalse(BenjiSmsPhone.objects.filter(phone_hash=phone_hash(PHONE)).exists())

    def test_ai_service_failure_reopens_what_it_closed(self) -> None:
        own = self.bind(screen=self.make_screen())
        others = self.bind(OTHER_PHONE)
        self.ai.fail = requests.ConnectionError()

        self.assert_refused(self.post(), service.UPSTREAM, status.HTTP_502_BAD_GATEWAY)

        for binding in (own, others):
            binding.refresh_from_db()
            self.assertEqual(binding.status, AssistantConversationStatus.ACTIVE)

    def test_a_phone_that_stopped_meanwhile_is_not_reopened(self) -> None:
        binding = self.bind()
        binding.end(AssistantConversationStatus.CLOSED)
        binding.phone.revoke()

        service._reopen(binding)

        binding.refresh_from_db()
        self.assertEqual(binding.status, AssistantConversationStatus.CLOSED)

    def test_failed_send_on_the_shared_path_leaves_no_mark(self) -> None:
        """A third screen decides the mark, but nothing went out: no mark, and the binding
        the phone had stays open."""
        closed = self.bind(screen=self.make_screen(), status=AssistantConversationStatus.CLOSED)
        closed.conversation.status = AssistantConversationStatus.CLOSED
        closed.conversation.save()
        active = self.bind(screen=self.make_screen())
        self.create.side_effect = TwilioRestException(500, "uri", "Twilio is down", code=20500)

        self.assert_refused(self.post(), service.SEND_FAILED, status.HTTP_502_BAD_GATEWAY)

        phone = BenjiSmsPhone.objects.get()
        self.assertIsNone(phone.shared_until)
        self.assertIsNone(phone.shared_at)
        active.refresh_from_db()
        self.assertEqual(active.status, AssistantConversationStatus.ACTIVE)

    def test_a_stop_during_the_request_gets_no_text(self) -> None:
        """A STOP that commits after the revocation check, while ai-service opens the
        conversation: no text, and the binding just made is taken back."""
        phone = BenjiSmsPhone.objects.create(phone_hash=phone_hash(PHONE))
        real = self.ai.__call__

        def stop_midway(*args: Any, **kwargs: Any) -> MagicMock:
            response = real(*args, **kwargs)
            phone.revoke()
            return response

        with patch("screener.assistant.ai_service_request", side_effect=stop_midway):
            self.assert_refused(self.post(), service.UNTEXTABLE, status.HTTP_422_UNPROCESSABLE_ENTITY)

        self.create.assert_not_called()
        self.assertFalse(BenjiSmsBinding.objects.filter(status=AssistantConversationStatus.ACTIVE).exists())
        phone.refresh_from_db()
        self.assertIsNotNone(phone.revoked_at)

    def test_a_stop_before_a_resend_gets_no_text(self) -> None:
        binding = self.bind()
        with patch.object(BenjiSmsPhone, "is_revoked_now", return_value=True):
            self.assert_refused(self.post(), service.UNTEXTABLE, status.HTTP_422_UNPROCESSABLE_ENTITY)
        self.create.assert_not_called()
        self.assertEqual(BenjiSmsBinding.objects.get(pk=binding.pk).status, AssistantConversationStatus.ACTIVE)

    def test_undo_keeps_a_phone_row_that_stopped_meanwhile(self) -> None:
        """A STOP during a first on-ramp that then fails: the row holds the opt-out."""
        phone = BenjiSmsPhone.objects.create(phone_hash=phone_hash(PHONE))
        phone.revoke()

        service._undo(None, phone, [])

        self.assertTrue(BenjiSmsPhone.objects.filter(pk=phone.pk, revoked_at__isnull=False).exists())

    def test_unknown_outcome_on_the_shared_path_keeps_the_mark(self) -> None:
        closed = self.bind(screen=self.make_screen(), status=AssistantConversationStatus.CLOSED)
        closed.conversation.status = AssistantConversationStatus.CLOSED
        closed.conversation.save()
        active = self.bind(screen=self.make_screen())
        self.create.side_effect = requests.ReadTimeout()

        self.assert_refused(self.post(), service.SEND_UNKNOWN, status.HTTP_502_BAD_GATEWAY)

        self.assertIsNotNone(BenjiSmsPhone.objects.get().shared_until)
        active.refresh_from_db()
        self.assertEqual(active.status, AssistantConversationStatus.CLOSED)

    def test_a_failed_record_of_an_unknown_outcome_stays_unknown(self) -> None:
        self.create.side_effect = requests.ReadTimeout()
        real_filter = BenjiSmsDelivery.objects.filter

        def failing_filter(*args: Any, **kwargs: Any) -> Any:
            qs = real_filter(*args, **kwargs)
            if "pk" in kwargs:
                broken = MagicMock(wraps=qs)
                broken.update.side_effect = RuntimeError("connection lost")
                return broken
            return qs

        with patch.object(BenjiSmsDelivery.objects, "filter", side_effect=failing_filter):
            self.assert_refused(self.post(), service.SEND_UNKNOWN, status.HTTP_502_BAD_GATEWAY)

        self.assertEqual(BenjiSmsBinding.objects.get().status, AssistantConversationStatus.ACTIVE)

    def test_a_failed_record_after_twilio_accepted_keeps_the_binding(self) -> None:
        real_update = BenjiSmsDelivery.objects.filter

        def failing_filter(*args: Any, **kwargs: Any) -> Any:
            qs = real_update(*args, **kwargs)
            if "pk" in kwargs:
                broken = MagicMock(wraps=qs)
                broken.update.side_effect = RuntimeError("connection lost")
                return broken
            return qs

        with patch.object(BenjiSmsDelivery.objects, "filter", side_effect=failing_filter):
            self.assert_refused(self.post(), service.SEND_UNKNOWN, status.HTTP_502_BAD_GATEWAY)

        self.create.assert_called_once()
        self.assertEqual(BenjiSmsBinding.objects.get().status, AssistantConversationStatus.ACTIVE)

    @override_settings(BENJI_SMS_HASH_KEY="")
    def test_missing_hash_key_is_disabled_not_a_crash(self) -> None:
        with patch.object(view.logger, "error") as alarm:
            self.assert_refused(self.post(), service.DISABLED, status.HTTP_403_FORBIDDEN)
        alarm.assert_called_once()
        self.create.assert_not_called()

    def test_a_closed_binding_stays_closed_once_something_replaced_it(self) -> None:
        old = self.bind(screen=self.make_screen())
        old.end(AssistantConversationStatus.CLOSED)
        newer = self.bind(screen=self.make_screen())

        service._reopen(old)

        old.refresh_from_db()
        self.assertEqual(old.status, AssistantConversationStatus.CLOSED)
        newer.refresh_from_db()
        self.assertEqual(newer.status, AssistantConversationStatus.ACTIVE)

    def test_undo_never_deletes_a_conversation_another_on_ramp_bound(self) -> None:
        """Two on-ramps for one screen can be handed the same new conversation; the one
        that lost the binding must not delete it from under the winner."""
        winner = self.bind()

        service._undo(winner.conversation, None, [])

        winner.refresh_from_db()
        self.assertEqual(winner.status, AssistantConversationStatus.ACTIVE)

    def test_a_phone_row_taken_back_mid_request_is_a_conflict(self) -> None:
        ghost = BenjiSmsPhone(pk=987654, phone_hash=phone_hash(PHONE))
        with patch.object(service, "_phone_for", return_value=(False, ghost)):
            self.assert_refused(self.post(), service.CONFLICT, status.HTTP_409_CONFLICT)
        self.create.assert_not_called()

    def test_failed_resend_keeps_the_binding(self) -> None:
        binding = self.bind()
        self.create.side_effect = TwilioRestException(500, "uri", "Twilio is down", code=20500)

        self.assert_refused(self.post(), service.SEND_FAILED, status.HTTP_502_BAD_GATEWAY)

        binding.refresh_from_db()
        self.assertEqual(binding.status, AssistantConversationStatus.ACTIVE)
        self.assertFalse(BenjiSmsDelivery.objects.exists())

    def test_unknown_outcome_keeps_the_binding_so_a_reply_routes(self) -> None:
        self.create.side_effect = requests.ReadTimeout()

        self.assert_refused(self.post(), service.SEND_UNKNOWN, status.HTTP_502_BAD_GATEWAY)

        binding = BenjiSmsBinding.objects.get()
        self.assertEqual(binding.status, AssistantConversationStatus.ACTIVE)
        delivery = BenjiSmsDelivery.objects.get()
        self.assertIsNone(delivery.outbound_sid)
        self.assertIsNotNone(delivery.sent_at)

    def test_ai_service_failure_sends_nothing(self) -> None:
        self.ai.fail = requests.ConnectionError()

        self.assert_refused(self.post(), service.UPSTREAM, status.HTTP_502_BAD_GATEWAY)

        self.create.assert_not_called()
        self.assertFalse(BenjiSmsBinding.objects.exists())
        self.assertFalse(BenjiSmsPhone.objects.exists())

    def test_gate_closing_mid_request_takes_everything_back(self) -> None:
        with patch.object(benji_sms, "_refusal_reason", side_effect=[None, "switch_off"]):
            self.assert_refused(self.post(), service.DISABLED, status.HTTP_403_FORBIDDEN)

        self.create.assert_not_called()
        self.assertFalse(BenjiSmsBinding.objects.exists())
        self.assertFalse(AssistantConversation.objects.exists())

    def test_existing_conversation_with_messages_is_ended_not_deleted(self) -> None:
        """ai-service handed back an active SMS conversation nobody is bound to: never
        ours to delete."""
        conversation = make_conversation(
            screen_uuid=self.screen.uuid, white_label=self.white_label.code, channel=AssistantChannel.SMS
        )
        make_message(conversation, 1)
        self.create.side_effect = TwilioRestException(500, "uri", "Twilio is down", code=20500)

        self.post()

        conversation.refresh_from_db()
        self.assertEqual(conversation.status, AssistantConversationStatus.CLOSED)
        self.assertEqual(conversation.sms_binding.status, AssistantConversationStatus.CLOSED)

    def test_a_surviving_binding_keeps_the_phones_older_one_closed(self) -> None:
        """The ended binding is the phone's newest; reopening an older one would leave an
        active binding that inbound routing never finds."""
        own = self.bind(screen=self.make_screen())
        leftover = make_conversation(
            screen_uuid=self.screen.uuid, white_label=self.white_label.code, channel=AssistantChannel.SMS
        )
        make_message(leftover, 1)
        self.create.side_effect = TwilioRestException(500, "uri", "Twilio is down", code=20500)

        self.post()

        own.refresh_from_db()
        self.assertEqual(own.status, AssistantConversationStatus.CLOSED)
        newest = BenjiSmsPhone.objects.get(phone_hash=phone_hash(PHONE)).newest_binding()
        self.assertEqual(newest.conversation_id, leftover.pk)


class ThrottleTests(OnrampTestCase):
    def setUp(self) -> None:
        super().setUp()
        tight = {
            "benji_onramp_ip": "4/hour",
            "benji_onramp_ip_day": "6/day",
            "benji_onramp_phone": "2/hour",
            "benji_onramp_phone_day": "3/day",
        }
        rates = patch.object(RateWindow, "THROTTLE_RATES", tight)
        rates.start()
        self.addCleanup(rates.stop)

    def test_per_number_limit_counts_texts_sent(self) -> None:
        self.assertEqual(self.post(ip="203.0.113.1").status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.post(ip="203.0.113.2").status_code, status.HTTP_201_CREATED)

        response = self.post(ip="203.0.113.3")

        self.assert_refused(response, view.THROTTLED, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertEqual(self.create.call_count, 2)
        # Another number from the same address is unaffected.
        self.assertEqual(self.post(OTHER_PHONE, ip="203.0.113.3").status_code, status.HTTP_201_CREATED)

    def test_refusals_do_not_spend_the_numbers_budget(self) -> None:
        self.white_label.feature_flags = {benji_sms.FLAG: False}
        self.white_label.save()
        for n in range(3):
            self.post(ip=f"203.0.113.{n}")

        self.white_label.feature_flags = {benji_sms.FLAG: True}
        self.white_label.save()
        self.assertEqual(self.post(ip="203.0.113.9").status_code, status.HTTP_201_CREATED)

    def test_per_ip_limit_counts_attempts(self) -> None:
        for n in range(4):
            self.post(f"+1303555020{n}", consent=False)

        self.assert_refused(self.post(), view.THROTTLED, status.HTTP_429_TOO_MANY_REQUESTS)
        self.create.assert_not_called()


class SentryScrubTests(SimpleTestCase):
    def test_onramp_events_lose_the_number(self) -> None:
        """The body and the view's locals hold the number: an event from this URL keeps
        neither, nor a number quoted in an exception message."""
        event = {
            "request": {"url": f"https://api.example.org{URL}", "data": {"phone": PHONE, "consent": True}},
            "exception": {
                "values": [
                    {
                        "type": "TwilioRestException",
                        "value": f"The 'To' number {PHONE} is not valid",
                        "stacktrace": {"frames": [{"function": "post", "vars": {"number": PHONE}}]},
                    }
                ]
            },
        }

        scrubbed = scrub_event(event, {})

        self.assertNotIn("3035550100", str(scrubbed))
