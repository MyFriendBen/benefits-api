"""The Benji SMS worker turn (MFB-2440, piece 1 of 4: MFB-2645).

What these pin: an inbound text runs through to a stored reply sent to its `From`, with
the outbound SID on the reply's delivery row; a second run of the same text sends
nothing and pays for no second reply; a turn whose binding ended, whose phone was
revoked or whose channel was switched off sends nothing, including when that happens
during the model call; failures worth another attempt are retried and the rest fail at
once; a send whose outcome is unknown is never resent; and nothing logged carries the
number, the text, the reply or the SID.

ai-service is faked in-process: it writes the exchange to the shared tables as the real
service does, so the delivery row's foreign key to the reply is real. Twilio is mocked.
Celery runs eagerly (pytest.ini), so retries and dead letters happen inside the call.
"""

import uuid
from typing import Any
from unittest.mock import MagicMock, patch

import requests
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import path
from twilio.base.exceptions import TwilioRestException

from benefits.urls import urlpatterns as project_urlpatterns
from integrations.services.communications import benji_sms
from integrations.services.communications import benji_sms_turn as turn
from integrations.services.communications.benji_sms_hash import phone_hash
from screener.models import (
    AssistantChannel,
    AssistantConversation,
    AssistantConversationStatus,
    AssistantMessage,
    BenjiSmsBinding,
    BenjiSmsDeadLetter,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsPhone,
    Screen,
    WhiteLabel,
)
from screener.tasks import (
    AI_SERVICE_BUSY_SECONDS,
    RETRY_BACKOFF_SECONDS,
    MAX_RETRIES,
    AiServiceMayStillBeWorking,
    TransientTurnError,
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


def _status_callback_stub(request: Any) -> None:
    return None


# The project's routes plus a stand-in for the status callback route (MFB-2441).
urlpatterns = [*project_urlpatterns, path(STATUS_PATH.lstrip("/"), _status_callback_stub, name="benji-sms-status")]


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
                message_id=uuid.uuid4(), conversation=conversation, seq=seq + 1, role="assistant", text=REPLY
            )
        reply = AssistantMessage.objects.get(conversation=conversation, seq=prior.seq + 1)
        return _response(
            200,
            {
                "user_message": {"message_id": str(prior.message_id), "role": "user", "text": prior.text},
                "assistant_message": {"message_id": str(reply.message_id), "role": "assistant", "text": reply.text},
            },
        )


@override_settings(**SETTINGS)
class TurnTestBase(TestCase):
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

    def _accept(self, **_: Any) -> MagicMock:
        self._outbound += 1
        return MagicMock(sid=f"SM{self._outbound:032x}")

    def run_turn(self) -> Any:
        """Run the job as the worker would, eagerly. Returns the EagerResult."""
        return benji_sms_turn.delay(str(self.conversation.pk), SID)

    def reply_rows(self) -> list[BenjiSmsDelivery]:
        return list(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY))

    def assertSentNothing(self) -> None:
        self.create.assert_not_called()
        self.assertFalse(BenjiSmsDelivery.objects.exclude(outbound_sid__isnull=True).exists())


class InboundToSentReplyTest(TurnTestBase):
    """The ticket's "done when": inbound → Benji call → stored reply → send, SID stored."""

    def test_the_reply_goes_to_the_inbound_sender_and_its_sid_is_stored(self) -> None:
        result = self.run_turn()

        self.assertEqual(result.get(), "sent")
        self.twilio.messages.assert_any_call(SID)
        self.create.assert_called_once_with(from_=OUR_NUMBER, to=PHONE, body=REPLY)
        (row,) = self.reply_rows()
        reply = AssistantMessage.objects.get(conversation=self.conversation, role="assistant")
        self.assertEqual(row.message_id, reply.message_id)
        self.assertEqual(row.binding_id, self.binding.pk)
        self.assertEqual(row.inbound_sid, SID)
        self.assertEqual(row.outbound_sid, f"SM{1:032x}")
        self.assertIsNotNone(row.sent_at)
        self.assertFalse(BenjiSmsDeadLetter.objects.exists())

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

    @override_settings(ROOT_URLCONF=__name__)
    def test_the_send_asks_for_delivery_status_once_the_route_exists(self) -> None:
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
        BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.DISCLOSURE, binding=self.binding, inbound_sid=SID)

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
        self.assertEqual(self.run_turn().get(), "sent")

        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()")
            self.assertEqual(cursor.fetchone()[0], 0)


def _lock_key(message_sid: str) -> int:
    import hashlib

    digest = hashlib.sha256(turn._TURN_LOCK_NAMESPACE + message_sid.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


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
        dead_letter = BenjiSmsDeadLetter.objects.get()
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
        self.assertSentNothing()

    def test_the_retry_after_a_failed_message_call_waits_for_ai_service_to_finish(self) -> None:
        # ai-service can still store the exchange after its router answered; a retry on
        # the short backoff could miss it and pay for a second reply.
        for failure in [(503, None), requests.ReadTimeout("slow"), requests.ConnectionError("reset")]:
            with self.subTest(failure=type(failure).__name__):
                # A fresh inbound each time: the same SID would find its reply already out.
                BenjiSmsDelivery.objects.all().delete()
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
        self.assertSentNothing()

    def test_ai_service_refusing_fails_at_once(self) -> None:
        self.ai.message_statuses = [(404, {"error": {"code": "conversation_not_found"}})]
        dead_letter = self.assertDeadLettered(self.run_failing(), turn.BenjiSmsTurnError, 1)
        self.assertEqual(dead_letter.error_type, f"{turn.__name__}.BenjiSmsTurnError")

    def test_a_reply_with_no_text_fails_at_once(self) -> None:
        self.ai.message_statuses = [(200, {"assistant_message": {"message_id": str(uuid.uuid4()), "text": " "}})]
        self.assertDeadLettered(self.run_failing(), turn.BenjiSmsTurnError, 1)
        self.assertSentNothing()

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

    def test_a_send_whose_outcome_is_unknown_is_never_resent(self) -> None:
        self.create.side_effect = requests.ReadTimeout("slow")

        self.assertDeadLettered(self.run_failing(), benji_sms.BenjiSmsDeliveryUnknown, 1)
        (row,) = self.reply_rows()
        self.assertIsNone(row.outbound_sid)
        self.assertIsNotNone(row.sent_at)

        self.create.side_effect = self._accept
        with self.assertLogs(turn.logger, level="WARNING") as logs:
            self.assertEqual(self.run_turn().get(), "maybe_sent")
        self.assertEqual(self.create.call_count, 1)
        self.assertIn(f"delivery {row.pk} may have gone out", "\n".join(logs.output))

    def test_an_sdk_failure_after_twilio_accepted_keeps_the_mark(self) -> None:
        # The SDK fails building its response from Twilio's 2xx: the text may be out.
        self.create.side_effect = TypeError("date_created is not a string")

        self.assertDeadLettered(self.run_failing(), benji_sms.BenjiSmsDeliveryUnknown, 1)
        (row,) = self.reply_rows()
        self.assertIsNotNone(row.sent_at)

        self.create.side_effect = self._accept
        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "maybe_sent")
        self.assertEqual(self.create.call_count, 1)

    def test_running_out_of_time_during_the_send_counts_as_unknown(self) -> None:
        from celery.exceptions import SoftTimeLimitExceeded

        self.create.side_effect = SoftTimeLimitExceeded()

        result = self.run_failing()

        self.assertIsInstance(result.result, benji_sms.BenjiSmsDeliveryUnknown)
        (row,) = self.reply_rows()
        self.assertIsNotNone(row.sent_at)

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

    def test_a_worker_lost_mid_send_is_not_resent(self) -> None:
        # The worker died after the request left: the mark is all that was written.
        def die(**_: Any) -> None:
            raise SystemExit("worker lost")

        self.create.side_effect = die
        with self.assertRaises(SystemExit):
            turn.run_turn(str(self.conversation.pk), SID)

        self.create.side_effect = self._accept
        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(self.run_turn().get(), "maybe_sent")
        self.assertEqual(self.create.call_count, 1)

    def test_a_failed_sid_write_after_twilio_accepted_never_resends(self) -> None:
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
            self.assertEqual(self.run_turn().get(), "maybe_sent")
        self.assertEqual(self.create.call_count, 1)

    def test_a_failure_before_the_request_leaves_the_reply_unsent(self) -> None:
        # Nothing reached Twilio, so the reply must stay retryable, not be written off.
        for target, attribute in [(turn, "status_callback_url"), (turn, "send_screen_sms")]:
            with self.subTest(attribute=attribute):
                BenjiSmsDeadLetter.objects.all().delete()
                BenjiSmsDelivery.objects.all().delete()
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
