"""One Benji SMS turn: the worker's answer to one inbound text (MFB-2440).

Design: MFB-1916 proposal v3, decisions 3, 5 and 6. Runs inside the
`screener.benji_sms_turn` job (screener/tasks.py), which owns retries and dead letters.
The inbound webhook (benji_sms_inbound.py) decided the text deserves a model turn and
queued it with two ids: the conversation and the inbound MessageSid.

IN ORDER
1. Load the conversation and its binding. Stop if the binding has ended, the phone was
   revoked, or the channel was switched off since the text was queued.
2. Stop if this inbound already has a reply out: a replayed or redelivered job.
3. Read the text and its `From` back from Twilio (`read_inbound`). Neither is in the
   job payload, and neither is written to our database by this module.
4. Refresh the conversation's context through ai-service's start call, with
   `_build_context(screen)`, as the web widget does when it opens. ai-service adds the
   screen's web turns to the prompt on every turn itself (MFB-2432), so nothing is
   seeded from here.
5. Post the text to ai-service with `channel: sms` and the inbound SID as
   `client_message_id`. A second post of the same SID returns the stored exchange
   instead of generating a new reply.
6. Claim the reply's delivery row (one per inbound, enforced by the database), send it
   to the inbound's `From` under a row lock, and store the outbound SID.

LEFT TO THE REST OF MFB-2440: the disclosure and the 450-character cap with MORE
(MFB-2646), the revocation intent (MFB-2647), and the apology, the redaction of the
inbound body at Twilio and the retry of a stored-but-unsent reply (MFB-2648).

RETRIES. Failures worth another attempt raise `TransientTurnError` (or requests'
connection and timeout errors, which the job retries too). Anything else fails the job
at once and dead-letters it. A send whose outcome is unknown is never retried: its row
gets `sent_at` with no `outbound_sid`, which every later run reads as "may have gone
out", and the job dead-letters as the alarm.

NOTHING HERE LOGS OR RAISES the number, the text, the reply or the SID. Log lines and
errors carry the outcome, ids that resolve to nothing at Twilio, and status codes.
"""

import enum
import logging
import uuid
from typing import Any, Optional

import requests
from celery.exceptions import SoftTimeLimitExceeded
from django.db import IntegrityError, transaction
from django.utils import timezone

from screener.assistant import (
    AI_SERVICE_WORKER_TIMEOUT,
    CONTEXT_PREFETCH,
    _build_context,
    ai_service_request,
)
from screener.models import (
    AssistantChannel,
    AssistantConversation,
    AssistantConversationStatus,
    BenjiSmsBinding,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    Screen,
)
from screener.tasks import TransientTurnError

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

logger = logging.getLogger(__name__)

SMS_CHANNEL = AssistantChannel.SMS.value
# ai-service's answer to a message for a conversation that is no longer active.
CONVERSATION_CLOSED = "conversation_closed"


class TurnOutcome(str, enum.Enum):
    """How a turn ended without an error. One is logged per turn."""

    SENT = "sent"
    # A reply for this inbound is already out, or may be: a replayed job.
    ALREADY_SENT = "already_sent"
    # The conversation was deleted while the text was queued (a deletion request).
    GONE = "gone"
    # The binding closed or expired, or ai-service found the conversation closed.
    ENDED = "ended"
    REVOKED = "revoked"
    CHANNEL_OFF = "channel_off"
    # ai-service's start call returned a conversation other than this binding's: the
    # binding ended between our check and the call. Nothing to answer.
    SUPERSEDED = "superseded"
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

    stopped = _stopped(binding)
    if stopped is not None:
        return stopped
    if _already_sent(message_sid):
        return TurnOutcome.ALREADY_SENT

    inbound = _read(message_sid)
    conversation = binding.conversation
    screen = (
        Screen.objects.select_related("white_label")
        .prefetch_related(*CONTEXT_PREFETCH)
        .filter(uuid=conversation.screen_uuid)
        .order_by("pk")
        .first()
    )
    if screen is None:
        raise BenjiSmsTurnError(f"Conversation {conversation_id} has no screen.")

    if not _refresh_context(conversation, screen):
        return TurnOutcome.SUPERSEDED
    reply = _post_message(conversation, inbound, message_sid)
    if reply is None:
        return TurnOutcome.ENDED

    delivery = _claim_reply(binding, message_sid, reply["message_id"])
    return _send_reply(delivery, binding, inbound, reply["text"])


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


def _already_sent(message_sid: str) -> bool:
    """Whether a reply to this inbound is out, or may be (`sent_at` with no SID)."""
    return (
        BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.REPLY, inbound_sid=message_sid)
        .exclude(outbound_sid__isnull=True, sent_at__isnull=True)
        .exists()
    )


def _read(message_sid: str) -> InboundMessage:
    try:
        return read_inbound(message_sid)
    except BenjiSmsReadError as exc:
        if exc.retryable:
            raise TransientTurnError(f"Inbound not read at Twilio (status={exc.status}).") from None
        raise


def _ai_service(path: str, body: dict, what: str) -> Optional[dict]:
    """POST to ai-service on the worker's budget. Returns the decoded body, or None when
    ai-service says the conversation is closed. requests' connection and timeout errors
    propagate: the job retries those."""
    response = ai_service_request("POST", path, json_body=body, timeout=AI_SERVICE_WORKER_TIMEOUT)
    status = response.status_code
    if status == 429 or status >= 500:
        raise TransientTurnError(f"ai-service answered {status} to the {what}.")
    try:
        data: Any = response.json()
    except ValueError:
        if 200 <= status < 300:
            raise TransientTurnError(f"ai-service sent an unreadable {status} to the {what}.") from None
        data = None
    if status == 409 and _error_code(data) == CONVERSATION_CLOSED:
        return None
    if not 200 <= status < 300 or not isinstance(data, dict):
        raise BenjiSmsTurnError(f"ai-service refused the {what}: status={status} code={_error_code(data)}")
    return data


def _error_code(data: Any) -> Optional[str]:
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def _refresh_context(conversation: AssistantConversation, screen: Screen) -> bool:
    """Send ai-service fresh context for this screen. False when ai-service answered
    with a conversation other than this one.

    The start call is how the web widget refreshes context too: ai-service returns the
    screen's active conversation on this channel with its snapshot updated, recording
    any change to the eligible programs (MFB-1938). It creates one when there is none,
    which here means the binding ended after `_stopped` looked. That new conversation is
    left alone: an on-ramp may be about to bind it, and an unbound, empty one does no
    harm (the next on-ramp on this screen is handed it).
    """
    payload = {
        "screen_uuid": str(screen.uuid),
        "white_label": screen.white_label.code,
        "locale": screen.supported_language_code(conversation.locale),
        "context": _build_context(screen),
        "channel": SMS_CHANNEL,
    }
    data = _ai_service("/v1/conversations", payload, "context refresh")
    returned = _uuid_or_none(data.get("conversation_id") if data else None)
    if returned == conversation.pk:
        return True
    logger.warning(
        "Benji SMS turn: context refresh for conversation %s returned conversation %s; dropping the turn.",
        conversation.pk,
        returned,
    )
    return False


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
    delivery: BenjiSmsDelivery, binding: BenjiSmsBinding, inbound: InboundMessage, text: str
) -> TurnOutcome:
    """Send the stored reply once, under a lock on its row.

    The lock is held across the Twilio call (10 s at most), so a second run of the same
    job waits and then finds the SID instead of sending again. A send whose outcome is
    unknown is recorded as `sent_at` with no SID, committed, and only then raised, so no
    later run resends it.
    """
    result = _send_locked(delivery, binding, inbound, text)
    if isinstance(result, BenjiSmsDeliveryUnknown):
        raise result
    return result


def _send_locked(
    delivery: BenjiSmsDelivery, binding: BenjiSmsBinding, inbound: InboundMessage, text: str
) -> "TurnOutcome | BenjiSmsDeliveryUnknown":
    """`_send_reply`'s transaction. Returns, rather than raises, an unknown outcome, so
    the `sent_at` that records it commits."""
    with transaction.atomic():
        row = BenjiSmsDelivery.objects.select_for_update().get(pk=delivery.pk)
        if row.outbound_sid or row.sent_at:
            return TurnOutcome.ALREADY_SENT
        # Last look before anything leaves: a STOP may have landed during the model call.
        stopped = _stopped(binding)
        if stopped is not None:
            return stopped
        try:
            outbound_sid = send_screen_sms(
                inbound.sender, text, white_label=binding.white_label, status_callback=status_callback_url()
            )
        except BenjiSmsSendError as exc:
            if exc.retryable:
                raise TransientTurnError(f"Reply not sent (status={exc.status} code={exc.code}).") from None
            raise
        except (BenjiSmsDeliveryUnknown, SoftTimeLimitExceeded) as exc:
            # SoftTimeLimitExceeded: the job's time ran out during the send, and Twilio
            # may have the text.
            row.sent_at = timezone.now()
            row.save(update_fields=["sent_at"])
            if isinstance(exc, BenjiSmsDeliveryUnknown):
                return exc
            return BenjiSmsDeliveryUnknown(type(exc).__name__)
        if outbound_sid is None:
            return TurnOutcome.REFUSED
        row.outbound_sid = outbound_sid
        row.sent_at = timezone.now()
        row.save(update_fields=["outbound_sid", "sent_at"])
        return TurnOutcome.SENT
