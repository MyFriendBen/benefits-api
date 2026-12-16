"""The Benji SMS delivery alarms (MFB-2441): `manage.py check_benji_sms_delivery`.

What these pin: each alarm fires on the condition it names and only then, once per row
for the per-row alarms; every alarm can be fired on purpose with a threshold of 0 (the
staging check); each kind has its own message template, so Sentry keeps them apart; and
no alarm line carries a body, a number, a hash or a Twilio SID.
"""

import logging
from collections import Counter
from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from twilio.base.exceptions import TwilioRestException

from integrations.services.communications import benji_sms
from integrations.services.communications import benji_sms_alarms as alarms
from screener.models import (
    AssistantChannel,
    AssistantConversationStatus,
    BenjiSmsBinding,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsPhone,
    WhiteLabel,
)
from screener.tests.assistant_helpers import make_conversation, make_message

LOGGER = "screener.management.commands.check_benji_sms_delivery"
PHONE_HASH = "f" * 64
TWILIO = {"TWILIO_SID": "AC" + "0" * 32, "TWILIO_TOKEN": "token"}


def sid(n: int) -> str:
    return f"SM{n:032x}"


class AlarmTestBase(TestCase):
    def setUp(self) -> None:
        self.now = timezone.now()
        self._n = 0
        self.white_label = WhiteLabel.objects.create(name="Test", code="test_sms", state_code="TS")
        self.phone = BenjiSmsPhone.objects.create(phone_hash=PHONE_HASH)
        self.binding = self.make_binding()

    def make_binding(self, **overrides: object) -> BenjiSmsBinding:
        conversation = make_conversation(white_label=self.white_label.code, channel=AssistantChannel.SMS)
        defaults = {
            "phone": self.phone,
            "white_label": self.white_label,
            "conversation": conversation,
            "consented_at": self.now,
            "consent_version": "benji.sms.consent-v1",
        }
        return BenjiSmsBinding.objects.create(**{**defaults, **overrides})

    def sent(self, minutes_ago: float, **fields: object) -> BenjiSmsDelivery:
        """A fixed reply that went out `minutes_ago`."""
        self._n += 1
        defaults: dict[str, object] = {
            "kind": BenjiSmsDeliveryKind.FIXED,
            "inbound_sid": sid(1000 + self._n),
            "outbound_sid": sid(self._n),
            "sent_at": self.now - timedelta(minutes=minutes_ago),
        }
        return BenjiSmsDelivery.objects.create(**{**defaults, **fields})

    def run_check(self, *args: str, now: datetime = None) -> tuple[str, list[str], list[str]]:
        """Run the command at `self.now`. Returns stdout, alarm lines, and their templates."""
        stdout = StringIO()
        with patch.object(timezone, "now", return_value=now or self.now), self.assertLogs(LOGGER, "DEBUG") as logs:
            logging.getLogger(LOGGER).debug("start")
            call_command("check_benji_sms_delivery", *args, stdout=stdout)
        errors = [r for r in logs.records if r.levelno >= logging.ERROR]
        return stdout.getvalue(), [r.getMessage() for r in errors], [str(r.msg) for r in errors]


class NoStatusAlarmTest(AlarmTestBase):
    def test_a_text_with_no_status_past_the_grace_alarms_once(self) -> None:
        row = self.sent(20)  # past the 15-minute grace

        _, lines, _ = self.run_check()
        self.assertEqual(len(lines), 1)
        self.assertIn("1 text(s) sent with no delivery status after 15 minutes", lines[0])
        self.assertIn(f"Delivery ids: {row.pk}.", lines[0])

        # Marked: the next run does not alarm on it again.
        _, lines, _ = self.run_check(now=self.now + timedelta(minutes=10))
        self.assertEqual(lines, [])
        row.refresh_from_db()
        self.assertEqual(row.no_status_alarmed_at, self.now)

    def test_a_run_that_starts_late_still_alarms_on_what_it_missed(self) -> None:
        """CodeRabbit on #1983: a run that starts late must leave no gap."""
        row = self.sent(16)
        # The run that would have seen it at 15 minutes never happened; this one, at 3 h.
        _, lines, _ = self.run_check(now=self.now + timedelta(hours=3))
        self.assertIn(f"Delivery ids: {row.pk}.", lines[0])

    def test_below_the_threshold_nothing_is_marked_and_it_counts_next_run(self) -> None:
        first = self.sent(20)
        self.assertEqual(self.run_check("--no-status-threshold", "2")[1], [])
        second = self.sent(18)

        _, lines, _ = self.run_check("--no-status-threshold", "2")

        self.assertIn(
            f"2 text(s) sent with no delivery status after 15 minutes. Delivery ids: {first.pk}, {second.pk}.", lines[0]
        )

    def test_a_claim_short_of_the_threshold_marks_nothing(self) -> None:
        """Rows locked elsewhere are skipped; if that leaves too few, none are marked."""
        rows = [self.sent(20).pk, self.sent(20).pk]
        already = self.sent(20, no_status_alarmed_at=self.now).pk

        alarmed: list[list[int]] = []

        self.assertIsNone(alarms.claim(alarms.NO_STATUS_MARK, [*rows, already], self.now, 3, alarmed.append))

        self.assertEqual(alarmed, [])
        self.assertEqual(BenjiSmsDelivery.objects.filter(pk__in=rows, no_status_alarmed_at__isnull=True).count(), 2)
        self.assertEqual(alarms.claim(alarms.NO_STATUS_MARK, [*rows, already], self.now, 2, alarmed.append), rows)
        self.assertEqual(alarmed, [rows])

    def test_a_claim_whose_alarm_fails_marks_nothing(self) -> None:
        """The alarm runs before the marks commit, so a row is never marked without it."""
        row = self.sent(20).pk

        def broken_alarm(claimed: list[int]) -> None:
            raise RuntimeError("logging failed")

        with self.assertRaises(RuntimeError):
            alarms.claim(alarms.NO_STATUS_MARK, [row], self.now, 1, broken_alarm)

        self.assertIsNone(BenjiSmsDelivery.objects.get(pk=row).no_status_alarmed_at)

    def test_a_status_that_lands_before_the_claim_does_not_alarm(self) -> None:
        row = self.sent(20)
        overdue = alarms.status_overdue(self.now, timedelta(minutes=15))
        BenjiSmsDelivery.objects.filter(pk=row.pk).update(delivery_status="sent", status_at=self.now)
        alarmed: list[list[int]] = []

        self.assertIsNone(alarms.claim(alarms.NO_STATUS_MARK, overdue, self.now, 1, alarmed.append))

        self.assertEqual(alarmed, [])
        self.assertIsNone(BenjiSmsDelivery.objects.get(pk=row.pk).no_status_alarmed_at)

    def test_a_text_older_than_the_lookback_is_left_alone(self) -> None:
        self.sent(60 * 25)
        self.assertEqual(self.run_check()[1], [])

    def test_a_text_with_a_status_or_still_inside_the_grace_does_not(self) -> None:
        self.sent(20, delivery_status="sent")
        self.sent(5)
        self.assertEqual(self.run_check()[1], [])

    def test_a_text_that_never_went_out_does_not(self) -> None:
        self.sent(20, outbound_sid=None)
        self.assertEqual(self.run_check()[1], [])


class UnsentAlarmTest(AlarmTestBase):
    def reply(self, minutes_ago: float, binding: BenjiSmsBinding = None, **fields: object) -> BenjiSmsDelivery:
        binding = binding or self.binding
        message = make_message(binding.conversation, seq=self._n + 1, role="assistant", text="SNAP helps.")
        self._n += 1
        defaults: dict[str, object] = {
            "kind": BenjiSmsDeliveryKind.REPLY,
            "binding": binding,
            "message": message,
            "inbound_sid": sid(2000 + self._n),
        }
        row = BenjiSmsDelivery.objects.create(**{**defaults, **fields})
        BenjiSmsDelivery.objects.filter(pk=row.pk).update(created_at=self.now - timedelta(minutes=minutes_ago))
        return row

    def test_a_reply_sent_before_the_claim_does_not_alarm(self) -> None:
        row = self.reply(77)
        unsent = [reply.delivery_id for reply in alarms.unsent_replies(self.now)]
        BenjiSmsDelivery.objects.filter(pk=row.pk).update(outbound_sid=sid(9001), sent_at=self.now)
        alarmed: list[list[int]] = []

        self.assertIsNone(alarms.claim(alarms.UNSENT_MARK, unsent, self.now, 1, alarmed.append))

        self.assertEqual(alarmed, [])

    def test_a_reply_still_unsent_when_the_retry_gives_up_alarms(self) -> None:
        # Past the retry's hour and the 12 minutes its last turn may take, in the last ten.
        row = self.reply(77)

        _, lines, _ = self.run_check()

        self.assertEqual(len(lines), 1)
        self.assertIn("1 reply(ies) generated but not sent", lines[0])
        self.assertIn(f"Delivery ids: {row.pk}.", lines[0])
        self.assertIn(f"Conversations: {self.binding.conversation_id}.", lines[0])

    def test_the_unsent_alarm_ignores_whether_the_channel_is_on(self) -> None:
        # The retry queues nothing while SMS is off (MFB-2918), but a reply held that way
        # still alarms: the person got no answer.
        for switch, flags in [("true", {benji_sms.FLAG: True}), ("", {}), ("true", {})]:
            with self.subTest(switch=switch, flags=flags):
                self.white_label.feature_flags = flags
                self.white_label.save(update_fields=["feature_flags"])
                row = self.reply(77)
                with override_settings(BENJI_SMS_OUTBOUND_ENABLED=switch):
                    _, lines, _ = self.run_check()
                self.assertEqual(len(lines), 1)
                self.assertIn(f"Delivery ids: {row.pk}.", lines[0])

    def test_a_reply_the_retry_still_covers_or_one_already_alarmed_does_not(self) -> None:
        self.reply(30)
        self.reply(69)  # the retry's last turn may still be at work
        self.reply(90, unsent_alarmed_at=self.now - timedelta(minutes=10))  # alarmed already
        self.assertEqual(self.run_check()[1], [])

    def test_each_reply_alarms_once_however_late_the_runs(self) -> None:
        row = self.reply(77)
        later = self.now + timedelta(hours=2)
        self.assertEqual(len(self.run_check(now=later)[1]), 1)
        self.assertEqual(self.run_check(now=later + timedelta(minutes=10))[1], [])
        row.refresh_from_db()
        self.assertEqual(row.unsent_alarmed_at, later)

    def test_a_reply_that_went_out_or_whose_binding_ended_does_not(self) -> None:
        self.reply(77, outbound_sid=sid(1), sent_at=self.now, part=1)
        ended = self.make_binding(phone=BenjiSmsPhone.objects.create(phone_hash="e" * 64))
        ended.end(AssistantConversationStatus.CLOSED)
        self.reply(77, binding=ended)
        self.assertEqual(self.run_check()[1], [])


class CacheAlarmTest(AlarmTestBase):
    def test_a_cache_that_answers_raises_nothing(self) -> None:
        output, lines, _ = self.run_check()
        self.assertEqual(lines, [])
        self.assertIn("cache ok", output)

    def test_a_cache_that_swallows_its_errors_alarms(self) -> None:
        # IGNORE_EXCEPTIONS: a set that silently does nothing and a get that misses.
        with patch.object(alarms.cache, "set"), patch.object(alarms.cache, "get", return_value=None):
            output, lines, _ = self.run_check()
        self.assertEqual(len(lines), 1)
        self.assertIn("app cache did not answer", lines[0])
        self.assertIn("NOT ANSWERING", output)

    def test_a_cache_that_raises_alarms(self) -> None:
        with patch.object(alarms.cache, "set", side_effect=ConnectionError("down")):
            _, lines, _ = self.run_check()
        self.assertIn("app cache did not answer", lines[0])


@override_settings(DEBUG=False, **TWILIO)
class DailyAlarmTest(AlarmTestBase):
    def setUp(self) -> None:
        super().setUp()
        client_patch = patch.object(benji_sms, "twilio_client")
        self.alerts = client_patch.start().return_value.monitor.v1.alerts.stream
        self.addCleanup(client_patch.stop)
        self.alerts.return_value = []

    def outcomes(self, delivered: int, undelivered: dict[int, int]) -> None:
        reported = self.now - timedelta(minutes=30)
        for _ in range(delivered):
            self.sent(60, delivery_status="delivered", status_at=reported, segments=1)
        for code, count in undelivered.items():
            for _ in range(count):
                self.sent(60, delivery_status="undelivered", delivery_error_code=code, status_at=reported, segments=1)

    def test_a_quiet_day_raises_nothing(self) -> None:
        self.outcomes(delivered=30, undelivered={30003: 1})
        output, lines, _ = self.run_check("--daily")
        self.assertEqual(lines, [])
        self.assertIn("1 of 31 not delivered (0 filtered), 31 segments (0 uncounted)", output)
        self.assertIn("webhook errors 0", output)

    def test_the_undelivered_rate_alarms_with_its_error_codes(self) -> None:
        self.outcomes(delivered=16, undelivered={30003: 3, 30005: 1})

        _, lines, _ = self.run_check("--daily")

        (line,) = lines
        self.assertIn("20% of texts not delivered (4 of 20) in the last 24 h, threshold 10%", line)
        self.assertIn("By error code: 30003×3, 30005×1.", line)

    def test_the_filtered_rate_alarms_on_carrier_and_registration_codes(self) -> None:
        self.outcomes(delivered=48, undelivered={30007: 1, 30034: 1})

        _, lines, _ = self.run_check("--daily")

        (line,) = lines
        self.assertIn("4.0% of texts blocked by carrier filtering or registration (2 of 50)", line)
        self.assertIn("30007×1, 30034×1", line)

    def test_outcomes_count_by_when_they_arrived_not_when_the_text_went_out(self) -> None:
        self.outcomes(delivered=18, undelivered={})
        # Sent before the range, reported inside it: counted.
        self.sent(
            60 * 30, delivery_status="undelivered", delivery_error_code=30003, status_at=self.now - timedelta(minutes=1)
        )
        self.sent(
            60 * 30, delivery_status="failed", delivery_error_code=30005, status_at=self.now - timedelta(minutes=1)
        )
        # Sent inside the range, reported before it began (an earlier run counted it).
        self.sent(60, delivery_status="undelivered", status_at=self.now - timedelta(hours=25))

        output, _, _ = self.run_check("--daily")

        self.assertIn("2 of 20 not delivered", output)

    def test_too_few_texts_for_a_rate(self) -> None:
        self.outcomes(delivered=1, undelivered={30007: 5})
        self.assertEqual(self.run_check("--daily")[1], [])

    def test_texts_without_an_outcome_do_not_count_towards_the_rate(self) -> None:
        self.outcomes(delivered=20, undelivered={})
        for _ in range(10):
            self.sent(60, delivery_status="sent")
        _, lines, _ = self.run_check("--daily", "--not-delivered-rate", "0.01")
        self.assertEqual(lines, [])

    def test_segment_spend_alarms(self) -> None:
        self.sent(60, segments=7)
        self.sent(60)
        _, lines, _ = self.run_check("--daily", "--segment-threshold", "5")
        (line,) = lines
        self.assertIn("7 billed segments in the last 24 h (1 texts uncounted), threshold 5.", line)

    def test_onramp_sends_alarm(self) -> None:
        for _ in range(3):
            self.sent(60, kind=BenjiSmsDeliveryKind.ONRAMP, inbound_sid=None)
        self.sent(60 * 25, kind=BenjiSmsDeliveryKind.ONRAMP, inbound_sid=None)
        _, lines, _ = self.run_check("--daily", "--onramp-threshold", "3")
        self.assertEqual(
            lines,
            [
                "Benji SMS delivery alarm (check_benji_sms_delivery): 3 on-ramp texts sent in the last 24 h, threshold 3."
            ],
        )

    def test_shared_marks_alarm(self) -> None:
        self.phone.mark_shared(self.now + timedelta(days=30), now=self.now - timedelta(hours=1))
        _, lines, _ = self.run_check("--daily", "--shared-threshold", "1")
        (line,) = lines
        self.assertIn("1 phones newly marked shared in the last 24 h, threshold 1.", line)

    def test_webhook_errors_count_only_our_webhooks(self) -> None:
        self.alerts.return_value = [
            MagicMock(request_url="https://api.example.test/api/assistant/sms/inbound/#rc=2", error_code="11200"),
            MagicMock(request_url="https://api.example.test/api/assistant/sms/status/", error_code="11200"),
            MagicMock(request_url="https://api.example.test/api/assistant/sms/inbound/fallback/", error_code="11205"),
            MagicMock(request_url="https://api.example.test/api/messages/", error_code="11200"),
            MagicMock(request_url=None, error_code="30007"),
        ]

        _, lines, _ = self.run_check("--daily")

        (line,) = lines
        self.assertIn("Twilio reported 3 webhook error(s) in the last 24 h, threshold 1.", line)
        self.assertIn("By error code: 11200×2, 11205×1.", line)
        kwargs = self.alerts.call_args.kwargs
        self.assertEqual(kwargs["log_level"], "error")
        self.assertEqual(kwargs["end_date"] - kwargs["start_date"], timedelta(hours=24))

    def test_reaching_the_read_limit_alarms(self) -> None:
        self.alerts.return_value = [MagicMock(request_url=None, error_code="30007")] * 3
        with patch.object(benji_sms, "ALERT_READ_LIMIT", 3):
            output, lines, _ = self.run_check("--daily")
        (line,) = lines
        self.assertIn("read the limit of 3 Twilio error alerts in the last 24 h", line)
        self.assertIn("(read limit reached)", output)

    def test_twilio_alerts_that_cannot_be_read_alarm(self) -> None:
        self.alerts.side_effect = TwilioRestException(401, "/Alerts", msg="nope", code=20003)
        _, lines, _ = self.run_check("--daily")
        (line,) = lines
        self.assertIn("could not read Twilio's error alerts: status=401 code=20003", line)

    def test_locally_twilio_is_not_read_and_nothing_alarms(self) -> None:
        with override_settings(DEBUG=True):
            output, lines, _ = self.run_check("--daily")
        self.assertEqual(lines, [])
        self.assertIn("webhook errors not read (DEBUG)", output)


@override_settings(DEBUG=False, **TWILIO)
class FireOnPurposeTest(AlarmTestBase):
    """docs/BENJI_SMS_ALARMS.md: a threshold of 0 fires each alarm on an empty database."""

    def test_every_frequent_alarm_fires_at_zero(self) -> None:
        _, lines, templates = self.run_check("--no-status-threshold", "0", "--unsent-threshold", "0")
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(set(templates)), 2)

    def test_every_daily_alarm_fires_at_zero(self) -> None:
        with patch.object(benji_sms, "twilio_client") as client:
            client.return_value.monitor.v1.alerts.stream.return_value = []
            _, lines, templates = self.run_check(
                "--daily",
                "--min-sample",
                "0",
                "--not-delivered-rate",
                "0",
                "--filtered-rate",
                "0",
                "--segment-threshold",
                "0",
                "--onramp-threshold",
                "0",
                "--shared-threshold",
                "0",
                "--webhook-error-threshold",
                "0",
            )
        self.assertEqual(len(lines), 6)
        # One template per kind, so Sentry keeps each in an issue of its own.
        self.assertEqual(len(set(templates)), 6)

    def test_no_alarm_line_carries_a_sid_or_a_hash(self) -> None:
        self.sent(20)
        self.sent(
            60, delivery_status="undelivered", delivery_error_code=30007, status_at=self.now - timedelta(minutes=1)
        )
        with patch.object(benji_sms, "twilio_client") as client:
            client.return_value.monitor.v1.alerts.stream.return_value = []
            _, frequent, _ = self.run_check()
            _, daily, _ = self.run_check("--daily", "--min-sample", "0")
        text = "\n".join(frequent + daily)
        self.assertTrue(frequent and daily)
        for row in BenjiSmsDelivery.objects.all():
            self.assertNotIn(row.outbound_sid, text)
            self.assertNotIn(row.inbound_sid, text)
        self.assertNotIn(PHONE_HASH, text)


class WebhookErrorCountsTest(TestCase):
    """`benji_sms.webhook_error_counts`, the one Twilio read behind the webhook-error alarm."""

    PATHS = frozenset({"/api/assistant/sms/inbound/"})

    def counts(self) -> Counter:
        now = timezone.now()
        return benji_sms.webhook_error_counts(now - timedelta(days=1), now, self.PATHS)

    @override_settings(DEBUG=True, **TWILIO)
    def test_refused_in_debug(self) -> None:
        with self.assertRaises(benji_sms.BenjiSmsAlertsError) as caught:
            self.counts()
        self.assertEqual(caught.exception.cause, benji_sms.READ_DEBUG)

    @override_settings(DEBUG=False, TWILIO_SID="", TWILIO_TOKEN="")
    def test_refused_without_credentials(self) -> None:
        with self.assertRaises(benji_sms.BenjiSmsAlertsError) as caught:
            self.counts()
        self.assertFalse(caught.exception.retryable)

    @override_settings(DEBUG=False, **TWILIO)
    def test_an_unparseable_error_code_counts_as_zero(self) -> None:
        with patch.object(benji_sms, "twilio_client") as client:
            client.return_value.monitor.v1.alerts.stream.return_value = [
                MagicMock(request_url="https://x.test/api/assistant/sms/inbound/", error_code=None)
            ]
            self.assertEqual(self.counts().by_code, Counter({0: 1}))

    @override_settings(DEBUG=False, **TWILIO)
    def test_the_error_never_carries_an_alerts_contents(self) -> None:
        with patch.object(benji_sms, "twilio_client") as client:
            client.return_value.monitor.v1.alerts.stream.side_effect = TwilioRestException(
                500, "/Alerts?To=+13035550100", msg="To +13035550100 failed", code=20500
            )
            with self.assertRaises(benji_sms.BenjiSmsAlertsError) as caught:
                self.counts()
        self.assertNotIn("+1303", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
