"""Dark-launch guards for Benji SMS (MFB-2433).

The point of these tests: no Benji text reaches Twilio unless the kill switch is on,
the white label's flag is on (for screen sends), DEBUG is off and Twilio is configured.
"""

import json
from contextlib import contextmanager
from typing import Iterator, Optional
from unittest.mock import MagicMock, patch

import requests
from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from twilio.base.exceptions import TwilioRestException
from twilio.http.response import Response
from twilio.rest import Client

from integrations.services.communications import benji_sms
from screener.feature_flags import WHITELABEL_FEATURE_FLAGS
from screener.models import WhiteLabel

_MISSING = object()
PHONE = "+15555550100"
TWILIO = {"TWILIO_SID": "AC" + "0" * 32, "TWILIO_TOKEN": "token", "TWILIO_PHONE_NUMBER": "+15555550199"}


@contextmanager
def switch(value: object = _MISSING) -> Iterator[None]:
    """Set the BENJI_SMS_OUTBOUND_ENABLED setting; _MISSING removes it entirely."""
    with override_settings():
        if value is _MISSING:
            del settings.BENJI_SMS_OUTBOUND_ENABLED
        else:
            setattr(settings, benji_sms.SWITCH, value)
        yield


def make_white_label(flag: Optional[bool]) -> WhiteLabel:
    flags = {} if flag is None else {benji_sms.FLAG: flag}
    return WhiteLabel.objects.create(name="Test", code="test_sms", state_code="TS", feature_flags=flags)


class FlagRegistrationTest(TestCase):
    def test_registered_for_both_sides_and_off_by_default(self) -> None:
        flag = WHITELABEL_FEATURE_FLAGS[benji_sms.FLAG]
        self.assertEqual(flag.scope, "both")
        self.assertFalse(flag.default)

    def test_white_label_without_the_key_reads_off(self) -> None:
        self.assertFalse(make_white_label(flag=None).has_feature(benji_sms.FLAG))

    def test_sync_adds_it_off(self) -> None:
        wl = make_white_label(flag=None)
        call_command("sync_feature_flags", stdout=MagicMock())
        wl.refresh_from_db()
        self.assertIs(wl.feature_flags[benji_sms.FLAG], False)


class OutboundSwitchTest(TestCase):
    def test_missing_is_off(self) -> None:
        with switch():
            self.assertFalse(benji_sms.outbound_enabled())

    def test_off_values(self) -> None:
        for value in ["", "false", "False", "0", "no", "off", "enabled", "ture", " "]:
            with self.subTest(value=value), switch(value):
                self.assertFalse(benji_sms.outbound_enabled())

    def test_on_values(self) -> None:
        for value in ["true", "True", "TRUE", "1", "yes", "on", " true "]:
            with self.subTest(value=value), switch(value):
                self.assertTrue(benji_sms.outbound_enabled())


@override_settings(DEBUG=False, **TWILIO)
class SendTest(TestCase):
    def setUp(self) -> None:
        client_patch = patch.object(benji_sms, "twilio_client")
        self.twilio = client_patch.start()
        self.addCleanup(client_patch.stop)
        self.create = self.twilio.return_value.messages.create
        self.create.return_value.sid = "SM123"

    def screen_send(self, white_label: Optional[WhiteLabel]) -> Optional[benji_sms.SentText]:
        return benji_sms.send_screen_sms(PHONE, "hello", white_label=white_label)  # type: ignore[arg-type]

    def fixed_reply(self) -> Optional[benji_sms.SentText]:
        return benji_sms.send_fixed_reply(PHONE, "hello")

    def assert_not_sent(self, result: Optional[benji_sms.SentText]) -> None:
        self.assertIsNone(result)
        self.create.assert_not_called()

    # Any gate closed: nothing reaches Twilio.

    def test_switch_missing_flag_on(self) -> None:
        with switch():
            self.assert_not_sent(self.screen_send(make_white_label(flag=True)))

    def test_switch_off_flag_on(self) -> None:
        with switch("false"):
            self.assert_not_sent(self.screen_send(make_white_label(flag=True)))

    def test_switch_on_flag_off(self) -> None:
        with switch("true"):
            self.assert_not_sent(self.screen_send(make_white_label(flag=False)))

    def test_switch_on_flag_unset(self) -> None:
        with switch("true"):
            self.assert_not_sent(self.screen_send(make_white_label(flag=None)))

    def test_both_off(self) -> None:
        with switch("false"):
            self.assert_not_sent(self.screen_send(make_white_label(flag=False)))

    def test_screen_send_without_white_label_refuses(self) -> None:
        # A nullable FK passed through must not skip the flag.
        with switch("true"):
            self.assert_not_sent(self.screen_send(None))

    def test_fixed_reply_needs_the_switch(self) -> None:
        with switch():
            self.assert_not_sent(self.fixed_reply())
        with switch("false"):
            self.assert_not_sent(self.fixed_reply())

    @override_settings(DEBUG=True)
    def test_debug_never_sends(self) -> None:
        with switch("true"):
            self.assert_not_sent(self.screen_send(make_white_label(flag=True)))
            self.assert_not_sent(self.fixed_reply())

    def test_missing_twilio_config_never_sends(self) -> None:
        wl = make_white_label(flag=True)
        for key in TWILIO:
            with self.subTest(key=key), switch("true"), override_settings(**{key: ""}):
                self.assert_not_sent(self.screen_send(wl))
                self.assert_not_sent(self.fixed_reply())

    # Every gate open: exactly one send.

    def test_screen_send_when_switch_and_flag_on(self) -> None:
        with switch("true"):
            sent = self.screen_send(make_white_label(flag=True))
        self.assertEqual(sent, benji_sms.SentText(sid="SM123", segments=None))
        self.create.assert_called_once_with(
            from_=TWILIO["TWILIO_PHONE_NUMBER"], to=PHONE, body="hello", smart_encoded="true"
        )

    def test_fixed_reply_sends_on_switch_alone(self) -> None:
        with switch("true"):
            self.assertEqual(self.fixed_reply(), benji_sms.SentText(sid="SM123"))
        self.create.assert_called_once()

    def test_the_segment_count_twilio_answers_with_is_returned(self) -> None:
        for value, expected in [("3", 3), (2, 2), ("0", None), ("", None), (None, None), ("x", None), (True, None)]:
            with self.subTest(value=value), switch("true"):
                self.create.return_value.num_segments = value
                self.assertEqual(self.fixed_reply().segments, expected)

    def test_passes_status_callback(self) -> None:
        with switch("true"):
            benji_sms.send_fixed_reply(PHONE, "hello", status_callback="https://example.test/status")
        self.assertEqual(self.create.call_args.kwargs["status_callback"], "https://example.test/status")

    def test_every_send_asks_twilio_for_smart_encoding(self) -> None:
        # MFB-3028: em dashes and curly quotes would bill a text as UCS-2.
        with switch("true"):
            self.fixed_reply()
            self.screen_send(make_white_label(flag=True))
        self.assertEqual([c.kwargs["smart_encoded"] for c in self.create.call_args_list], ["true", "true"])

    def test_white_label_is_required_for_screen_sends(self) -> None:
        with switch("true"), self.assertRaises(TypeError):
            benji_sms.send_screen_sms(PHONE, "hello")  # type: ignore[call-arg]
        self.create.assert_not_called()

    # The pre-checks agree with the sends.

    def test_can_send_for_screen(self) -> None:
        on, off = make_white_label(flag=True), WhiteLabel.objects.create(
            name="Off", code="off_sms", feature_flags={benji_sms.FLAG: False}
        )
        with switch("true"):
            self.assertTrue(benji_sms.can_send_for_screen(on))
            self.assertFalse(benji_sms.can_send_for_screen(off))
            self.assertFalse(benji_sms.can_send_for_screen(None))
        with switch("false"):
            self.assertFalse(benji_sms.can_send_for_screen(on))

    def test_can_send_fixed_reply(self) -> None:
        with switch("true"):
            self.assertTrue(benji_sms.can_send_fixed_reply())
        with switch():
            self.assertFalse(benji_sms.can_send_fixed_reply())
        with switch("true"), override_settings(DEBUG=True):
            self.assertFalse(benji_sms.can_send_fixed_reply())

    # Nothing personal leaves in logs or errors.

    def test_refusal_is_logged_with_its_reason_and_no_phone_or_body(self) -> None:
        with switch("true"), self.assertLogs(benji_sms.logger, level="WARNING") as logs:
            self.screen_send(make_white_label(flag=False))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("reason=flag_off", logs.output[0])
        self.assertIn("white_label=test_sms", logs.output[0])
        self.assertNotIn("5555550100", logs.output[0])
        self.assertNotIn("hello", logs.output[0])

    def test_twilio_error_is_reraised_without_the_number(self) -> None:
        self.create.side_effect = TwilioRestException(
            400, "/Messages.json", msg=f"The 'To' number {PHONE} is not a valid phone number.", code=21211
        )
        with switch("true"), self.assertRaises(benji_sms.BenjiSmsSendError) as ctx:
            self.fixed_reply()
        err = ctx.exception
        self.assertEqual((err.status, err.code), (400, 21211))
        self.assertNotIn("5555550100", str(err))
        # Chain suppressed, so error reporters don't pick up Twilio's message.
        self.assertIsNone(err.__cause__)
        self.assertTrue(err.__suppress_context__)

    def test_connect_timeout_is_not_sent(self) -> None:
        self.create.side_effect = requests.ConnectTimeout("api.twilio.com")
        with switch("true"), self.assertRaises(benji_sms.BenjiSmsSendError) as ctx:
            self.fixed_reply()
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_read_timeout_and_dropped_connection_are_delivery_unknown(self) -> None:
        for exc in [requests.ReadTimeout("slow"), requests.ConnectionError("reset")]:
            with self.subTest(exc=type(exc).__name__), switch("true"):
                self.create.side_effect = exc
                with self.assertRaises(benji_sms.BenjiSmsDeliveryUnknown) as ctx:
                    self.screen_send(make_white_label(flag=True))
                err = ctx.exception
                self.assertEqual(err.cause, type(exc).__name__)
                self.assertTrue(err.__suppress_context__)
                # Not a BenjiSmsSendError, so `except BenjiSmsSendError: retry` can't resend it.
                self.assertNotIsInstance(err, benji_sms.BenjiSmsSendError)
                self.assertIsInstance(err, benji_sms.BenjiSmsError)
                WhiteLabel.objects.filter(code="test_sms").delete()

    def test_any_other_failure_of_the_request_is_delivery_unknown(self) -> None:
        # E.g. the SDK failing to build its MessageInstance from a 2xx body: Twilio may
        # already have the text, so it must never read as "not sent".
        self.create.side_effect = TypeError("date_created is not a string")
        with switch("true"), self.assertRaises(benji_sms.BenjiSmsDeliveryUnknown) as ctx:
            self.fixed_reply()
        self.assertEqual(ctx.exception.cause, "TypeError")
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_a_client_that_cannot_be_built_fails_as_itself(self) -> None:
        # Before any request, so not an unknown outcome.
        self.twilio.side_effect = RuntimeError("bad credentials type")
        with switch("true"), self.assertRaises(RuntimeError):
            self.fixed_reply()
        self.create.assert_not_called()


class ChannelEnabledTest(TestCase):
    def test_needs_the_switch_and_the_flag(self) -> None:
        on, off = make_white_label(flag=True), WhiteLabel(name="Off", code="off_sms", state_code="TS")
        with switch("true"):
            self.assertTrue(benji_sms.channel_enabled(on))
            self.assertFalse(benji_sms.channel_enabled(off))
            self.assertFalse(benji_sms.channel_enabled(None))
        with switch():
            self.assertFalse(benji_sms.channel_enabled(on))

    def test_debug_and_missing_credentials_do_not_matter(self) -> None:
        """So local work can run a turn end to end; only the send itself is refused."""
        with switch("true"), override_settings(DEBUG=True, TWILIO_SID="", TWILIO_TOKEN="", TWILIO_PHONE_NUMBER=""):
            white_label = make_white_label(flag=True)
            self.assertTrue(benji_sms.channel_enabled(white_label))
            self.assertFalse(benji_sms.can_send_for_screen(white_label))


MEDIA_SID = "MM" + "9" * 32


@override_settings(DEBUG=False, **TWILIO)
class DeleteInboundMediaTest(TestCase):
    def setUp(self) -> None:
        client_patch = patch.object(benji_sms, "twilio_client")
        self.twilio = client_patch.start()
        self.addCleanup(client_patch.stop)
        self.messages = self.twilio.return_value.messages
        self.media_list = self.messages.return_value.media.list

    def test_deletes_every_media_file_of_the_message(self) -> None:
        files = [MagicMock(), MagicMock()]
        self.media_list.return_value = files

        self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 2)

        self.messages.assert_called_once_with(MEDIA_SID)
        for media in files:
            media.delete.assert_called_once_with()

    def test_is_not_behind_the_kill_switch(self) -> None:
        """Switching Benji off must not leave people's pictures at Twilio."""
        self.media_list.return_value = [MagicMock()]
        with switch():
            self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 1)

    def test_a_message_with_no_media_is_done(self) -> None:
        self.media_list.return_value = []
        self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 0)

    def test_media_or_a_message_already_gone_counts_as_done(self) -> None:
        gone = MagicMock()
        gone.delete.side_effect = TwilioRestException(404, "/Media/ME1", msg="not found", code=20404)
        self.media_list.return_value = [gone, MagicMock()]
        self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 2)

        self.media_list.side_effect = TwilioRestException(404, f"/Messages/{MEDIA_SID}/Media", msg="x", code=20404)
        self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 0)

    def test_does_nothing_in_debug(self) -> None:
        with override_settings(DEBUG=True), self.assertLogs(benji_sms.logger, level="WARNING"):
            self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 0)
        self.twilio.assert_not_called()

    def test_without_credentials_it_fails_loudly_rather_than_skip(self) -> None:
        with override_settings(TWILIO_TOKEN=""), self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
            benji_sms.delete_inbound_media(MEDIA_SID)
        self.assertEqual(ctx.exception.cause, benji_sms.MEDIA_NOT_CONFIGURED)
        # A retry cannot fix missing credentials.
        self.assertFalse(ctx.exception.retryable)
        self.twilio.assert_not_called()

    def test_a_twilio_refusal_carries_codes_but_never_the_sid(self) -> None:
        self.media_list.side_effect = TwilioRestException(
            401, f"/Messages/{MEDIA_SID}/Media.json", msg=f"Unable to fetch {MEDIA_SID}", code=20003
        )
        with self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
            benji_sms.delete_inbound_media(MEDIA_SID)
        err = ctx.exception
        self.assertEqual((err.status, err.code), (401, 20003))
        self.assertFalse(err.retryable)
        self.assertNotIn(MEDIA_SID, str(err))
        self.assertTrue(err.__suppress_context__)

    def test_which_failures_are_worth_another_attempt(self) -> None:
        for status, retryable in [(500, True), (503, True), (429, True), (400, False), (403, False)]:
            with self.subTest(status=status):
                self.media_list.side_effect = TwilioRestException(status, "/Media", msg="x", code=1)
                with self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
                    benji_sms.delete_inbound_media(MEDIA_SID)
                self.assertIs(ctx.exception.retryable, retryable)

    def test_a_network_failure_is_retryable_and_names_only_its_type(self) -> None:
        self.media_list.side_effect = requests.ReadTimeout(f"https://api.twilio.com/Messages/{MEDIA_SID}")
        with self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
            benji_sms.delete_inbound_media(MEDIA_SID)
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.cause, "ReadTimeout")
        self.assertNotIn(MEDIA_SID, str(ctx.exception))


MEDIA_JSON = json.dumps(
    {
        "media_list": [
            {"sid": "ME" + "1" * 32, "parent_sid": MEDIA_SID, "account_sid": TWILIO["TWILIO_SID"], "uri": "/x.json"}
        ],
        "next_page_uri": None,
        "page": 0,
        "page_size": 50,
    }
)


@override_settings(DEBUG=False, **TWILIO)
class DeleteInboundMediaHttpTest(TestCase):
    """Twilio's real SDK over canned HTTP responses, so each failure raises whatever the
    SDK actually raises for it (listing a page does not raise TwilioRestException)."""

    def respond(self, *responses: tuple[int, str]) -> MagicMock:
        http = MagicMock()
        http.request.side_effect = [Response(status, body) for status, body in responses]
        client = Client(TWILIO["TWILIO_SID"], TWILIO["TWILIO_TOKEN"], http_client=http)
        client_patch = patch.object(benji_sms, "twilio_client", return_value=client)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        return http

    def test_lists_and_deletes(self) -> None:
        http = self.respond((200, MEDIA_JSON), (204, ""))
        self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 1)
        self.assertEqual([c.args[0] for c in http.request.call_args_list], ["GET", "DELETE"])

    def test_a_message_already_gone_is_done(self) -> None:
        self.respond((404, '{"code": 20404, "message": "not found", "status": 404}'))
        self.assertEqual(benji_sms.delete_inbound_media(MEDIA_SID), 0)

    def test_list_failures_are_retried_by_status(self) -> None:
        for status, retryable in [(503, True), (500, True), (429, True), (401, False), (400, False)]:
            with self.subTest(status=status):
                self.respond((status, f'{{"message": "Unable to fetch {MEDIA_SID}"}}'))
                with self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
                    benji_sms.delete_inbound_media(MEDIA_SID)
                self.assertEqual(ctx.exception.status, status)
                self.assertIs(ctx.exception.retryable, retryable)
                self.assertNotIn(MEDIA_SID, str(ctx.exception))
                self.assertTrue(ctx.exception.__suppress_context__)

    def test_an_unreadable_list_is_retried(self) -> None:
        self.respond((200, '{"media_list": ['))
        with self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
            benji_sms.delete_inbound_media(MEDIA_SID)
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.cause, "JSONDecodeError")

    def test_a_failed_delete_is_retried_by_status(self) -> None:
        self.respond((200, MEDIA_JSON), (503, '{"code": 20500, "message": "x", "status": 503}'))
        with self.assertRaises(benji_sms.BenjiSmsMediaError) as ctx:
            benji_sms.delete_inbound_media(MEDIA_SID)
        self.assertEqual(ctx.exception.status, 503)
        self.assertTrue(ctx.exception.retryable)


INBOUND_SID = "SM" + "c3" * 16


def message_json(direction: str = "inbound", sender: Optional[str] = PHONE, body: str = "what is snap") -> str:
    return json.dumps({"sid": INBOUND_SID, "direction": direction, "from": sender, "body": body})


@override_settings(DEBUG=False, **TWILIO)
class ReadInboundHttpTest(TestCase):
    """`read_inbound` over Twilio's real SDK and canned HTTP responses (MFB-2440)."""

    def respond(self, *responses: tuple[int, str]) -> MagicMock:
        http = MagicMock()
        http.request.side_effect = [Response(status, body) for status, body in responses]
        client = Client(TWILIO["TWILIO_SID"], TWILIO["TWILIO_TOKEN"], http_client=http)
        client_patch = patch.object(benji_sms, "twilio_client", return_value=client)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        return http

    def read_error(self) -> benji_sms.BenjiSmsReadError:
        with self.assertRaises(benji_sms.BenjiSmsReadError) as ctx:
            benji_sms.read_inbound(INBOUND_SID)
        self.assertNotIn(INBOUND_SID, str(ctx.exception))
        self.assertNotIn(PHONE, str(ctx.exception))
        return ctx.exception

    def test_reads_the_sender_and_the_text(self) -> None:
        http = self.respond((200, message_json()))

        inbound = benji_sms.read_inbound(INBOUND_SID)

        self.assertEqual((inbound.sender, inbound.body), (PHONE, "what is snap"))
        method, url = http.request.call_args.args[:2]
        self.assertEqual(method, "GET")
        self.assertTrue(url.endswith(f"/Messages/{INBOUND_SID}.json"))

    def test_neither_the_number_nor_the_text_is_in_its_repr(self) -> None:
        self.respond((200, message_json()))
        inbound = benji_sms.read_inbound(INBOUND_SID)
        self.assertNotIn(PHONE, repr(inbound))
        self.assertNotIn("snap", repr(inbound))

    def test_a_redacted_body_reads_as_empty(self) -> None:
        self.respond((200, message_json(body="")))
        self.assertEqual(benji_sms.read_inbound(INBOUND_SID).body, "")

    def test_failures_are_retried_by_status(self) -> None:
        for status, retryable in [(503, True), (500, True), (429, True), (404, False), (401, False)]:
            with self.subTest(status=status):
                self.respond((status, f'{{"code": 20404, "message": "No {INBOUND_SID}", "status": {status}}}'))
                error = self.read_error()
                self.assertEqual(error.status, status)
                self.assertIs(error.retryable, retryable)
                self.assertTrue(error.__suppress_context__)

    def test_an_unreadable_answer_and_a_network_failure_are_retried(self) -> None:
        self.respond((200, '{"sid": '))
        self.assertTrue(self.read_error().retryable)

        http = self.respond()
        http.request.side_effect = requests.ReadTimeout("slow")
        error = self.read_error()
        self.assertTrue(error.retryable)
        self.assertEqual(error.cause, "ReadTimeout")

    def test_only_a_text_someone_sent_us_is_answered(self) -> None:
        for direction, sender in [("outbound-api", PHONE), ("inbound", None)]:
            with self.subTest(direction=direction, sender=sender):
                self.respond((200, message_json(direction=direction, sender=sender)))
                error = self.read_error()
                self.assertEqual(error.cause, benji_sms.READ_NOT_INBOUND)
                self.assertFalse(error.retryable)

    def test_debug_and_missing_credentials_fail_without_calling_twilio(self) -> None:
        http = self.respond()
        for overrides, cause in [({"DEBUG": True}, benji_sms.READ_DEBUG), ({"TWILIO_TOKEN": ""}, "not_configured")]:
            with self.subTest(cause=cause), override_settings(**overrides):
                error = self.read_error()
                self.assertEqual(error.cause, cause)
                self.assertFalse(error.retryable)
        http.request.assert_not_called()

    def test_not_behind_the_kill_switch(self) -> None:
        """Reading sends nothing; the send is what the switch gates."""
        self.respond((200, message_json()))
        with switch():
            self.assertEqual(benji_sms.read_inbound(INBOUND_SID).sender, PHONE)


@override_settings(DEBUG=False, **TWILIO)
class RedactInboundHttpTest(TestCase):
    """`redact_inbound` over Twilio's real SDK and canned HTTP responses (MFB-2648)."""

    def respond(self, *responses: tuple[int, str]) -> MagicMock:
        http = MagicMock()
        http.request.side_effect = [Response(status, body) for status, body in responses]
        client = Client(TWILIO["TWILIO_SID"], TWILIO["TWILIO_TOKEN"], http_client=http)
        client_patch = patch.object(benji_sms, "twilio_client", return_value=client)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        return http

    def redact_error(self) -> benji_sms.BenjiSmsRedactError:
        with self.assertRaises(benji_sms.BenjiSmsRedactError) as ctx:
            benji_sms.redact_inbound(INBOUND_SID)
        self.assertNotIn(INBOUND_SID, str(ctx.exception))
        return ctx.exception

    def test_blanks_the_body_and_keeps_the_message(self) -> None:
        http = self.respond((200, message_json(body="")))

        self.assertTrue(benji_sms.redact_inbound(INBOUND_SID))

        method, url = http.request.call_args.args[:2]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith(f"/Messages/{INBOUND_SID}.json"))
        # A blank Body redacts; a DELETE would lose the envelope a rerun reads `From` from.
        self.assertEqual(http.request.call_args.kwargs["data"], {"Body": ""})

    def test_a_404_is_raised_not_taken_as_done(self) -> None:
        # Twilio 404s an update to a text seconds old that it blanks minutes later; the
        # job decides whether to try again (MFB-2648).
        self.respond((404, f'{{"code": 20404, "message": "No {INBOUND_SID}", "status": 404}}'))
        error = self.redact_error()
        self.assertTrue(error.not_found)
        self.assertFalse(error.retryable)
        self.assertTrue(error.__suppress_context__)

    def test_only_a_404_is_not_found(self) -> None:
        for status in (None, 400, 429, 503):
            with self.subTest(status=status):
                self.assertFalse(benji_sms.BenjiSmsRedactError(status, None).not_found)

    def test_failures_are_retried_by_status(self) -> None:
        for status, retryable in [(503, True), (500, True), (429, True), (401, False), (400, False)]:
            with self.subTest(status=status):
                self.respond((status, f'{{"code": 20001, "message": "No {INBOUND_SID}", "status": {status}}}'))
                error = self.redact_error()
                self.assertEqual(error.status, status)
                self.assertIs(error.retryable, retryable)
                self.assertTrue(error.__suppress_context__)

    def test_an_unreadable_answer_and_a_network_failure_are_retried(self) -> None:
        self.respond((200, '{"sid": '))
        self.assertTrue(self.redact_error().retryable)

        http = self.respond()
        http.request.side_effect = requests.ConnectionError("reset")
        error = self.redact_error()
        self.assertTrue(error.retryable)
        self.assertEqual(error.cause, "ConnectionError")

    def test_does_nothing_in_debug(self) -> None:
        http = self.respond()
        with override_settings(DEBUG=True):
            self.assertFalse(benji_sms.redact_inbound(INBOUND_SID))
        http.request.assert_not_called()

    def test_without_credentials_it_fails_loudly_rather_than_skip(self) -> None:
        http = self.respond()
        with override_settings(TWILIO_TOKEN=""):
            error = self.redact_error()
        self.assertEqual(error.cause, "not_configured")
        self.assertFalse(error.retryable)
        http.request.assert_not_called()

    def test_not_behind_the_kill_switch(self) -> None:
        """Turning Benji off must not leave people's texts at Twilio."""
        self.respond((200, message_json(body="")))
        with switch():
            self.assertTrue(benji_sms.redact_inbound(INBOUND_SID))


class SendErrorRetryableTest(TestCase):
    def test_retryable_when_twilio_was_never_reached_or_is_failing(self) -> None:
        for status, retryable in [(None, True), (429, True), (503, True), (400, False), (404, False)]:
            with self.subTest(status=status):
                self.assertIs(benji_sms.BenjiSmsSendError(status, None).retryable, retryable)


urlpatterns: list = []


class StatusCallbackUrlTest(TestCase):
    @override_settings(ROOT_URLCONF=__name__)
    def test_none_if_the_route_is_missing(self) -> None:
        self.assertIsNone(benji_sms.status_callback_url())

    @override_settings(BACKEND_DOMAIN="https://api.example.test/")
    def test_the_public_url_of_the_route(self) -> None:
        self.assertEqual(benji_sms.status_callback_url(), "https://api.example.test/api/assistant/sms/status/")
