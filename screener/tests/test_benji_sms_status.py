"""The Benji SMS status callback (MFB-2441).

What these pin: a request Twilio did not sign is refused before any lookup, and every
refusal is an alarm line; a signed callback writes the status, error code and time on
the delivery row with that outbound SID; callbacks that arrive out of order never move a
row backwards; a SID with no row is answered 200 and changes nothing; and nothing logged
carries the number or the SID.
"""

import logging
from datetime import timedelta
from typing import Optional
from urllib.parse import urlencode

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from integrations.management.commands.fake_benji_sms_inbound import sign
from integrations.services.communications import benji_sms, twilio_signature
from screener.models import (
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsPhone,
    BenjiSmsStatusUpdate,
)

TOKEN = "test-twilio-token"
ORIGIN = "https://api.example.test"
STATUS_PATH = "/api/assistant/sms/status/"
OUTBOUND_SID = "SM" + "c3" * 16
OTHER_SID = "SM" + "d4" * 16
PHONE = "+13035550100"
OUR_NUMBER = "+15555550199"
LOGGER = "screener.benji_sms_status"
SIGNATURE_LOGGER = twilio_signature.__name__


def callback_params(sid: str, status: str, error_code: Optional[int] = None) -> dict[str, str]:
    """The fields Twilio posts to a status callback for an outbound SMS."""
    params = {
        "MessageSid": sid,
        "SmsSid": sid,
        "MessageStatus": status,
        "SmsStatus": status,
        "AccountSid": "AC" + "0" * 32,
        "From": OUR_NUMBER,
        "To": PHONE,
        "ApiVersion": "2010-04-01",
    }
    if error_code is not None:
        params["ErrorCode"] = str(error_code)
    return params


@override_settings(DEBUG=False, TWILIO_TOKEN=TOKEN, BACKEND_DOMAIN=ORIGIN)
class StatusCallbackTest(TestCase):
    def setUp(self) -> None:
        self.row = BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.FIXED, inbound_sid="SM" + "e5" * 16, outbound_sid=OUTBOUND_SID
        )

    def post(
        self, params: dict[str, str], *, token: str = TOKEN, signed: bool = True
    ) -> "object":  # django's test response
        headers = {"HTTP_X_TWILIO_SIGNATURE": sign(token, ORIGIN + STATUS_PATH, params)} if signed else {}
        return self.client.post(
            STATUS_PATH, data=urlencode(params), content_type="application/x-www-form-urlencoded", **headers
        )

    def callback(self, status: str, error_code: Optional[int] = None, sid: str = OUTBOUND_SID) -> "object":
        with self.assertLogs(LOGGER, level="INFO"):
            return self.post(callback_params(sid, status, error_code))

    def test_the_route_is_the_one_sends_ask_for(self) -> None:
        self.assertEqual(reverse(benji_sms.STATUS_CALLBACK_URL_NAME), STATUS_PATH)
        self.assertEqual(benji_sms.status_callback_url(), ORIGIN + STATUS_PATH)

    def test_delivered_is_recorded(self) -> None:
        before = timezone.now()
        response = self.callback("delivered")

        self.assertEqual(response.status_code, 200)
        self.row.refresh_from_db()
        self.assertEqual(self.row.delivery_status, "delivered")
        self.assertIsNone(self.row.delivery_error_code)
        self.assertGreaterEqual(self.row.status_at, before)

    def test_undelivered_keeps_the_error_code_and_warns(self) -> None:
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            response = self.post(callback_params(OUTBOUND_SID, "undelivered", 30007))

        self.assertEqual(response.status_code, 200)
        self.row.refresh_from_db()
        self.assertEqual((self.row.delivery_status, self.row.delivery_error_code), ("undelivered", 30007))
        self.assertIn(f"delivery={self.row.pk} status=undelivered error_code=30007", logs.output[0])

    def test_a_repeated_undelivered_warns_once(self) -> None:
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.post(callback_params(OUTBOUND_SID, "undelivered", 30007))
            self.post(callback_params(OUTBOUND_SID, "undelivered", 30007))

        self.assertEqual([record.levelname for record in logs.records], ["WARNING", "INFO"])
        self.assertIn("outcome=duplicate", logs.output[1])

    def test_a_late_sent_does_not_undo_delivered(self) -> None:
        self.callback("delivered")
        self.row.refresh_from_db()
        delivered_at = self.row.status_at

        response = self.callback("sent")

        self.assertEqual(response.status_code, 200)
        self.row.refresh_from_db()
        self.assertEqual(self.row.delivery_status, "delivered")
        self.assertEqual(self.row.status_at, delivered_at)

    def test_each_step_forward_is_recorded(self) -> None:
        for status in ("queued", "sent", "failed"):
            self.callback(status, 30003 if status == "failed" else None)
            self.row.refresh_from_db()
            self.assertEqual(self.row.delivery_status, status)
        self.assertEqual(self.row.delivery_error_code, 30003)

    def test_the_first_outcome_stands(self) -> None:
        self.callback("undelivered", 30005)
        self.callback("delivered")
        self.row.refresh_from_db()
        self.assertEqual((self.row.delivery_status, self.row.delivery_error_code), ("undelivered", 30005))

    def test_a_status_twilio_adds_later_is_recorded_but_never_over_an_outcome(self) -> None:
        self.callback("sending")
        self.callback("handed_to_carrier")
        self.row.refresh_from_db()
        self.assertEqual(self.row.delivery_status, "handed_to_carrier")

        self.callback("delivered")
        self.callback("handed_to_carrier")
        self.row.refresh_from_db()
        self.assertEqual(self.row.delivery_status, "delivered")

    def test_segments_are_taken_when_twilio_sends_them(self) -> None:
        params = {**callback_params(OUTBOUND_SID, "sent"), "NumSegments": "3"}
        with self.assertLogs(LOGGER, level="INFO"):
            self.post(params)
        self.row.refresh_from_db()
        self.assertEqual(self.row.segments, 3)

    def test_a_sid_with_no_row_is_answered_and_changes_nothing(self) -> None:
        with self.assertLogs(LOGGER, level="INFO") as logs:
            response = self.post(callback_params(OTHER_SID, "delivered"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("outcome=unknown delivery=None", logs.output[0])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.delivery_status)

    def test_a_signed_post_without_a_status_is_a_400(self) -> None:
        params = callback_params(OUTBOUND_SID, "delivered")
        del params["MessageStatus"], params["SmsStatus"]
        with self.assertLogs(LOGGER, level="ERROR"):
            self.assertEqual(self.post(params).status_code, 400)

    def test_a_status_that_is_not_a_word_is_a_400(self) -> None:
        with self.assertLogs(LOGGER, level="ERROR"):
            self.assertEqual(self.post(callback_params(OUTBOUND_SID, "DELIVERED; drop")).status_code, 400)

    def test_an_unsigned_post_is_refused_before_any_lookup_and_alarms(self) -> None:
        with self.assertNumQueries(0), self.assertLogs(SIGNATURE_LOGGER, level="ERROR") as logs:
            response = self.post(callback_params(OUTBOUND_SID, "delivered"), signed=False)

        self.assertEqual(response.status_code, 403)
        self.assertIn("signature check failed: webhook=benji-sms-status reason=no_signature", logs.output[0])
        self.row.refresh_from_db()
        self.assertIsNone(self.row.delivery_status)

    def test_a_wrong_signature_alarms_as_a_mismatch(self) -> None:
        with self.assertLogs(SIGNATURE_LOGGER, level="ERROR") as logs:
            response = self.post(callback_params(OUTBOUND_SID, "delivered"), token="someone-elses")

        self.assertEqual(response.status_code, 403)
        self.assertIn("reason=mismatch", logs.output[0])

    def test_without_a_token_every_post_alarms(self) -> None:
        with override_settings(TWILIO_TOKEN=""), self.assertLogs(SIGNATURE_LOGGER, level="ERROR") as logs:
            response = self.post(callback_params(OUTBOUND_SID, "delivered"), token="")

        self.assertEqual(response.status_code, 403)
        self.assertIn("reason=no_token", logs.output[0])

    def test_the_inbound_webhook_alarms_the_same_way(self) -> None:
        with self.assertLogs(SIGNATURE_LOGGER, level="ERROR") as logs:
            response = self.client.post(
                "/api/assistant/sms/inbound/",
                data=urlencode({"MessageSid": OUTBOUND_SID, "From": PHONE, "Body": "hi"}),
                content_type="application/x-www-form-urlencoded",
            )

        self.assertEqual(response.status_code, 403)
        self.assertIn("webhook=benji-sms-inbound reason=no_signature", logs.output[0])

    def test_nothing_logged_carries_the_number_or_the_sid(self) -> None:
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger(LOGGER).info("start")
            self.post(callback_params(OUTBOUND_SID, "undelivered", 30007))
            self.post(callback_params(OUTBOUND_SID, "delivered"), signed=False)
        text = "\n".join(logs.output)
        for secret in (OUTBOUND_SID, PHONE, OUR_NUMBER):
            self.assertNotIn(secret, text)


class RecordStatusTest(TestCase):
    def test_a_repeat_is_a_duplicate_and_keeps_the_time_it_was_first_recorded(self) -> None:
        row = BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.FIXED, outbound_sid=OUTBOUND_SID)
        first = timezone.now() - timedelta(minutes=5)
        BenjiSmsDelivery.objects.record_status(OUTBOUND_SID, "delivered", now=first)

        update, delivery_id = BenjiSmsDelivery.objects.record_status(OUTBOUND_SID, "delivered")

        self.assertEqual((update, delivery_id), (BenjiSmsStatusUpdate.DUPLICATE, row.pk))
        row.refresh_from_db()
        self.assertEqual(row.status_at, first)

    def test_a_stale_status_is_reported_as_stale(self) -> None:
        BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.FIXED, outbound_sid=OUTBOUND_SID)
        BenjiSmsDelivery.objects.record_status(OUTBOUND_SID, "delivered")
        update, _ = BenjiSmsDelivery.objects.record_status(OUTBOUND_SID, "sent")
        self.assertEqual(update, BenjiSmsStatusUpdate.STALE)

    def test_segments_are_kept_even_from_a_stale_callback(self) -> None:
        row = BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.FIXED, outbound_sid=OUTBOUND_SID)
        BenjiSmsDelivery.objects.record_status(OUTBOUND_SID, "delivered")
        BenjiSmsDelivery.objects.record_status(OUTBOUND_SID, "sent", segments=2)
        row.refresh_from_db()
        self.assertEqual((row.delivery_status, row.segments), ("delivered", 2))


class MarkSharedTest(TestCase):
    def test_a_new_mark_records_when_it_was_set(self) -> None:
        phone = BenjiSmsPhone.objects.create(phone_hash="a" * 64)
        now = timezone.now()
        phone.mark_shared(now + timedelta(days=30), now=now)

        phone.refresh_from_db()
        self.assertEqual(phone.shared_at, now)
        self.assertEqual(phone.shared_until, now + timedelta(days=30))

    def test_extending_a_mark_in_force_does_not_count_it_again(self) -> None:
        phone = BenjiSmsPhone.objects.create(phone_hash="a" * 64)
        first = timezone.now() - timedelta(days=2)
        phone.mark_shared(first + timedelta(days=30), now=first)

        phone.mark_shared(timezone.now() + timedelta(days=30))

        phone.refresh_from_db()
        self.assertEqual(phone.shared_at, first)

    def test_a_stale_instance_does_not_count_a_mark_in_force_again(self) -> None:
        phone = BenjiSmsPhone.objects.create(phone_hash="a" * 64)
        stale = BenjiSmsPhone.objects.get(pk=phone.pk)
        first = timezone.now() - timedelta(days=2)
        phone.mark_shared(first + timedelta(days=30), now=first)

        stale.mark_shared(timezone.now() + timedelta(days=30))

        stale.refresh_from_db()
        self.assertEqual(stale.shared_at, first)

    def test_a_lapsed_mark_set_again_counts_again(self) -> None:
        phone = BenjiSmsPhone.objects.create(phone_hash="a" * 64)
        old = timezone.now() - timedelta(days=60)
        phone.mark_shared(old + timedelta(days=30), now=old)

        now = timezone.now()
        phone.mark_shared(now + timedelta(days=30), now=now)

        phone.refresh_from_db()
        self.assertEqual(phone.shared_at, now)
