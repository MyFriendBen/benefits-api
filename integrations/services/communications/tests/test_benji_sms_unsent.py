"""The retry of stored-but-unsent Benji SMS replies (MFB-2648).

What these pin: a reply stored with no outbound SID is picked up and sent by a rerun of
its turn, which replays the stored exchange rather than paying for another; so are the
later parts of a long reply still owed; and nothing is queued that may already have
gone out, that got the apology, that is too new (its job may still be at work) or too
old, whose binding has ended, or whose channel is off (the kill switch or the flag): with
SMS off the Scheduler job queues nothing (MFB-2918).
"""

from datetime import timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from twilio.base.exceptions import TwilioRestException

from integrations.services.communications import benji_sms
from integrations.services.communications import benji_sms_turn as turn
from integrations.services.communications import benji_sms_unsent as unsent
from integrations.services.communications.tests.test_benji_sms_turn import (
    TEN_PART_REPLY,
    REPLY,
    SID,
    TurnTestBase,
)
from screener.models import AssistantConversationStatus, BenjiSmsBinding, BenjiSmsDelivery, BenjiSmsDeliveryKind

LONG_REPLY = " ".join(f"Sentence number {n} is here." for n in range(40))
UNSENT_LOGGER = unsent.__name__


class UnsentRetryTest(TurnTestBase):
    def refused_by_the_gates(self) -> None:
        """The reply is stored and claimed, then the gates refuse the send (the flag off
        for a moment): the turn ends `refused`, with nothing out and no apology."""
        self.white_label.feature_flags = {}
        self.white_label.save(update_fields=["feature_flags"])
        with patch.object(turn, "_stopped", return_value=None):
            self.assertEqual(self.run_turn().get(), "refused")
        self.white_label.feature_flags = {benji_sms.FLAG: True}
        self.white_label.save(update_fields=["feature_flags"])

    def age(self, minutes: float) -> None:
        """Make this inbound's reply row `minutes` old."""
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=SID).update(
            created_at=timezone.now() - timedelta(minutes=minutes)
        )

    def test_a_stored_but_unsent_reply_is_picked_up_on_retry(self) -> None:
        # The ticket's "done when".
        self.refused_by_the_gates()
        self.age(15)
        self.create.reset_mock()
        # The turn redacted the inbound when it ended; the rerun reads a blank body.
        self.fetch.return_value = MagicMock(direction="inbound", from_="+13035550100", body="")

        with self.assertLogs(UNSENT_LOGGER, level="WARNING") as logs:
            self.assertEqual(unsent.retry_unsent(), 1)

        self.assertEqual(self.bodies_sent(), [REPLY])
        (row,) = self.reply_rows()
        self.assertTrue(row.outbound_sid)
        # A replay of the stored exchange, not a second completion.
        self.assertEqual(self.ai.generations, 1)
        self.assertEqual(self.ai.bodies("/messages")[-1]["client_message_id"], SID)
        self.assertIn("queued 1 stored replies again", logs.output[0])
        self.assertNotIn(SID, logs.output[0])

    def test_the_later_parts_still_owed_are_sent(self) -> None:
        self.ai.reply = LONG_REPLY
        refused = TwilioRestException(503, "/Messages", msg="down", code=20503)
        self.create.side_effect = [MagicMock(sid="SM" + "b1" * 16), refused, refused]
        with self.assertLogs("screener.tasks", level="ERROR"):
            self.run_turn()
        self.age(15)
        self.create.side_effect = self._accept

        self.assertEqual(unsent.retry_unsent(), 1)

        parts = turn._parts(LONG_REPLY)
        self.assertEqual(self.bodies_sent()[3:], parts[1:])
        self.assertEqual(BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER).count(), len(parts) - 1)

    def test_parts_past_the_fourth_are_owed_too(self) -> None:
        # MFB-2747: no cap. Parts 1-4 are out and the job for part 5 failed both attempts.
        self.ai.reply = TEN_PART_REPLY
        refused = TwilioRestException(503, "/Messages", msg="down", code=20503)
        self.create.side_effect = [MagicMock(sid="SM" + f"c{n}" * 16) for n in range(1, 5)] + [refused, refused]
        with self.assertLogs("screener.tasks", level="ERROR"):
            self.run_turn()
        self.age(15)
        self.create.side_effect = self._accept
        self.create.reset_mock()

        self.assertEqual(unsent.retry_unsent(), 1)

        self.assertEqual(self.bodies_sent(), turn._parts(TEN_PART_REPLY)[4:])

    def test_the_rest_of_a_reply_a_stop_ended_is_left_alone_after_a_start(self) -> None:
        self.ai.reply = LONG_REPLY
        with patch.object(turn, "enqueue_reply_part"):
            self.run_turn()
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)
        self.age(15)

        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_a_reply_sent_in_full_is_left_alone(self) -> None:
        self.ai.reply = LONG_REPLY
        self.run_turn()
        self.age(15)
        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_a_reply_whose_job_may_still_be_at_work_is_left_alone(self) -> None:
        self.refused_by_the_gates()
        self.age(5)
        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_a_reply_too_old_to_read_as_an_answer_is_left_alone(self) -> None:
        self.refused_by_the_gates()
        self.age(61)
        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_the_window_edges(self) -> None:
        self.refused_by_the_gates()
        conversation = str(self.conversation.pk)
        for minutes, owed in [(11.9, False), (12.1, True), (59.9, True), (60.1, False)]:
            with self.subTest(minutes=minutes):
                self.age(minutes)
                self.assertEqual(unsent.unsent_inbounds(), [(conversation, SID)] if owed else [])

    def test_a_reply_whose_outcome_is_unknown_is_owed_and_resent(self) -> None:
        self.refused_by_the_gates()
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).update(sent_at=timezone.now())
        self.age(15)
        self.assertEqual(unsent.unsent_inbounds(), [(str(self.conversation.pk), SID)])

        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(unsent.retry_unsent(), 1)
        self.assertTrue(BenjiSmsDelivery.objects.get(kind=BenjiSmsDeliveryKind.REPLY).outbound_sid)

    def test_a_reply_whose_outcome_is_unknown_and_a_stop_ended_is_left_alone(self) -> None:
        # A STOP after a text that may have gone out ends the reply, even after a START.
        self.refused_by_the_gates()
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).update(sent_at=timezone.now())
        self.phone.revoke(inbound_sid="SM" + "5a" * 16)
        self.phone.clear_revocation(inbound_sid="SM" + "5b" * 16)
        self.age(15)

        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_a_later_part_whose_outcome_is_unknown_is_owed_and_resent(self) -> None:
        # MFB-3025: part 2 marked with no SID, part 3 never claimed: the rerun sends both.
        self.ai.reply = LONG_REPLY
        self.run_turn()
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER, part=2).update(outbound_sid=None)
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER, part__gt=2).delete()
        self.age(15)
        self.assertEqual(unsent.unsent_inbounds(), [(str(self.conversation.pk), SID)])

        sent_before = len(self.bodies_sent())
        with self.assertLogs(turn.logger, level="WARNING"):
            self.assertEqual(unsent.retry_unsent(), 1)
        self.assertEqual(self.bodies_sent()[sent_before:], turn._parts(LONG_REPLY)[1:])

    def test_an_inbound_that_got_the_apology_is_never_queued(self) -> None:
        self.refused_by_the_gates()
        BenjiSmsDelivery.objects.claim_fixed(SID, self.binding)
        self.age(15)
        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_an_ended_binding_is_left_alone(self) -> None:
        self.refused_by_the_gates()
        BenjiSmsBinding.objects.filter(pk=self.binding.pk).update(status=AssistantConversationStatus.EXPIRED)
        self.age(15)
        self.assertEqual(unsent.unsent_inbounds(), [])

    def test_one_that_cannot_be_queued_does_not_stop_the_rest(self) -> None:
        self.refused_by_the_gates()
        other_sid = "SM" + "e7" * 16
        self.fetch.return_value = MagicMock(direction="inbound", from_="+13035550100", body="another question")
        self.refused_by_the_gates_for(other_sid)
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY).update(
            created_at=timezone.now() - timedelta(minutes=15)
        )
        calls = []

        def enqueue(conversation_id: str, inbound_sid: str) -> None:
            calls.append(inbound_sid)
            if len(calls) == 1:
                raise RuntimeError("broker full")

        with (
            patch.object(unsent, "enqueue_turn", side_effect=enqueue),
            self.assertLogs(UNSENT_LOGGER, level="WARNING") as logs,
        ):
            self.assertEqual(unsent.retry_unsent(), 1)

        self.assertEqual(len(calls), 2)
        output = "\n".join(logs.output)
        self.assertIn("could not queue conversation", output)
        self.assertIn("(1 failed to queue)", output)
        for sid in (SID, other_sid):
            self.assertNotIn(sid, output)

    def refused_by_the_gates_for(self, sid: str) -> None:
        self.white_label.feature_flags = {}
        self.white_label.save(update_fields=["feature_flags"])
        with patch.object(turn, "_stopped", return_value=None):
            self.assertEqual(self.run_turn(sid).get(), "refused")
        self.white_label.feature_flags = {benji_sms.FLAG: True}
        self.white_label.save(update_fields=["feature_flags"])

    def test_nothing_owed_logs_nothing_and_the_command_says_so(self) -> None:
        out = StringIO()
        with patch.object(unsent.logger, "warning") as warning:
            call_command("retry_benji_sms_unsent", stdout=out)
        warning.assert_not_called()
        self.assertEqual(out.getvalue().strip(), "Benji SMS unsent retry: 0 queued.")

    def test_nothing_is_queued_while_the_kill_switch_is_off(self) -> None:
        self.refused_by_the_gates()
        self.age(15)
        out = StringIO()

        with (
            override_settings(BENJI_SMS_OUTBOUND_ENABLED=""),
            patch.object(unsent, "enqueue_turn") as enqueue,
            patch.object(unsent.logger, "warning") as warning,
        ):
            self.assertEqual(unsent.unsent_inbounds(), [])
            call_command("retry_benji_sms_unsent", stdout=out)

        enqueue.assert_not_called()
        warning.assert_not_called()
        self.assertEqual(out.getvalue().strip(), "Benji SMS unsent retry: 0 queued (outbound SMS is off).")
        # Back on inside the window, the reply is picked up.
        self.assertEqual(unsent.unsent_inbounds(), [(str(self.conversation.pk), SID)])

    def test_a_white_label_with_the_flag_off_is_left_alone(self) -> None:
        self.refused_by_the_gates()
        self.age(15)
        self.white_label.feature_flags = {}
        self.white_label.save(update_fields=["feature_flags"])

        with patch.object(unsent, "enqueue_turn") as enqueue:
            self.assertEqual(unsent.retry_unsent(), 0)

        enqueue.assert_not_called()
        self.white_label.feature_flags = {benji_sms.FLAG: True}
        self.white_label.save(update_fields=["feature_flags"])
        self.assertEqual(unsent.unsent_inbounds(), [(str(self.conversation.pk), SID)])

    def test_the_flag_is_checked_for_each_white_label(self) -> None:
        def white_label(pk: int, flag_on: bool) -> MagicMock:
            label = MagicMock(pk=pk)
            label.has_feature.side_effect = lambda name: flag_on and name == benji_sms.FLAG
            return label

        def row(label: MagicMock, sid: str) -> MagicMock:
            return MagicMock(binding=MagicMock(white_label=label, conversation_id=label.pk), inbound_sid=sid)

        off, on = white_label(1, False), white_label(2, True)
        rows = [row(off, "SM-off-1"), row(on, "SM-on-1"), row(off, "SM-off-2"), row(on, "SM-on-2")]
        with patch.object(unsent, "owed_replies", return_value=rows):
            self.assertEqual(unsent.unsent_inbounds(), [("2", "SM-on-1"), ("2", "SM-on-2")])
        # Checked once per white label, not once per reply.
        self.assertEqual(off.has_feature.call_count, 1)
        self.assertEqual(on.has_feature.call_count, 1)
