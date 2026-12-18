"""One Benji SMS turn: the worker's answer to one inbound text (MFB-2440).

Design: MFB-1916 proposal v3, decisions 3, 5 and 6. Runs inside the
`screener.benji_sms_turn` job (screener/tasks.py), which owns retries and dead letters.
The inbound webhook (benji_sms_inbound.py) decided the text deserves a model turn and
queued it with two ids: the conversation and the inbound MessageSid.

IN ORDER
1. Load the conversation and its binding. Stop if the binding has ended, the phone was
   revoked, or the channel was switched off since the text was queued.
2. If this inbound's reply is already out (a replayed or redelivered job), queue the
   next of its later parts still owed, and stop.
3. Read the text and its `From` back from Twilio (`read_inbound`). Neither is in the
   job payload, and neither is written to our database by this module.
4. Post the text to ai-service with `channel: sms` and the inbound SID as
   `client_message_id`. A second post of the same SID returns the stored exchange
   instead of generating a new reply.
5. Send what the conversation's latest earlier reply still owes, whatever its age
   (EARLIER REPLY OWED, MFB-3026).
6. Claim the reply's delivery row (one per inbound, enforced by the database).
7. First reply in the conversation: send the AI disclosure first, as its own text.
8. Send the reply's first text to the inbound's `From` and store its outbound SID. Each
   later text goes out in a job of its own (`send_reply_part`).

LONG REPLIES (MFB-2646, MFB-2747; MFB-1916 proposal v3, decision 6) go out whole, in as
many texts of at most REPLY_CAP characters as they need, with no cap on how many.
`split_all` cuts them at sentence ends, never inside a link, a phone number, an email or
a navigator block. The reply's row is part 1; each later part has a REMAINDER row of its
own, numbered, so each text has its own SID and delivery status.

The turn sends part 1 only. Each later part goes out in a job of its own
(`screener.benji_sms_reply_part`, `send_reply_part`), which sends the first part still
owed and queues the next, so no reply is long enough to run one job out of time. A part
job runs the turn's checks before its text: the per-inbound lock, the binding (a STOP
between two parts ends the reply there, for good: a START after it does not bring the
rest back, `_reply_stopped`) and the conversation's answer lock. The next job
is queued only once both locks are let go, so it never finds them held by the run that
queued it. A part job that fails retries its own part; the parts before it are out and
are not sent again.

EARLIER REPLY OWED (MFB-3026). A reply's texts still owed after a failed send would
otherwise wait for the unsent retry, 12 to 60 minutes, and could land after the answer
to the person's next text. So a turn, before it sends its own reply, sends what the
conversation's latest earlier reply still owes, to this inbound's `From`, whatever its
age: the new text shows the person is there, and it is still their answer. That is the
reply's first text if it is not out (never sent, or its outcome unknown), then each
later part not out, in order, under that reply's per-inbound lock and the answer lock,
with every check and mark its own sends have. Not a reply a STOP ended (`stopped_at`),
nor one that got the apology. It runs after the model call, so a text that revokes
consent in words sends nothing more. A run of that reply that holds its inbound for more
than EARLIER_REPLY_WAIT_SECONDS is sending it now, and the turn answers without it; past
EARLIER_REPLY_SEND_SECONDS of sends, the turn queues that reply's part job for the rest
(a first text still owed waits for its own retries or the next text) and answers. A
failure a retry can fix fails the turn, as its own sends do; any other is logged and the
turn answers (not the soft time limit, nor a lost database connection). Once it has held
that inbound's lock, the turn queues its redaction too. Only the latest earlier reply is looked at: an older one still owed is the
unsent retry's, inside its window.

Twilio does not promise that separate texts arrive in the order sent; each part is sent
only once Twilio has accepted the one before, which is the most the API offers. A reply's
texts are sent one at a time under the conversation's answer lock
(`_one_answer_at_a_time`), but the lock is let go between two parts, each in its own job.

THE DISCLOSURE goes out once per conversation (`benji_sms_delivery_one_disclosure_per_
binding`; a conversation has one binding for good), before the first reply. It is
claimed and marked in one insert, so two runs never send it at once; one whose outcome is
unknown is sent again (AT LEAST ONCE). Two first texts answered at
once can race, and the loser's reply may then reach the phone before the winner's
disclosure: the database decides who sends it, not the order the texts arrive in.

CONTEXT. The turn does not refresh the conversation's context: ai-service answers from
the snapshot stored when the conversation was opened, which the on-ramp builds from what
the results page showed. Refreshing here could only use `_build_context`'s server-side
fallback, which drops the page's own filters (legal status, mutual exclusions, per-member
insurance) and so could name programs the household never saw; and ai-service's start
call, the only refresh it offers, creates a conversation when the binding has just
ended, which then blocks START from resuming the real one. How the SMS context follows
later edits to the household's answers is for the on-ramp (MFB-2438). ai-service adds
the screen's web turns to the prompt on every turn itself (MFB-2432).

REVOCATION (MFB-2647). When the response's `intents.revocation` is true, the turn drops
the reply (stored, never sent, no delivery row, no disclosure), revokes the number and
closes the conversation as a STOP keyword does, and sends only the fixed STOP
confirmation (`_honor_revocation`).

FAILURE AND REDACTION (MFB-2648; MFB-1916 proposal v3, decision 5).
- A turn that fails for good is answered with the fixed apology and the results link
  (`apologize`, queued by the job's dead letter), unless some of its reply went out or
  may have. The apology is the inbound's one fixed reply, and an inbound that has one is
  finished: no later run sends its reply (`outcome=fixed_reply`), so the person never
  gets "sorry" and then the answer.
- A reply stored with no outbound SID, and a long reply's later parts still owed, are
  retryable and never lost: `benji_sms_unsent.retry_unsent`, run by Heroku Scheduler,
  queues their turn again. The rerun replays the stored exchange from ai-service, resends
  a first text whose outcome is unknown from the stored message, or, with the first text
  out, queues the next part owed.
- Once a turn has finished with its text, the inbound body is blanked at Twilio (a
  `screener.benji_sms_redact_inbound` job). Redaction keeps the envelope, so a rerun still
  reads `From`; a rerun that finds the body blank and no reply stored has nothing to
  answer (`outcome=no_text`).

ONE RUN AT A TIME per inbound SID (`_one_run_per_inbound`): a second post of the same
text queues a second job, and the one that finds the SID taken stops before calling
ai-service. A newer text's turn sending this inbound's owed texts holds it too (EARLIER
REPLY OWED), and sends what is owed.

RETRIES. Failures worth another attempt raise `TransientTurnError`. On the message call
that is `AiServiceMayStillBeWorking`, whose retry waits until ai-service must have
finished the first call (screener/tasks.py, AI_SERVICE_BUSY_SECONDS). Anything else
fails the job at once and dead-letters it, including a context ai-service cannot read.

AT LEAST ONCE for the reply's texts and the disclosure (MFB-3025). Every text's row is
marked `sent_at` (no SID) and committed before the request goes to Twilio, and the mark
is taken off only where nothing can have left. A mark with no SID means the outcome is
unknown: a Twilio timeout, the soft time limit during the send, a worker killed
mid-send, a failed SID write. Such a text is owed, and sent again: the job retries
(`SendOutcomeUnknown`), and a later run (a replayed job, the unsent retry) resends it,
logging `may have gone out; resending` at WARNING. A text can so arrive twice, which is
better than a person left with half an answer. Fixed replies (the STOP confirmation,
the apology) stay at most once: a second "sorry" is worse than none. The reply's row
exists before its send (it ties the inbound to the message) and is marked by an update;
the disclosure's and a later part's rows are created marked, and deleted if nothing
left. A resend of the reply's first text that fails with nothing out keeps its mark, as
an earlier attempt may have gone out. A part whose send failed is sent again by its
job's retry, and the parts before it are not. A part job that fails for good (a
database error, both attempts failed) keeps its part and the ones after it owed: the
unsent retry (`benji_sms_unsent`) queues the turn again, which queues the part job
again. No apology follows a reply that is partly out, or may be. A reply a STOP ended
(`stopped_at`) is never resent, whatever its marks.

NOTHING HERE LOGS OR RAISES the number, the text, the reply or the SID. Log lines and
errors carry the outcome, ids that resolve to nothing at Twilio, and status codes.
"""

import enum
import hashlib
import logging
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional, Union

import requests
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import IntegrityError, InterfaceError, OperationalError, connection, transaction
from django.utils import timezone

from screener.assistant import AI_SERVICE_WORKER_TIMEOUT, ai_service_request
from screener.models import (
    AssistantChannel,
    AssistantConversation,
    AssistantConversationStatus,
    BenjiSmsBinding,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
)
from screener.tasks import AiServiceMayStillBeWorking, TransientTurnError, enqueue_redaction, enqueue_reply_part

from .benji_sms import (
    TWILIO_OPTED_OUT,
    BenjiSmsDeliveryUnknown,
    BenjiSmsReadError,
    BenjiSmsSendError,
    InboundMessage,
    SentText,
    channel_enabled,
    read_inbound,
    send_screen_sms,
    status_callback_url,
)
from .benji_sms_replies import APOLOGY, DISCLOSURE, STOP, reply_text
from .benji_sms_split import split_all

logger = logging.getLogger(__name__)

SMS_CHANNEL = AssistantChannel.SMS.value
# The most characters one text of a reply carries (MFB-1916 proposal v3, decision 6).
# Three billed segments in plain ASCII, up to seven with accented letters (every send asks
# Twilio to swap curly punctuation for plain, MFB-3028); the cap is about readable texts,
# not the bill.
REPLY_CAP = 450
# ai-service's answer to a message for a conversation that is no longer active.
CONVERSATION_CLOSED = "conversation_closed"
# ai-service's 502 when the conversation's stored context snapshot does not parse.
CONTEXT_UNREADABLE = "context_unreadable"
# Namespace for the per-inbound advisory lock (`_one_run_per_inbound`), so its keys
# cannot collide with any other advisory lock in the database.
_TURN_LOCK_NAMESPACE = b"benji_sms_turn:"
# Namespace for the per-conversation answer lock (`_one_answer_at_a_time`).
_ANSWER_LOCK_NAMESPACE = b"benji_sms_answer:"
# How long a text waits for another in the same conversation to finish sending: the
# disclosure and a reply's first text, or one later part, usually a second. Past it, the job's retry
# tries again; a reply that waits out both attempts (Twilio slow for a while) stays
# claimed and unsent, and the job's failure sends the apology instead (`apologize`). A
# part job that waits out both is dead-lettered with no apology; its part stays owed.
ANSWER_LOCK_WAIT_SECONDS = 12
# How long a turn waits for the run of an earlier reply (its part job, or a rerun of its
# turn) to let go of that reply's inbound before sending what it owes (MFB-3026). That
# run holds it for about a second per text; one that holds it longer is at work on it,
# so the turn answers without waiting more.
EARLIER_REPLY_WAIT_SECONDS = 5
# A turn starts no send of an earlier reply's owed texts after this long (a text usually
# takes well under a second), so the turn stays inside its time limit (screener/tasks.py).
# The rest go out in that reply's own part job.
EARLIER_REPLY_SEND_SECONDS = 5
# How often a wait for an inbound's lock looks again.
_LOCK_POLL_SECONDS = 0.25
# Postgres's lock_not_available: the wait ran out.
LOCK_NOT_AVAILABLE = "55P03"


class SendOutcomeUnknown(TransientTurnError):
    """A reply's text, or the disclosure, may have gone out: Twilio timed out, or the
    job's time ran out during the send. Its mark stays, the text is owed, and the job's
    retry sends it again (AT LEAST ONCE). Its own class so a dead letter says which."""


class TurnOutcome(str, enum.Enum):
    """How a turn ended without an error. One is logged per turn."""

    SENT = "sent"
    # This inbound's reply is already out, every part of it: a replayed job.
    ALREADY_SENT = "already_sent"
    # The reply's first text was already out and a later part was still owed: the turn
    # queued its job (a replayed job, or the unsent retry).
    RESUMED = "resumed"
    # The reply's first text may have gone out (marked, no SID), so the apology does not
    # follow it; or a part job found it so and left it to the turn, which resends it.
    MAYBE_SENT = "maybe_sent"
    # The conversation was deleted while the text was queued (a deletion request).
    GONE = "gone"
    # The binding closed or expired, ai-service found the conversation closed, or a STOP
    # ended the reply between two parts (`stopped_at`, even after a START).
    ENDED = "ended"
    REVOKED = "revoked"
    # The model flagged the text as a revocation (`intents.revocation`): the number is now
    # revoked and its conversation closed, and the reply was dropped (MFB-2647).
    REVOCATION = "revocation"
    CHANNEL_OFF = "channel_off"
    # Another run of the same inbound holds it (a second post of the text queued a second
    # job). That run answers it; this one stops before paying for a reply.
    IN_PROGRESS = "in_progress"
    # send_screen_sms refused (kill switch, flag, DEBUG or credentials). The reply is
    # stored and its row stays unsent; send_screen_sms logs the reason.
    REFUSED = "refused"
    # The apology job sent the apology (MFB-2648), or may have.
    APOLOGIZED = "apologized"
    # The inbound already has its one fixed reply: the apology after a run that failed for
    # good (MFB-2648), or a revocation's STOP confirmation. Its reply is never sent.
    FIXED_REPLY = "fixed_reply"
    # The text is blank at Twilio and no reply is stored for it: an earlier run finished
    # with it and redacted it (MFB-2648), or the person sent nothing. Nothing to answer.
    NO_TEXT = "no_text"


class AnswerLockBusy(TransientTurnError):
    """The wait for another reply in the conversation to finish sending ran out."""


class BenjiSmsTurnError(Exception):
    """A turn that another attempt would not fix: a bug or a broken setup. Fails the job
    at once. Its message is ids and status codes only."""


def run_turn(conversation_id: str, message_sid: str) -> TurnOutcome:
    """Answer one inbound text. Safe to run more than once for the same text."""
    outcome = _run(conversation_id, message_sid)
    # INFO: this logger has its own handler (settings.LOGGING).
    logger.info("Benji SMS turn: outcome=%s conversation=%s", outcome.value, conversation_id)
    if outcome is not TurnOutcome.IN_PROGRESS:
        # The turn is done with the text: whatever it ended in, ai-service has the
        # exchange or will never need it. Only a run that holds the text keeps it.
        # A part job reads only the envelope (`From`), which redaction keeps.
        _redact_later(message_sid, None if outcome is TurnOutcome.GONE else conversation_id)
    if outcome in (TurnOutcome.SENT, TurnOutcome.RESUMED):
        # Outside the locks, so the part job never finds them held by this run.
        _queue_next_part(conversation_id, message_sid)
    return outcome


def send_reply_part(conversation_id: str, message_sid: str) -> TurnOutcome:
    """Send the first later part of an inbound's reply still owed, then queue the job for
    the next (LONG REPLIES). Run by the `screener.benji_sms_reply_part` job, which the
    turn queues once the reply's first text is out. Safe to run more than once: a part
    already out is never sent again, and a run with nothing owed queues nothing."""
    outcome = _run_part(conversation_id, message_sid)
    logger.info("Benji SMS reply part: outcome=%s conversation=%s", outcome.value, conversation_id)
    if outcome in (TurnOutcome.SENT, TurnOutcome.ALREADY_SENT):
        # ALREADY_SENT too: a part found claimed by another run may still have parts
        # owed after it. `_queue_next_part` queues only if one is.
        _queue_next_part(conversation_id, message_sid)
    return outcome


def _queue_next_part(conversation_id: str, message_sid: str) -> None:
    """Queue the part job if the inbound's reply still has a later part to send.

    A failure to queue raises `TransientTurnError`, for the job that sent the text before
    it to retry, if it has an attempt left. A turn's retry finds its text out and queues
    the part again; a part job's retry sends the owed part itself and queues the one after.
    With no attempt left, the job dead-letters (the alarm; no apology, as the reply is
    partly out) and the part stays owed for the unsent retry (`benji_sms_unsent`)."""
    try:
        if _next_part_owed(message_sid) is None:
            return
        enqueue_reply_part(conversation_id, message_sid)
    except Exception as exc:
        raise TransientTurnError(f"The next part of a reply could not be queued ({type(exc).__name__}).") from None


def _redact_later(message_sid: str, conversation_id: Optional[str]) -> None:
    """Queue the redaction of the inbound body at Twilio. A failure to queue is logged,
    not raised: the reply already went (or never will), and failing the job now would
    dead-letter a finished turn and send it the apology."""
    try:
        enqueue_redaction(message_sid, conversation_id)
    except Exception as exc:
        logger.error(
            "Benji SMS turn: the inbound's redaction could not be queued (%s; conversation %s).",
            type(exc).__name__,
            conversation_id,
        )


def _run(conversation_id: str, message_sid: str) -> TurnOutcome:
    binding = _binding(conversation_id)
    if binding is None:
        return TurnOutcome.GONE
    with _one_run_per_inbound(message_sid) as held:
        if not held:
            return TurnOutcome.IN_PROGRESS
        return _run_held(binding, conversation_id, message_sid)


def _binding(conversation_id: str) -> Optional[BenjiSmsBinding]:
    """The conversation's binding, or None when the conversation was deleted while the
    job waited (a deletion request)."""
    binding = (
        BenjiSmsBinding.objects.select_related("phone", "white_label", "conversation")
        .filter(conversation_id=conversation_id)
        .first()
    )
    if binding is None and AssistantConversation.objects.filter(pk=conversation_id).exists():
        # The webhook queues only bound SMS conversations, and a binding is never
        # deleted without its conversation.
        raise BenjiSmsTurnError(f"Conversation {conversation_id} has no SMS binding.")
    return binding


@contextmanager
def _one_run_per_inbound(message_sid: str, wait_seconds: float = 0) -> Iterator[bool]:
    """Let one run of a given inbound reach ai-service at a time. Yields whether this run
    may go ahead, after looking again for up to `wait_seconds` if the lock is held.

    Twilio can post one text twice, and the webhook queues a turn for each post, so two
    jobs for one SID can run at once. Without this, both would post the same
    `client_message_id` before either exchange is stored, and ai-service would generate
    (and bill) two replies. A Postgres session-level advisory lock, not a transaction, so
    nothing is held open across the ai-service and Twilio calls. A run that finds it held
    stops: the holder answers the text, or fails it into its own retry or dead letter.
    """
    key = _lock_key(_TURN_LOCK_NAMESPACE, message_sid)
    # Looked for again rather than waited on, so two waits can never deadlock.
    deadline = time.monotonic() + wait_seconds
    while True:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
            held = bool(cursor.fetchone()[0])
        if held or time.monotonic() >= deadline:
            break
        time.sleep(_LOCK_POLL_SECONDS)
    try:
        yield held
    finally:
        if held:
            _unlock(key)


@contextmanager
def _one_answer_at_a_time(binding: BenjiSmsBinding) -> Iterator[None]:
    """Hold the conversation's answer lock while a text is sent: the disclosure and a
    reply's first text, or one later part of a reply (`send_reply_part`).

    Two texts from the person, answered at once, are different inbounds, which the
    per-inbound lock does not serialize. Without this, their two replies' texts could go
    out at the same moment. A text waits, up to ANSWER_LOCK_WAIT_SECONDS, for the one
    before to finish. The lock is let go between two parts of a reply, each sent by its
    own job. Session-level, like `_one_run_per_inbound`, so no transaction stays
    open across the sends. A wait that runs out is retried by the job.
    """
    key = _lock_key(_ANSWER_LOCK_NAMESPACE, str(binding.pk))
    try:
        # A transaction only to scope the wait: `lock_timeout` set for it alone ends with
        # it, while the session-level lock outlives it.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [f"{ANSWER_LOCK_WAIT_SECONDS}s"])
            cursor.execute("SELECT pg_advisory_lock(%s)", [key])
    except OperationalError as exc:
        if _sqlstate(exc) != LOCK_NOT_AVAILABLE:
            raise
        raise AnswerLockBusy("Another answer in this conversation is still being sent.") from None
    try:
        yield
    finally:
        _unlock(key)


def _sqlstate(exc: Exception) -> Optional[str]:
    """The Postgres error code behind a Django database error, if any."""
    cause = exc.__cause__
    return getattr(cause, "pgcode", None) or getattr(cause, "sqlstate", None)


def _lock_key(namespace: bytes, value: str) -> int:
    """A bigint advisory-lock key for `value`, which no other namespace's keys collide with."""
    digest = hashlib.sha256(namespace + value.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _unlock(key: int) -> None:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [key])
    except Exception as exc:
        # Closing the connection ends the session, which releases every lock it holds,
        # so a lock can never outlive a broken connection and block a later run.
        logger.warning("Benji SMS turn: advisory unlock failed (%s); closing the connection.", type(exc).__name__)
        connection.close()


def _run_held(binding: BenjiSmsBinding, conversation_id: str, message_sid: str) -> TurnOutcome:
    stopped = _stopped(binding)
    if stopped is not None:
        return stopped
    if _fixed_reply_sent(message_sid):
        # The apology ended this inbound, or a revocation did (a START since may have
        # cleared it): nothing more is sent for it, and ai-service is not asked again.
        return TurnOutcome.FIXED_REPLY
    claimed = (
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=message_sid)
        .select_related("message")
        .first()
    )
    if claimed is not None and claimed.outbound_sid:
        # The reply's first text is out: a replayed or retried job.
        return _finish_reply(claimed)
    if claimed is not None and claimed.sent_at is not None:
        # The first text's outcome is unknown (marked, no SID): it is owed, and sent again
        # from the stored message, so ai-service is not asked again. Not after a STOP.
        if claimed.stopped_at is not None:
            return TurnOutcome.ENDED
        inbound = _read(message_sid)
        # An earlier attempt may have left the earlier reply's owed texts (its own run held
        # them then): they still go first.
        _send_earlier_reply_owed(binding, message_sid, inbound)
        with _one_answer_at_a_time(binding):
            not_disclosed = _disclose_once(binding, inbound, message_sid, binding.conversation.locale)
            if not_disclosed is not None:
                return not_disclosed
            return _send_reply(claimed, binding, inbound)

    inbound = _read(message_sid)
    if claimed is None and not inbound.body.strip():
        # Blank at Twilio with no reply stored: an earlier run finished with the text and
        # redacted it, so posting it would ask ai-service to answer nothing. With a reply
        # claimed, the post below replays the stored exchange and the body is not used.
        return TurnOutcome.NO_TEXT
    reply = _post_message(binding.conversation, inbound, message_sid)
    if reply is None:
        return TurnOutcome.ENDED
    if reply["revocation"]:
        # Before the reply gets a row, and before the disclosure: nothing generated is
        # sent, nor an earlier reply's owed texts.
        return _honor_revocation(binding, inbound, message_sid)

    _send_earlier_reply_owed(binding, message_sid, inbound)
    delivery = _claim_reply(binding, message_sid, reply["message_id"])
    if delivery.message_id != reply["message_id"]:
        # An earlier run claimed the row for another exchange. The row's message is the
        # one sent, so the record and the text always agree; this run's is not.
        logger.warning(
            "Benji SMS turn: conversation %s has two replies for one inbound; sending the claimed one.",
            conversation_id,
        )
    # Runs on one inbound are serialized and this one found the reply unmarked, so the
    # reply is about to be sent: the disclosure cannot go out for a reply that will not.
    # One text at a time in the conversation, so another reply's text never lands
    # between the disclosure and this reply's first text.
    with _one_answer_at_a_time(binding):
        not_disclosed = _disclose_once(binding, inbound, message_sid, binding.conversation.locale)
        if not_disclosed is not None:
            return not_disclosed
        return _send_reply(delivery, binding, inbound)


def _send_earlier_reply_owed(binding: BenjiSmsBinding, message_sid: str, inbound: InboundMessage) -> None:
    """Send what the conversation's latest earlier reply still owes, before this inbound's
    reply (EARLIER REPLY OWED, MFB-3026). Its sends fail as the reply's own do (the job
    retries, and the retry looks again first); one a retry cannot fix is logged and the
    turn answers all the same, so one broken earlier text never fails every later one. A
    send a gate refused or a check stopped ends it, and the reply's own checks decide."""
    replies = BenjiSmsDelivery.objects.filter(binding=binding, kind=BenjiSmsDeliveryKind.REPLY)
    own = replies.filter(inbound_sid=message_sid).only("pk").first()
    earlier_ones = replies.exclude(inbound_sid=message_sid)
    if own is not None:
        # A rerun of a reply already claimed: only a reply claimed before it is earlier.
        # A newer text's reply, claimed since, must not go first. By row id, the order
        # the rows were inserted in, not by dyno clocks.
        earlier_ones = earlier_ones.filter(pk__lt=own.pk)
    earlier = earlier_ones.select_related("message").order_by("-pk").first()
    if earlier is None or _owed_text(earlier) is None:
        return
    with _one_run_per_inbound(earlier.inbound_sid, wait_seconds=EARLIER_REPLY_WAIT_SECONDS) as held:
        if not held:
            logger.info(
                "Benji SMS turn: an earlier reply's own run is sending it; answering (conversation %s).",
                binding.conversation_id,
            )
            return
        try:
            with _one_answer_at_a_time(binding):
                try:
                    sent, more = _send_owed_texts(earlier.pk, binding, inbound)
                except (TransientTurnError, SoftTimeLimitExceeded, OperationalError, InterfaceError):
                    # A retry can fix it; the job's time is up (swallowing it would run the
                    # turn on to the hard kill, with no dead letter); or the database session
                    # may be gone, and with it this run's own inbound lock.
                    raise
                except Exception as exc:
                    # Class only: the text can quote ids. The earlier text stays owed.
                    logger.error(
                        "Benji SMS turn: an earlier reply's owed text failed (%s); answering (conversation %s).",
                        type(exc).__name__,
                        binding.conversation_id,
                    )
                    return
        finally:
            # That inbound's own run may have found its lock held by this one and stopped
            # (`in_progress`, which does not redact), with nothing left to run it again.
            # Its reply is stored, so its body is never needed again; redaction is
            # idempotent, so one more is harmless. Queued however the sends ended.
            _redact_later(earlier.inbound_sid, str(binding.conversation_id))
    if sent:
        logger.info(
            "Benji SMS turn: sent %d owed text(s) of an earlier reply first (conversation %s).",
            sent,
            binding.conversation_id,
        )
    if more:
        # Out of time for them here: the earlier reply's own part job sends the rest,
        # queued now the locks are let go. If it cannot be queued, the unsent retry does.
        try:
            _queue_next_part(str(binding.conversation_id), earlier.inbound_sid)
        except TransientTurnError as exc:
            logger.error("Benji SMS turn: %s (conversation %s)", exc, binding.conversation_id)


def _owed_text(reply: BenjiSmsDelivery) -> Optional[int]:
    """The reply's next text still owed: 1 for its first text (never sent, or its outcome
    unknown), a later part's number, or None when nothing is, or nothing may be sent (a
    STOP ended it, or it got the apology)."""
    if reply.stopped_at is not None or _fixed_reply_sent(reply.inbound_sid):
        return None
    if not reply.outbound_sid:
        return 1
    if reply.part is None:
        # Sent before replies went out in parts (MFB-2646): the whole reply in one text.
        return None
    return _next_part(len(_parts(reply.message.text)), _later_part_sids(reply))


def _send_owed_texts(reply_pk: int, binding: BenjiSmsBinding, inbound: InboundMessage) -> tuple[int, bool]:
    """Send the reply's owed texts in order, each as its own run would (marks, checks,
    resends), to `inbound`'s `From`. Returns how many went, and whether some are still
    owed because the time for them ran out. Called under the reply's per-inbound lock and
    the answer lock."""
    started = time.monotonic()
    callback = status_callback_url()
    sent = 0
    while True:
        reply = BenjiSmsDelivery.objects.select_related("message").filter(pk=reply_pk).first()
        number = None if reply is None else _owed_text(reply)
        if number is None:
            return sent, False
        if time.monotonic() - started >= EARLIER_REPLY_SEND_SECONDS:
            return sent, True
        if number == 1:
            not_disclosed = _disclose_once(binding, inbound, reply.inbound_sid, binding.conversation.locale)
            if not_disclosed is not None:
                return sent, False
            if time.monotonic() - started >= EARLIER_REPLY_SEND_SECONDS:
                # The disclosure took the time: the first text stays owed, for that
                # reply's own retries and the next text's turn.
                return sent, True
            outcome = _send_reply(reply, binding, inbound)
        else:
            claimed = _claim_part(reply, binding, number)
            if isinstance(claimed, TurnOutcome):
                return sent, False
            text = _parts(reply.message.text)[number - 1]
            outcome = _deliver(claimed.pk, inbound, text, binding, callback, _drop_attempt)
        if outcome is not TurnOutcome.SENT:
            return sent, False
        sent += 1


def _honor_revocation(binding: BenjiSmsBinding, inbound: InboundMessage, message_sid: str) -> TurnOutcome:
    """The text revoked consent in words (the model's `intents.revocation`): drop the
    reply, revoke the number, close the conversation and send only the fixed STOP
    confirmation, the way a STOP keyword does (`BenjiSmsPhone.revoke`).

    The revocation comes first and is never held up by the flag or by the binding: a
    person who asked to stop is revoked even if the channel was switched off, or the
    binding expired, during the model call. The
    confirmation is the one send to a revoked number, best effort like the webhook's: it
    is claimed once per inbound, and if it fails it is lost, not retried (a rerun finds
    the number revoked and stops). The generated reply stays stored and is never sent.

    The revocation is committed before the answer lock is taken. The lock waits up to
    ANSWER_LOCK_WAIT_SECONDS for another reply's texts, and a wait that runs out raises
    for a retry: a retry posts the text again, and a replay from an ai-service older than
    MFB-2443, which did not store `intents` with the exchange, could send the reply
    instead. ai-service now returns the stored `intents` on a replay. Only the
    confirmation takes the lock, so it cannot land between the texts of another reply
    (whose next part sees the revocation); if the wait runs out it is sent anyway.
    """
    if binding.phone.is_revoked_now():
        # A STOP landed first, and has done what this would.
        return TurnOutcome.REVOKED
    # Not `_stopped`: a binding that ended during the model call (an expiry, a newer
    # on-ramp) does not revoke the number, so the person's word still has to. `turn_sid`
    # because the webhook has already recorded this text's receipt as `queued`: plain
    # `revoke` would take it for a replayed STOP and change nothing.
    if not binding.phone.revoke(turn_sid=message_sid):
        return TurnOutcome.REVOKED
    # The flag as it is now, so the send's gate sees a channel switched off during the call.
    binding.white_label.refresh_from_db(fields=["feature_flags"])
    body = reply_text(STOP, binding.conversation.locale)
    _send_fixed_in_turn(binding, inbound, message_sid, body, "STOP confirmation")
    return TurnOutcome.REVOCATION


def apologize(conversation_id: str, message_sid: str) -> TurnOutcome:
    """Send the fixed apology with the results link for a turn that failed for good
    (MFB-2648; MFB-1916 proposal v3, decision 5), so silence is never the last thing the
    person sees. Run by the `screener.benji_sms_apology` job, which the turn's dead
    letter queues.

    Nothing is sent when some of the reply went out or may have (the rest of a long reply
    is `benji_sms_unsent`'s to finish), when the binding may no longer be answered, or
    when the inbound already has its fixed reply. Once claimed, the apology ends the
    inbound: no later run sends its reply (`_run_held`). That holds when Twilio refuses it
    for good (logged): whatever stopped the apology would stop the reply too, and retrying
    the reply would only fail again. A refusal worth another attempt (Twilio 429 or 5xx,
    or never reached) lets the claim go and is retried by the job, and so does finding
    another run of the turn holding the inbound; if that fails too, the stored reply stays
    open to the unsent retry. A gate refusal (the channel switched off) lets the claim go
    and is not retried; the unsent retry sends the stored reply once the channel is back.
    The binding is checked again as the apology is claimed, under its lock, so a STOP that
    lands meanwhile is never answered with "sorry".
    """
    outcome = _apologize(conversation_id, message_sid)
    logger.info("Benji SMS apology: outcome=%s conversation=%s", outcome.value, conversation_id)
    return outcome


def _apologize(conversation_id: str, message_sid: str) -> TurnOutcome:
    try:
        binding = _binding(conversation_id)
    except BenjiSmsTurnError:
        # A conversation with no binding: the turn's own dead letter is the alarm for it,
        # and with no binding there is no number to apologize to.
        return TurnOutcome.GONE
    if binding is None:
        return TurnOutcome.GONE
    # The same lock as the turn, so a rerun of the turn (a replayed webhook, the unsent
    # retry) and the apology never both answer the text.
    with _one_run_per_inbound(message_sid) as held:
        if not held:
            # A rerun of the turn holds the text (a replayed webhook, the unsent retry).
            # It may stop without answering (`no_text`), so look again shortly.
            raise TransientTurnError("Another run of this inbound holds it.")
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        out = BenjiSmsDelivery.objects.filter(
            inbound_sid=message_sid,
            kind__in=(BenjiSmsDeliveryKind.REPLY, BenjiSmsDeliveryKind.REMAINDER),
            sent_at__isnull=False,
        )
        if out.filter(outbound_sid__isnull=False).exists():
            return TurnOutcome.ALREADY_SENT
        if out.exists():
            return TurnOutcome.MAYBE_SENT
        if _fixed_reply_sent(message_sid):
            return TurnOutcome.FIXED_REPLY
        inbound = _read(message_sid)
        body = reply_text(APOLOGY, binding.conversation.locale, results_link=_results_link(binding))
        sent = _send_fixed_in_turn(binding, inbound, message_sid, body, "apology", last_word=True)
        if isinstance(sent, TurnOutcome):
            return sent
        return TurnOutcome.APOLOGIZED if sent else TurnOutcome.REFUSED


def _results_link(binding: BenjiSmsBinding) -> str:
    """The conversation's results page, the URL the results email and Benji's web context
    use (`screener.assistant`)."""
    site = str(settings.FRONTEND_DOMAIN).rstrip("/")
    return f"{site}/{binding.white_label.code}/{binding.conversation.screen_uuid}/results/benefits"


def _fixed_reply_sent(message_sid: str) -> bool:
    """Whether the inbound has its one fixed reply: the apology, or a STOP confirmation."""
    return BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.FIXED, inbound_sid=message_sid).exists()


def _send_fixed_in_turn(
    binding: BenjiSmsBinding,
    inbound: InboundMessage,
    message_sid: str,
    body: str,
    label: str,
    last_word: bool = False,
) -> Union[bool, TurnOutcome]:
    """Send a fixed reply under the conversation's answer lock, so it does not go out at
    the same moment as another text. The lock is free between two parts of a long reply,
    so it can land between them. If the wait runs out it is sent anyway: it is the
    last word on this inbound, and a retry would not improve it. Returns whether it went
    out (or may have). `last_word` is `_send_fixed`'s."""
    try:
        with _one_answer_at_a_time(binding):
            return _send_fixed(binding, inbound, message_sid, body, label, last_word)
    except AnswerLockBusy:
        logger.warning("Benji SMS turn: another reply was still sending; sending the %s anyway.", label)
        return _send_fixed(binding, inbound, message_sid, body, label, last_word)


def _send_fixed(
    binding: BenjiSmsBinding,
    inbound: InboundMessage,
    message_sid: str,
    body: str,
    label: str,
    last_word: bool = False,
) -> Union[bool, TurnOutcome]:
    """Send a fixed reply, at most once per inbound (`claim_fixed`). Returns whether it
    went out or may have; a claim already taken means another run sent it. Only a failure
    before any request (a missing Twilio setting) is raised, and with `last_word` a
    refusal worth another attempt.

    With `last_word` the claim is the last look: under the binding's lock, so a STOP
    committing now is seen rather than overtaken, and the binding is checked again (the
    Twilio read and the answer lock came after the first check). Returns why not to send
    instead, if it may no longer be answered. The STOP confirmation skips this: it is the
    one send a revoked number gets.

    A failed send is logged. For the STOP confirmation it lets the claim go and is not
    retried: the number is already revoked, and the revocation is what matters. With
    `last_word` (the apology), a Twilio refusal for good keeps the claim, so the
    inbound stays ended (`_run_held`) rather than open to a reply that would fail the same
    way; a refusal worth another attempt lets it go and raises for the job's retry. A
    gate refusal lets it go too: the channel was switched off, and the stored reply should
    stay open to the unsent retry once it is back on."""
    if last_word:
        with transaction.atomic():
            _lock_binding(binding)
            stopped = _stopped(binding)
            if stopped is not None:
                return stopped
            delivery = BenjiSmsDelivery.objects.claim_fixed(message_sid, binding)
    else:
        delivery = BenjiSmsDelivery.objects.claim_fixed(message_sid, binding)
    if delivery is None:
        return True
    try:
        sent = send_screen_sms(
            inbound.sender, body, white_label=binding.white_label, status_callback=status_callback_url()
        )
    except BenjiSmsSendError as exc:
        # Twilio refused or was never reached: nothing left.
        log = logger.warning if exc.code == TWILIO_OPTED_OUT else logger.error
        log("Benji SMS turn: %s not sent: status=%s code=%s", label, exc.status, exc.code)
        if last_word and not exc.retryable:
            return False
        delivery.delete()
        if last_word:
            raise TransientTurnError(f"The {label} was not sent (status={exc.status} code={exc.code}).") from None
        return False
    except (BenjiSmsDeliveryUnknown, SoftTimeLimitExceeded) as exc:
        # It may have gone out: the row stays, with no SID, so nothing resends it.
        logger.error("Benji SMS turn: %s delivery unknown: cause=%s", label, type(exc).__name__)
        return True
    except Exception:
        # Before any request (see `_deliver`): nothing left.
        delivery.delete()
        raise
    if sent is None:
        # A gate refused (it logged why): nothing left.
        delivery.delete()
        return False
    BenjiSmsDelivery.objects.filter(pk=delivery.pk).update(
        outbound_sid=sent.sid, segments=sent.segments, sent_at=timezone.now()
    )
    return True


def _stopped(binding: BenjiSmsBinding) -> Optional[TurnOutcome]:
    """Why this binding must not be answered right now, or None. Re-read from the
    database: a STOP, an expiry or the flag turned off may have landed since the text
    was queued, or during the model call."""
    if not BenjiSmsBinding.objects.filter(pk=binding.pk, status=AssistantConversationStatus.ACTIVE).exists():
        return TurnOutcome.ENDED
    if binding.phone.is_revoked_now():
        return TurnOutcome.REVOKED
    binding.white_label.refresh_from_db(fields=["feature_flags"])
    if not channel_enabled(binding.white_label):
        return TurnOutcome.CHANNEL_OFF
    return None


def _reply_stopped(delivery: BenjiSmsDelivery) -> bool:
    """Whether a STOP ended this reply after its first text (`stopped_at`, set by
    `BenjiSmsPhone.revoke`), even one a START has since undone. `_stopped` alone would
    miss it, as a START reactivates the binding the STOP closed. Read from the database,
    so a STOP that committed since the row was fetched is seen."""
    return BenjiSmsDelivery.objects.filter(pk=delivery.pk, stopped_at__isnull=False).exists()


def _parts(text: str) -> list[str]:
    """The texts a reply goes out in: as many as it needs, at most REPLY_CAP characters
    each (MFB-2747: no reply is cut short)."""
    return split_all(text, REPLY_CAP)


def _next_part(count: int, sids: dict[int, Optional[str]]) -> Optional[int]:
    """The first later part (2 to `count`) of a reply whose first text is out that is not
    out, given the later parts' SIDs by part number: one with no row yet, or one whose
    outcome is unknown (a row with no SID), which is owed and sent again. None when every
    part is out."""
    for number in range(2, count + 1):
        if not sids.get(number):
            return number
    return None


def _next_part_owed(message_sid: str) -> Optional[int]:
    """The next later part of the inbound's reply still to send, if any (`_next_part`)."""
    delivery = (
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=message_sid)
        .select_related("message")
        .first()
    )
    if delivery is None or not delivery.outbound_sid or delivery.part is None:
        return None
    return _next_part(len(_parts(delivery.message.text)), _later_part_sids(delivery))


def _read(message_sid: str) -> InboundMessage:
    try:
        return read_inbound(message_sid)
    except BenjiSmsReadError as exc:
        if exc.retryable:
            raise TransientTurnError(f"Inbound not read at Twilio (status={exc.status}).") from None
        raise


def _ai_service(path: str, body: dict, what: str) -> Optional[dict]:
    """POST to ai-service on the worker's budget. Returns the decoded body, or None when
    ai-service says the conversation is closed.

    A failure worth another attempt raises `AiServiceMayStillBeWorking`, so the retry
    waits for ai-service to finish: it can still be generating after its router answered
    or our timeout fired. That includes requests' timeout and connection errors, which
    the job would otherwise retry on the short backoff.
    """
    started = time.monotonic()
    try:
        response = ai_service_request("POST", path, json_body=body, timeout=AI_SERVICE_WORKER_TIMEOUT)
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise AiServiceMayStillBeWorking(
            f"ai-service did not answer the {what} ({type(exc).__name__}).", time.monotonic() - started
        ) from None
    elapsed = time.monotonic() - started
    status = response.status_code
    try:
        data: Any = response.json()
    except ValueError:
        data = None
    if status >= 500 and _error_code(data) == CONTEXT_UNREADABLE:
        # The conversation's stored context does not parse. Nothing a retry can change.
        raise BenjiSmsTurnError(f"ai-service cannot read the context of the {what} (status={status}).")
    if status == 429 or status >= 500 or (200 <= status < 300 and data is None):
        raise AiServiceMayStillBeWorking(f"ai-service answered {status} to the {what}.", elapsed)
    if status == 409 and _error_code(data) == CONVERSATION_CLOSED:
        return None
    if not 200 <= status < 300 or not isinstance(data, dict):
        raise BenjiSmsTurnError(f"ai-service refused the {what}: status={status} code={_error_code(data)}")
    return data


def _error_code(data: Any) -> Optional[str]:
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def _post_message(conversation: AssistantConversation, inbound: InboundMessage, message_sid: str) -> Optional[dict]:
    """The stored reply as `{"message_id": UUID, "text": str, "revocation": bool}`, or
    None when the conversation closed in the meantime.

    `revocation` is ai-service's `intents.revocation`, true only for a literal `true`: an
    absent block (a prompt variant without it) or any other value is an ordinary reply."""
    payload = {
        "text": inbound.body,
        "client_message_id": message_sid,
        "screen_uuid": str(conversation.screen_uuid),
        "channel": SMS_CHANNEL,
    }
    data = _ai_service(f"/v1/conversations/{conversation.pk}/messages", payload, "message")
    if data is None:
        return None
    reply = data.get("assistant_message")
    message_id = _uuid_or_none(reply.get("message_id")) if isinstance(reply, dict) else None
    text = reply.get("text") if isinstance(reply, dict) else None
    if message_id is None or not isinstance(text, str) or not text.strip():
        raise BenjiSmsTurnError(f"ai-service sent no usable reply for conversation {conversation.pk}.")
    intents = data.get("intents")
    revocation = isinstance(intents, dict) and intents.get("revocation") is True
    return {"message_id": message_id, "text": text, "revocation": revocation}


def _uuid_or_none(value: Any) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _claim_reply(binding: BenjiSmsBinding, message_sid: str, message_id: uuid.UUID) -> BenjiSmsDelivery:
    """The one reply row for this inbound, created on the first run and found on later
    ones (`benji_sms_delivery_one_reply_per_inbound`)."""
    reply_rows = BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=message_sid)
    existing = reply_rows.first()
    if existing is not None:
        return existing
    try:
        # Its own savepoint, so losing the race leaves the connection usable.
        with transaction.atomic():
            return BenjiSmsDelivery.objects.create(
                kind=BenjiSmsDeliveryKind.REPLY,
                message_id=message_id,
                binding=binding,
                inbound_sid=message_sid,
                part=1,
            )
    except IntegrityError:
        # Another run of this job claimed it first. Anything else (the reply's message
        # row missing) is not that, and .get raises.
        return reply_rows.get()


def _send_reply(delivery: BenjiSmsDelivery, binding: BenjiSmsBinding, inbound: InboundMessage) -> TurnOutcome:
    """Send the first text of the row's reply, at least once. `run_turn` queues the job for
    the later parts, if any, once the locks are let go.

    The text sent is the row's own message, so the record always names what the person
    received, whichever run claimed the row.

    AT LEAST ONCE. Before the request goes to Twilio, the row is marked as possibly sent
    (`sent_at`, no SID) in a transaction that commits. A mark with no SID is an unknown
    outcome (a failed SID write, the soft time limit, a lost database, a worker killed
    mid-send), and the text is owed: the job's retry, or a later run, sends it again and
    logs that at WARNING. The mark is cleared only where nothing can have left on a first
    attempt: Twilio refused or was never reached, a gate refused, or something failed
    before any request. A resend that fails so keeps it (`_keep_attempt`): an earlier
    attempt may have gone out, so the apology still holds back. The later parts follow
    the same rule, each on its own row (`send_reply_part`).

    Runs on one inbound are serialized by `_one_run_per_inbound`; the row lock in
    `_mark_attempt` keeps the check-and-mark atomic all the same. Called under
    `_one_answer_at_a_time`.
    """
    # Everything but the requests themselves is worked out before the mark, so a failure
    # here leaves the reply unsent.
    first = _parts(delivery.message.text)[0]
    callback = status_callback_url()

    marked = _mark_attempt(delivery, binding)
    if isinstance(marked, TurnOutcome):
        return marked
    undo = _keep_attempt if marked else _clear_attempt
    return _deliver(delivery.pk, inbound, first, binding, callback, undo)


def _finish_reply(delivery: BenjiSmsDelivery) -> TurnOutcome:
    """For a rerun that finds the reply's first text out: RESUMED if a later part is still
    owed (`run_turn` queues its job), and nothing is sent here. Nothing more is sent
    after a STOP (`stopped_at`)."""
    if delivery.part is None:
        # Sent before replies went out in parts (MFB-2646): the whole reply in one text.
        return TurnOutcome.ALREADY_SENT
    if delivery.stopped_at is not None:
        return TurnOutcome.ENDED
    owed = _first_part_owed(delivery, _parts(delivery.message.text))
    return owed if isinstance(owed, TurnOutcome) else TurnOutcome.RESUMED


def _first_part_owed(delivery: BenjiSmsDelivery, parts: list[str]) -> Union[int, TurnOutcome]:
    """The number of the next later part to send (`_next_part`), or ALREADY_SENT when
    every part is out."""
    number = _next_part(len(parts), _later_part_sids(delivery))
    return TurnOutcome.ALREADY_SENT if number is None else number


def _later_part_rows(delivery: BenjiSmsDelivery) -> Any:
    return BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER, inbound_sid=delivery.inbound_sid).only(
        "pk", "part", "outbound_sid"
    )


def _later_part_sids(delivery: BenjiSmsDelivery) -> dict[int, Optional[str]]:
    return {row.part: row.outbound_sid for row in _later_part_rows(delivery)}


def _run_part(conversation_id: str, message_sid: str) -> TurnOutcome:
    """`send_reply_part`'s work: the turn's checks, then the first later part owed."""
    binding = _binding(conversation_id)
    if binding is None:
        return TurnOutcome.GONE
    with _one_run_per_inbound(message_sid) as held:
        if not held:
            # A rerun of the turn, or another part job, holds the inbound (a replayed
            # job, the unsent retry). Look again shortly: if it stops without sending,
            # nothing else would send this part.
            raise TransientTurnError("Another run of this inbound holds it.")
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        delivery = (
            BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=message_sid)
            .select_related("message")
            .first()
        )
        if delivery is None or delivery.part is None:
            # Queued only once a reply sent in parts has its first text out.
            raise BenjiSmsTurnError(f"Conversation {conversation_id} has no reply in parts to continue.")
        if not delivery.outbound_sid:
            # The first text's outcome is unknown (its SID was not recorded). It is the
            # turn's to resend (its retry, or the unsent retry's rerun), which then queues
            # this job again.
            return TurnOutcome.MAYBE_SENT
        if delivery.stopped_at is not None:
            return TurnOutcome.ENDED
        parts = _parts(delivery.message.text)
        number = _first_part_owed(delivery, parts)
        if isinstance(number, TurnOutcome):
            return number
        inbound = _read(message_sid)
        callback = status_callback_url()
        with _one_answer_at_a_time(binding):
            claimed = _claim_part(delivery, binding, number)
            if isinstance(claimed, TurnOutcome):
                return claimed
            return _deliver(claimed.pk, inbound, parts[number - 1], binding, callback, _drop_attempt)


def _claim_part(
    delivery: BenjiSmsDelivery, binding: BenjiSmsBinding, number: int
) -> Union[BenjiSmsDelivery, TurnOutcome]:
    """Create the row of part `number` already marked as possibly sent, or mark again the
    row of a part whose outcome was unknown, and commit. Returns why not to send instead:
    a binding that may no longer be answered, or a reply a STOP ended (a STOP between two
    parts ends the reply there, for good)."""
    with transaction.atomic():
        # The binding's lock before the last look, so a STOP committing now (it holds
        # the lock) is seen rather than overtaken.
        _lock_binding(binding)
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        if _reply_stopped(delivery):
            # A STOP and a START both since the last look.
            return TurnOutcome.ENDED
        owed = _later_part_rows(delivery).select_for_update().filter(part=number).first()
        if owed is not None:
            if owed.outbound_sid:
                return TurnOutcome.ALREADY_SENT
            # Its outcome was unknown: owed, and sent again.
            _resending(owed.pk)
            BenjiSmsDelivery.objects.filter(pk=owed.pk).update(sent_at=timezone.now())
            return owed
        try:
            # Its own savepoint, so a refused insert leaves the transaction usable.
            with transaction.atomic():
                return BenjiSmsDelivery.objects.create(
                    kind=BenjiSmsDeliveryKind.REMAINDER,
                    message_id=delivery.message_id,
                    binding=binding,
                    inbound_sid=delivery.inbound_sid,
                    part=number,
                    sent_at=timezone.now(),
                )
        except IntegrityError:
            # Runs on one inbound are serialized and this one found no row for the part,
            # so only a broken row gets here: re-raise unless it is the race after all.
            if _later_part_rows(delivery).filter(part=number).exists():
                return TurnOutcome.ALREADY_SENT
            raise


def _disclose_once(
    binding: BenjiSmsBinding, inbound: InboundMessage, message_sid: str, locale: Optional[str]
) -> Optional[TurnOutcome]:
    """Send the AI disclosure if this conversation has never had it. Returns None to go
    on to the reply, or why not to: the binding may no longer be answered, or a gate
    refused (and would refuse the reply too).

    At least once, as the reply's texts: one whose outcome is unknown (marked, no SID)
    raises for the job's retry with the reply still unmarked, and the next run that sends
    a reply in this conversation sends it again before that reply. Errors are otherwise
    the send's own, as for the reply. If no attempt is left, the job's failure sends the
    apology. Called under `_one_answer_at_a_time`, so no other run is sending it.
    """
    disclosures = BenjiSmsDelivery.objects.filter(binding=binding, kind=BenjiSmsDeliveryKind.DISCLOSURE)
    if disclosures.filter(outbound_sid__isnull=False).exists():
        return None
    text = reply_text(DISCLOSURE, locale)
    callback = status_callback_url()
    claimed = _claim_disclosure(binding, message_sid, disclosures)
    if claimed is TurnOutcome.ALREADY_SENT:
        # Another text's run claimed it first.
        return None
    if isinstance(claimed, TurnOutcome):
        return claimed
    outcome = _deliver(claimed.pk, inbound, text, binding, callback, _drop_attempt)
    return None if outcome is TurnOutcome.SENT else outcome


def _claim_disclosure(
    binding: BenjiSmsBinding, message_sid: str, existing: Any
) -> Union[BenjiSmsDelivery, TurnOutcome]:
    """Create the conversation's disclosure row already marked as possibly sent, or mark
    again one whose outcome was unknown, and commit. Returns why not to send instead: a
    binding that may no longer be answered, or ALREADY_SENT when `existing` (the
    conversation's disclosure rows) has one, claimed by another text's run."""
    with transaction.atomic():
        # The binding's lock before the last look, so a STOP committing now (it holds
        # the lock) is seen rather than overtaken.
        _lock_binding(binding)
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        owed = existing.select_for_update().filter(outbound_sid__isnull=True).first()
        if owed is not None:
            # Its outcome was unknown: owed, and sent again.
            _resending(owed.pk)
            BenjiSmsDelivery.objects.filter(pk=owed.pk).update(sent_at=timezone.now())
            return owed
        for attempt in range(2):
            try:
                # Its own savepoint, so losing the race leaves the transaction usable.
                with transaction.atomic():
                    return BenjiSmsDelivery.objects.create(
                        kind=BenjiSmsDeliveryKind.DISCLOSURE,
                        binding=binding,
                        inbound_sid=message_sid,
                        sent_at=timezone.now(),
                    )
            except IntegrityError:
                if existing.exists():
                    return TurnOutcome.ALREADY_SENT
                # Either the row that won was deleted since (its send failed with
                # nothing out), so try once more, or a broken row (a check constraint),
                # which the second try raises.
                if attempt:
                    raise
    raise AssertionError("unreachable")


def _deliver(
    delivery_pk: int,
    inbound: InboundMessage,
    text: str,
    binding: BenjiSmsBinding,
    callback: Optional[str],
    undo: Callable[[int], None],
) -> TurnOutcome:
    """Send `text` for a row already marked as possibly sent, and store its SID. `undo`
    takes the mark off where nothing can have left. Returns SENT or REFUSED."""
    try:
        sent = send_screen_sms(inbound.sender, text, white_label=binding.white_label, status_callback=callback)
    except BenjiSmsSendError as exc:
        # Twilio refused, or was never reached: nothing left.
        undo(delivery_pk)
        if exc.retryable:
            raise TransientTurnError(f"Text not sent (status={exc.status} code={exc.code}).") from None
        raise
    except BenjiSmsDeliveryUnknown as exc:
        # The mark stays: the text may be out. It is owed all the same, and the job's
        # retry sends it again (AT LEAST ONCE).
        raise SendOutcomeUnknown(f"Text may have gone out ({exc}); owed, to resend.") from None
    except SoftTimeLimitExceeded:
        # The job's time ran out during the send, and Twilio may have the text.
        raise SendOutcomeUnknown(
            f"Text may have gone out ({SoftTimeLimitExceeded.__name__}); owed, to resend."
        ) from None
    except Exception:
        # `send_screen_sms` turns every failure of the request into one of its two
        # errors, so anything else came before a request: nothing left.
        undo(delivery_pk)
        raise
    if sent is None:
        # Refused by a gate before any request: nothing left.
        undo(delivery_pk)
        return TurnOutcome.REFUSED

    _record_sid(delivery_pk, sent)
    return TurnOutcome.SENT


def _mark_attempt(delivery: BenjiSmsDelivery, binding: BenjiSmsBinding) -> Union[TurnOutcome, bool]:
    """Mark the row as possibly sent, and commit. Returns why not to send instead: a reply
    already out, one a STOP ended, or a binding that may no longer be answered. Otherwise
    whether this is a resend: the row was already marked, its outcome unknown."""
    with transaction.atomic():
        # The binding's lock before the last look, so a STOP committing now (it holds
        # the lock) is seen rather than overtaken.
        _lock_binding(binding)
        row = BenjiSmsDelivery.objects.select_for_update().get(pk=delivery.pk)
        if row.outbound_sid:
            return TurnOutcome.ALREADY_SENT
        if row.stopped_at is not None:
            # A STOP after a text that may have gone out: the reply ended there.
            return TurnOutcome.ENDED
        # Last look before anything leaves: a STOP may have landed during the model call.
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        resending = row.sent_at is not None
        if resending:
            _resending(row.pk)
        # A reply row claimed before parts existed (MFB-2646) has no part number; marking
        # it now makes it part 1, so a retry continues its later parts.
        BenjiSmsDelivery.objects.filter(pk=row.pk).update(sent_at=timezone.now(), part=row.part or 1)
    return resending


def _lock_binding(binding: BenjiSmsBinding) -> None:
    """Lock the binding's row until the transaction ends."""
    list(BenjiSmsBinding.objects.select_for_update().filter(pk=binding.pk).values_list("pk", flat=True))


def _clear_attempt(delivery_pk: int) -> None:
    """Take the mark off a reply that did not leave, so a retry can send it. And any
    STOP's `stopped_at`: with nothing out, that STOP came before every text of the reply,
    like one before the mark, so after a START the reply is owed whole."""
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery_pk, outbound_sid__isnull=True).update(sent_at=None, stopped_at=None)
    except Exception as exc:
        # The send's own error is what leaves. The reply now reads as possibly sent, which
        # holds back the apology; it is still owed and resent. Class only: the text can
        # quote ids.
        logger.error(
            "Benji SMS turn: delivery %s was not sent but stays marked as possibly sent (%s).",
            delivery_pk,
            type(exc).__name__,
        )


def _keep_attempt(delivery_pk: int) -> None:
    """Leave the mark on a resent reply whose resend did not leave: an earlier attempt may
    have, so the apology still holds back and a STOP after it still ends the reply. The
    text stays owed either way."""


def _drop_attempt(delivery_pk: int) -> None:
    """Delete a row created marked (the disclosure's, a later part's) whose send did not
    leave, so a retry can claim and send it afresh. On a failed resend an earlier attempt
    may be on the phone; the row goes all the same, as the text is owed either way."""
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery_pk, outbound_sid__isnull=True).delete()
    except Exception as exc:
        # As in _clear_attempt: the row now reads as possibly sent, and is resent as owed.
        logger.error(
            "Benji SMS turn: delivery %s was not sent but stays marked as possibly sent (%s).",
            delivery_pk,
            type(exc).__name__,
        )


def _record_sid(delivery_pk: int, sent: SentText) -> None:
    """Store the SID Twilio returned, and the segments it says the text took. A failure
    here leaves the row marked with no SID, an unknown outcome to every later run, so the
    text is sent again although it went out (AT LEAST ONCE: a sure duplicate, which is
    rare). `sent_at` keeps the mark's time, when the text was committed to go."""
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery_pk).update(outbound_sid=sent.sid, segments=sent.segments)
    except BaseException as exc:
        # Class only: the text can quote the SID, which resolves to the number at Twilio.
        logger.error(
            "Benji SMS turn: delivery %s went out but its SID was not recorded (%s).",
            delivery_pk,
            type(exc).__name__,
        )
        raise


def _resending(delivery_pk: int) -> None:
    # WARNING: the person may get this text twice (its first attempt's outcome was
    # unknown). Resent all the same: a missing text is worse (AT LEAST ONCE).
    logger.warning("Benji SMS turn: delivery %s may have gone out; resending.", delivery_pk)
