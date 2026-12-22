"""The Benji SMS worker turn (MFB-2440, pieces 1 and 2 of 4: MFB-2645, MFB-2646).

What these pin: an inbound text runs through to a stored reply sent to its `From`, with
the outbound SID on the reply's delivery row; a second run of the same text sends
nothing and pays for no second reply; a turn whose binding ended, whose phone was
revoked or whose channel was switched off sends nothing, including when that happens
during the model call; failures worth another attempt are retried and the rest fail at
once; a reply text or disclosure whose outcome is unknown is resent (MFB-3025), a fixed
reply never is; and nothing logged carries the
number, the text, the reply or the SID. And (MFB-2646): the first reply in a conversation
is preceded by the AI disclosure, sent once per conversation; and a long reply goes out
whole, in several texts at the cap, each sent once, resumed on a retry, stopped by a STOP.
And (MFB-2747): however many texts a reply needs, each later one in a job of its own.

Most tests start with the disclosure already sent (`already_disclosed`), so they are
about the reply alone; DisclosureTest starts without it.

ai-service is faked in-process: it writes the exchange to the shared tables as the real
service does, so the delivery row's foreign key to the reply is real. Twilio is mocked.
Celery runs eagerly (pytest.ini), so retries and dead letters happen inside the call.
"""

import uuid
from datetime import timedelta
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import requests
from celery.exceptions import Retry, SoftTimeLimitExceeded
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from twilio.base.exceptions import TwilioRestException

from integrations.services.communications import benji_sms
from integrations.services.communications import benji_sms_replies as replies
from integrations.services.communications import benji_sms_turn as turn
from integrations.services.communications.benji_sms_hash import phone_hash
from integrations.services.communications.tests.test_benji_sms_replies import add_translation
from screener.models import (
    AssistantChannel,
    AssistantConversation,
    AssistantConversationStatus,
    AssistantMessage,
    BenjiSmsBinding,
    BenjiSmsDeadLetter,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsInboundReceipt,
    BenjiSmsOutcome,
    BenjiSmsPhone,
    Screen,
    WhiteLabel,
)
from screener.tasks import (
    AI_SERVICE_BUSY_SECONDS,
    RETRY_BACKOFF_SECONDS,
    MAX_RETRIES,
    REDACTION_DELAY_SECONDS,
    REDACTION_NOT_FOUND_RETRY_SECONDS,
    AiServiceMayStillBeWorking,
    InboundNotFoundAtTwilio,
    TransientTurnError,
    benji_sms_redact_inbound,
    benji_sms_reply_part,
    benji_sms_turn,
)
from screener.tests.assistant_helpers import make_conversation

PHONE = "+13035550100"
OUR_NUMBER = "+15555550199"
SID = "SM" + "d4" * 16
TEXT = "what is snap for my family"
REPLY = "SNAP helps with groceries. Your results show you may be able to apply."
ORIGIN = "https://api.example.test"
STATUS_PATH = "/api/assistant/sms/status/"
TASKS_LOGGER = "screener.tasks"

SETTINGS: dict[str, Any] = {
    "DEBUG": False,
    "TWILIO_SID": "AC" + "0" * 32,
    "TWILIO_TOKEN": "test-twilio-token",
    "TWILIO_PHONE_NUMBER": OUR_NUMBER,
    "BACKEND_DOMAIN": ORIGIN,
    "FRONTEND_DOMAIN": "https://screener.example.test",
    "BENJI_SMS_HASH_KEY": "k" * 64,
    "BENJI_SMS_OUTBOUND_ENABLED": "true",
}


def _response(status: int, body: Any = None) -> MagicMock:
    response = MagicMock(status_code=status)
    if body is None:
        response.json.side_effect = ValueError("no JSON")
    else:
        response.json.return_value = body
    return response


class FakeAiService:
    """ai-service's two endpoints, writing to the shared tables as the real one does.

    `message_statuses` queues error answers for the message endpoint, one per call,
    before it answers normally. Any other path is a test failure: the turn makes no other call.
    `during_generation` runs while the reply is being generated.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, float]] = []
        self.generations = 0
        self.message_statuses: list[tuple[int, Any]] = []
        self.during_generation: Any = None
        # What the model answers with.
        self.reply = REPLY
        # The response's `intents` block, if any (MFB-2647).
        self.intents: Any = None

    def paths(self) -> list[str]:
        return [p for p, _, _ in self.calls]

    def bodies(self, path_suffix: str) -> list[dict]:
        return [body for p, body, _ in self.calls if p.endswith(path_suffix)]

    def __call__(self, method: str, path: str, *, json_body: dict, timeout: float, **_: Any) -> MagicMock:
        self.calls.append((path, json_body, timeout))
        if not path.endswith("/messages"):
            raise AssertionError(f"Unexpected ai-service call: {path}")
        return self._message(path.split("/")[3], json_body)

    def _message(self, conversation_id: str, body: dict) -> MagicMock:
        if self.message_statuses:
            return _response(*self.message_statuses.pop(0))
        conversation = AssistantConversation.objects.get(pk=conversation_id)
        if conversation.status != AssistantConversationStatus.ACTIVE:
            return _response(409, {"error": {"code": "conversation_closed"}})
        prior = AssistantMessage.objects.filter(
            conversation=conversation, role="user", client_message_id=body["client_message_id"]
        ).first()
        if prior is None:
            self.generations += 1
            if self.during_generation:
                self.during_generation()
            seq = conversation.messages.count()
            prior = AssistantMessage.objects.create(
                message_id=uuid.uuid4(),
                conversation=conversation,
                seq=seq,
                role="user",
                text=body["text"],
                client_message_id=body["client_message_id"],
            )
            AssistantMessage.objects.create(
                message_id=uuid.uuid4(), conversation=conversation, seq=seq + 1, role="assistant", text=self.reply
            )
        reply = AssistantMessage.objects.get(conversation=conversation, seq=prior.seq + 1)
        payload = {
            "user_message": {"message_id": str(prior.message_id), "role": "user", "text": prior.text},
            "assistant_message": {"message_id": str(reply.message_id), "role": "assistant", "text": reply.text},
        }
        if self.intents is not None:
            payload["intents"] = self.intents
        return _response(200, payload)


def apology_text(screen: Screen) -> str:
    link = f"{SETTINGS['FRONTEND_DOMAIN']}/{screen.white_label.code}/{screen.uuid}/results/benefits"
    return replies.APOLOGY.default.replace(replies.RESULTS_PLACEHOLDER, link)


@override_settings(**SETTINGS)
class TurnTestBase(TestCase):
    # A disclosure row from an earlier turn, so the conversation's next reply is all
    # that goes out.
    already_disclosed = True

    def setUp(self) -> None:
        super().setUp()
        self.ai = FakeAiService()
        ai_patch = patch.object(turn, "ai_service_request", side_effect=self.ai)
        ai_patch.start()
        self.addCleanup(ai_patch.stop)

        client_patch = patch.object(benji_sms, "twilio_client")
        self.twilio = client_patch.start().return_value
        self.addCleanup(client_patch.stop)
        self.fetch = self.twilio.messages.return_value.fetch
        self.fetch.return_value = MagicMock(direction="inbound", from_=PHONE, body=TEXT)
        self.create = self.twilio.messages.create
        self._outbound = 0
        self.create.side_effect = self._accept

        self.white_label = WhiteLabel.objects.create(
            name="Test", code="test_sms", state_code="TS", feature_flags={benji_sms.FLAG: True}
        )
        self.screen = Screen.objects.create(
            white_label=self.white_label, zipcode="80014", household_size=2, completed=True
        )
        self.conversation = make_conversation(
            screen_uuid=self.screen.uuid,
            white_label=self.white_label.code,
            channel=AssistantChannel.SMS,
            locale="en-us",
        )
        self.phone = BenjiSmsPhone.objects.create(phone_hash=phone_hash(PHONE))
        self.binding = BenjiSmsBinding.objects.create(
            phone=self.phone,
            white_label=self.white_label,
            conversation=self.conversation,
            consented_at=self.conversation.created_at,
            consent_version="benji.sms.consent-v1",
        )
        self.earlier = []
        if self.already_disclosed:
            self.earlier.append(
                BenjiSmsDelivery.objects.create(
                    kind=BenjiSmsDeliveryKind.DISCLOSURE,
                    binding=self.binding,
                    inbound_sid="SM" + "0e" * 16,
                    outbound_sid="SM" + "0d" * 16,
                    sent_at=self.conversation.created_at,
                ).pk
            )

    def _accept(self, **_: Any) -> MagicMock:
        self._outbound += 1
        return MagicMock(sid=f"SM{self._outbound:032x}")

    def run_turn(self, sid: str = SID) -> Any:
        """Run the job as the worker would, eagerly. Returns the EagerResult."""
        return benji_sms_turn.delay(str(self.conversation.pk), sid)

    def texted(self, sid: str, body: str) -> Any:
        """The person texted `body` as inbound `sid`; run its turn."""
        self.fetch.return_value = MagicMock(direction="inbound", from_=PHONE, body=body)
        return self.run_turn(sid)

    def bodies_sent(self) -> list[str]:
        return [c.kwargs["body"] for c in self.create.call_args_list]

    def reply_rows(self) -> list[BenjiSmsDelivery]:
        return list(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY))

    def assertApologizedOnly(self) -> None:
        """The apology, with the results link, is the one text sent for the inbound."""
        self.assertEqual(self.bodies_sent(), [apology_text(self.screen)])
        (row,) = BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED)
        self.assertEqual(row.inbound_sid, SID)
        self.assertTrue(row.outbound_sid)
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, sent_at__isnull=False))

    def assertSentNothing(self) -> None:
        self.create.assert_not_called()
        self.assertFalse(
            BenjiSmsDelivery.objects.exclude(outbound_sid__isnull=True).exclude(pk__in=self.earlier).exists()
        )


class InboundToSentReplyTest(TurnTestBase):
    """The ticket's "done when": inbound → Benji call → stored reply → send, SID stored."""

    def test_the_reply_goes_to_the_inbound_sender_and_its_sid_is_stored(self) -> None:
        result = self.run_turn()

        self.assertEqual(result.get(), "sent")
        self.twilio.messages.assert_any_call(SID)
        self.create.assert_called_once_with(
            from_=OUR_NUMBER, to=PHONE, body=REPLY, status_callback=ORIGIN + STATUS_PATH, smart_encoded="true"
        )
        (row,) = self.reply_rows()
        reply = AssistantMessage.objects.get(conversation=self.conversation, role="assistant")
        self.assertEqual(row.message_id, reply.message_id)
        self.assertEqual(row.binding_id, self.binding.pk)
        self.assertEqual(row.inbound_sid, SID)
        self.assertEqual(row.outbound_sid, f"SM{1:032x}")
        self.assertIsNotNone(row.sent_at)
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_every_text_out_stores_the_segments_twilio_reports(self) -> None:
        accept = self._accept

        def with_segments(**kwargs: Any) -> MagicMock:
            message = accept(**kwargs)
            message.num_segments = "3"
            return message

        self.create.side_effect = with_segments
        self.assertEqual(self.run_turn().get(), "sent")

        rows = BenjiSmsDelivery.objects.filter(outbound_sid__isnull=False).exclude(outbound_sid="SM" + "0d" * 16)
        self.assertTrue(rows)
        self.assertEqual({row.segments for row in rows}, {3})

    def test_ai_service_gets_the_text_on_the_sms_channel_and_no_context_refresh(self) -> None:
        stored = dict(self.conversation.context)

        self.run_turn()

        # One call: the reply comes from the context stored when the conversation opened.
        self.assertEqual(self.ai.paths(), [f"/v1/conversations/{self.conversation.pk}/messages"])
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.context, stored)
        (message,) = self.ai.bodies("/messages")
        self.assertEqual(
            message,
            {"text": TEXT, "client_message_id": SID, "screen_uuid": str(self.screen.uuid), "channel": "sms"},
        )
        # The worker's budget, not the web path's.
        self.assertTrue(all(timeout == turn.AI_SERVICE_WORKER_TIMEOUT for _, _, timeout in self.ai.calls))

    def test_the_send_asks_for_delivery_status(self) -> None:
        self.run_turn()
        self.assertEqual(self.create.call_args.kwargs["status_callback"], ORIGIN + STATUS_PATH)

    def test_nothing_logged_carries_the_number_the_text_the_reply_or_the_sid(self) -> None:
        with self.assertLogs(level="DEBUG") as logs:
            self.run_turn()

        output = "\n".join(logs.output)
        self.assertIn("outcome=sent", output)
        for secret in (PHONE, TEXT, REPLY, SID, phone_hash(PHONE)):
            self.assertNotIn(secret, output)


class SecondRunTest(TurnTestBase):
    """At least once: the same job can run again, and must not text the person twice."""

    def test_a_second_run_of_the_same_text_sends_nothing_and_generates_nothing(self) -> None:
        self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(self.run_turn().get(), "already_sent")

        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(self.ai.generations, 1)
        self.assertEqual(len(self.reply_rows()), 1)
        self.assertEqual(AssistantMessage.objects.filter(conversation=self.conversation).count(), 2)

    def test_a_retried_send_reuses_the_stored_reply(self) -> None:
        # Twilio fails once, then accepts: the second attempt replays the exchange.
        self.create.side_effect = [
            TwilioRestException(503, "/Messages", msg="down", code=20503),
            MagicMock(sid="SM" + "e5" * 16),
        ]

        self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(self.ai.generations, 1)
        self.assertEqual(self.ai.bodies("/messages")[1]["client_message_id"], SID)
        (row,) = self.reply_rows()
        self.assertEqual(row.outbound_sid, "SM" + "e5" * 16)

    def test_one_reply_row_per_inbound_is_enforced_by_the_database(self) -> None:
        self.run_turn()
        (row,) = self.reply_rows()
        with self.assertRaises(IntegrityError), transaction.atomic():
            BenjiSmsDelivery.objects.create(
                kind=BenjiSmsDeliveryKind.REPLY, message_id=row.message_id, binding=self.binding, inbound_sid=SID
            )
        # Other kinds for the same inbound are allowed: the disclosure goes with the reply.
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.DISCLOSURE).update(inbound_sid=SID)

    def test_the_text_sent_is_the_claimed_rows_message(self) -> None:
        # An earlier run claimed the row for another exchange (a refused send, then a
        # second generation). The record and the text the person gets must agree.
        earlier = AssistantMessage.objects.create(
            message_id=uuid.uuid4(), conversation=self.conversation, seq=50, role="assistant", text="Earlier reply."
        )
        BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.REPLY, message=earlier, binding=self.binding, inbound_sid=SID
        )

        with self.assertLogs(turn.logger, level="WARNING") as logs:
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.create.call_args.kwargs["body"], "Earlier reply.")
        (row,) = self.reply_rows()
        self.assertEqual(row.message_id, earlier.message_id)
        self.assertIn("two replies for one inbound", "\n".join(logs.output))

    def test_a_reply_row_claimed_by_another_run_is_shared_not_duplicated(self) -> None:
        self.run_turn()
        (row,) = self.reply_rows()
        self.assertEqual(turn._claim_reply(self.binding, SID, row.message_id).pk, row.pk)


class OneRunPerInboundTest(TurnTestBase):
    """A second post of one text queues a second job; only one may reach ai-service."""

    def test_a_run_that_finds_the_inbound_taken_stops_before_ai_service(self) -> None:
        from django.db import connection

        other = connection.get_new_connection(connection.get_connection_params())
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [_lock_key(SID)])

        self.assertEqual(self.run_turn().get(), "in_progress")

        self.assertEqual(self.ai.calls, [])
        self.fetch.assert_not_called()
        self.assertSentNothing()

        # Once the other run lets go, the text is answered.
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [_lock_key(SID)])
        self.assertEqual(self.run_turn().get(), "sent")

    def test_the_lock_is_let_go_after_every_run(self) -> None:
        self.ai.message_statuses = [(404, {"error": {"code": "conversation_not_found"}})]
        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.run_turn()
        # The failed run's apology took the lock too, and let it go: the next run gets
        # past it (it would say in_progress otherwise) and finds the inbound answered.
        self.assertEqual(self.run_turn().get(), "fixed_reply")

        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()")
            self.assertEqual(cursor.fetchone()[0], 0)


def _lock_key(message_sid: str) -> int:
    import hashlib

    digest = hashlib.sha256(turn._TURN_LOCK_NAMESPACE + message_sid.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class RevocationTest(TurnTestBase):
    """A text that revokes consent in words (`intents.revocation`, MFB-2647)."""

    def setUp(self) -> None:
        super().setUp()
        self.ai.intents = {"revocation": True}
        self.ai.reply = "Sure, I can help with that. SNAP is a food program."

    def stop_confirmations(self) -> list[BenjiSmsDelivery]:
        return list(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED))

    def test_only_the_stop_confirmation_is_sent_and_the_reply_is_dropped(self) -> None:
        self.assertEqual(self.texted(SID, "please stop texting me").get(), "revocation")

        self.assertEqual(self.bodies_sent(), [replies.reply_text(replies.STOP, "en-us")])
        self.assertEqual(self.create.call_args.kwargs["to"], PHONE)
        self.assertEqual(self.reply_rows(), [])
        (confirmation,) = self.stop_confirmations()
        self.assertEqual(confirmation.inbound_sid, SID)
        self.assertTrue(confirmation.outbound_sid)

    def test_the_number_is_revoked_and_the_conversation_closed(self) -> None:
        self.texted(SID, "please stop texting me")

        self.phone.refresh_from_db()
        self.binding.refresh_from_db()
        self.conversation.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)
        self.assertEqual(self.phone.revoked_conversation_id, self.conversation.pk)
        self.assertEqual(self.binding.status, AssistantConversationStatus.CLOSED)
        self.assertEqual(self.conversation.status, AssistantConversationStatus.CLOSED)

    def test_no_disclosure_goes_out_on_a_revocation_turn(self) -> None:
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.DISCLOSURE).delete()

        self.texted(SID, "please stop texting me")

        self.assertEqual(self.bodies_sent(), [replies.reply_text(replies.STOP, "en-us")])
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.DISCLOSURE).exists())

    def test_a_later_text_from_the_number_is_handled_as_revoked(self) -> None:
        self.texted(SID, "please stop texting me")
        self.create.reset_mock()
        self.ai.calls.clear()

        later = "SM" + "e5" * 16
        self.assertEqual(self.texted(later, "hello again").get(), "ended")

        self.assertEqual(self.ai.calls, [])
        self.create.assert_not_called()

    def test_the_confirmation_is_in_the_conversations_language(self) -> None:
        add_translation(replies.STOP.label, "You won't get more texts.", es="No recibirá más mensajes de Benji.")
        AssistantConversation.objects.filter(pk=self.conversation.pk).update(locale="es")

        self.texted(SID, "por favor ya no me escriba")

        self.assertEqual(self.bodies_sent(), ["No recibirá más mensajes de Benji."])

    def test_a_rerun_sends_nothing_more(self) -> None:
        self.texted(SID, "please stop texting me")
        self.create.reset_mock()

        self.assertEqual(self.run_turn().get(), "ended")

        self.create.assert_not_called()
        self.assertEqual(len(self.stop_confirmations()), 1)

    def test_a_confirmation_twilio_refuses_is_lost_but_the_revocation_stands(self) -> None:
        self.create.side_effect = TwilioRestException(500, "uri", "boom")

        with self.assertLogs(turn.logger, level="ERROR"):
            self.assertEqual(self.texted(SID, "please stop texting me").get(), "revocation")

        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)
        self.assertEqual(self.stop_confirmations(), [])
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_confirmation_whose_outcome_is_unknown_is_never_resent(self) -> None:
        self.create.side_effect = requests.ReadTimeout("slow")

        with self.assertLogs(turn.logger, level="ERROR"):
            self.assertEqual(self.texted(SID, "please stop texting me").get(), "revocation")

        # The claim stays, with no SID: the one fixed reply this inbound can get is spent.
        (row,) = self.stop_confirmations()
        self.assertIsNone(row.outbound_sid)
        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)

    def test_a_gate_refusing_the_send_still_revokes(self) -> None:
        with override_settings(TWILIO_PHONE_NUMBER=""), self.assertLogs(benji_sms.logger, level="WARNING"):
            self.assertEqual(self.texted(SID, "please stop texting me").get(), "revocation")

        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)
        self.assertEqual(self.stop_confirmations(), [])

    def test_the_flag_turned_off_during_the_model_call_still_revokes(self) -> None:
        self.ai.during_generation = lambda: WhiteLabel.objects.filter(pk=self.white_label.pk).update(
            feature_flags={benji_sms.FLAG: False}
        )

        with self.assertLogs(benji_sms.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "revocation")

        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)
        self.create.assert_not_called()

    def test_an_answer_lock_wait_that_runs_out_still_revokes_and_confirms_once(self) -> None:
        # Another reply holds the conversation's answer lock for longer than the wait.
        with (
            patch.object(turn, "_one_answer_at_a_time", side_effect=turn.AnswerLockBusy("still sending")),
            self.assertLogs(turn.logger, level="WARNING"),
        ):
            self.assertEqual(self.texted(SID, "please stop texting me").get(), "revocation")

        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)
        self.assertEqual(self.bodies_sent(), [replies.reply_text(replies.STOP, "en-us")])
        self.assertEqual(len(self.stop_confirmations()), 1)

    def test_a_retry_after_a_failure_before_the_revocation_still_revokes(self) -> None:
        # The first attempt fails before the revocation commits; ai-service replays the
        # stored exchange on the retry, with its `intents`.
        real = BenjiSmsPhone.revoke
        calls = []

        def flaky(phone: BenjiSmsPhone, *args: Any, **kwargs: Any) -> bool:
            calls.append(1)
            if len(calls) == 1:
                raise TransientTurnError("database hiccup")
            return real(phone, *args, **kwargs)

        with patch.object(BenjiSmsPhone, "revoke", flaky):
            self.assertEqual(self.texted(SID, "please stop texting me").get(), "revocation")

        self.assertEqual(self.ai.generations, 1)
        self.assertEqual(self.bodies_sent(), [replies.reply_text(replies.STOP, "en-us")])
        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)

    def test_a_stop_during_the_model_call_is_not_confirmed_twice(self) -> None:
        self.ai.during_generation = lambda: self.phone.revoke()

        self.assertEqual(self.run_turn().get(), "revoked")

        self.create.assert_not_called()

    def test_a_binding_that_ended_during_the_model_call_does_not_stop_the_revocation(self) -> None:
        # An expiry (or a newer on-ramp) closes the binding but does not revoke the number.
        self.ai.during_generation = lambda: self.binding.end(AssistantConversationStatus.EXPIRED)

        self.assertEqual(self.run_turn().get(), "revocation")

        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)
        self.assertEqual(self.bodies_sent(), [replies.reply_text(replies.STOP, "en-us")])

    def test_the_receipt_becomes_a_stop_and_a_replayed_webhook_sends_nothing(self) -> None:
        receipt = BenjiSmsInboundReceipt.objects.arrive(self.phone, SID)
        BenjiSmsInboundReceipt.objects.record(
            self.phone, SID, BenjiSmsOutcome.QUEUED.value, conversation_id=self.conversation.pk
        )

        self.run_turn()

        receipt.refresh_from_db()
        self.assertEqual(receipt.outcome, BenjiSmsOutcome.STOPPED.value)
        self.assertTrue(receipt.applied)

    def test_a_start_still_unfinished_when_the_revocation_lands_cannot_undo_it(self) -> None:
        start_sid = "SM" + "f6" * 16
        started = BenjiSmsInboundReceipt.objects.arrive(self.phone, start_sid)
        BenjiSmsInboundReceipt.objects.arrive(self.phone, SID)
        BenjiSmsInboundReceipt.objects.record(
            self.phone, SID, BenjiSmsOutcome.QUEUED.value, conversation_id=self.conversation.pk
        )
        self.run_turn()

        # Twilio replays the START that stalled before the revocation.
        cleared, resumed = self.phone.clear_revocation(inbound_sid=start_sid, arrival=started)

        self.assertEqual((cleared, resumed), (False, False))
        self.phone.refresh_from_db()
        self.assertIsNotNone(self.phone.revoked_at)

    def test_a_replayed_turn_does_not_revoke_again_after_a_start(self) -> None:
        BenjiSmsInboundReceipt.objects.arrive(self.phone, SID)
        BenjiSmsInboundReceipt.objects.record(
            self.phone, SID, BenjiSmsOutcome.QUEUED.value, conversation_id=self.conversation.pk
        )
        self.run_turn()
        start_sid = "SM" + "f8" * 16
        later = BenjiSmsInboundReceipt.objects.arrive(self.phone, start_sid)
        self.phone.clear_revocation(inbound_sid=start_sid, arrival=later)
        self.binding.refresh_from_db()
        self.assertEqual(self.binding.status, AssistantConversationStatus.ACTIVE)

        # A duplicate run of the revoking text, after the START: its STOP confirmation is
        # the inbound's fixed reply, so the run stops there, before ai-service.
        self.create.reset_mock()
        calls = len(self.ai.calls)
        self.assertEqual(self.run_turn().get(), "fixed_reply")
        self.assertEqual(len(self.ai.calls), calls)

        self.phone.refresh_from_db()
        self.binding.refresh_from_db()
        self.assertIsNone(self.phone.revoked_at)
        self.assertEqual(self.binding.status, AssistantConversationStatus.ACTIVE)
        self.create.assert_not_called()

    def test_a_start_sent_after_the_revocation_still_clears_it(self) -> None:
        BenjiSmsInboundReceipt.objects.arrive(self.phone, SID)
        BenjiSmsInboundReceipt.objects.record(
            self.phone, SID, BenjiSmsOutcome.QUEUED.value, conversation_id=self.conversation.pk
        )
        self.run_turn()
        start_sid = "SM" + "f7" * 16
        later = BenjiSmsInboundReceipt.objects.arrive(self.phone, start_sid)

        cleared, _ = self.phone.clear_revocation(inbound_sid=start_sid, arrival=later)

        self.assertTrue(cleared)
        self.phone.refresh_from_db()
        self.assertIsNone(self.phone.revoked_at)

    def test_a_revocation_flag_that_is_not_true_is_an_ordinary_reply(self) -> None:
        for intents in ({"revocation": False}, {"revocation": "true"}, {"revocation": 1}, {}, "yes", None):
            with self.subTest(intents=intents):
                self.ai.intents = intents
                self.create.reset_mock()
                BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).delete()
                sid = "SM" + uuid.uuid4().hex

                self.assertEqual(self.texted(sid, TEXT).get(), "sent")

                self.assertEqual(self.bodies_sent(), [self.ai.reply])
                self.phone.refresh_from_db()
                self.assertIsNone(self.phone.revoked_at)

    def test_nothing_logged_carries_the_number_the_text_or_the_sid(self) -> None:
        with self.assertLogs(level="DEBUG") as logs:
            self.texted(SID, "please stop texting me")

        text = "\n".join(logs.output)
        for secret in (PHONE, "please stop texting me", SID, self.ai.reply):
            self.assertNotIn(secret, text)


class StoppedTurnTest(TurnTestBase):
    """Things that can change while a text waits in the queue, or during the model call."""

    def assertStoppedBeforeAiService(self, outcome: str) -> None:
        self.assertEqual(self.run_turn().get(), outcome)
        self.assertEqual(self.ai.calls, [])
        self.fetch.assert_not_called()
        self.assertSentNothing()

    def test_an_ended_binding_is_not_answered(self) -> None:
        self.binding.end(AssistantConversationStatus.EXPIRED)
        self.assertStoppedBeforeAiService("ended")

    def test_a_revoked_phone_is_not_answered(self) -> None:
        BenjiSmsPhone.objects.filter(pk=self.phone.pk).update(revoked_at=self.conversation.created_at)
        self.assertStoppedBeforeAiService("revoked")

    def test_a_channel_switched_off_is_not_answered(self) -> None:
        WhiteLabel.objects.filter(pk=self.white_label.pk).update(feature_flags={benji_sms.FLAG: False})
        self.binding.white_label.refresh_from_db()
        self.assertStoppedBeforeAiService("channel_off")

    def test_a_stop_during_the_model_call_sends_nothing(self) -> None:
        # A STOP revokes the phone and closes its binding.
        self.ai.during_generation = lambda: self.phone.revoke()

        self.assertEqual(self.run_turn().get(), "ended")

        self.assertSentNothing()
        (row,) = self.reply_rows()
        self.assertIsNone(row.sent_at)

    def test_a_revocation_during_the_model_call_sends_nothing(self) -> None:
        # The revocation alone, without the binding closing: each is checked.
        self.ai.during_generation = lambda: BenjiSmsPhone.objects.filter(pk=self.phone.pk).update(
            revoked_at=self.conversation.created_at
        )

        self.assertEqual(self.run_turn().get(), "revoked")
        self.assertSentNothing()

    def test_the_flag_turned_off_during_the_model_call_sends_nothing(self) -> None:
        self.ai.during_generation = lambda: WhiteLabel.objects.filter(pk=self.white_label.pk).update(
            feature_flags={benji_sms.FLAG: False}
        )

        self.assertEqual(self.run_turn().get(), "channel_off")
        self.assertSentNothing()

    def test_a_conversation_ai_service_finds_closed_is_not_answered(self) -> None:
        self.ai.message_statuses = [(409, {"error": {"code": "conversation_closed"}})]
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertSentNothing()

    def test_a_send_the_gates_refuse_leaves_the_stored_reply_unsent(self) -> None:
        with override_settings(TWILIO_PHONE_NUMBER=""), self.assertLogs(benji_sms.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "refused")

        (row,) = self.reply_rows()
        self.assertIsNone(row.outbound_sid)
        self.assertIsNone(row.sent_at)


class FailedTurnTest(TurnTestBase):
    def assertDeadLettered(self, result: Any, exc_type: type, attempts: int) -> BenjiSmsDeadLetter:
        self.assertTrue(result.failed())
        self.assertIsInstance(result.result, exc_type)
        # The turn's own: a failed apology (it cannot read the inbound either) has its own.
        dead_letter = BenjiSmsDeadLetter.objects.get(task_name="screener.benji_sms_turn")
        self.assertEqual(dead_letter.attempts, attempts)
        self.assertEqual(dead_letter.conversation_id, self.conversation.pk)
        self.assertEqual(dead_letter.inbound_sid, SID)
        return dead_letter

    def run_failing(self) -> Any:
        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            return self.run_turn()

    def test_ai_service_failing_is_retried_then_dead_lettered(self) -> None:
        self.ai.message_statuses = [(503, None), (502, {"error": {"code": "ai_upstream_error"}})]
        self.assertDeadLettered(self.run_failing(), TransientTurnError, MAX_RETRIES + 1)
        self.assertApologizedOnly()

    def test_the_retry_after_a_failed_message_call_waits_for_ai_service_to_finish(self) -> None:
        # ai-service can still store the exchange after its router answered; a retry on
        # the short backoff could miss it and pay for a second reply.
        for failure in [(503, None), requests.ReadTimeout("slow"), requests.ConnectionError("reset")]:
            with self.subTest(failure=type(failure).__name__):
                # A fresh inbound each time: the same SID would find its reply already out.
                BenjiSmsDelivery.objects.exclude(pk__in=self.earlier).delete()
                AssistantMessage.objects.filter(conversation=self.conversation).delete()
                calls = {"n": 0}
                fake = self.ai

                def fail_once(method: str, path: str, **kwargs: Any) -> MagicMock:
                    if path.endswith("/messages") and calls["n"] == 0:
                        calls["n"] += 1
                        if isinstance(failure, Exception):
                            raise failure
                        return _response(*failure)
                    return fake(method, path, **kwargs)

                with (
                    patch.object(turn, "ai_service_request", side_effect=fail_once),
                    patch.object(benji_sms_turn, "retry", wraps=benji_sms_turn.retry) as retry,
                ):
                    self.run_turn()

                # The call failed at once, so the retry waits the whole window.
                self.assertEqual(retry.call_args.kwargs["countdown"], AI_SERVICE_BUSY_SECONDS)
                self.assertIsInstance(retry.call_args.kwargs["exc"], AiServiceMayStillBeWorking)

    def test_ai_service_failing_once_is_answered_on_the_second_attempt(self) -> None:
        self.ai.message_statuses = [(503, None)]
        self.assertEqual(self.run_turn().get(), "sent")

    def test_ai_service_timing_out_is_retried(self) -> None:
        calls = {"n": 0}
        fake = self.ai

        def slow_once(method: str, path: str, **kwargs: Any) -> MagicMock:
            if path.endswith("/messages") and calls["n"] == 0:
                calls["n"] += 1
                raise requests.ReadTimeout("slow")
            return fake(method, path, **kwargs)

        with patch.object(turn, "ai_service_request", side_effect=slow_once):
            self.assertEqual(self.run_turn().get(), "sent")

    def test_the_retry_wait_counts_from_the_start_of_the_call(self) -> None:
        # Measured from when the call started, never less than the usual backoff.
        for elapsed, countdown in [
            (0.2, AI_SERVICE_BUSY_SECONDS),
            (30.0, 15),
            (44.5, RETRY_BACKOFF_SECONDS),
            (60.0, RETRY_BACKOFF_SECONDS),
        ]:
            with self.subTest(elapsed=elapsed):
                self.assertEqual(AiServiceMayStillBeWorking("x", elapsed).countdown, countdown)

    def test_the_retry_wait_survives_celery_rebuilding_the_error(self) -> None:
        import pickle

        rebuilt = pickle.loads(pickle.dumps(AiServiceMayStillBeWorking("ai-service answered 503.", 30.0)))
        self.assertEqual((str(rebuilt), rebuilt.countdown), ("ai-service answered 503.", 15))

    def test_a_context_ai_service_cannot_read_fails_at_once(self) -> None:
        self.ai.message_statuses = [(502, {"error": {"code": "context_unreadable"}})]
        self.assertDeadLettered(self.run_failing(), turn.BenjiSmsTurnError, 1)
        self.assertApologizedOnly()

    def test_ai_service_refusing_fails_at_once(self) -> None:
        self.ai.message_statuses = [(404, {"error": {"code": "conversation_not_found"}})]
        dead_letter = self.assertDeadLettered(self.run_failing(), turn.BenjiSmsTurnError, 1)
        self.assertEqual(dead_letter.error_type, f"{turn.__name__}.BenjiSmsTurnError")

    def test_a_reply_with_no_text_fails_at_once(self) -> None:
        self.ai.message_statuses = [(200, {"assistant_message": {"message_id": str(uuid.uuid4()), "text": " "}})]
        self.assertDeadLettered(self.run_failing(), turn.BenjiSmsTurnError, 1)
        self.assertApologizedOnly()

    def test_twilio_failing_to_read_the_inbound_is_retried(self) -> None:
        self.fetch.side_effect = TwilioRestException(503, "/Messages", msg="down", code=20503)
        self.assertDeadLettered(self.run_failing(), TransientTurnError, MAX_RETRIES + 1)
        self.assertEqual(self.ai.calls, [])

    def test_an_inbound_twilio_does_not_have_fails_at_once(self) -> None:
        self.fetch.side_effect = TwilioRestException(404, "/Messages", msg="not found", code=20404)
        self.assertDeadLettered(self.run_failing(), benji_sms.BenjiSmsReadError, 1)

    def test_a_send_twilio_refuses_for_good_fails_at_once(self) -> None:
        # 21610: the number replied STOP to Twilio. A retry cannot change that.
        self.create.side_effect = TwilioRestException(400, "/Messages", msg="unsubscribed", code=21610)

        self.assertDeadLettered(self.run_failing(), benji_sms.BenjiSmsSendError, 1)

        (row,) = self.reply_rows()
        self.assertIsNone(row.outbound_sid)
        self.assertIsNone(row.sent_at)

    def test_a_send_whose_outcome_is_unknown_is_resent_by_the_jobs_retry(self) -> None:
        # MFB-3025: a Twilio timeout may have left the person with nothing, so the text is
        # owed. The retry sends it again, at the cost of a possible second copy.
        self.create.side_effect = [requests.ReadTimeout("slow"), self._accept()]

        with self.assertLogs(turn.logger, level="WARNING") as logs:
            self.assertEqual(self.run_turn().get(), "sent")

        (row,) = self.reply_rows()
        self.assertTrue(row.outbound_sid)
        self.assertEqual(self.create.call_count, 2)
        self.assertEqual(self.bodies_sent()[0], self.bodies_sent()[1])
        self.assertIn(f"delivery {row.pk} may have gone out; resending", "\n".join(logs.output))
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_send_unknown_on_both_attempts_is_dead_lettered_then_resent_by_a_rerun(self) -> None:
        self.create.side_effect = requests.ReadTimeout("slow")

        self.assertDeadLettered(self.run_failing(), turn.SendOutcomeUnknown, MAX_RETRIES + 1)
        (row,) = self.reply_rows()
        self.assertIsNone(row.outbound_sid)
        self.assertIsNotNone(row.sent_at)
        # The text may be out, so no "sorry" follows it.
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED).exists())

        # The unsent retry's rerun sends it again, from the stored message.
        self.create.side_effect = self._accept
        self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(self.create.call_count, MAX_RETRIES + 2)
        self.assertTrue(self.reply_rows()[0].outbound_sid)

    def test_a_resend_refused_with_nothing_out_keeps_the_mark_and_gets_no_apology(self) -> None:
        # The first attempt may have gone out; the resend is refused for good. An earlier
        # text may still be on the phone, so no "sorry" follows it.
        self.create.side_effect = [
            requests.ReadTimeout("slow"),
            TwilioRestException(400, "/Messages", msg="unsubscribed", code=21610),
        ]

        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.run_turn()

        (row,) = self.reply_rows()
        self.assertIsNotNone(row.sent_at)
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED).exists())

    def test_a_stop_after_a_first_text_of_unknown_outcome_ends_the_reply_after_a_start(self) -> None:
        self.create.side_effect = requests.ReadTimeout("slow")
        self.run_failing()
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)

        self.create.side_effect = self._accept
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertEqual(self.create.call_count, MAX_RETRIES + 1)

    def test_a_stop_after_an_unknown_reply_from_before_parts_ends_it_after_a_start(self) -> None:
        # A reply row claimed before parts existed (MFB-2646) has no part number.
        self.create.side_effect = requests.ReadTimeout("slow")
        self.run_failing()
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).update(part=None)
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)

        self.create.side_effect = self._accept
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertEqual(self.create.call_count, MAX_RETRIES + 1)

    def test_an_sdk_failure_after_twilio_accepted_keeps_the_mark_and_resends(self) -> None:
        # The SDK fails building its response from Twilio's 2xx: the text may be out.
        self.create.side_effect = [TypeError("date_created is not a string"), self._accept()]

        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(self.create.call_count, 2)

    def test_running_out_of_time_during_the_send_counts_as_unknown(self) -> None:
        from celery.exceptions import SoftTimeLimitExceeded

        self.create.side_effect = SoftTimeLimitExceeded()

        result = self.run_failing()

        self.assertIsInstance(result.result, turn.SendOutcomeUnknown)
        (row,) = self.reply_rows()
        self.assertIsNotNone(row.sent_at)
        self.assertEqual(self.create.call_count, MAX_RETRIES + 1)

    def test_the_reply_is_marked_before_the_request_leaves(self) -> None:
        # Committed before Twilio is called, so whatever happens after (a lost database,
        # a killed worker) no later run sends the reply again.
        seen: list[Any] = []

        def look_then_accept(**kwargs: Any) -> MagicMock:
            seen.append(
                BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).values_list("sent_at", flat=True).get()
            )
            return self._accept(**kwargs)

        self.create.side_effect = look_then_accept
        self.run_turn()

        self.assertIsNotNone(seen[0])
        # The SID write keeps the mark's time: answers are ordered by it.
        self.assertEqual(self.reply_rows()[0].sent_at, seen[0])

    def test_a_worker_lost_mid_send_is_resent_by_the_next_run(self) -> None:
        # The worker died after the request left: the mark is all that was written.
        def die(**_: Any) -> None:
            raise SystemExit("worker lost")

        self.create.side_effect = die
        with self.assertRaises(SystemExit):
            turn.run_turn(str(self.conversation.pk), SID)

        self.create.side_effect = self._accept
        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(self.create.call_count, 2)
        # From the stored message: ai-service is not asked again.
        self.assertEqual(self.bodies_sent()[0], self.bodies_sent()[1])

    def test_a_failed_sid_write_after_twilio_accepted_is_resent(self) -> None:
        # The text did go out, but nothing records it: the rule is at least once, so a
        # rerun sends it again (the person gets it twice).
        from celery.exceptions import SoftTimeLimitExceeded

        real_record = turn._record_sid

        def time_out_writing(delivery_pk: int, outbound_sid: str) -> None:
            with patch.object(BenjiSmsDelivery.objects, "filter", side_effect=SoftTimeLimitExceeded()):
                real_record(delivery_pk, outbound_sid)

        with patch.object(turn, "_record_sid", time_out_writing), self.assertLogs(turn.logger, level="ERROR") as logs:
            result = self.run_failing()

        self.assertIsInstance(result.result, SoftTimeLimitExceeded)
        output = "\n".join(logs.output)
        self.assertIn("went out but its SID was not recorded (SoftTimeLimitExceeded)", output)
        self.assertNotIn(f"SM{1:032x}", output)
        (row,) = self.reply_rows()
        self.assertIsNotNone(row.sent_at)
        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(self.create.call_count, 2)

    def test_a_failure_before_the_request_leaves_the_reply_unsent(self) -> None:
        # Nothing reached Twilio, so the reply must stay retryable, not be written off.
        for target, attribute in [(turn, "status_callback_url"), (turn, "send_screen_sms")]:
            with self.subTest(attribute=attribute):
                BenjiSmsDeadLetter.objects.all().delete()
                BenjiSmsDelivery.objects.exclude(pk__in=self.earlier).delete()
                AssistantMessage.objects.filter(conversation=self.conversation).delete()
                with patch.object(target, attribute, side_effect=RuntimeError("before any request")):
                    self.assertDeadLettered(self.run_failing(), RuntimeError, 1)

                (row,) = self.reply_rows()
                self.assertIsNone(row.outbound_sid)
                self.assertIsNone(row.sent_at)

    def test_a_mark_that_cannot_be_cleared_is_an_error(self) -> None:
        with (
            patch.object(BenjiSmsDelivery.objects, "filter", side_effect=RuntimeError("db down")),
            self.assertLogs(turn.logger, level="ERROR") as logs,
        ):
            turn._clear_attempt(1)

        self.assertIn("delivery 1 was not sent but stays marked as possibly sent (RuntimeError)", logs.output[0])


DISCLOSURE_TEXT = replies.DISCLOSURE.default
SID_2 = "SM" + "d5" * 16
# About 1,100 characters: three texts at the cap.
LONG_REPLY = " ".join(
    [
        "You may qualify for SNAP, which helps pay for groceries every month.",
        "You can apply online at https://peak.colorado.gov/apply, by phone, or in person at your county office.",
        "You will need pay stubs from the last 30 days, a photo ID for each adult, and a bill with your address.",
        "If anyone in your home pays for child care or medical bills, bring receipts too, because those can raise "
        "your benefit.",
        "Most families hear back within 30 days. If you want help applying, this organization can walk you through "
        "it:\nDenver Human Services\n(720) 944-3666\nhelp@denvergov.org\n",
        "You may also qualify for WIC, which helps with food for children under five and for pregnant women.",
        "And when you file your taxes next year, the Child Tax Credit could add money back for each child.",
        "Your results also list energy help for winter heating bills, which opens in November and closes when "
        "the money runs out, so it is worth applying early.",
        "If your income changes, tell the county within ten days, because it can change what you get.",
        "Ask me about any of these, and I can tell you what to expect when you apply.",
    ]
)
# Twenty sentences of about 210 characters: two to a text, ten texts.
TEN_PART_REPLY = " ".join(
    f"Program {n} could help your household, and you can read how to apply on its page in your results, "
    f"where the documents it asks for and the office to call are listed together, so nothing has to be "
    f"looked up twice."
    for n in range(1, 21)
)


class DisclosureTest(TurnTestBase):
    """The AI disclosure: its own text, before the first reply, once per conversation."""

    already_disclosed = False

    def disclosures(self) -> list[BenjiSmsDelivery]:
        return list(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.DISCLOSURE))

    def test_the_first_reply_is_preceded_by_the_disclosure_as_its_own_text(self) -> None:
        with self.assertLogs(replies.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), [DISCLOSURE_TEXT, REPLY])
        self.assertTrue(all(c.kwargs["to"] == PHONE for c in self.create.call_args_list))
        (row,) = self.disclosures()
        self.assertEqual((row.binding_id, row.inbound_sid, row.message_id), (self.binding.pk, SID, None))
        self.assertEqual(row.outbound_sid, f"SM{1:032x}")
        self.assertEqual(self.reply_rows()[0].outbound_sid, f"SM{2:032x}")

    def test_the_disclosure_goes_out_once_per_conversation(self) -> None:
        self.run_turn()
        self.texted(SID_2, "and wic?")
        self.run_turn()  # a replayed job

        self.assertEqual(self.bodies_sent(), [DISCLOSURE_TEXT, REPLY, REPLY])
        self.assertEqual(len(self.disclosures()), 1)

    def test_the_disclosure_is_in_the_conversations_language(self) -> None:
        add_translation(replies.DISCLOSURE.label, "English disclosure", es="Benji es un asistente de IA.")
        AssistantConversation.objects.filter(pk=self.conversation.pk).update(locale="es")

        self.run_turn()

        self.assertEqual(self.bodies_sent()[0], "Benji es un asistente de IA.")

    def test_one_disclosure_per_conversation_is_enforced_by_the_database(self) -> None:
        self.run_turn()
        with self.assertRaises(IntegrityError), transaction.atomic():
            BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.DISCLOSURE, binding=self.binding)

    def test_a_disclosure_another_texts_run_sent_is_not_sent_again(self) -> None:
        # Two first texts answered at once: the database lets one of them send it.
        BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.DISCLOSURE,
            binding=self.binding,
            inbound_sid=SID_2,
            sent_at=timezone.now(),
            outbound_sid="SM" + "d1" * 16,
        )
        disclosures = BenjiSmsDelivery.objects.filter(binding=self.binding, kind=BenjiSmsDeliveryKind.DISCLOSURE)

        self.assertIs(
            turn._claim_disclosure(self.binding, SID, disclosures),
            turn.TurnOutcome.ALREADY_SENT,
        )

    def test_a_disclosure_another_texts_run_left_unknown_is_claimed_to_send_again(self) -> None:
        left = BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.DISCLOSURE, binding=self.binding, inbound_sid=SID_2, sent_at=timezone.now()
        )
        disclosures = BenjiSmsDelivery.objects.filter(binding=self.binding, kind=BenjiSmsDeliveryKind.DISCLOSURE)

        with self.assertLogs(turn.logger, level="WARNING"):
            claimed = turn._claim_disclosure(self.binding, SID, disclosures)

        self.assertEqual(claimed.pk, left.pk)

    def test_a_disclosure_claim_lost_to_a_row_since_deleted_is_tried_again(self) -> None:
        # The other run's send failed with nothing out and deleted its row between this
        # run's refused insert and its look: the second insert wins.
        real_create = BenjiSmsDelivery.objects.create
        calls = {"n": 0}

        def refuse_once(**kwargs: Any) -> BenjiSmsDelivery:
            calls["n"] += 1
            if calls["n"] == 1:
                raise IntegrityError("duplicate key value violates unique constraint")
            return real_create(**kwargs)

        disclosures = BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.DISCLOSURE)
        with patch.object(BenjiSmsDelivery.objects, "create", side_effect=refuse_once):
            claimed = turn._claim_disclosure(self.binding, SID, disclosures)

        self.assertIsInstance(claimed, BenjiSmsDelivery)
        self.assertEqual(calls["n"], 2)

    def test_a_disclosure_that_failed_is_sent_before_the_reply_on_the_retry(self) -> None:
        self.create.side_effect = [
            TwilioRestException(503, "/Messages", msg="down", code=20503),
            MagicMock(sid="SM" + "a1" * 16),
            MagicMock(sid="SM" + "a2" * 16),
        ]
        with self.assertLogs(replies.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), [DISCLOSURE_TEXT, DISCLOSURE_TEXT, REPLY])
        (row,) = self.disclosures()
        self.assertEqual(row.outbound_sid, "SM" + "a1" * 16)

    def test_a_disclosure_whose_outcome_is_unknown_is_resent_before_the_reply(self) -> None:
        # MFB-3025: the retry sends the disclosure again, and only then the reply.
        self.create.side_effect = [requests.ReadTimeout("slow"), self._accept(), self._accept()]

        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), [DISCLOSURE_TEXT, DISCLOSURE_TEXT, REPLY])
        (row,) = self.disclosures()
        self.assertTrue(row.outbound_sid)
        self.assertTrue(self.reply_rows()[0].outbound_sid)

    def test_a_disclosure_the_gates_refuse_leaves_nothing_behind(self) -> None:
        with override_settings(TWILIO_PHONE_NUMBER=""), self.assertLogs(benji_sms.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "refused")

        self.assertEqual(self.disclosures(), [])
        self.assertIsNone(self.reply_rows()[0].sent_at)
        self.create.assert_not_called()

    def test_a_stop_during_the_model_call_sends_no_disclosure(self) -> None:
        self.ai.during_generation = lambda: self.phone.revoke()
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertSentNothing()
        self.assertEqual(self.disclosures(), [])

    def test_no_reply_no_disclosure(self) -> None:
        self.ai.message_statuses = [(409, {"error": {"code": "conversation_closed"}})]
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertEqual(self.disclosures(), [])


class LongReplyTest(TurnTestBase):
    """A reply over the cap goes out whole, in several texts, without being asked for."""

    def setUp(self) -> None:
        super().setUp()
        self.ai.reply = LONG_REPLY

    def part_rows(self) -> list[BenjiSmsDelivery]:
        return list(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER).order_by("part"))

    def test_a_reply_that_fits_is_one_text(self) -> None:
        self.ai.reply = REPLY
        self.run_turn()

        self.assertEqual(self.bodies_sent(), [REPLY])
        self.assertEqual(self.reply_rows()[0].part, 1)
        self.assertEqual(self.part_rows(), [])

    def test_a_long_reply_goes_out_in_order_in_texts_that_fit(self) -> None:
        self.assertEqual(self.run_turn().get(), "sent")

        parts = self.bodies_sent()
        self.assertEqual(len(parts), 3)
        for part in parts:
            self.assertLessEqual(len(part), turn.REPLY_CAP)
            self.assertNotIn("MORE", part)
        # Nothing lost, nothing repeated, in order.
        self.assertEqual(" ".join(parts).split(), LONG_REPLY.split())
        self.assertTrue(any("Denver Human Services\n(720) 944-3666\nhelp@denvergov.org" in p for p in parts))
        # One model call, one text per row, each with its own SID.
        self.assertEqual(len(self.ai.calls), 1)
        (reply,) = self.reply_rows()
        self.assertEqual((reply.part, reply.outbound_sid), (1, f"SM{1:032x}"))
        rows = self.part_rows()
        self.assertEqual([(r.part, r.outbound_sid) for r in rows], [(2, f"SM{2:032x}"), (3, f"SM{3:032x}")])
        for row in rows:
            self.assertEqual(
                (row.message_id, row.binding_id, row.inbound_sid), (reply.message_id, self.binding.pk, SID)
            )
            self.assertIsNotNone(row.sent_at)
            self.assertEqual(row.remainder_text, "")

    def test_a_replayed_job_sends_nothing_more(self) -> None:
        self.run_turn()
        self.assertEqual(self.run_turn().get(), "already_sent")
        self.assertEqual(len(self.bodies_sent()), 3)
        self.assertEqual(self.ai.generations, 1)

    def test_a_part_twilio_refused_is_sent_on_the_retry_and_the_parts_before_it_are_not(self) -> None:
        self.create.side_effect = [
            MagicMock(sid="SM" + "a1" * 16),
            TwilioRestException(503, "/Messages", msg="down", code=20503),
            MagicMock(sid="SM" + "a2" * 16),
            MagicMock(sid="SM" + "a3" * 16),
        ]

        self.assertEqual(self.run_turn().get(), "sent")

        first, second, second_again, third = self.bodies_sent()
        self.assertEqual(second, second_again)
        self.assertEqual(" ".join([first, second, third]).split(), LONG_REPLY.split())
        self.assertEqual(
            [(r.part, r.outbound_sid) for r in self.part_rows()], [(2, "SM" + "a2" * 16), (3, "SM" + "a3" * 16)]
        )

    def test_the_rest_goes_out_when_a_part_job_that_failed_for_good_is_run_again(self) -> None:
        # The part job failed for good with nothing out (a database error before the
        # send, not retried): dead-lettered, no apology, and the rerun sends the rest only.
        real_claim = turn._claim_part
        with (
            patch.object(turn, "_claim_part", side_effect=RuntimeError("db hiccup")),
            self.assertLogs(TASKS_LOGGER, level="ERROR"),
        ):
            self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(len(self.bodies_sent()), 1)
        dead_letter = BenjiSmsDeadLetter.objects.get()
        self.assertEqual(
            (dead_letter.task_name, dead_letter.conversation_id, dead_letter.inbound_sid),
            ("screener.benji_sms_reply_part", self.conversation.pk, SID),
        )
        self.assertEqual(dead_letter.attempts, 1)
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED).exists())

        with patch.object(turn, "_claim_part", side_effect=real_claim):
            self.assertEqual(self.run_turn().get(), "resumed")

        self.assertEqual(len(self.bodies_sent()), 3)
        self.assertEqual(" ".join(self.bodies_sent()).split(), LONG_REPLY.split())
        self.assertEqual(self.ai.generations, 1)

    def test_a_part_whose_outcome_is_unknown_is_resent_and_the_rest_follow(self) -> None:
        # MFB-3025: part 2 timed out at Twilio; its job's retry sends it again, then the
        # rest go out in order.
        expected = turn._parts(LONG_REPLY)
        calls = []

        def time_out_part_two_once(**kwargs: Any) -> Any:
            calls.append(kwargs["body"])
            if kwargs["body"] == expected[1] and calls.count(expected[1]) == 1:
                raise requests.ReadTimeout("slow")
            return self._accept()

        self.create.side_effect = time_out_part_two_once
        with self.assertLogs(turn.logger, level="WARNING") as logs:
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), [expected[0], expected[1]] + expected[1:])
        self.assertTrue(all(part.outbound_sid for part in self.part_rows()))
        self.assertEqual(len(self.part_rows()), len(expected) - 1)
        part_two = self.part_rows()[0]
        self.assertIn(f"delivery {part_two.pk} may have gone out; resending", "\n".join(logs.output))
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_stop_between_texts_sends_no_more(self) -> None:
        def accept_then_stop(**kwargs: Any) -> MagicMock:
            sent = self._accept(**kwargs)
            self.phone.revoke()
            return sent

        self.create.side_effect = accept_then_stop

        with patch.object(turn, "send_reply_part", wraps=turn.send_reply_part) as part_job:
            self.assertEqual(self.run_turn().get(), "sent")
        # The part job ran its checks and found the conversation closed by the STOP.
        self.assertEqual([c.args for c in part_job.call_args_list], [(str(self.conversation.pk), SID)])
        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), turn.TurnOutcome.ENDED.value)
        self.assertEqual(len(self.bodies_sent()), 1)
        self.assertEqual(self.part_rows(), [])

    def test_a_reply_sent_whole_before_parts_existed_is_not_continued(self) -> None:
        # A row from before this change has no part number: its reply went out in one text.
        self.run_turn()
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER).delete()
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).update(part=None)

        self.assertEqual(self.run_turn().get(), "already_sent")
        self.assertEqual(len(self.bodies_sent()), 3)

    def test_an_unsent_reply_claimed_before_parts_existed_is_sent_in_full(self) -> None:
        # Claimed (no part number) by the code before this change, never sent. Marking it
        # makes it part 1, so a refused later part is still sent on the retry.
        message = AssistantMessage.objects.create(
            message_id=uuid.uuid4(), conversation=self.conversation, seq=40, role="assistant", text=LONG_REPLY
        )
        BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.REPLY, message=message, binding=self.binding, inbound_sid=SID
        )
        self.create.side_effect = [
            MagicMock(sid="SM" + "a1" * 16),
            TwilioRestException(503, "/Messages", msg="down", code=20503),
            MagicMock(sid="SM" + "a2" * 16),
            MagicMock(sid="SM" + "a3" * 16),
        ]

        self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.reply_rows()[0].part, 1)
        self.assertEqual([r.part for r in self.part_rows()], [2, 3])
        first, second, _, third = self.bodies_sent()
        self.assertEqual(" ".join([first, second, third]).split(), LONG_REPLY.split())

    def test_a_stop_committing_as_a_part_is_claimed_sends_no_more(self) -> None:
        # The part job's first looks pass; the STOP lands before the claim, which looks
        # again under the binding's lock.
        real_read = turn._read

        def stop_then_read(message_sid: str) -> Any:
            self.phone.revoke()
            return real_read(message_sid)

        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
        with patch.object(turn, "_read", side_effect=stop_then_read) as read:
            self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "ended")

        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(self.bodies_sent()), 1)
        self.assertEqual(self.part_rows(), [])

    def stop_then_start(self) -> None:
        """The person texts STOP, then START: the conversation the STOP closed resumes."""
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)
        self.binding.refresh_from_db()
        self.assertEqual(self.binding.status, AssistantConversationStatus.ACTIVE)

    def test_a_start_after_a_stop_between_parts_does_not_bring_the_rest_back(self) -> None:
        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
        self.stop_then_start()

        # The queued part job, and a rerun of the turn (the unsent retry), send nothing.
        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "ended")
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertEqual(len(self.bodies_sent()), 1)
        self.assertEqual(self.part_rows(), [])

    def test_a_stop_and_start_before_the_reply_do_not_end_it(self) -> None:
        # A STOP recorded before the reply's first text is not one between its parts.
        self.stop_then_start()
        self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(" ".join(self.bodies_sent()).split(), LONG_REPLY.split())

    def test_a_stop_that_arrived_before_the_first_text_but_applied_after_it_ends_the_reply(self) -> None:
        # "stop texting me" (B) arrives while the answer to A is generated, and its turn
        # revokes after A's first text is out. B's arrival is older than A's first text,
        # yet it is the STOP that text precedes: a START after it does not bring A back.
        stop_sid = "SM" + "b0" * 16
        BenjiSmsInboundReceipt.objects.arrive(self.phone, stop_sid)
        BenjiSmsInboundReceipt.objects.decide(self.phone, stop_sid, BenjiSmsOutcome.QUEUED.value, self.conversation.pk)
        with patch.object(turn, "enqueue_reply_part"):
            self.assertEqual(self.run_turn().get(), "sent")
        self.assertTrue(self.phone.revoke(turn_sid=stop_sid))
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)
        self.binding.refresh_from_db()
        self.assertEqual(self.binding.status, AssistantConversationStatus.ACTIVE)

        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "ended")
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertEqual(len(self.bodies_sent()), 1)

    def test_a_stop_and_start_while_a_part_waits_to_be_claimed_end_the_reply(self) -> None:
        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
        real_read = turn._read

        def stop_and_start_then_read(message_sid: str) -> Any:
            # Both land after the part job's first looks, before it claims its part.
            self.stop_then_start()
            return real_read(message_sid)

        with patch.object(turn, "_read", side_effect=stop_and_start_then_read):
            self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "ended")
        self.assertEqual(len(self.bodies_sent()), 1)
        self.assertEqual(self.part_rows(), [])

    def test_a_stop_does_not_mark_a_reply_not_yet_going_out(self) -> None:
        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
        unmarked = BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.REPLY,
            message=AssistantMessage.objects.filter(conversation=self.conversation).last(),
            binding=self.binding,
            inbound_sid="SM" + "7c" * 16,
            part=1,
        )
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)

        reply = BenjiSmsDelivery.objects.get(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=SID)
        self.assertIsNotNone(reply.stopped_at)
        unmarked.refresh_from_db()
        self.assertIsNone(unmarked.stopped_at)

    def test_a_reply_refused_at_its_first_text_by_a_stop_is_owed_whole_after_a_start(self) -> None:
        # The STOP lands while text 1 is with Twilio, which refuses it (21610): nothing
        # left, so the STOP came before every text, and START brings the whole reply.
        expected = turn._parts(LONG_REPLY)

        refused = []

        def stop_then_refuse(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("body") == expected[0] and not refused:
                refused.append(True)
                self.phone.revoke()
                raise TwilioRestException(400, "/Messages", msg="unsubscribed", code=21610)
            return self._accept(*args, **kwargs)

        with patch.object(self.create, "side_effect", stop_then_refuse):
            self.run_turn()
            reply = BenjiSmsDelivery.objects.get(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=SID)
            self.assertIsNone(reply.sent_at)
            self.assertIsNone(reply.stopped_at)

            self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)
            self.create.reset_mock()
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), expected)

    def test_a_ten_part_reply_goes_out_in_full_in_order_one_job_per_later_part(self) -> None:
        # MFB-2747: no cap on how many texts a reply takes, and no job sends more than one
        # of its later texts, so no reply is long enough to run a job out of time.
        self.ai.reply = TEN_PART_REPLY
        expected = turn._parts(TEN_PART_REPLY)
        self.assertEqual(len(expected), 10)

        with patch.object(turn, "enqueue_reply_part", wraps=turn.enqueue_reply_part) as queued:
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), expected)
        self.assertEqual(queued.call_count, 9)
        self.assertEqual([r.part for r in self.part_rows()], list(range(2, 11)))
        self.assertTrue(all(r.outbound_sid for r in self.part_rows()))
        self.assertTrue(all(c.kwargs["to"] == PHONE for c in self.create.call_args_list))
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_part_job_that_fails_retries_only_its_own_part(self) -> None:
        self.ai.reply = TEN_PART_REPLY
        expected = turn._parts(TEN_PART_REPLY)
        refused = TwilioRestException(503, "/Messages", msg="down", code=20503)
        sids = [MagicMock(sid=f"SM{n:032x}") for n in range(1, 11)]
        # Part 5 is refused once.
        self.create.side_effect = sids[:4] + [refused] + sids[4:]

        self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), expected[:5] + expected[4:])
        self.assertEqual(
            [(r.part, r.outbound_sid) for r in self.part_rows()], [(n, f"SM{n:032x}") for n in range(2, 11)]
        )
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_part_job_run_again_sends_nothing_twice(self) -> None:
        self.run_turn()
        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "already_sent")
        self.assertEqual(len(self.bodies_sent()), 3)

    def test_a_duplicate_part_job_sends_the_next_part_owed_not_its_own_again(self) -> None:
        # Part 2 is out and part 3 owed (the job that sent part 2 died before queueing
        # part 3). Whichever part job runs next sends part 3, once, in order.
        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
            self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "sent")
        self.assertEqual([r.part for r in self.part_rows()], [2])

        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "sent")
        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "already_sent")

        self.assertEqual(" ".join(self.bodies_sent()).split(), LONG_REPLY.split())
        self.assertEqual([r.part for r in self.part_rows()], [2, 3])

    def test_a_part_job_that_finds_the_inbound_taken_sends_nothing_and_retries(self) -> None:
        from django.db import connection

        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
        other = connection.get_new_connection(connection.get_connection_params())
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [_lock_key(SID)])

        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            result = benji_sms_reply_part.delay(str(self.conversation.pk), SID)
        self.assertIsInstance(result.result, TransientTurnError)
        # Both attempts looked, then the dead letter: the alarm, and no apology.
        self.assertEqual(BenjiSmsDeadLetter.objects.get(task_name="screener.benji_sms_reply_part").attempts, 2)
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED).exists())
        self.assertEqual(len(self.bodies_sent()), 1)

        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [_lock_key(SID)])
        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "sent")
        self.assertEqual(len(self.bodies_sent()), 3)

    def test_a_part_that_could_not_be_queued_is_queued_by_the_turns_retry(self) -> None:
        real = turn.enqueue_reply_part
        calls = []

        def broker_down_once(*args: Any) -> Any:
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("broker down")
            return real(*args)

        with patch.object(turn, "enqueue_reply_part", side_effect=broker_down_once):
            # The first attempt sent part 1 and failed to queue part 2; the retry finds
            # part 1 out and queues part 2, which queues part 3.
            self.assertEqual(self.run_turn().get(), "resumed")

        self.assertEqual(" ".join(self.bodies_sent()).split(), LONG_REPLY.split())
        self.assertEqual(len(self.bodies_sent()), 3)
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_reply_that_fits_queues_no_part_job(self) -> None:
        self.ai.reply = REPLY
        with patch.object(turn, "enqueue_reply_part") as queued:
            self.assertEqual(self.run_turn().get(), "sent")
        queued.assert_not_called()

    def test_one_row_per_part_is_enforced_by_the_database(self) -> None:
        self.run_turn()
        reply = self.reply_rows()[0]
        with self.assertRaises(IntegrityError), transaction.atomic():
            BenjiSmsDelivery.objects.create(
                kind=BenjiSmsDeliveryKind.REMAINDER,
                message_id=reply.message_id,
                binding=self.binding,
                inbound_sid=SID,
                part=2,
            )

    def test_a_later_part_must_have_a_part_number(self) -> None:
        # NULLs would slip past the per-part unique constraint, so the database refuses them.
        self.run_turn()
        reply = self.reply_rows()[0]
        for part in (None, 1):
            with self.subTest(part=part), self.assertRaises(IntegrityError), transaction.atomic():
                BenjiSmsDelivery.objects.create(
                    kind=BenjiSmsDeliveryKind.REMAINDER,
                    message_id=reply.message_id,
                    binding=self.binding,
                    inbound_sid="SM" + "f1" * 16,
                    part=part,
                )

    def test_a_reply_waits_for_another_reply_in_the_conversation_to_finish_sending(self) -> None:
        # Another reply's texts are going out (its run holds the lock from another
        # connection). This one is not marked until they are done, so the two never
        # interleave.
        from django.db import connection

        other = connection.get_new_connection(connection.get_connection_params())
        self.addCleanup(other.close)
        key = turn._lock_key(turn._ANSWER_LOCK_NAMESPACE, str(self.binding.pk))
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [key])

        with patch.object(turn, "ANSWER_LOCK_WAIT_SECONDS", 1), self.assertLogs(TASKS_LOGGER, level="ERROR"):
            result = self.run_turn()

        self.assertIsInstance(result.result, TransientTurnError)
        self.assertIsNone(self.reply_rows()[0].sent_at)
        # Both attempts waited out the lock: the reply was never marked, and the
        # apology, which waits once and then goes anyway, is the only text sent.
        self.assertEqual(self.bodies_sent(), [apology_text(self.screen)])

        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [key])
        self.assertEqual(self.run_turn().get(), "fixed_reply")
        self.assertEqual(len(self.bodies_sent()), 1)

    def test_the_answer_lock_is_let_go_after_every_reply(self) -> None:
        self.run_turn()
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()")
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_nothing_logged_carries_the_reply(self) -> None:
        with self.assertLogs(level="DEBUG") as logs:
            self.run_turn()
        output = "\n".join(logs.output)
        self.assertIn("outcome=sent", output)
        for secret in (PHONE, SID, LONG_REPLY[:40], LONG_REPLY[-40:]):
            self.assertNotIn(secret, output)


NEXT_REPLY = "WIC helps with food for children under five. Your results show it too."


class EarlierReplyOwedTest(TurnTestBase):
    """MFB-3026: before its own reply, a turn sends what the conversation's latest earlier
    reply still owes, so a late text never lands after the newer answer."""

    def setUp(self) -> None:
        super().setUp()
        self.ai.reply = LONG_REPLY
        self.parts = turn._parts(LONG_REPLY)

    def leave_part_three_owed(self) -> None:
        """The first reply's part job fails for good on part 3, with nothing out (a
        database error before the send): parts 1 and 2 out, part 3 owed."""
        real_claim = turn._claim_part

        def fail_part_three(delivery: Any, binding: Any, number: int) -> Any:
            if number == 3:
                raise RuntimeError("db hiccup")
            return real_claim(delivery, binding, number)

        with (
            patch.object(turn, "_claim_part", side_effect=fail_part_three),
            self.assertLogs(TASKS_LOGGER, level="ERROR"),
        ):
            self.assertEqual(self.run_turn().get(), "sent")
        self.assertEqual(self.bodies_sent(), self.parts[:2])
        self.ai.reply = NEXT_REPLY

    def test_a_part_still_owed_goes_out_before_the_next_reply_whatever_its_age(self) -> None:
        self.leave_part_three_owed()
        # Long past the unsent retry's window.
        BenjiSmsDelivery.objects.filter(inbound_sid=SID).update(created_at=timezone.now() - timedelta(days=2))

        with (
            patch.object(turn, "_redact_later", wraps=turn._redact_later) as redact_later,
            self.assertLogs(turn.logger, level="INFO") as logs,
        ):
            self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), self.parts + [NEXT_REPLY])
        self.assertIn("sent 1 owed text(s) of an earlier reply first", "\n".join(logs.output))
        # The earlier inbound's own run may have stopped at its held lock, unredacted.
        redact_later.assert_any_call(SID, str(self.conversation.pk))
        (part_three,) = BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER, part=3)
        self.assertEqual(part_three.inbound_sid, SID)
        self.assertTrue(part_three.outbound_sid)

        # The earlier reply's part job, still queued, finds its part out and sends nothing.
        self.assertEqual(benji_sms_reply_part.delay(str(self.conversation.pk), SID).get(), "already_sent")
        self.assertEqual(self.bodies_sent(), self.parts + [NEXT_REPLY])

    def test_a_first_text_whose_outcome_is_unknown_is_resent_before_the_next_reply(self) -> None:
        self.ai.reply = REPLY
        self.create.side_effect = requests.ReadTimeout("slow")
        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.run_turn()
        self.create.side_effect = self._accept
        self.ai.reply = NEXT_REPLY

        self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), [REPLY] * (MAX_RETRIES + 2) + [NEXT_REPLY])
        self.assertTrue(BenjiSmsDelivery.objects.get(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=SID).outbound_sid)

    def test_a_resend_of_the_next_reply_still_sends_the_earlier_owed_text_first(self) -> None:
        # The next reply's first attempt left the earlier reply alone (its own run held
        # it then) and timed out at Twilio; the resend sends part 3 first.
        self.leave_part_three_owed()
        self.create.side_effect = requests.ReadTimeout("slow")
        with (
            patch.object(turn, "_send_earlier_reply_owed"),
            self.assertLogs(TASKS_LOGGER, level="ERROR"),
        ):
            self.texted(SID_2, "and wic?")
        self.create.side_effect = self._accept

        self.assertEqual(self.run_turn(SID_2).get(), "sent")

        self.assertEqual(self.bodies_sent()[-2:], [self.parts[2], NEXT_REPLY])

    def test_a_rerun_never_sends_a_newer_reply_first(self) -> None:
        # Text A's reply is claimed and unsent (its send failed, retry pending); text B's
        # reply, claimed after it, has part 3 owed. A's rerun sends A's reply only: B's
        # owed part is not "earlier", and must not go before it.
        self.ai.reply = REPLY
        self.run_turn()
        BenjiSmsDelivery.objects.filter(inbound_sid=SID).update(outbound_sid=None, sent_at=None)
        self.ai.reply = LONG_REPLY
        real_claim = turn._claim_part

        def fail_part_three(delivery: Any, binding: Any, number: int) -> Any:
            if number == 3:
                raise RuntimeError("db hiccup")
            return real_claim(delivery, binding, number)

        with (
            patch.object(turn, "_send_earlier_reply_owed"),
            patch.object(turn, "_claim_part", side_effect=fail_part_three),
            self.assertLogs(TASKS_LOGGER, level="ERROR"),
        ):
            self.texted(SID_2, "and wic?")
        self.assertEqual(self.bodies_sent(), [REPLY] + self.parts[:2])

        self.assertEqual(self.run_turn(SID).get(), "sent")

        self.assertEqual(self.bodies_sent(), [REPLY] + self.parts[:2] + [REPLY])

    def test_an_earlier_text_that_fails_for_good_does_not_fail_the_next_reply(self) -> None:
        self.leave_part_three_owed()
        real_claim = turn._claim_part

        def fail_part_three(delivery: Any, binding: Any, number: int) -> Any:
            if number == 3:
                raise RuntimeError("broken row")
            return real_claim(delivery, binding, number)

        with (
            patch.object(turn, "_claim_part", side_effect=fail_part_three),
            patch.object(turn, "_redact_later", wraps=turn._redact_later) as redact_later,
            self.assertLogs(turn.logger, level="ERROR") as logs,
        ):
            self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), self.parts[:2] + [NEXT_REPLY])
        # Redacted all the same: its own run may have stopped at the held lock.
        redact_later.assert_any_call(SID, str(self.conversation.pk))
        self.assertIn("an earlier reply's owed text failed (RuntimeError)", "\n".join(logs.output))
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED).exists())

    def test_the_soft_time_limit_in_an_earlier_text_fails_the_turn(self) -> None:
        # Swallowed, the turn would run on to the hard kill, with no dead letter.
        self.leave_part_three_owed()
        real_claim = turn._claim_part

        def run_out_of_time(delivery: Any, binding: Any, number: int) -> Any:
            if number == 3:
                raise SoftTimeLimitExceeded()
            return real_claim(delivery, binding, number)

        with (
            patch.object(turn, "_claim_part", side_effect=run_out_of_time),
            self.assertLogs(TASKS_LOGGER, level="ERROR"),
        ):
            self.texted(SID_2, "and wic?")

        self.assertNotIn(NEXT_REPLY, self.bodies_sent())
        self.assertTrue(
            BenjiSmsDeadLetter.objects.filter(task_name="screener.benji_sms_turn", inbound_sid=SID_2).exists()
        )

    def test_a_reply_never_sent_goes_out_before_the_next_reply(self) -> None:
        # A gate refused it, or its job was lost before it sent anything.
        self.ai.reply = REPLY
        self.run_turn()
        BenjiSmsDelivery.objects.filter(inbound_sid=SID).update(outbound_sid=None, sent_at=None)
        self.ai.reply = NEXT_REPLY

        self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), [REPLY, REPLY, NEXT_REPLY])

    def test_a_reply_that_got_the_apology_is_not_sent(self) -> None:
        self.ai.reply = REPLY
        self.run_turn()
        BenjiSmsDelivery.objects.filter(inbound_sid=SID).update(outbound_sid=None, sent_at=None)
        BenjiSmsDelivery.objects.create(
            kind=BenjiSmsDeliveryKind.FIXED, binding=self.binding, inbound_sid=SID, outbound_sid="SM" + "f1" * 16
        )
        self.ai.reply = NEXT_REPLY

        self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), [REPLY, NEXT_REPLY])

    def test_a_reply_a_stop_ended_is_not_finished_after_a_start(self) -> None:
        self.leave_part_three_owed()
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)

        self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), self.parts[:2] + [NEXT_REPLY])

    def test_a_revocation_in_words_sends_no_earlier_owed_text(self) -> None:
        self.leave_part_three_owed()
        self.ai.intents = {"revocation": True}

        self.assertEqual(self.texted(SID_2, "stop texting me").get(), "revocation")

        sent = self.bodies_sent()
        self.assertEqual(sent[:2], self.parts[:2])
        self.assertNotIn(self.parts[2], sent)
        self.assertNotIn(NEXT_REPLY, sent)

    def test_an_earlier_reply_its_own_run_holds_is_left_to_it(self) -> None:
        self.leave_part_three_owed()
        from django.db import connection

        other = connection.get_new_connection(connection.get_connection_params())
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [_lock_key(SID)])

        with (
            patch.object(turn, "EARLIER_REPLY_WAIT_SECONDS", 0),
            self.assertLogs(turn.logger, level="INFO") as logs,
        ):
            self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        self.assertEqual(self.bodies_sent(), self.parts[:2] + [NEXT_REPLY])
        self.assertIn("an earlier reply's own run is sending it", "\n".join(logs.output))

    def test_out_of_time_the_rest_goes_in_the_earlier_replys_part_job(self) -> None:
        self.leave_part_three_owed()

        with patch.object(turn, "EARLIER_REPLY_SEND_SECONDS", 0):
            self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        # Queued once the locks were let go, and run at once here (Celery is eager).
        self.assertEqual(self.bodies_sent(), self.parts + [NEXT_REPLY])

    def test_a_finished_earlier_reply_takes_no_lock(self) -> None:
        self.ai.reply = REPLY
        self.run_turn()
        self.ai.reply = NEXT_REPLY

        with patch.object(turn, "_send_owed_texts") as send_owed:
            self.assertEqual(self.texted(SID_2, "and wic?").get(), "sent")

        send_owed.assert_not_called()
        self.assertEqual(self.bodies_sent(), [REPLY, NEXT_REPLY])


class ApologyTest(TurnTestBase):
    """A turn that fails for good is answered with the fixed apology (MFB-2648)."""

    def setUp(self) -> None:
        super().setUp()
        self.redact = self.twilio.messages.return_value.update

    def fail_reply_send_once(self) -> None:
        """Twilio refuses the reply for good (a retry cannot change it), then accepts."""
        refused = TwilioRestException(400, "/Messages", msg="refused", code=21612)
        self.create.side_effect = [refused, MagicMock(sid="SM" + "a9" * 16)]

    def fail_turn(self) -> Any:
        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            return self.run_turn()

    def fixed_rows(self) -> list[BenjiSmsDelivery]:
        return list(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED))

    def test_a_forced_send_failure_produces_the_apology(self) -> None:
        # The ticket's "done when".
        self.fail_reply_send_once()

        result = self.fail_turn()

        self.assertIsInstance(result.result, benji_sms.BenjiSmsSendError)
        self.assertEqual(self.bodies_sent(), [REPLY, apology_text(self.screen)])
        self.assertEqual(self.create.call_args.kwargs["to"], PHONE)
        (apology,) = self.fixed_rows()
        self.assertEqual((apology.inbound_sid, apology.outbound_sid), (SID, "SM" + "a9" * 16))
        self.assertEqual(apology.binding_id, self.binding.pk)
        self.assertIsNotNone(apology.sent_at)
        # The reply stays stored and unsent.
        (reply,) = self.reply_rows()
        self.assertIsNone(reply.sent_at)

    def test_the_apology_carries_the_conversations_results_link(self) -> None:
        self.fail_reply_send_once()
        self.fail_turn()
        self.assertIn(
            f"https://screener.example.test/test_sms/{self.screen.uuid}/results/benefits", self.bodies_sent()[-1]
        )

    def test_the_apology_is_in_the_conversations_language(self) -> None:
        add_translation(replies.APOLOGY.label, "Sorry. {results_link}", es="Lo sentimos. {results_link}")
        self.conversation.locale = "es"
        self.conversation.save(update_fields=["locale"])
        self.fail_reply_send_once()

        self.fail_turn()

        self.assertEqual(
            self.bodies_sent()[-1],
            f"Lo sentimos. https://screener.example.test/test_sms/{self.screen.uuid}/results/benefits",
        )

    def test_the_apology_ends_the_inbound(self) -> None:
        self.fail_reply_send_once()
        self.fail_turn()
        calls = len(self.ai.calls)
        self.create.side_effect = self._accept

        # A replayed webhook, or the unsent retry, runs the turn again: nothing goes.
        self.assertEqual(self.run_turn().get(), "fixed_reply")

        self.assertEqual(len(self.bodies_sent()), 2)
        self.assertEqual(len(self.ai.calls), calls)

    def test_the_apology_goes_out_once(self) -> None:
        from screener.tasks import benji_sms_apology

        self.fail_reply_send_once()
        self.fail_turn()
        self.create.side_effect = self._accept

        self.assertEqual(benji_sms_apology.delay(str(self.conversation.pk), SID).get(), "fixed_reply")

        self.assertEqual(len(self.fixed_rows()), 1)
        self.assertEqual(len(self.bodies_sent()), 2)

    def test_no_apology_when_the_reply_may_have_gone_out(self) -> None:
        self.create.side_effect = requests.ReadTimeout("slow")

        self.fail_turn()

        # Sent again by the retry (at least once), and never followed by "sorry".
        self.assertEqual(self.bodies_sent(), [REPLY] * (MAX_RETRIES + 1))
        self.assertEqual(self.fixed_rows(), [])

    def test_no_apology_when_part_of_a_long_reply_went_out(self) -> None:
        self.ai.reply = " ".join(f"Sentence number {n} is here." for n in range(40))
        refused = TwilioRestException(503, "/Messages", msg="down", code=20503)
        self.create.side_effect = [MagicMock(sid="SM" + "b1" * 16), refused, refused]

        self.fail_turn()

        self.assertEqual(self.create.call_count, 3)
        self.assertEqual(self.fixed_rows(), [])

    def test_no_apology_when_the_binding_ended_in_the_meantime(self) -> None:
        self.ai.message_statuses = [(404, {"error": {"code": "conversation_not_found"}})]

        def end() -> None:
            BenjiSmsBinding.objects.filter(pk=self.binding.pk).update(status=AssistantConversationStatus.EXPIRED)

        with patch.object(turn, "_read", wraps=turn._read) as read:
            read.side_effect = lambda sid: (end(), turn.read_inbound(sid))[1]
            self.fail_turn()

        self.create.assert_not_called()
        self.assertEqual(self.fixed_rows(), [])

    def test_an_apology_twilio_refuses_for_good_still_ends_the_inbound(self) -> None:
        # Whatever stopped the apology would stop the reply: retrying it would only fail
        # again, with a dead letter each time.
        refused = TwilioRestException(400, "/Messages", msg="refused", code=21612)
        self.create.side_effect = [refused, refused]

        with self.assertLogs(turn.logger, level="ERROR") as logs:
            self.fail_turn()

        self.assertIn("apology not sent: status=400 code=21612", "\n".join(logs.output))
        (apology,) = self.fixed_rows()
        self.assertIsNone(apology.outbound_sid)
        self.assertFalse(BenjiSmsDeadLetter.objects.filter(task_name="screener.benji_sms_apology").exists())
        self.create.side_effect = self._accept
        self.assertEqual(self.run_turn().get(), "fixed_reply")
        self.assertEqual(self.create.call_count, 2)

    def test_an_apology_twilio_refuses_for_now_is_retried(self) -> None:
        refused = TwilioRestException(400, "/Messages", msg="refused", code=21612)
        down = TwilioRestException(503, "/Messages", msg="down", code=20503)
        self.create.side_effect = [refused, down, MagicMock(sid="SM" + "a9" * 16)]

        self.fail_turn()

        self.assertEqual(self.bodies_sent(), [REPLY, apology_text(self.screen), apology_text(self.screen)])
        (apology,) = self.fixed_rows()
        self.assertEqual(apology.outbound_sid, "SM" + "a9" * 16)

    def test_an_apology_twilio_keeps_refusing_for_now_leaves_the_reply_retryable(self) -> None:
        refused = TwilioRestException(400, "/Messages", msg="refused", code=21612)
        down = TwilioRestException(503, "/Messages", msg="down", code=20503)
        self.create.side_effect = [refused, down, down]

        self.fail_turn()

        dead_letter = BenjiSmsDeadLetter.objects.get(task_name="screener.benji_sms_apology")
        self.assertEqual(dead_letter.attempts, MAX_RETRIES + 1)
        self.assertEqual(self.fixed_rows(), [])
        # Nothing reached the person, so the stored reply is the unsent retry's to send.
        (reply,) = self.reply_rows()
        self.assertIsNone(reply.sent_at)

    def test_an_apology_a_gate_refuses_leaves_the_reply_retryable(self) -> None:
        # Twilio refuses the reply for good; then the channel is switched off, and the gate
        # refuses the apology (send_screen_sms returns None). Once the channel is back, the
        # unsent retry sends the stored reply.
        refused = benji_sms.BenjiSmsSendError(400, 21612)
        with patch.object(turn, "send_screen_sms", side_effect=[refused, None]):
            self.fail_turn()

        self.assertEqual(self.fixed_rows(), [])
        (reply,) = self.reply_rows()
        self.assertIsNone(reply.sent_at)

    def test_a_stop_landing_before_the_apology_is_claimed_gets_no_apology(self) -> None:
        # The check before the Twilio read passes; the STOP commits during the read.
        from screener.tasks import benji_sms_apology

        self.fail_reply_send_once()
        with patch.object(turn, "apologize"), self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.run_turn()
        real_read = turn._read

        def stop_during_read(sid: str) -> Any:
            self.phone.revoke()
            return real_read(sid)

        with patch.object(turn, "_read", side_effect=stop_during_read):
            # Revoking closes the binding, which `_stopped` sees first.
            self.assertEqual(benji_sms_apology.delay(str(self.conversation.pk), SID).get(), "ended")

        self.assertEqual(self.bodies_sent(), [REPLY])
        self.assertEqual(self.fixed_rows(), [])

    def test_an_apology_that_finds_a_rerun_holding_the_inbound_tries_again(self) -> None:
        from django.db import connection

        from screener.tasks import benji_sms_apology

        self.fail_reply_send_once()
        with patch.object(turn, "apologize"), self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.run_turn()
        other = connection.get_new_connection(connection.get_connection_params())
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [_lock_key(SID)])
        calls = {"n": 0}
        real = turn._one_run_per_inbound

        @contextmanager
        def held_once(sid: str) -> Any:
            calls["n"] += 1
            if calls["n"] == 2:
                with other.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [_lock_key(SID)])
            with real(sid) as held:
                yield held

        with patch.object(turn, "_one_run_per_inbound", side_effect=held_once):
            self.assertEqual(benji_sms_apology.delay(str(self.conversation.pk), SID).get(), "apologized")

        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.bodies_sent()[-1], apology_text(self.screen))

    def test_an_apology_whose_outcome_is_unknown_is_never_resent(self) -> None:
        from screener.tasks import benji_sms_apology

        refused = TwilioRestException(400, "/Messages", msg="refused", code=21612)
        self.create.side_effect = [refused, requests.ReadTimeout("slow")]

        self.fail_turn()
        self.create.side_effect = self._accept

        self.assertEqual(benji_sms_apology.delay(str(self.conversation.pk), SID).get(), "fixed_reply")
        (apology,) = self.fixed_rows()
        self.assertIsNone(apology.outbound_sid)
        self.assertEqual(self.create.call_count, 2)

    def test_an_apology_that_cannot_read_the_inbound_is_retried_then_dead_lettered(self) -> None:
        self.fetch.side_effect = TwilioRestException(503, "/Messages", msg="down", code=20503)

        self.fail_turn()

        apology = BenjiSmsDeadLetter.objects.get(task_name="screener.benji_sms_apology")
        self.assertEqual(apology.attempts, MAX_RETRIES + 1)
        self.assertEqual((apology.conversation_id, apology.inbound_sid), (self.conversation.pk, SID))
        self.create.assert_not_called()

    def test_nothing_logged_carries_the_number_the_text_or_the_sid(self) -> None:
        self.fail_reply_send_once()
        with self.assertLogs(level="DEBUG") as logs:
            self.run_turn()

        output = "\n".join(logs.output)
        self.assertIn("Benji SMS apology: outcome=apologized", output)
        for secret in (PHONE, TEXT, REPLY, SID, phone_hash(PHONE)):
            self.assertNotIn(secret, output)


class RedactionTest(TurnTestBase):
    """The inbound body is blanked at Twilio once the turn has finished (MFB-2648)."""

    def setUp(self) -> None:
        super().setUp()
        self.redact = self.twilio.messages.return_value.update

    def assertRedactedOnce(self) -> None:
        self.redact.assert_called_once_with(body="")
        self.assertIn(((SID,),), [(c.args,) for c in self.twilio.messages.call_args_list])

    def test_a_sent_turn_redacts_the_inbound(self) -> None:
        self.assertEqual(self.run_turn().get(), "sent")
        self.assertRedactedOnce()

    def test_the_body_is_kept_until_the_last_attempt(self) -> None:
        # The first attempt fails at ai-service: the retry still has to read the text.
        reads = []
        self.fetch.side_effect = lambda: (reads.append(self.redact.call_count), self.fetch.return_value)[1]
        self.fetch.return_value = MagicMock(direction="inbound", from_=PHONE, body=TEXT)
        self.ai.message_statuses = [(503, None)]

        self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(reads, [0, 0])
        self.assertEqual(self.ai.bodies("/messages")[1]["text"], TEXT)
        self.assertRedactedOnce()

    def test_a_turn_that_ends_without_a_reply_still_redacts(self) -> None:
        BenjiSmsBinding.objects.filter(pk=self.binding.pk).update(status=AssistantConversationStatus.EXPIRED)
        self.assertEqual(self.run_turn().get(), "ended")
        self.assertRedactedOnce()

    def test_a_revocation_turn_redacts(self) -> None:
        self.ai.intents = {"revocation": True}
        self.assertEqual(self.run_turn().get(), "revocation")
        self.assertRedactedOnce()

    def test_a_turn_that_failed_for_good_redacts(self) -> None:
        self.ai.message_statuses = [(404, {"error": {"code": "conversation_not_found"}})]
        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.run_turn()
        self.assertRedactedOnce()

    def test_a_deleted_conversations_inbound_is_redacted(self) -> None:
        conversation_id = str(self.conversation.pk)
        self.conversation.delete()

        self.assertEqual(benji_sms_turn.delay(conversation_id, SID).get(), "gone")

        self.assertRedactedOnce()

    def test_a_run_that_finds_the_inbound_taken_leaves_the_body(self) -> None:
        from django.db import connection

        other = connection.get_new_connection(connection.get_connection_params())
        self.addCleanup(other.close)
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [_lock_key(SID)])

        self.assertEqual(self.run_turn().get(), "in_progress")

        self.redact.assert_not_called()

    def test_a_redaction_twilio_refuses_is_retried_then_dead_lettered(self) -> None:
        self.redact.side_effect = TwilioRestException(503, "/Messages", msg="down", code=20503)

        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.assertEqual(self.run_turn().get(), "sent")

        dead_letter = BenjiSmsDeadLetter.objects.get()
        self.assertEqual(dead_letter.task_name, "screener.benji_sms_redact_inbound")
        self.assertEqual(dead_letter.attempts, MAX_RETRIES + 1)
        self.assertEqual((dead_letter.conversation_id, dead_letter.inbound_sid), (self.conversation.pk, SID))
        # The reply was not held back, nor sent twice.
        self.assertEqual(self.bodies_sent(), [REPLY])

    def test_a_redaction_twilio_answers_404_to_is_tried_again(self) -> None:
        # Staging: an update seconds after the text came in got a 404, and the same update
        # minutes later blanked it. The 404 is "not yet", not "gone" (MFB-2648).
        not_found = TwilioRestException(404, "/Messages", msg="not found", code=20404)
        self.redact.side_effect = [not_found, MagicMock()]

        self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.redact.call_count, 2)
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

    def test_a_404_is_tried_again_on_the_longer_countdown_and_logged(self) -> None:
        # Eager mode ignores countdowns, so the retry itself is caught here.
        self.redact.side_effect = TwilioRestException(404, "/Messages", msg="not found", code=20404)
        conversation_id = str(self.conversation.pk)
        with (
            patch.object(benji_sms_redact_inbound, "retry", side_effect=Retry()) as retry,
            self.assertLogs(TASKS_LOGGER, level="WARNING") as logs,
        ):
            benji_sms_redact_inbound.apply(args=(SID, conversation_id))

        self.assertEqual(retry.call_args.kwargs["countdown"], REDACTION_NOT_FOUND_RETRY_SECONDS)
        self.assertIsInstance(retry.call_args.kwargs["exc"], InboundNotFoundAtTwilio)
        output = "\n".join(logs.output)
        self.assertIn(f"Twilio answered 404 on attempt 1 (conversation {conversation_id})", output)
        self.assertNotIn(SID, output)

    def test_a_redaction_that_404s_every_attempt_raises_the_alarm(self) -> None:
        self.redact.side_effect = TwilioRestException(404, "/Messages", msg="not found", code=20404)

        with self.assertLogs(TASKS_LOGGER, level="ERROR") as logs:
            self.assertEqual(self.run_turn().get(), "sent")

        dead_letter = BenjiSmsDeadLetter.objects.get()
        self.assertEqual(dead_letter.task_name, "screener.benji_sms_redact_inbound")
        self.assertEqual(dead_letter.error_type, "screener.tasks.InboundNotFoundAtTwilio")
        self.assertEqual(dead_letter.attempts, MAX_RETRIES + 1)
        self.assertEqual((dead_letter.conversation_id, dead_letter.inbound_sid), (self.conversation.pk, SID))
        self.assertNotIn(SID, "\n".join(logs.output))

    def test_a_404_after_a_retried_5xx_is_dead_lettered(self) -> None:
        # One retry in all: the 5xx used it, so the 404 that follows raises the alarm.
        self.redact.side_effect = [
            TwilioRestException(503, "/Messages", msg="down", code=20503),
            TwilioRestException(404, "/Messages", msg="not found", code=20404),
        ]

        with self.assertLogs(TASKS_LOGGER, level="ERROR"):
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.redact.call_count, 2)
        dead_letter = BenjiSmsDeadLetter.objects.get()
        self.assertEqual(dead_letter.error_type, "screener.tasks.InboundNotFoundAtTwilio")

    def test_the_redaction_waits_before_its_first_attempt(self) -> None:
        with patch("screener.tasks.benji_sms_redact_inbound.apply_async") as apply_async:
            self.assertEqual(self.run_turn().get(), "sent")

        apply_async.assert_called_once()
        self.assertEqual(apply_async.call_args.kwargs["countdown"], REDACTION_DELAY_SECONDS)
        self.assertEqual(apply_async.call_args.kwargs["args"], (SID, str(self.conversation.pk)))

    def test_a_redaction_that_cannot_be_queued_does_not_fail_the_turn(self) -> None:
        with (
            patch.object(turn, "enqueue_redaction", side_effect=RuntimeError("broker full")),
            self.assertLogs(turn.logger, level="ERROR") as logs,
        ):
            self.assertEqual(self.run_turn().get(), "sent")

        self.assertIn("redaction could not be queued (RuntimeError", "\n".join(logs.output))
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())
        self.assertFalse(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED).exists())

    def test_a_rerun_after_the_redaction_with_nothing_stored_answers_nothing(self) -> None:
        # The first run ended before ai-service (the channel was off); the body is now blank.
        self.fetch.return_value = MagicMock(direction="inbound", from_=PHONE, body="")

        self.assertEqual(self.run_turn().get(), "no_text")

        self.assertEqual(self.ai.calls, [])
        self.assertSentNothing()

    def test_a_rerun_after_the_redaction_with_a_reply_stored_replays_it(self) -> None:
        # The first run stored the reply and the gates refused its send.
        self.white_label.feature_flags = {}
        self.white_label.save(update_fields=["feature_flags"])
        with patch.object(turn, "_stopped", return_value=None):
            self.assertEqual(self.run_turn().get(), "refused")
        self.white_label.feature_flags = {benji_sms.FLAG: True}
        self.white_label.save(update_fields=["feature_flags"])
        self.fetch.return_value = MagicMock(direction="inbound", from_=PHONE, body="")

        self.assertEqual(self.run_turn().get(), "sent")

        self.assertEqual(self.bodies_sent(), [REPLY])
        self.assertEqual(self.ai.generations, 1)
