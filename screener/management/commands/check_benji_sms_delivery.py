"""Alarms on Benji SMS delivery (MFB-2441; proposal v3, decisions 5 and 10).

Two Heroku Scheduler jobs run this command:

Every 10 minutes, `check_benji_sms_delivery`; each overdue row alarms once, whenever the
runs happen (benji_sms_alarms.py, PER-ROW ALARMS):
- no status: a text that went out has had no status callback for STATUS_GRACE;
- generated but not sent: a stored reply still owed after the unsent retry's hour and
  the time its last turn may take;
- cache: the app cache does not answer, so the cache-backed throttles (Save My Results,
  MFB-2437) are failing open.

Once a day, `check_benji_sms_delivery --daily`, over the last 24 hours:
- undelivered rate, and the carrier-filtered rate, of the outcomes Twilio reported;
- billed segments;
- on-ramp sends (MFB-2438);
- phones newly marked shared;
- Twilio's error alerts for posts to our webhooks (the webhook-error count), and an
  alarm if the read of them reached its limit.

Webhook signature failures are alarmed as they happen, one line each
(integrations/services/communications/twilio_signature.py).

As in check_benji_sms_broker: each alarm is one ERROR log line, which Sentry turns into
an event and the Scheduler dyno's log shows. The message names this command, and each
kind of alarm has its own template, so Sentry keeps each in its own issue. Ids, counts
and error codes only: never a body, a number, a hash or a Twilio SID. Every run also
prints one summary line, alarm or not.

Every threshold is an option, and an alarm fires when its count is at least its
threshold, so `0` fires it on purpose (the staging check in docs/BENJI_SMS_ALARMS.md).
The default figures are working ones; the operations ticket settles them against
traffic. Carrier names are not known here (Twilio's callback does not carry them); the
per-carrier view is Twilio's Messaging Insights.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone

from integrations.services.communications import benji_sms_alarms as alarms
from integrations.services.communications.benji_sms import BenjiSmsAlertsError

logger = logging.getLogger(__name__)

ALARM_PREFIX = "Benji SMS delivery alarm (check_benji_sms_delivery)"

# How long a text may go without any status callback. Twilio posts `sent` within
# seconds, so this is generous; it only has to be shorter than anyone would wait.
STATUS_GRACE = timedelta(minutes=15)
DAILY_WINDOW = timedelta(hours=24)

# Working figures (proposal v3, decision 10: "figures decided in the operations sub-issue").
DEFAULT_MIN_SAMPLE = 20
DEFAULT_NOT_DELIVERED_RATE = 0.10
DEFAULT_FILTERED_RATE = 0.02
# About $25 a day at Twilio's US rate per segment.
DEFAULT_SEGMENTS = 3000
DEFAULT_ONRAMP_SENDS = 300
DEFAULT_SHARED_MARKS = 10
DEFAULT_WEBHOOK_ERRORS = 1
DEFAULT_NO_STATUS = 1
DEFAULT_UNSENT = 1

# The most ids one alarm line lists. The count is always the full one.
MAX_IDS = 20


def _ids(values: list) -> str:
    shown = ", ".join(str(value) for value in values[:MAX_IDS])
    return shown + (f" and {len(values) - MAX_IDS} more" if len(values) > MAX_IDS else "")


def _span(since: datetime, until: datetime) -> str:
    """The range as an alarm line says it: "24 h", "10 min"."""
    minutes = round((until - since).total_seconds() / 60)
    return f"{minutes // 60} h" if minutes % 60 == 0 and minutes >= 60 else f"{minutes} min"


def _codes(counts: dict) -> str:
    """`30007×3, 30003×1`, most frequent first; code 0 is "none"."""
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{code or 'none'}×{count}" for code, count in ordered) or "none"


class Command(BaseCommand):
    help = "Alarm on Benji SMS delivery: missing statuses, unsent replies, the cache; with --daily, rates and spend."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--daily",
            action="store_true",
            help="Run the once-a-day checks (rates, spend, on-ramp, shared marks, webhook errors).",
        )
        parser.add_argument(
            "--window-minutes",
            type=int,
            default=None,
            help="With --daily, how far back to count (default 1440, a day). Match the Scheduler interval.",
        )
        # Every-10-minutes thresholds.
        parser.add_argument("--status-grace-minutes", type=int, default=int(STATUS_GRACE.total_seconds() // 60))
        parser.add_argument("--no-status-threshold", type=int, default=DEFAULT_NO_STATUS)
        parser.add_argument("--unsent-threshold", type=int, default=DEFAULT_UNSENT)
        # Daily thresholds.
        parser.add_argument(
            "--min-sample",
            type=int,
            default=DEFAULT_MIN_SAMPLE,
            help="Texts with an outcome needed before the rate alarms can fire.",
        )
        parser.add_argument("--not-delivered-rate", type=float, default=DEFAULT_NOT_DELIVERED_RATE)
        parser.add_argument("--filtered-rate", type=float, default=DEFAULT_FILTERED_RATE)
        parser.add_argument("--segment-threshold", type=int, default=DEFAULT_SEGMENTS)
        parser.add_argument("--onramp-threshold", type=int, default=DEFAULT_ONRAMP_SENDS)
        parser.add_argument("--shared-threshold", type=int, default=DEFAULT_SHARED_MARKS)
        parser.add_argument("--webhook-error-threshold", type=int, default=DEFAULT_WEBHOOK_ERRORS)

    def handle(self, *args: Any, **options: Any) -> None:
        now = timezone.now()
        if not options["daily"]:
            self._frequent(now, options)
            return
        minutes = options["window_minutes"]
        self._daily(now - (timedelta(minutes=minutes) if minutes is not None else DAILY_WINDOW), now, options)

    def _frequent(self, now: datetime, options: dict) -> None:
        grace = timedelta(minutes=options["status_grace_minutes"])
        # Below its threshold a row is left unmarked, so it counts again next run.
        overdue = alarms.status_overdue(now, grace)

        def alarm_no_status(claimed: list[int]) -> None:
            logger.error(
                f"{ALARM_PREFIX}: %d text(s) sent with no delivery status after %d minutes. Delivery ids: %s.",
                len(claimed),
                options["status_grace_minutes"],
                _ids(claimed),
            )

        claimed = alarms.claim(alarms.NO_STATUS_MARK, overdue, now, options["no_status_threshold"], alarm_no_status)
        if claimed is not None:
            overdue = claimed

        unsent = alarms.unsent_replies(now)

        def alarm_unsent(claimed: list[int]) -> None:
            claimed_ids = set(claimed)
            rows = [row for row in unsent if row.delivery_id in claimed_ids]
            logger.error(
                f"{ALARM_PREFIX}: %d reply(ies) generated but not sent, past the unsent retry. "
                "Delivery ids: %s. Conversations: %s.",
                len(rows),
                _ids([row.delivery_id for row in rows]),
                _ids(sorted({row.conversation_id for row in rows})),
            )

        claimed = alarms.claim(
            alarms.UNSENT_MARK, [row.delivery_id for row in unsent], now, options["unsent_threshold"], alarm_unsent
        )
        if claimed is not None:
            claimed_ids = set(claimed)
            unsent = [row for row in unsent if row.delivery_id in claimed_ids]

        cache_ok = alarms.cache_answers()
        if not cache_ok:
            logger.error(
                f"{ALARM_PREFIX}: the app cache did not answer; cache-backed throttles "
                "(Save My Results) are failing open."
            )

        self.stdout.write(
            f"Benji SMS delivery: {len(overdue)} with no status, {len(unsent)} unsent past the retry, "
            f"cache {'ok' if cache_ok else 'NOT ANSWERING'} ({now:%Y-%m-%d %H:%M} UTC)."
        )

    def _daily(self, since: datetime, until: datetime, options: dict) -> None:
        outcomes = alarms.delivery_outcomes(since, until)
        sampled = outcomes.final >= options["min_sample"]
        if sampled and outcomes.not_delivered_rate >= options["not_delivered_rate"]:
            logger.error(
                f"{ALARM_PREFIX}: %d%% of texts not delivered (%d of %d) in the last %s, threshold %d%%. "
                "By error code: %s.",
                round(outcomes.not_delivered_rate * 100),
                outcomes.not_delivered,
                outcomes.final,
                _span(since, until),
                round(options["not_delivered_rate"] * 100),
                _codes(outcomes.by_error_code),
            )
        if sampled and outcomes.filtered_rate >= options["filtered_rate"]:
            filtered = {code: n for code, n in outcomes.by_error_code.items() if code in alarms.CARRIER_FILTER_CODES}
            logger.error(
                f"{ALARM_PREFIX}: %.1f%% of texts blocked by carrier filtering or registration (%d of %d) "
                "in the last %s, threshold %.1f%%. By error code: %s.",
                outcomes.filtered_rate * 100,
                outcomes.filtered,
                outcomes.final,
                _span(since, until),
                options["filtered_rate"] * 100,
                _codes(filtered),
            )

        spend = alarms.segment_spend(since, until)
        if spend.segments >= options["segment_threshold"]:
            logger.error(
                f"{ALARM_PREFIX}: %d billed segments in the last %s (%d texts uncounted), threshold %d.",
                spend.segments,
                _span(since, until),
                spend.uncounted,
                options["segment_threshold"],
            )

        onramp = alarms.onramp_sends(since, until)
        if onramp >= options["onramp_threshold"]:
            logger.error(
                f"{ALARM_PREFIX}: %d on-ramp texts sent in the last %s, threshold %d.",
                onramp,
                _span(since, until),
                options["onramp_threshold"],
            )

        shared = alarms.shared_marks(since, until)
        if shared >= options["shared_threshold"]:
            logger.error(
                f"{ALARM_PREFIX}: %d phones newly marked shared in the last %s, threshold %d.",
                shared,
                _span(since, until),
                options["shared_threshold"],
            )

        errors_text = self._webhook_errors(since, until, options)

        self.stdout.write(
            f"Benji SMS delivery, last {_span(since, until)}: {outcomes.not_delivered} of {outcomes.final} not delivered "
            f"({outcomes.filtered} filtered), {spend.segments} segments ({spend.uncounted} uncounted), "
            f"{onramp} on-ramp texts, {shared} shared marks, webhook errors {errors_text}."
        )

    def _webhook_errors(self, since: datetime, until: datetime, options: dict) -> str:
        try:
            errors = alarms.webhook_errors(since, until)
        except BenjiSmsAlertsError as exc:
            if settings.DEBUG:
                # No real account to read locally.
                return "not read (DEBUG)"
            logger.error(
                f"{ALARM_PREFIX}: could not read Twilio's error alerts: status=%s code=%s cause=%s.",
                exc.status,
                exc.code,
                exc.cause,
            )
            return "not read"
        if errors.truncated:
            logger.error(
                f"{ALARM_PREFIX}: read the limit of %d Twilio error alerts in the last %s; "
                "the webhook-error count is a floor. Check Twilio's Monitor log.",
                errors.alerts_read,
                _span(since, until),
            )
        total = sum(errors.by_code.values())
        if total >= options["webhook_error_threshold"]:
            logger.error(
                f"{ALARM_PREFIX}: Twilio reported %d webhook error(s) in the last %s, threshold %d. "
                "By error code: %s.",
                total,
                _span(since, until),
                options["webhook_error_threshold"],
                _codes(errors.by_code),
            )
        return f"{total} ({_codes(errors.by_code)})" + (" (read limit reached)" if errors.truncated else "")
