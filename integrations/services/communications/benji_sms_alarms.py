"""What the Benji SMS delivery alarms count (MFB-2441; proposal v3, decisions 5 and 10).

Each function answers one question about a time range, from the delivery rows, the
phone rows, the app cache or Twilio's alert log. `manage.py check_benji_sms_delivery`
asks them on a schedule and turns the answers into alarm lines; the thresholds live
there.

IDS, COUNTS AND ERROR CODES ONLY. Nothing here returns a message body, a phone number, a
phone hash or a Twilio SID (a SID resolves to the number at Twilio). Delivery rows and
conversations are named by their database ids, which trace an alarm to the admin and
the transcript without identifying anyone.

PER-ROW ALARMS ARE MARKED, NOT WINDOWED. A text with no status and a reply left unsent
alarm once each: a run looks back ALARM_LOOKBACK for rows past their deadline that have
not alarmed yet, and marks the ones it alarms on (`claim`). Heroku Scheduler is
best-effort, so a run that starts late or not at all leaves nothing uncovered, and two
runs never alarm on the same row.

The daily counts are over ranges, half-open [since, until).
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.urls import NoReverseMatch, reverse

from screener.models import (
    BENJI_SMS_FINAL_STATUSES,
    BENJI_SMS_NOT_DELIVERED,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsPhone,
)

from .benji_sms import WebhookErrors, webhook_error_counts
from .benji_sms_unsent import RETRY_AFTER, RETRY_WINDOW, owed_replies

# Twilio error codes that mean a carrier, or Twilio on a carrier's rules, blocked the
# text rather than the phone being unreachable: 30007 carrier filtering ("flagged as
# objectionable"), 30032 a toll-free number not verified, 30034 a 10DLC number not
# registered to an approved campaign. Each is a sender or content problem on our side.
CARRIER_FILTER_CODES = frozenset({30007, 30032, 30034})

# The URL names of every webhook Twilio posts to for Benji SMS. Twilio's error alerts
# for any of them count towards the webhook-error alarm.
WEBHOOK_URL_NAMES = ("benji-sms-inbound", "benji-sms-inbound-fallback", "benji-sms-status")

CACHE_PROBE_KEY = "benji_sms:alarm_cache_probe"

# How far back the per-row alarms look for rows that have not alarmed yet. A row older
# than this is left alone: an outage of the Scheduler that long is its own problem, and
# rows with no binding are purged after a day anyway.
ALARM_LOOKBACK = timedelta(hours=24)

NO_STATUS_MARK = "no_status_alarmed_at"
UNSENT_MARK = "unsent_alarmed_at"


def status_overdue(now: datetime, grace: timedelta) -> list[int]:
    """Delivery rows whose text went out (an outbound SID) and that still have no status
    `grace` after it was sent, and have not alarmed for it (NO_STATUS_MARK).

    Twilio posts `sent` within seconds of a send, so none at all means the callback is
    not reaching us: a send without the callback URL, a refused signature, a route
    that fails. Ids, oldest first.
    """
    return list(
        BenjiSmsDelivery.objects.filter(
            outbound_sid__isnull=False,
            delivery_status__isnull=True,
            no_status_alarmed_at__isnull=True,
            sent_at__gte=now - grace - ALARM_LOOKBACK,
            sent_at__lt=now - grace,
        )
        .order_by("sent_at", "pk")
        .values_list("pk", flat=True)
    )


def claim(
    mark: str, delivery_ids: list[int], now: datetime, threshold: int, alarm: Callable[[list[int]], None]
) -> Optional[list[int]]:
    """Alarm on these rows and mark them, if at least `threshold` of them can be claimed:
    those not marked already and not locked by someone else (another run, a status
    callback, a turn), which are skipped rather than waited for. Returns the rows marked,
    or None, marking nothing, when too few could be claimed: they stay open for the next
    run.

    Once the rows are locked, each is checked again against its alarm's condition
    (`_STILL_DUE`), so a status callback or a send that committed after the caller's
    query does not alarm.

    `alarm` is called with the claimed ids inside the transaction, before the marks
    commit, so a row is never marked without its alarm line. If the commit then fails,
    the next run alarms on it again: at least once, never zero times."""
    with transaction.atomic():
        locked = list(
            BenjiSmsDelivery.objects.select_for_update(skip_locked=True)
            .filter(pk__in=delivery_ids, **{f"{mark}__isnull": True})
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        claimed = _STILL_DUE[mark](locked)
        if len(claimed) < threshold:
            return None
        BenjiSmsDelivery.objects.filter(pk__in=claimed).update(**{mark: now})
        alarm(claimed)
    return claimed


def _still_without_status(delivery_ids: list[int]) -> list[int]:
    return list(
        BenjiSmsDelivery.objects.filter(pk__in=delivery_ids, delivery_status__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _still_unsent(delivery_ids: list[int]) -> list[int]:
    owed = {row.pk for row in owed_replies(pk__in=delivery_ids)}
    return [pk for pk in delivery_ids if pk in owed]


_STILL_DUE: dict[str, Callable[[list[int]], list[int]]] = {
    NO_STATUS_MARK: _still_without_status,
    UNSENT_MARK: _still_unsent,
}


@dataclass(frozen=True)
class UnsentReply:
    delivery_id: int
    conversation_id: str


# How old a reply is when it becomes the "generated but not sent" alarm: past the unsent
# retry's window, plus the time the turn the retry last queued may still be at work.
UNSENT_DEADLINE = RETRY_WINDOW + RETRY_AFTER


def unsent_replies(now: datetime) -> list[UnsentReply]:
    """Replies generated and stored but never sent in full, older than UNSENT_DEADLINE,
    that have not alarmed for it (UNSENT_MARK).

    The retry (benji_sms_unsent.py) keeps queueing such a reply for an hour, and the
    last turn it queues can take up to RETRY_AFTER to finish; a reply still owed after
    that reaches the person only ahead of the answer to their next text, if it is still
    the conversation's latest reply (MFB-3026). Same rules as the retry, so a reply the retry leaves
    alone on purpose (a closed binding, one that got the apology, one a STOP ended) is
    not an alarm either. A text whose outcome stayed unknown is owed (MFB-3025), so it
    is one. A reply the retry held because the channel was off is
    one: the person got no answer.
    """
    rows = owed_replies(
        created_at__gte=now - UNSENT_DEADLINE - ALARM_LOOKBACK,
        created_at__lt=now - UNSENT_DEADLINE,
        unsent_alarmed_at__isnull=True,
    )
    return [UnsentReply(delivery_id=row.pk, conversation_id=str(row.binding.conversation_id)) for row in rows]


def cache_answers() -> bool:
    """Whether the app cache stores and returns a value right now.

    The cache swallows its own errors (IGNORE_EXCEPTIONS), so an outage reads as a miss
    and the cache-backed throttles on Save My Results (MFB-2437) let every request
    through. A value written and not read back is that outage.
    """
    token = uuid.uuid4().hex
    try:
        cache.set(CACHE_PROBE_KEY, token, timeout=60)
        return cache.get(CACHE_PROBE_KEY) == token
    except Exception:
        return False


@dataclass(frozen=True)
class DeliveryOutcomes:
    """Texts sent in a range that have an outcome, and what it was."""

    # Texts with a final status: delivered, read, undelivered, failed, canceled.
    final: int = 0
    # Of those, undelivered or failed.
    not_delivered: int = 0
    # Of those, blocked by a carrier or for registration (CARRIER_FILTER_CODES).
    filtered: int = 0
    # Undelivered and failed texts by Twilio error code (0 when Twilio gave none).
    by_error_code: Counter = field(default_factory=Counter)

    @property
    def not_delivered_rate(self) -> float:
        return self.not_delivered / self.final if self.final else 0.0

    @property
    def filtered_rate(self) -> float:
        return self.filtered / self.final if self.final else 0.0


def delivery_outcomes(since: datetime, until: datetime) -> DeliveryOutcomes:
    """The outcomes Twilio reported in [since, until), whenever the texts were sent.

    Chosen by when the outcome arrived (`status_at`), not when the text went out, so
    each outcome is counted once, by the run whose range it arrived in: a text sent just
    before one run whose `undelivered` comes in after it counts in the next. A text
    still `sent` (no carrier report yet) neither helps nor hurts the rate.
    """
    rows = BenjiSmsDelivery.objects.filter(
        outbound_sid__isnull=False,
        status_at__gte=since,
        status_at__lt=until,
        delivery_status__in=BENJI_SMS_FINAL_STATUSES,
    ).values_list("delivery_status", "delivery_error_code")
    final = 0
    by_error_code: Counter = Counter()
    for status, error_code in rows:
        final += 1
        if status in BENJI_SMS_NOT_DELIVERED:
            by_error_code[error_code or 0] += 1
    filtered = sum(count for code, count in by_error_code.items() if code in CARRIER_FILTER_CODES)
    return DeliveryOutcomes(
        final=final,
        not_delivered=sum(by_error_code.values()),
        filtered=filtered,
        by_error_code=by_error_code,
    )


@dataclass(frozen=True)
class SegmentSpend:
    # Billed segments Twilio reported for the texts sent in the range.
    segments: int
    # Texts sent in the range with no count from Twilio, not in `segments`.
    uncounted: int


def segment_spend(since: datetime, until: datetime) -> SegmentSpend:
    """Billed segments for every Benji text sent in [since, until), all kinds."""
    # One statement, so a callback recording a count mid-check cannot drop a text from
    # both figures.
    figures = BenjiSmsDelivery.objects.filter(
        outbound_sid__isnull=False, sent_at__gte=since, sent_at__lt=until
    ).aggregate(total=Sum("segments"), uncounted=Count("pk", filter=Q(segments__isnull=True)))
    return SegmentSpend(segments=int(figures["total"] or 0), uncounted=figures["uncounted"])


def onramp_sends(since: datetime, until: datetime) -> int:
    """On-ramp texts sent in [since, until) (MFB-2438)."""
    return BenjiSmsDelivery.objects.filter(
        kind=BenjiSmsDeliveryKind.ONRAMP, outbound_sid__isnull=False, sent_at__gte=since, sent_at__lt=until
    ).count()


def shared_marks(since: datetime, until: datetime) -> int:
    """Phones newly marked shared in [since, until) (`BenjiSmsPhone.mark_shared`)."""
    return BenjiSmsPhone.objects.filter(shared_at__gte=since, shared_at__lt=until).count()


def webhook_paths() -> frozenset[str]:
    """The paths of the Benji SMS webhooks, as Twilio's alerts give them."""
    paths = set()
    for name in WEBHOOK_URL_NAMES:
        try:
            paths.add(reverse(name))
        except NoReverseMatch:
            continue
    return frozenset(paths)


def webhook_errors(since: datetime, until: datetime) -> WebhookErrors:
    """Twilio's error alerts for posts to our webhooks in [since, until), by error code.
    Raises `benji_sms.BenjiSmsAlertsError` when Twilio cannot be read."""
    return webhook_error_counts(since, until, webhook_paths())
