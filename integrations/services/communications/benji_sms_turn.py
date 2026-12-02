"""One Benji SMS turn: the worker's answer to one inbound text (MFB-2440).

Design: MFB-1916 proposal v3, decisions 3, 5 and 6. Runs inside the
`screener.benji_sms_turn` job (screener/tasks.py), which owns retries and dead letters.
The inbound webhook (benji_sms_inbound.py) decided the text deserves a model turn and
queued it with two ids: the conversation and the inbound MessageSid.

IN ORDER
1. Load the conversation and its binding. Stop if the binding has ended, the phone was
   revoked, or the channel was switched off since the text was queued.
2. Stop if this inbound already has an answer out: a replayed or redelivered job.
3. Read the text and its `From` back from Twilio (`read_inbound`). Neither is in the
   job payload, and neither is written to our database by this module.
4. MORE, with part of a reply held back: send the next part, and stop. No model call.
5. Post the text to ai-service with `channel: sms` and the inbound SID as
   `client_message_id`. A second post of the same SID returns the stored exchange
   instead of generating a new reply.
6. Claim the reply's delivery row (one per inbound, enforced by the database).
7. First reply in the conversation: send the AI disclosure first, as its own text.
8. Cap the reply, send it to the inbound's `From`, and store the outbound SID.

THE CAP (MFB-2646; MFB-1916 proposal v3, decision 6). A reply over REPLY_CAP characters
is cut where `split_reply` says (a sentence end, never inside a link, a phone number, an
email or a navigator block) and ends with the MORE line; the text sent, line included,
fits the cap. The rest is held on the reply's delivery row (`remainder_text`). The
person's MORE, in their language or English, sends the next part the same way, from a
REMAINDER row that holds what is still left, so MORE can be chained to the end. MORE
continues the latest answer sent in the conversation: a new question's reply replaces
whatever was held. MORE with nothing held is an ordinary text for the model. Replies and
MOREs in one conversation are sent one at a time, from the mark of a reply (or claim of
a part) to the end of its send (`_one_answer_at_a_time`), so a double tap sends two
parts in order, never the same part twice, and never a part before the one it follows.

THE DISCLOSURE goes out once per conversation (`benji_sms_delivery_one_disclosure_per_
binding`; a conversation has one binding for good), before the first reply. It is
claimed and marked in one insert, so it is never sent twice. Two first texts answered at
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

LEFT TO THE REST OF MFB-2440: the revocation intent (MFB-2647), and the apology, the
redaction of the inbound body at Twilio and the retry of a stored-but-unsent reply
(MFB-2648).

ONE RUN AT A TIME per inbound SID (`_one_run_per_inbound`): a second post of the same
text queues a second job, and the one that finds the SID taken stops before calling
ai-service.

RETRIES. Failures worth another attempt raise `TransientTurnError`. On the message call
that is `AiServiceMayStillBeWorking`, whose retry waits until ai-service must have
finished the first call (screener/tasks.py, AI_SERVICE_BUSY_SECONDS). Anything else
fails the job at once and dead-letters it, including a context ai-service cannot read.

AT MOST ONCE. Every text's row is marked `sent_at` (no SID) and committed before the
request goes to Twilio, and the mark is taken off only where nothing can have left. Every
later run reads a mark with no SID as "may have gone out" and never resends
(`outcome=maybe_sent`), so a send whose outcome is unknown, a failed SID write and a
worker killed mid-send all end without a second text. The reply's row exists before its
send (it ties the inbound to the message) and is marked by an update; the disclosure's
and a remainder's rows are created marked, and deleted if nothing left.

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
from django.db import IntegrityError, OperationalError, connection, transaction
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
from screener.tasks import AiServiceMayStillBeWorking, TransientTurnError

from .benji_sms import (
    BenjiSmsDeliveryUnknown,
    BenjiSmsReadError,
    BenjiSmsSendError,
    InboundMessage,
    channel_enabled,
    read_inbound,
    send_screen_sms,
    status_callback_url,
)
from .benji_sms_keywords import is_one_of
from .benji_sms_replies import DISCLOSURE, MORE_LINE, MORE_WORD, reply_text
from .benji_sms_split import split_reply

logger = logging.getLogger(__name__)

SMS_CHANNEL = AssistantChannel.SMS.value
# The most characters one reply text carries, MORE line included (MFB-1916 proposal v3,
# decision 6). Three billed segments in plain ASCII, up to seven with accented letters or
# curly punctuation; the cap is about a readable answer, not the bill.
REPLY_CAP = 450
# Between the part of a reply that fits and the MORE line.
MORE_SEPARATOR = "\n\n"
MORE_PLACEHOLDER = "{more}"
# Accepted in every conversation, whatever its language's word for MORE.
ENGLISH_MORE = "more"
# Kinds that carry Benji's answer to an inbound text.
_ANSWER_KINDS = [BenjiSmsDeliveryKind.REPLY, BenjiSmsDeliveryKind.REMAINDER]
# ai-service's answer to a message for a conversation that is no longer active.
CONVERSATION_CLOSED = "conversation_closed"
# ai-service's 502 when the conversation's stored context snapshot does not parse.
CONTEXT_UNREADABLE = "context_unreadable"
# Namespace for the per-inbound advisory lock (`_one_run_per_inbound`), so its keys
# cannot collide with any other advisory lock in the database.
_TURN_LOCK_NAMESPACE = b"benji_sms_turn:"
# Namespace for the per-conversation answer lock (`_one_answer_at_a_time`).
_ANSWER_LOCK_NAMESPACE = b"benji_sms_answer:"
# How long a reply or a MORE waits for another in the same conversation to finish sending: one
# Twilio send is at most 10s (twilio_client). Past it, the job's retry tries again.
ANSWER_LOCK_WAIT_SECONDS = 12
# Postgres's lock_not_available: the wait ran out.
LOCK_NOT_AVAILABLE = "55P03"


class TurnOutcome(str, enum.Enum):
    """How a turn ended without an error. One is logged per turn."""

    SENT = "sent"
    # MORE: the next part of a held reply went out.
    CONTINUED = "continued"
    # An answer to this inbound is already out: a replayed job.
    ALREADY_SENT = "already_sent"
    # An answer to this inbound may have gone out (marked, no SID) and is never resent.
    MAYBE_SENT = "maybe_sent"
    # The conversation was deleted while the text was queued (a deletion request).
    GONE = "gone"
    # The binding closed or expired, or ai-service found the conversation closed.
    ENDED = "ended"
    REVOKED = "revoked"
    CHANNEL_OFF = "channel_off"
    # Another run of the same inbound holds it (a second post of the text queued a second
    # job). That run answers it; this one stops before paying for a reply.
    IN_PROGRESS = "in_progress"
    # send_screen_sms refused (kill switch, flag, DEBUG or credentials). The reply is
    # stored and its row stays unsent; send_screen_sms logs the reason.
    REFUSED = "refused"


class BenjiSmsTurnError(Exception):
    """A turn that another attempt would not fix: a bug or a broken setup. Fails the job
    at once. Its message is ids and status codes only."""


def run_turn(conversation_id: str, message_sid: str) -> TurnOutcome:
    """Answer one inbound text. Safe to run more than once for the same text."""
    outcome = _run(conversation_id, message_sid)
    # INFO: this logger has its own handler (settings.LOGGING).
    logger.info("Benji SMS turn: outcome=%s conversation=%s", outcome.value, conversation_id)
    return outcome


def _run(conversation_id: str, message_sid: str) -> TurnOutcome:
    binding = (
        BenjiSmsBinding.objects.select_related("phone", "white_label", "conversation")
        .filter(conversation_id=conversation_id)
        .first()
    )
    if binding is None:
        if not AssistantConversation.objects.filter(pk=conversation_id).exists():
            return TurnOutcome.GONE
        # The webhook queues only bound SMS conversations, and a binding is never
        # deleted without its conversation.
        raise BenjiSmsTurnError(f"Conversation {conversation_id} has no SMS binding.")

    with _one_run_per_inbound(message_sid) as held:
        if not held:
            return TurnOutcome.IN_PROGRESS
        return _run_held(binding, conversation_id, message_sid)


@contextmanager
def _one_run_per_inbound(message_sid: str) -> Iterator[bool]:
    """Let one run of a given inbound reach ai-service at a time. Yields whether this run
    may go ahead.

    Twilio can post one text twice, and the webhook queues a turn for each post, so two
    jobs for one SID can run at once. Without this, both would post the same
    `client_message_id` before either exchange is stored, and ai-service would generate
    (and bill) two replies. A Postgres session-level advisory lock, not a transaction, so
    nothing is held open across the ai-service and Twilio calls. A run that finds it held
    stops: the holder answers the text, or fails it into its own retry or dead letter.
    """
    key = _lock_key(_TURN_LOCK_NAMESPACE, message_sid)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        held = bool(cursor.fetchone()[0])
    try:
        yield held
    finally:
        if held:
            _unlock(key)


@contextmanager
def _one_answer_at_a_time(binding: BenjiSmsBinding) -> Iterator[None]:
    """Hold the conversation's answer lock from the mark (or claim) of a reply or a part
    to the end of its send.

    Each part's claim depends on how the text before it ended: if Twilio refuses a reply
    or a part, its mark comes off (or its row is dropped) so it can be sent again, and a
    MORE that had claimed the part after it meanwhile would have sent it out of order or
    skipped it. Two texts of MORE (a double tap), or a MORE and a new question, are
    different inbounds, which the per-inbound lock does not serialize. So a reply or a
    MORE waits, up to ANSWER_LOCK_WAIT_SECONDS, for the one before to finish, then goes
    on from whatever it left. Session-level, like `_one_run_per_inbound`, so no
    transaction stays open across the send. A wait that runs out is retried by the job.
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
        raise TransientTurnError("Another answer in this conversation is still being sent.") from None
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
    sent = _sent_answer(message_sid)
    if sent is not None:
        return TurnOutcome.ALREADY_SENT if sent.outbound_sid else _maybe_sent(sent.pk)

    inbound = _read(message_sid)
    locale = binding.conversation.locale
    if _held_remainder(binding) is not None and _is_more(inbound.body, locale):
        continued = _send_more(binding, inbound, message_sid, locale)
        if continued is not None:
            return continued
        # Another MORE took the last part meanwhile: this one is an ordinary text.

    reply = _post_message(binding.conversation, inbound, message_sid)
    if reply is None:
        return TurnOutcome.ENDED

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
    not_disclosed = _disclose_once(binding, inbound, message_sid, locale)
    if not_disclosed is not None:
        return not_disclosed
    return _send_reply(delivery, binding, inbound, locale)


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


def _sent_answer(message_sid: str) -> Optional[BenjiSmsDelivery]:
    """This inbound's reply or remainder row if it is out, or may be (`sent_at` with no
    SID)."""
    return (
        BenjiSmsDelivery.objects.filter(kind__in=_ANSWER_KINDS, inbound_sid=message_sid)
        .exclude(outbound_sid__isnull=True, sent_at__isnull=True)
        .only("pk", "outbound_sid")
        .first()
    )


def _held_remainder(binding: BenjiSmsBinding) -> Optional[BenjiSmsDelivery]:
    """The latest answer sent in this conversation, if part of it is still held for MORE.

    Only answers that are out, or may be: the person cannot ask for the rest of a reply
    that never left. A newer reply with nothing held means there is nothing to continue.
    Latest by `sent_at` (the mark), not by row: a reply's row is claimed before it is
    marked, with the disclosure's send in between, so a part sent on MORE meanwhile can
    have a later row and an earlier mark.
    """
    latest = (
        BenjiSmsDelivery.objects.filter(binding=binding, kind__in=_ANSWER_KINDS, sent_at__isnull=False)
        .order_by("-sent_at", "-pk")
        .only("pk", "message_id", "remainder_text")
        .first()
    )
    return latest if latest is not None and latest.remainder_text else None


def _is_more(body: str, locale: Optional[str]) -> bool:
    return is_one_of(body, [ENGLISH_MORE, reply_text(MORE_WORD, locale)])


def _cap(text: str, locale: Optional[str]) -> tuple[str, str]:
    """The text to send for `text`, at most REPLY_CAP characters with the MORE line when
    it was cut, and what is held back ("" when it all fits)."""
    text = text.strip()
    if len(text) <= REPLY_CAP:
        return text, ""
    line = reply_text(MORE_LINE, locale).replace(MORE_PLACEHOLDER, reply_text(MORE_WORD, locale))
    # A runaway translation of the line must not squeeze the answer to nothing.
    budget = max(REPLY_CAP - len(MORE_SEPARATOR) - len(line), REPLY_CAP // 2)
    head, rest = split_reply(text, budget)
    if not rest:
        return head, ""
    return f"{head}{MORE_SEPARATOR}{line}", rest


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
    """The stored reply as `{"message_id": UUID, "text": str}`, or None when the
    conversation closed in the meantime."""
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
    return {"message_id": message_id, "text": text}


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
            )
    except IntegrityError:
        # Another run of this job claimed it first. Anything else (the reply's message
        # row missing) is not that, and .get raises.
        return reply_rows.get()


def _send_reply(
    delivery: BenjiSmsDelivery, binding: BenjiSmsBinding, inbound: InboundMessage, locale: Optional[str]
) -> TurnOutcome:
    """Send the row's reply at most once, capped.

    The text sent is the row's own message, so the record always names what the person
    received, whichever run claimed the row. What the cap holds back is written to the
    row with the mark, so it is held exactly when the first part may be out.

    AT MOST ONCE. Before the request goes to Twilio, the row is marked as possibly sent
    (`sent_at`, no SID) in a transaction that commits. Every later run reads that mark as
    "may have gone out" and never resends, so nothing that happens from then on can text
    the person twice: a failed SID write, the soft time limit, a lost database, or a
    worker killed mid-send. The mark is cleared only where nothing can have left: Twilio
    refused or was never reached, a gate refused, or something failed before any
    request. A mark left by a killed worker is never retried; the rerun logs it
    (`outcome=maybe_sent`, WARNING), and whether the person got the text is for the
    delivery-status reconciliation of MFB-2648 to settle.

    Runs on one inbound are serialized by `_one_run_per_inbound`; the row lock in
    `_mark_attempt` keeps the check-and-mark atomic all the same.
    """
    # Everything but the request itself is worked out before the mark, so a failure
    # here leaves the reply unsent.
    text, remainder = _cap(delivery.message.text, locale)
    callback = status_callback_url()

    # Under the conversation's answer lock, so no MORE claims this reply's next part
    # until it is known whether the first part went out.
    with _one_answer_at_a_time(binding):
        marked = _mark_attempt(delivery, binding, remainder)
        if marked is not None:
            return marked
        return _deliver(delivery.pk, inbound, text, binding, callback, _clear_attempt)


def _send_more(
    binding: BenjiSmsBinding, inbound: InboundMessage, message_sid: str, locale: Optional[str]
) -> Optional[TurnOutcome]:
    """Answer MORE with the next part of the held reply, capped like the reply was. Its
    row holds what is left after it, for the next MORE. Returns None when nothing is held
    any more: another MORE took the last part while this one was read."""
    callback = status_callback_url()
    with _one_answer_at_a_time(binding):
        claimed = _claim_next_part(binding, message_sid, locale)
        if claimed is None or isinstance(claimed, TurnOutcome):
            return claimed
        row, text = claimed
        outcome = _deliver(row.pk, inbound, text, binding, callback, _drop_attempt)
    return TurnOutcome.CONTINUED if outcome is TurnOutcome.SENT else outcome


def _claim_next_part(
    binding: BenjiSmsBinding, message_sid: str, locale: Optional[str]
) -> Union[None, TurnOutcome, tuple[BenjiSmsDelivery, str]]:
    """Claim the next part of the held reply for this MORE: its row, created marked, and
    its text. None when nothing is held; a TurnOutcome when not to send. Called under
    `_one_answer_at_a_time`.

    The binding's row lock orders the claim against a new reply's mark (`_mark_attempt`
    takes it too), so whichever commits last has the later `sent_at` and is the answer
    the next MORE continues.
    """
    with transaction.atomic():
        _lock_binding(binding)
        # Last look before anything leaves, under the lock a STOP's commit holds.
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        held = _held_remainder(binding)
        if held is None:
            return None
        text, rest = _cap(held.remainder_text, locale)
        try:
            # Its own savepoint, so a refused insert leaves the transaction usable.
            with transaction.atomic():
                row = BenjiSmsDelivery.objects.create(
                    kind=BenjiSmsDeliveryKind.REMAINDER,
                    message_id=held.message_id,
                    binding=binding,
                    inbound_sid=message_sid,
                    remainder_text=rest,
                    sent_at=timezone.now(),
                )
        except IntegrityError:
            # Runs on one inbound are serialized, and this one found no part out, so
            # only a broken row gets here: re-raise unless it is the race after all.
            if BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REMAINDER, inbound_sid=message_sid).exists():
                return TurnOutcome.ALREADY_SENT
            raise
    return row, text


def _disclose_once(
    binding: BenjiSmsBinding, inbound: InboundMessage, message_sid: str, locale: Optional[str]
) -> Optional[TurnOutcome]:
    """Send the AI disclosure if this conversation has never had it. Returns None to go
    on to the reply, or why not to: the binding may no longer be answered, or a gate
    refused (and would refuse the reply too).

    A disclosure that may have gone out (marked, no SID) counts as sent: never twice.
    Errors are the send's own, as for the reply. One whose outcome is unknown fails the
    job before the reply, which stays unmarked and so retryable (MFB-2648).
    """
    disclosures = BenjiSmsDelivery.objects.filter(binding=binding, kind=BenjiSmsDeliveryKind.DISCLOSURE)
    if disclosures.exists():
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
    """Create the conversation's disclosure row already marked as possibly sent, and
    commit. Returns why not to send instead: a binding that may no longer be answered,
    or ALREADY_SENT when `existing` (the conversation's disclosure rows) has one, claimed
    by another text's run."""
    with transaction.atomic():
        # The binding's lock before the last look, so a STOP committing now (it holds
        # the lock) is seen rather than overtaken.
        _lock_binding(binding)
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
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
        outbound_sid = send_screen_sms(inbound.sender, text, white_label=binding.white_label, status_callback=callback)
    except BenjiSmsSendError as exc:
        # Twilio refused, or was never reached: nothing left.
        undo(delivery_pk)
        if exc.retryable:
            raise TransientTurnError(f"Text not sent (status={exc.status} code={exc.code}).") from None
        raise
    except BenjiSmsDeliveryUnknown:
        # The mark stays: the text may be out.
        raise
    except SoftTimeLimitExceeded:
        # The job's time ran out during the send, and Twilio may have the text.
        raise BenjiSmsDeliveryUnknown(SoftTimeLimitExceeded.__name__) from None
    except Exception:
        # `send_screen_sms` turns every failure of the request into one of its two
        # errors, so anything else came before a request: nothing left.
        undo(delivery_pk)
        raise
    if outbound_sid is None:
        # Refused by a gate before any request: nothing left.
        undo(delivery_pk)
        return TurnOutcome.REFUSED

    _record_sid(delivery_pk, outbound_sid)
    return TurnOutcome.SENT


def _mark_attempt(delivery: BenjiSmsDelivery, binding: BenjiSmsBinding, remainder: str) -> Optional[TurnOutcome]:
    """Mark the row as possibly sent, with what the cap held back, and commit. Returns
    why not to send instead, if anything: a reply already out (or possibly out), or a
    binding that may no longer be answered."""
    with transaction.atomic():
        # The binding first, as `_claim_next_part` takes it: a MORE's claim and this mark
        # cannot interleave, so `sent_at` order is the order answers were committed.
        _lock_binding(binding)
        row = BenjiSmsDelivery.objects.select_for_update().get(pk=delivery.pk)
        if row.outbound_sid:
            return TurnOutcome.ALREADY_SENT
        if row.sent_at:
            return _maybe_sent(row.pk)
        # Last look before anything leaves: a STOP may have landed during the model call.
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        BenjiSmsDelivery.objects.filter(pk=row.pk).update(sent_at=timezone.now(), remainder_text=remainder)
    return None


def _lock_binding(binding: BenjiSmsBinding) -> None:
    """Lock the binding's row until the transaction ends."""
    list(BenjiSmsBinding.objects.select_for_update().filter(pk=binding.pk).values_list("pk", flat=True))


def _clear_attempt(delivery_pk: int) -> None:
    """Take the mark off a reply that did not leave, so a retry can send it."""
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery_pk, outbound_sid__isnull=True).update(sent_at=None)
    except Exception as exc:
        # The send's own error is what leaves. The reply now reads as possibly sent and
        # will not be retried; this is its only trace. Class only: the text can quote ids.
        logger.error(
            "Benji SMS turn: delivery %s was not sent but stays marked as possibly sent (%s).",
            delivery_pk,
            type(exc).__name__,
        )


def _drop_attempt(delivery_pk: int) -> None:
    """Delete a row created marked (the disclosure's, a remainder's) whose text did not
    leave, so a retry can claim and send it afresh."""
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery_pk, outbound_sid__isnull=True).delete()
    except Exception as exc:
        # As in _clear_attempt: the row now reads as possibly sent and is never resent.
        logger.error(
            "Benji SMS turn: delivery %s was not sent but stays marked as possibly sent (%s).",
            delivery_pk,
            type(exc).__name__,
        )


def _record_sid(delivery_pk: int, outbound_sid: str) -> None:
    """Store the SID Twilio returned. The mark is already committed, so a failure here
    cannot lead to a second send; it only leaves the row without the SID the status
    callback looks it up by. `sent_at` keeps the mark's time, when the text was
    committed to go: `_held_remainder` orders answers by it."""
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery_pk).update(outbound_sid=outbound_sid)
    except BaseException as exc:
        # Class only: the text can quote the SID, which resolves to the number at Twilio.
        logger.error(
            "Benji SMS turn: delivery %s went out but its SID was not recorded (%s).",
            delivery_pk,
            type(exc).__name__,
        )
        raise


def _maybe_sent(delivery_pk: int) -> TurnOutcome:
    # WARNING: a person may be waiting on a reply that never left (a worker killed
    # mid-send). Nothing resends it.
    logger.warning("Benji SMS turn: delivery %s may have gone out; not resending.", delivery_pk)
    return TurnOutcome.MAYBE_SENT
