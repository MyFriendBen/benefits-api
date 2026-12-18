"""Benji SMS background jobs (MFB-2436; MFB-1916 proposal v3, decision 5).

ONE QUEUE, FIVE JOBS. Every job runs on the `benji_sms` queue, consumed by the
`worker` process type (Procfile) through the dedicated broker (benefits/celery_config.py).
`benji_sms_turn` generates the reply to one inbound text and sends its first text. The
inbound webhook (MFB-2439) enqueues it through `enqueue_turn`; the turn itself is
integrations/services/communications/benji_sms_turn.py (MFB-2440). A reply that needs
more texts sends each later one in a `benji_sms_reply_part` job, which the turn queues
and each part job queues for the next (MFB-2747).
`benji_sms_delete_media` deletes the pictures of one inbound MMS at Twilio (MFB-2439;
proposal v3, decision 7), enqueued by the webhook through `enqueue_media_deletion`.
A turn that fails for good queues two more from its dead letter (MFB-2648):
`benji_sms_apology` sends the fixed apology if none of the reply went out, and
`benji_sms_redact_inbound` blanks the inbound body at Twilio, which a finished turn also
queues. `benji_sms_ping` is not a job but a probe: it runs under the same policy, so
`manage.py benji_sms_worker_check` proves the path a job takes.

PAYLOADS CARRY IDS ONLY: the conversation id and the inbound Twilio MessageSid. Never
message text, the phone number or its hash (privacy companion §2). The worker reads
`From` from the message at Twilio when it sends.

AT LEAST ONCE. Jobs are acknowledged after they run and handed out again if the
worker dies mid-job (settings: CELERY_TASK_ACKS_LATE), so a turn can run twice. The
turn absorbs that by sending the inbound SID to ai-service as `client_message_id`
(ai-service answers a repeat with the stored reply) and by sending through one delivery
row per inbound, locked and checked before the send. A job is delivered at most MAX_DELIVERIES times, counted on the broker,
so one that kills its worker every time cannot loop.

RETRIES. Connection failures, timeouts and `TransientTurnError` are retried once, after
a fixed backoff: two attempts, the proposal's working figure. Anything else fails
at once. A job that fails its last attempt is dead-lettered: a `BenjiSmsDeadLetter`
row with ids and the error's class, and an ERROR log that reaches Sentry. So is a job
whose retry cannot be queued, and one delivered too many times.

SENTRY AND LOGS. Celery prints a job's arguments in its own log lines ("Task ...
received"), which Sentry also keeps as breadcrumbs; the turn task publishes with the SID
masked in that printed form (`argsrepr`), retries included. Sentry's Celery integration
attaches each job's arguments and stack locals to its events, and benefits/sentry_scrub.py
strips those from every Celery event and redacts anything shaped like a MessageSid from
every event, wherever it appears (exception text, breadcrumbs, request URLs).
"""

import logging
import math
import re
import uuid
from typing import Any, Optional

import redis
import requests
from celery import Task, shared_task
from celery.exceptions import Reject, SoftTimeLimitExceeded
from celery.result import AsyncResult
from celery.utils.saferepr import saferepr
from django.conf import settings

from benefits.celery_config import broker_client_kwargs
from integrations.services.communications.benji_sms import (
    BenjiSmsMediaError,
    BenjiSmsRedactError,
    delete_inbound_media,
    redact_inbound,
)

from .models import BenjiSmsDeadLetter

logger = logging.getLogger(__name__)

BENJI_SMS_QUEUE = "benji_sms"

# A Twilio message SID: SM (SMS) or MM (MMS), then 32 lowercase hex digits.
MESSAGE_SID_RE = re.compile(r"\A(SM|MM)[0-9a-f]{32}\Z")

# Two attempts in all, RETRY_BACKOFF_SECONDS apart (Celery's retry_backoff is
# base * 2**retries, so the one retry waits the base). No jitter: Celery's is "full",
# a random wait between 0 and the backoff, and a second attempt fired straight after a
# timeout mostly times out too. With one retry there is no herd to spread.
MAX_RETRIES = 1
RETRY_BACKOFF_SECONDS = 5
RETRY_BACKOFF_MAX_SECONDS = 30
# The retry after ai-service failed or went silent on the message call
# (`AiServiceMayStillBeWorking`) waits until ai-service must be done with the first call.
# Its router may answer at 30s, or the connection drop sooner, but its dyno carries on: one
# Fireworks call of 20s, a 0.5s pause and a second of 20s, then the write, about 41s from
# the start of the call. A retry before then could miss the stored exchange by
# `client_message_id` and pay for a second reply. So the retry runs this long after the
# call STARTED (never sooner than RETRY_BACKOFF_SECONDS after the failure).
AI_SERVICE_BUSY_SECONDS = 45
# Redaction waits this long after the turn before its first attempt. On staging Twilio
# answered 404 to an update two seconds after the text came in and blanked the same
# message minutes later (MFB-2648); a message seconds old is not reliably updatable.
REDACTION_DELAY_SECONDS = 30
# A redaction that still gets a 404 tries once more this much later. A second 404 is
# dead-lettered: the body may still be at Twilio, so it must raise the alarm.
REDACTION_NOT_FOUND_RETRY_SECONDS = 45

# Per attempt. A turn makes one ai-service call, AI_SERVICE_WORKER_TIMEOUT (35s,
# screener/assistant.py), and up to three Twilio calls at 10s each: read the inbound's
# `From`, send the disclosure on a first reply, and send the reply's first text. Each
# later text is a `benji_sms_reply_part` job of its own, with these limits of its own: a
# Twilio read and one send. So no reply is long enough to run a job out of time
# (benji_sms_turn.py, LONG REPLIES). Plus up to 12s waiting for another text in the same
# conversation to finish sending (ANSWER_LOCK_WAIT_SECONDS), plus the database: about
# 77s for a turn when each call ends at its timeout. A turn that first sends an earlier
# reply's owed texts (benji_sms_turn.py, EARLIER REPLY OWED, MFB-3026) adds up to 5s
# waiting for that reply's own run (EARLIER_REPLY_WAIT_SECONDS), a second answer-lock
# wait of up to 12s, and sends started in the first 5s (EARLIER_REPLY_SEND_SECONDS), the
# last up to 10s: about 109s, inside the soft limit. Those timeouts bound connecting and
# reading separately, so a call that is slow at both could take twice as long; a Twilio
# send usually takes well under a second. The soft limit raises SoftTimeLimitExceeded
# inside the job, which fails it through on_failure and so dead-letters it. One that lands
# during a Twilio send of a reply's text or the disclosure is SendOutcomeUnknown: the text
# is owed and the job's retry sends it again (benji_sms_turn.py, AT LEAST ONCE, MFB-3025).
# If that fails too, a reply text that may be out gets no apology; an unknown disclosure
# does, as none of the reply went out. The hard limit kills the worker child, and Celery then skips on_failure: it
# logs "Hard time limit (125s) exceeded for ..." at ERROR (Sentry sees it) but writes no
# dead-letter row. Only a job that swallows the soft limit, or hangs where Python cannot
# interrupt it, gets that far. The broker's visibility_timeout (settings, 300s) must
# outlast the longest a fetched job can stay unacknowledged, or a slow job is handed out
# twice: the countdown, then a wait for a free child (up to one attempt), then its own
# attempt. That is the longest countdown (AI_SERVICE_BUSY_SECONDS and
# REDACTION_NOT_FOUND_RETRY_SECONDS, 45; REDACTION_DELAY_SECONDS is 30) +
# 2 * TIME_LIMIT_SECONDS: 45 + 250 = 295s. Keep every countdown at 45s or less.
# That bound is per job, not under a burst. The prefetch limit of one per child does not
# cap countdown jobs: the worker holds every one it fetches, and each held one lets it
# fetch one more message of any kind (every finished turn queues a redaction, so a burst
# of texts means many). A job queued behind that backlog can outlast the timeout and be
# handed out again. Both runs are safe: a turn's second run finds the inbound taken or
# replays the stored reply (benji_sms_turn.py, ONE RUN AT A TIME), and redaction is
# idempotent. `worker_eta_task_limit` would cap the backlog, but at the cap the worker
# stops taking new texts too, so it is left unset at pilot volume (MFB-2648 review).
SOFT_TIME_LIMIT_SECONDS = 115
TIME_LIMIT_SECONDS = 125

# Deliveries of one job before it is dead-lettered unrun: its two attempts, plus one
# redelivery after a lost worker (a deploy or a crash mid-job). Only a job that keeps
# killing its worker child reaches the cap, which CELERY_TASK_REJECT_ON_WORKER_LOST would
# otherwise requeue forever.
MAX_DELIVERIES = MAX_RETRIES + 2
# The count lives on the broker under this prefix, and expires well after any job could
# still be redelivered (the visibility timeout is 300s).
DELIVERY_COUNT_PREFIX = "benji_sms:deliveries:"
DELIVERY_COUNT_TTL_SECONDS = 3600


class TransientTurnError(Exception):
    """A failure worth a second attempt that requests would not raise on its own.

    For the turn to raise on, e.g., a 5xx from ai-service or a retryable Twilio error.
    Its message never reaches the dead-letter row, but it does reach logs and Sentry,
    so it must not quote message text, numbers or hashes.
    """


class AiServiceMayStillBeWorking(TransientTurnError):
    """ai-service failed, timed out or could not be reached on the message call, and may
    still store the exchange. Retried once like any TransientTurnError, but `countdown`
    seconds later: what is left of AI_SERVICE_BUSY_SECONDS since the call started, so the
    retry replays what ai-service stored."""

    def __init__(self, message: str, elapsed: float = 0.0) -> None:
        self.elapsed = elapsed
        super().__init__(message)

    def __reduce__(self) -> tuple:
        # Celery rebuilds a failed job's exception from `args`; keep `elapsed` with it.
        return (type(self), (self.args[0], self.elapsed))

    @property
    def countdown(self) -> int:
        return max(RETRY_BACKOFF_SECONDS, math.ceil(AI_SERVICE_BUSY_SECONDS - self.elapsed))


class InboundNotFoundAtTwilio(TransientTurnError):
    """Twilio answered 404 to the redaction of an inbound it delivered to us moments ago.
    Retried once, REDACTION_NOT_FOUND_RETRY_SECONDS later; dead-lettered after that."""


class TooManyDeliveries(Exception):
    """The job was handed out MAX_DELIVERIES times without finishing."""


class BrokerNotConfigured(RuntimeError):
    """No broker is attached and tasks are not eager, so a job would go nowhere."""


RETRYABLE_ERRORS = (TransientTurnError, requests.ConnectionError, requests.Timeout)


def _uuid_or_none(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def _sid_or_none(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and MESSAGE_SID_RE.match(value) else None


_broker_client: Optional[redis.Redis] = None


def _count_delivery(task_id: str) -> int:
    """Count one more delivery of this job on the broker, and return the total."""
    global _broker_client
    url = settings.CELERY_BROKER_URL
    if _broker_client is None:
        _broker_client = redis.Redis.from_url(url, **broker_client_kwargs(url))
    key = f"{DELIVERY_COUNT_PREFIX}{task_id}"
    pipe = _broker_client.pipeline()
    pipe.incr(key)
    pipe.expire(key, DELIVERY_COUNT_TTL_SECONDS)
    count, _ = pipe.execute()
    return int(count)


class BenjiSmsTask(Task):
    """Retry and dead-letter policy shared by every job on the Benji SMS queue."""

    autoretry_for = RETRYABLE_ERRORS
    max_retries = MAX_RETRIES
    retry_backoff = RETRY_BACKOFF_SECONDS
    retry_backoff_max = RETRY_BACKOFF_MAX_SECONDS
    retry_jitter = False
    soft_time_limit = SOFT_TIME_LIMIT_SECONDS
    time_limit = TIME_LIMIT_SECONDS

    def dead_letter_ids(self, args: tuple, kwargs: dict) -> tuple[Optional[str], Optional[str]]:
        """(conversation id, inbound SID) for this job's dead-letter row. None for jobs
        that carry neither."""
        return None, None

    def before_start(self, task_id: str, args: tuple, kwargs: dict) -> None:
        """Refuse a job delivered more than MAX_DELIVERIES times.

        Raising here fails the job through on_failure, so it is dead-lettered without
        running. Skipped in eager mode, where nothing is delivered. If the broker cannot
        count (it is full or down), the job runs: a count is not worth a lost reply.
        """
        if self.request.is_eager or not settings.CELERY_BROKER_URL:
            return
        try:
            deliveries = _count_delivery(task_id)
        except redis.RedisError as exc:
            logger.warning("Benji SMS job %s: delivery not counted (%s).", task_id, type(exc).__name__)
            return
        if deliveries > MAX_DELIVERIES:
            raise TooManyDeliveries(f"Delivered {deliveries} times; the cap is {MAX_DELIVERIES}.")

    def retry(
        self,
        args: Optional[tuple] = None,
        kwargs: Optional[dict] = None,
        exc: Optional[BaseException] = None,
        throw: bool = True,
        eta: Any = None,
        countdown: Optional[float] = None,
        max_retries: Optional[int] = None,
        **options: Any,
    ) -> Any:
        """Celery's retry, plus a dead letter when the next attempt cannot be queued.

        When publishing the retry fails (a full or unreachable broker), Celery raises
        Reject(requeue=False): the message is deleted and on_failure never runs, so the
        job would vanish with no row and no alarm.
        """
        try:
            return super().retry(
                args=args,
                kwargs=kwargs,
                exc=exc,
                throw=throw,
                eta=eta,
                countdown=countdown,
                max_retries=max_retries,
                **options,
            )
        except Reject as reject:
            request = self.request
            self.dead_letter(
                exc if exc is not None else reject.reason,
                request.id,
                tuple(request.args or ()),
                dict(request.kwargs or {}),
            )
            raise

    def on_failure(self, exc: BaseException, task_id: str, args: tuple, kwargs: dict, einfo: Any) -> None:
        """Celery calls this once per job, when it fails for good: a retryable error on
        the last attempt, or any other error on any attempt. Earlier attempts go through
        on_retry instead."""
        self.dead_letter(exc, task_id, args, kwargs)

    def dead_letter(self, exc: BaseException, task_id: str, args: tuple, kwargs: dict) -> None:
        """Record the job as failed for good, and raise the alarm."""
        attempts = self.request.retries + 1
        error_type = f"{type(exc).__module__}.{type(exc).__qualname__}"
        conversation_id, inbound_sid = self.dead_letter_ids(args, kwargs)
        # Never let recording the failure raise out of the failure handler: Celery would
        # log that error in place of the job's own.
        try:
            dead_letter = BenjiSmsDeadLetter.objects.record(
                task_name=self.name,
                task_id=task_id,
                attempts=attempts,
                error_type=error_type,
                conversation_id=conversation_id,
                inbound_sid=inbound_sid,
            )
        except Exception:
            logger.exception(
                "Benji SMS job %s (%s) failed every attempt and could not be dead-lettered.", task_id, self.name
            )
            return
        # The alarm. Ids and the error class only: no SID (it resolves to the number at
        # Twilio) and no exception message.
        logger.error(
            "Benji SMS job dead-lettered: %s failed %d attempt(s) with %s (dead letter %s, task %s, conversation %s).",
            self.name,
            attempts,
            error_type,
            dead_letter.pk,
            task_id,
            dead_letter.conversation_id,
        )


# What a MessageSid argument prints as in Celery's log lines and task events.
MASKED_SID = "<MessageSid>"


def _mask_sid(value: Any) -> Any:
    return MASKED_SID if _sid_or_none(value) else value


class SidMaskingTask(BenjiSmsTask):
    """A job that takes a MessageSid, which must not reach Celery's log lines."""

    def apply_async(
        self, args: Optional[tuple] = None, kwargs: Optional[dict] = None, *rest: Any, **options: Any
    ) -> AsyncResult:
        """Publish with the SID masked in the printed form of the arguments.

        Celery logs `argsrepr` ("Task ... received") and Sentry keeps those lines as
        breadcrumbs. A retry publishes a fresh message through here too, and Celery does
        not carry the first message's argsrepr over, so masking at enqueue alone would
        let the retry print the SID.
        """
        options.setdefault("argsrepr", saferepr(tuple(_mask_sid(arg) for arg in (args or ()))))
        options.setdefault("kwargsrepr", saferepr({key: _mask_sid(value) for key, value in (kwargs or {}).items()}))
        return super().apply_async(args, kwargs, *rest, **options)


class TurnIdsTask(SidMaskingTask):
    """A job whose arguments are (conversation_id, message_sid)."""

    def dead_letter_ids(self, args: tuple, kwargs: dict) -> tuple[Optional[str], Optional[str]]:
        conversation_id = kwargs.get("conversation_id", args[0] if len(args) > 0 else None)
        message_sid = kwargs.get("message_sid", args[1] if len(args) > 1 else None)
        return _uuid_or_none(conversation_id), _sid_or_none(message_sid)


class BenjiSmsTurnTask(TurnIdsTask):
    def dead_letter(self, exc: BaseException, task_id: str, args: tuple, kwargs: dict) -> None:
        """Dead-letter the turn, then queue what a turn that failed for good still owes
        the person (MFB-2648): the apology, which sends only if none of the reply went
        out, and the redaction of the inbound body at Twilio. Both are their own jobs, so
        they get attempts and time of their own; this one may be past its soft limit."""
        super().dead_letter(exc, task_id, args, kwargs)
        conversation_id, message_sid = self.dead_letter_ids(args, kwargs)
        if conversation_id is None or message_sid is None:
            return
        owed = (
            ("apology", lambda: enqueue_apology(conversation_id, message_sid)),
            ("redaction", lambda: enqueue_redaction(message_sid, conversation_id)),
        )
        for what, enqueue in owed:
            try:
                enqueue()
            except Exception as error:
                # Never raise out of the failure handler. Class only: no SID.
                logger.error(
                    "Benji SMS turn %s failed for good and its %s could not be queued (%s; conversation %s).",
                    task_id,
                    what,
                    type(error).__name__,
                    conversation_id,
                )


def _turn_payload(conversation_id: Any, message_sid: Any) -> tuple[str, str]:
    """The job's two arguments, normalized. Raises ValueError on anything else, without
    echoing the value."""
    conversation = _uuid_or_none(conversation_id)
    if conversation is None:
        raise ValueError("conversation_id must be a UUID.")
    sid = _sid_or_none(message_sid)
    if sid is None:
        raise ValueError("message_sid must be a Twilio message SID (SM or MM, then 32 hex digits).")
    return conversation, sid


@shared_task(base=BenjiSmsTurnTask, bind=True, name="screener.benji_sms_turn", queue=BENJI_SMS_QUEUE)
def benji_sms_turn(self: BenjiSmsTurnTask, conversation_id: str, message_sid: str) -> str:
    """Generate and send Benji's reply to one inbound text. Returns how the turn ended.

    The turn is `integrations.services.communications.benji_sms_turn.run_turn` (MFB-2440),
    which absorbs a second run of the same text.
    """
    # Imported here: the turn module imports this one for TransientTurnError, and pulls
    # in the assistant's context builder, which the webhook process never needs.
    from integrations.services.communications.benji_sms_turn import run_turn

    conversation, sid = _turn_payload(conversation_id, message_sid)
    try:
        return run_turn(conversation, sid).value
    except AiServiceMayStillBeWorking as exc:
        # Same one retry as autoretry_for would give, on a longer countdown. Past the
        # last attempt, Celery raises `exc`, and on_failure dead-letters it.
        raise self.retry(exc=exc, countdown=exc.countdown)


@shared_task(base=TurnIdsTask, name="screener.benji_sms_reply_part", queue=BENJI_SMS_QUEUE)
def benji_sms_reply_part(conversation_id: str, message_sid: str) -> str:
    """Send the next later text of one inbound's reply, and queue the job for the one after
    (MFB-2747). Returns how it ended.

    The turn queues it once the reply's first text is out. A failure for good is
    dead-lettered, with no apology: the reply is partly out, and the unsent retry
    (`benji_sms_unsent`) queues the rest again.
    """
    from integrations.services.communications.benji_sms_turn import send_reply_part

    conversation, sid = _turn_payload(conversation_id, message_sid)
    return send_reply_part(conversation, sid).value


@shared_task(base=TurnIdsTask, name="screener.benji_sms_apology", queue=BENJI_SMS_QUEUE)
def benji_sms_apology(conversation_id: str, message_sid: str) -> str:
    """Send the fixed apology for a turn that failed every attempt, if none of its reply
    went out (MFB-2648). Returns how it ended.

    Queued only by the turn's dead letter. At most once per inbound: the apology is the
    inbound's one fixed reply (`claim_fixed`), and once it is claimed the turn treats the
    inbound as answered. A Twilio refusal worth another attempt (429, 5xx, never
    reached), a failed read of the inbound's `From`, and another run holding the inbound
    are retried; a refusal for good or by a gate is logged and not retried.
    """
    from integrations.services.communications.benji_sms_turn import apologize

    conversation, sid = _turn_payload(conversation_id, message_sid)
    return apologize(conversation, sid).value


class RedactionTask(SidMaskingTask):
    def dead_letter_ids(self, args: tuple, kwargs: dict) -> tuple[Optional[str], Optional[str]]:
        message_sid = kwargs.get("message_sid", args[0] if len(args) > 0 else None)
        conversation_id = kwargs.get("conversation_id", args[1] if len(args) > 1 else None)
        return _uuid_or_none(conversation_id), _sid_or_none(message_sid)


@shared_task(bind=True, base=RedactionTask, name="screener.benji_sms_redact_inbound", queue=BENJI_SMS_QUEUE)
def benji_sms_redact_inbound(self: RedactionTask, message_sid: str, conversation_id: Optional[str] = None) -> bool:
    """Blank one inbound text's body at Twilio once its turn is over (MFB-2648; privacy
    companion v3, item 6). Returns whether a message was redacted.

    Queued REDACTION_DELAY_SECONDS after the turn (`enqueue_redaction`). `conversation_id`
    is only for the dead-letter row, as for the media deletion. Safe to run twice. A
    failure Twilio might not repeat is retried, and so is a 404, on a longer countdown;
    one that fails every attempt is dead-lettered, which is the alarm that the body may
    still be at Twilio: blank it from the console or the API.
    """
    sid = _sid_or_none(message_sid)
    if sid is None:
        raise ValueError("message_sid must be a Twilio message SID (SM or MM, then 32 hex digits).")
    try:
        return redact_inbound(sid)
    except BenjiSmsRedactError as exc:
        if exc.not_found:
            # Same one retry as autoretry_for would give, on a longer countdown, and the
            # same budget: a 404 after a retried 5xx is dead-lettered at once. Past the
            # last attempt, Celery raises the error, and on_failure dead-letters it.
            # Logged so the worker log shows how long Twilio took (no SID).
            logger.warning(
                "Benji SMS redaction: Twilio answered 404 on attempt %d (conversation %s).",
                self.request.retries + 1,
                _uuid_or_none(conversation_id),
            )
            not_found = InboundNotFoundAtTwilio("Twilio answered 404 to the inbound's redaction.")
            raise self.retry(exc=not_found, countdown=REDACTION_NOT_FOUND_RETRY_SECONDS)
        if exc.retryable:
            raise TransientTurnError(f"Inbound redaction failed at Twilio (status={exc.status}).") from None
        raise


class BenjiSmsMediaTask(SidMaskingTask):
    def dead_letter_ids(self, args: tuple, kwargs: dict) -> tuple[Optional[str], Optional[str]]:
        """The SID is kept only alongside a conversation (a stranger's picture has none):
        `BenjiSmsDeadLetterManager.record` drops a SID that has nothing to cascade with."""
        message_sid = kwargs.get("message_sid", args[0] if len(args) > 0 else None)
        conversation_id = kwargs.get("conversation_id", args[1] if len(args) > 1 else None)
        return _uuid_or_none(conversation_id), _sid_or_none(message_sid)


@shared_task(base=BenjiSmsMediaTask, name="screener.benji_sms_delete_media", queue=BENJI_SMS_QUEUE)
def benji_sms_delete_media(message_sid: str, conversation_id: Optional[str] = None) -> int:
    """Delete the media Twilio holds for one inbound message. Returns how many files.

    `conversation_id` is only for the dead-letter row, so a failure can be traced to a
    conversation and is deleted with it. Safe to run twice: deleted media stays deleted.
    A failure Twilio might not repeat is retried; one that fails every attempt, or that
    a retry cannot fix (no Twilio credentials), is dead-lettered. The dead letter is the
    alarm that this job could not confirm the deletion: check the message's media at
    Twilio, since a replayed webhook queues a second job that may already have done it.
    """
    sid = _sid_or_none(message_sid)
    if sid is None:
        raise ValueError("message_sid must be a Twilio message SID (SM or MM, then 32 hex digits).")
    try:
        return delete_inbound_media(sid)
    except SoftTimeLimitExceeded:
        # Up to ten files at up to 10s each can outlast one attempt. The next attempt
        # lists and deletes what is left.
        raise TransientTurnError("Media deletion ran out of time.") from None
    except BenjiSmsMediaError as exc:
        if exc.retryable:
            raise TransientTurnError(f"Media deletion failed at Twilio (status={exc.status}).") from None
        raise


@shared_task(base=BenjiSmsTask, name="screener.benji_sms_ping", queue=BENJI_SMS_QUEUE, ignore_result=False)
def benji_sms_ping(fail: bool = False) -> str:
    """Probe for benji_sms_worker_check. `fail` raises a retryable error on every attempt,
    so the job is retried and then dead-lettered exactly as a failing turn would be."""
    if fail:
        raise TransientTurnError("Forced failure from benji_sms_worker_check --fail.")
    return "pong"


def require_broker() -> None:
    """Raise BrokerNotConfigured unless a job would actually reach a worker.

    Without a broker URL Celery falls back to an AMQP broker on localhost, and a publish
    fails with a connection-refused error that does not name the missing setting.
    """
    if not settings.CELERY_TASK_ALWAYS_EAGER and not settings.CELERY_BROKER_URL:
        raise BrokerNotConfigured("CELERY_BROKER_URL is not set and Celery is not in eager mode.")


def enqueue_turn(conversation_id: Any, message_sid: Any) -> AsyncResult:
    """Queue the reply to one inbound text. The only way the webhook starts a turn.

    Raises ValueError on a payload that is not a conversation id and a MessageSid, and
    BrokerNotConfigured when there is nowhere to send it.
    """
    conversation, sid = _turn_payload(conversation_id, message_sid)
    require_broker()
    return benji_sms_turn.apply_async(args=(conversation, sid), queue=BENJI_SMS_QUEUE)


def enqueue_reply_part(conversation_id: Any, message_sid: Any) -> AsyncResult:
    """Queue the next later text of one inbound's reply. Same checks as `enqueue_turn`."""
    conversation, sid = _turn_payload(conversation_id, message_sid)
    require_broker()
    return benji_sms_reply_part.apply_async(args=(conversation, sid), queue=BENJI_SMS_QUEUE)


def enqueue_media_deletion(message_sid: Any, conversation_id: Any = None) -> AsyncResult:
    """Queue the deletion of one inbound message's media at Twilio.

    `conversation_id` is optional: a picture from a number with no conversation is
    deleted all the same. Raises ValueError on anything that is not a MessageSid (or
    not a UUID, when a conversation is given), and BrokerNotConfigured when there is
    nowhere to send it.
    """
    sid = _sid_or_none(message_sid)
    if sid is None:
        raise ValueError("message_sid must be a Twilio message SID (SM or MM, then 32 hex digits).")
    conversation = None
    if conversation_id is not None:
        conversation = _uuid_or_none(conversation_id)
        if conversation is None:
            raise ValueError("conversation_id must be a UUID.")
    require_broker()
    return benji_sms_delete_media.apply_async(args=(sid, conversation), queue=BENJI_SMS_QUEUE)


def enqueue_apology(conversation_id: Any, message_sid: Any) -> AsyncResult:
    """Queue the apology for a turn that failed for good (MFB-2648). Raises ValueError on
    a payload that is not a conversation id and a MessageSid, and BrokerNotConfigured when
    there is nowhere to send it."""
    conversation, sid = _turn_payload(conversation_id, message_sid)
    require_broker()
    return benji_sms_apology.apply_async(args=(conversation, sid), queue=BENJI_SMS_QUEUE)


def enqueue_redaction(message_sid: Any, conversation_id: Any = None) -> AsyncResult:
    """Queue the redaction of one inbound text's body at Twilio (MFB-2648), to run
    REDACTION_DELAY_SECONDS from now. Same checks as `enqueue_media_deletion`."""
    sid = _sid_or_none(message_sid)
    if sid is None:
        raise ValueError("message_sid must be a Twilio message SID (SM or MM, then 32 hex digits).")
    conversation = None
    if conversation_id is not None:
        conversation = _uuid_or_none(conversation_id)
        if conversation is None:
            raise ValueError("conversation_id must be a UUID.")
    require_broker()
    return benji_sms_redact_inbound.apply_async(
        args=(sid, conversation), queue=BENJI_SMS_QUEUE, countdown=REDACTION_DELAY_SECONDS
    )
