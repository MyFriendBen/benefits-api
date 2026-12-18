"""The retry of stored-but-unsent Benji SMS replies (MFB-2648).

MFB-1916 proposal v3, decision 5: "a reply stored with no outbound SID is a retryable
state". The turn's own two attempts cover most failures; this covers what they leave:

- a reply the gates refused (the flag or the kill switch off for a moment);
- a job lost before it sent anything (a worker killed, a broker restart, a hard time
  limit, a dead letter that could not be written);
- a text whose outcome stayed unknown (marked, no SID) after the job's own retries:
  owed, and resent (MFB-3025, benji_sms_turn.py, AT LEAST ONCE);
- a long reply whose later parts are still owed after a job failed between two parts.

A newer text in the conversation does not wait for this: its turn sends the latest
earlier reply's owed texts first, whatever their age (benji_sms_turn.py, EARLIER REPLY
OWED, MFB-3026), unless that reply's own run held it then, or it is not the latest
earlier reply. RETRY_WINDOW still bounds those, and replies with no newer text.

`retry_unsent` queues the turn of each such inbound again, and the rerun picks up where
the stored rows say: it replays the stored exchange from ai-service by
`client_message_id` (no second completion) and sends what is owed, under the turn's
at-least-once rules. With the first text out, the rerun queues the job for the next later
part, which queues the rest one by one. Run by Heroku Scheduler (`manage.py retry_benji_sms_unsent`).

What it leaves alone:
- an inbound that got the apology: a turn that failed for good was answered by it, and
  "sorry" followed by the answer is worse than either (benji_sms_turn.py, FAILURE AND
  REDACTION);
- the rest of a reply a STOP ended between two parts, even after a START;
- replies claimed less than RETRY_AFTER ago, whose job may still be running or retrying,
  and more than RETRY_WINDOW ago, which would arrive too late to read as an answer.
  Inside the window an inbound is queued again on every run until it is out, ends or
  gets its apology; the turn's locks and marks make each rerun safe.
- bindings no longer active, and bindings whose channel is off (the kill switch, or
  the flag off for the white label). A rerun would stop before sending (`channel_off`),
  so queueing it would only add work, and with no worker running (production before
  launch) a backlog that trips the broker's depth alarm. Such a reply is picked up by
  the first run after the channel is back, if it is still inside the window. The turn
  checks the rest (a revoked phone) and checks the channel again.
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

from django.utils import timezone

from screener.models import AssistantConversationStatus, BenjiSmsDelivery, BenjiSmsDeliveryKind
from screener.tasks import enqueue_turn

from .benji_sms import channel_enabled, outbound_enabled
from .benji_sms_turn import _next_part, _parts

logger = logging.getLogger(__name__)

# Past the longest a turn's job is likely still at work on its reply (screener/tasks.py):
# two attempts of up to 125 s and the retry's wait (up to 45 s), a redelivery after the
# broker's 300 s visibility timeout, and the redelivered run with a wait for a free child,
# about 680 s in all. A long reply's later parts are jobs of their own (MFB-2747), and a
# chain of them slowed by retries can run past this. A rerun queued sooner is still safe:
# the per-inbound lock and the send marks absorb it, and each part still goes out once,
# though a part job that finds the inbound held on both attempts is dead-lettered (an
# alarm for a reply that went out). This keeps it from being routine.
RETRY_AFTER = timedelta(minutes=12)
# An answer that arrives more than an hour after the question no longer reads as one.
RETRY_WINDOW = timedelta(hours=1)


def unsent_inbounds(now: Optional[datetime] = None) -> list[tuple[str, str]]:
    """(conversation id, inbound SID) for each reply owed a send: stored with no text
    out, or out with later parts still to go; only where the channel is on."""
    if not outbound_enabled():
        return []
    now = now or timezone.now()
    owed = owed_replies(created_at__gte=now - RETRY_WINDOW, created_at__lte=now - RETRY_AFTER)
    channel_on: dict[int, bool] = {}
    inbounds = []
    for reply in owed:
        white_label = reply.binding.white_label
        if white_label.pk not in channel_on:
            channel_on[white_label.pk] = channel_enabled(white_label)
        if channel_on[white_label.pk]:
            inbounds.append((str(reply.binding.conversation_id), reply.inbound_sid))
    return inbounds


def owed_replies(**filters: object) -> list[BenjiSmsDelivery]:
    """The reply rows owed a send, among those `filters` select (a `created_at` range, and
    the like): stored with no text out,
    or out with later parts still to go and no STOP since its first text (a START after
    the STOP does not bring the rest back, as in the turn); on an active binding, with no
    apology.

    The retry asks about the window it still retries. The "generated but not sent" alarm
    (benji_sms_alarms.py) asks about the replies that have just left it."""
    apologized = BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED, inbound_sid__isnull=False).values(
        "inbound_sid"
    )
    replies = (
        BenjiSmsDelivery.objects.filter(
            kind=BenjiSmsDeliveryKind.REPLY,
            binding__status=AssistantConversationStatus.ACTIVE,
            **filters,
        )
        .exclude(inbound_sid__in=apologized)
        .select_related("message", "binding__white_label")
        .order_by("created_at")
    )
    replies = list(replies)
    # Every later part of every reply in the window, in one query.
    later: dict[str, dict[int, Optional[str]]] = {}
    for inbound_sid, part, outbound_sid in BenjiSmsDelivery.objects.filter(
        kind=BenjiSmsDeliveryKind.REMAINDER, inbound_sid__in=[reply.inbound_sid for reply in replies]
    ).values_list("inbound_sid", "part", "outbound_sid"):
        later.setdefault(inbound_sid, {})[part] = outbound_sid
    owed = []
    for reply in replies:
        if not reply.outbound_sid and reply.stopped_at is None:
            # Never sent, or its outcome unknown (marked, no SID): owed either way. Not a
            # reply a STOP ended after a text that may have gone out.
            owed.append(reply)
        elif (
            reply.outbound_sid
            and reply.part is not None
            and reply.stopped_at is None
            and _later_parts_owed(reply, later.get(reply.inbound_sid, {}))
        ):
            owed.append(reply)
    return owed


def _later_parts_owed(reply: BenjiSmsDelivery, sids: dict[int, Optional[str]]) -> bool:
    """Whether a reply whose first text is out still has a later part to send, given its
    later parts' SIDs by part number. A part whose outcome was unknown (marked, no SID)
    is owed, as in the turn."""
    return _next_part(len(_parts(reply.message.text)), sids) is not None


def retry_unsent(now: Optional[datetime] = None) -> int:
    """Queue the turn of every inbound whose reply is owed a send. Returns how many were
    queued. A failure to queue one is logged and the rest still go."""
    queued = 0
    failed = 0
    for conversation_id, inbound_sid in unsent_inbounds(now):
        try:
            enqueue_turn(conversation_id, inbound_sid)
        except Exception as exc:
            failed += 1
            # Class and ids only: the SID resolves to the number at Twilio.
            logger.error(
                "Benji SMS unsent retry: could not queue conversation %s (%s).", conversation_id, type(exc).__name__
            )
            continue
        queued += 1
    if queued or failed:
        # WARNING: each one is a reply that something stopped, worth seeing in the logs.
        logger.warning("Benji SMS unsent retry: queued %d stored replies again (%d failed to queue).", queued, failed)
    return queued
