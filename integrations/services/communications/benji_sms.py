"""The one place Benji SMS leaves benefits-api.

Benji over SMS ships dark (MFB-2433). Every Benji text goes through one of two
functions, and both refuse unless every gate that applies holds:

``send_screen_sms`` is for anything sent on behalf of a screen. Gates:
  1. ``BENJI_SMS_OUTBOUND_ENABLED`` is set to a true value. Read fail-closed: missing,
     empty or anything unrecognised means off. This is the global kill switch.
  2. A white label is given and ``white_label.has_feature("benji_sms")``. A missing
     white label refuses: it never means "skip the flag".
  3. ``settings.DEBUG`` is off, so local work never reaches Twilio.
  4. Twilio credentials and a sending number are configured.

``send_fixed_reply`` is for fixed replies that belong to no white label (stranger,
expired, shared). Same gates minus the flag.

Nothing else should send Benji texts or call ``twilio_client()``. The Save My Results
text in ``message.py`` is a separate path with its own client and is not gated here.

Both return a ``SentText``: the message SID and, when Twilio says, how many billed
segments the text took (MFB-2441, for the daily spend alarm). The status callback does
not carry the count, so the send's answer is where it comes from.

Four calls here send nothing. ``delete_inbound_media`` deletes the pictures of an
inbound MMS at Twilio (MFB-2439; proposal v3, decision 7). It is not behind the kill
switch or the flag, because turning Benji off must not leave people's pictures at
Twilio. ``read_inbound`` reads one inbound text back from Twilio for the worker's turn
(MFB-2440): the job carries only the MessageSid, so the text and the number to answer
are read where Twilio keeps them, never from our database or the queue.
``redact_inbound`` blanks an inbound text's body at Twilio once its turn is over
(MFB-2648), and like the media deletion is not behind the switch or the flag.
``webhook_error_counts`` reads Twilio's error alerts for our webhooks, for the daily
alarm (MFB-2441).

Failures raise one of two errors, both ``BenjiSmsError``, so a caller can tell
whether retrying is safe:

``BenjiSmsSendError``
    Not sent: Twilio rejected the request, or it never reached Twilio. Safe to retry.
``BenjiSmsDeliveryUnknown``
    The request may have reached Twilio (read timeout, connection dropped after
    sending). Retrying can text the person twice: fixed replies are not resent; a Benji
    reply's texts and the disclosure are (benji_sms_turn.py, AT LEAST ONCE).

Nothing here logs or raises the phone number or the body: refusals log the reason
and white label code, and both errors carry only Twilio's status and error code or
the exception type, with the original chain suppressed.
"""

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.urls import NoReverseMatch, reverse
from twilio.base.exceptions import TwilioException, TwilioRestException

from screener.models import WhiteLabel

from .twilio_client import twilio_client

logger = logging.getLogger(__name__)

FLAG = "benji_sms"
SWITCH = "BENJI_SMS_OUTBOUND_ENABLED"
# The URL name of the status callback webhook (MFB-2441). Every send asks Twilio to
# report delivery to it (`status_callback_url`).
STATUS_CALLBACK_URL_NAME = "benji-sms-status"
# `BenjiSmsMediaError.cause` when Twilio credentials are missing: a setup fault that a
# retry cannot fix.
MEDIA_NOT_CONFIGURED = "not_configured"
# `BenjiSmsReadError.cause` values that a retry cannot fix: no credentials, DEBUG (no
# real message exists), and a SID that is not a text someone sent us.
READ_NOT_CONFIGURED = MEDIA_NOT_CONFIGURED
READ_DEBUG = "debug"
READ_NOT_INBOUND = "not_inbound"
_SETUP_FAULTS = frozenset({MEDIA_NOT_CONFIGURED, READ_DEBUG, READ_NOT_INBOUND})
# The most alerts one daily check reads (`webhook_error_counts`). Reaching it is an alarm
# of its own: Twilio lists the newest first, so the oldest of the day go uncounted.
ALERT_READ_LIMIT = 1000
_TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
# Twilio's error for a send to a number that opted out with a carrier keyword. Expected
# whenever our keyword list and Twilio's disagree about a wording, so not an alarm.
TWILIO_OPTED_OUT = 21610


class BenjiSmsError(Exception):
    """A Benji SMS send failed. Never carries the number or the body."""


class BenjiSmsSendError(BenjiSmsError):
    """Not sent. Carries Twilio's status and error code when Twilio answered."""

    def __init__(self, status: Optional[int], code: Optional[int]) -> None:
        self.status = status
        self.code = code
        super().__init__(f"Benji SMS not sent: status={status} code={code}")

    def __reduce__(self) -> tuple:
        # See BenjiSmsTwilioCallError.__reduce__.
        return (type(self), (self.status, self.code))

    @property
    def retryable(self) -> bool:
        """Never reached Twilio, or Twilio is overloaded or failing: the same send may
        go through next time. Any other refusal (an unsubscribed or invalid number, a
        blocked send) will not change."""
        return self.status is None or self.status == 429 or self.status >= 500


class BenjiSmsTwilioCallError(BenjiSmsError):
    """A Twilio call that sends nothing failed. Carries Twilio's status and error code
    when Twilio answered, or the exception type (or a setup fault) when it did not.
    Never the SID: it resolves to the number at Twilio."""

    what = "Benji SMS Twilio call failed"

    def __init__(self, status: Optional[int], code: Optional[int], cause: Optional[str] = None) -> None:
        self.status = status
        self.code = code
        self.cause = cause
        super().__init__(f"{self.what}: status={status} code={code} cause={cause}")

    def __reduce__(self) -> tuple:
        # Celery rebuilds a failed job's exception from its `args`, which here is the
        # one formatted message and does not fit `__init__`. Without this it falls back
        # to the nearest class it can rebuild, and the dead letter names `BenjiSmsError`.
        return (type(self), (self.status, self.code, self.cause))

    @property
    def retryable(self) -> bool:
        """Twilio never answered, is overloaded or is failing: worth another attempt.
        Any other answer (bad credentials, a refused request) will not change, and
        neither will a setup fault on our side."""
        if self.cause in _SETUP_FAULTS:
            return False
        return self.status is None or self.status == 429 or self.status >= 500


class BenjiSmsMediaError(BenjiSmsTwilioCallError):
    """An inbound message's media could not be deleted at Twilio."""

    what = "Benji SMS media not deleted"


class BenjiSmsReadError(BenjiSmsTwilioCallError):
    """An inbound message could not be read back from Twilio."""

    what = "Benji SMS inbound not read"


class BenjiSmsRedactError(BenjiSmsTwilioCallError):
    """An inbound message's body could not be redacted at Twilio."""

    what = "Benji SMS inbound not redacted"

    @property
    def not_found(self) -> bool:
        """Twilio said it holds no message under this SID (see `redact_inbound`)."""
        return self.status == 404


class BenjiSmsAlertsError(BenjiSmsTwilioCallError):
    """Twilio's error alerts could not be read."""

    what = "Benji SMS Twilio alerts not read"


class BenjiSmsDeliveryUnknown(BenjiSmsError):
    """The request may have reached Twilio, so the text may have gone out. Fixed replies
    are not resent; a Benji reply's texts and the disclosure are (benji_sms_turn.py, AT
    LEAST ONCE)."""

    def __init__(self, cause: str) -> None:
        self.cause = cause
        super().__init__(f"Benji SMS delivery unknown: {cause}")

    def __reduce__(self) -> tuple:
        # See BenjiSmsTwilioCallError.__reduce__.
        return (type(self), (self.cause,))


@dataclass(frozen=True)
class SentText:
    """A text Twilio accepted: its SID, and how many billed segments it took, if Twilio
    said (None when it did not, or said 0, as it does for a Messaging Service send before
    a sender is assigned)."""

    sid: str
    segments: Optional[int] = None


def _segments(value: Any) -> Optional[int]:
    """Twilio's `num_segments`, a string of digits, as a positive int; None otherwise."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        count = int(value)
    except ValueError:
        return None
    # The column is a SmallIntegerField; anything near its limit is not a real count.
    return count if 0 < count < 1000 else None


def outbound_enabled() -> bool:
    """The global kill switch. Missing or unrecognised means off."""
    raw = getattr(settings, SWITCH, "")
    return str(raw).strip().lower() in _TRUE_VALUES


def _refusal_reason(white_label: Optional[WhiteLabel], *, screen_send: bool) -> Optional[str]:
    if not outbound_enabled():
        return "switch_off"
    if screen_send:
        if white_label is None:
            return "no_white_label"
        if not white_label.has_feature(FLAG):
            return "flag_off"
    if settings.DEBUG:
        return "debug"
    if not (settings.TWILIO_SID and settings.TWILIO_TOKEN and settings.TWILIO_PHONE_NUMBER):
        return "not_configured"
    return None


def can_send_for_screen(white_label: Optional[WhiteLabel]) -> bool:
    """Whether ``send_screen_sms`` would send for this white label right now.

    For callers that have work to do before sending (the on-ramp creates a binding
    and a conversation) and should skip it when the send would be refused anyway.
    """
    return _refusal_reason(white_label, screen_send=True) is None


def channel_enabled(white_label: Optional[WhiteLabel]) -> bool:
    """Whether Benji SMS is switched on for this white label: the kill switch and the flag.

    For deciding whether to start work that ends in a send, such as queueing a turn,
    which would pay for a model reply nobody can be sent. Unlike `can_send_for_screen`
    it ignores DEBUG and missing Twilio credentials, so local work still runs a turn
    end to end and stops only at the send.
    """
    return outbound_enabled() and white_label is not None and white_label.has_feature(FLAG)


def status_callback_url() -> Optional[str]:
    """Where Twilio should report a Benji text's delivery status, or None.

    The status callback route (MFB-2441) is registered under STATUS_CALLBACK_URL_NAME.
    None only if it is not, so Twilio is never told to post to a URL that does not exist
    (each failed post would count as a webhook error).
    """
    try:
        path = reverse(STATUS_CALLBACK_URL_NAME)
    except NoReverseMatch:
        return None
    return str(settings.BACKEND_DOMAIN).rstrip("/") + path


def can_send_fixed_reply() -> bool:
    """Whether ``send_fixed_reply`` would send right now."""
    return _refusal_reason(None, screen_send=False) is None


def send_screen_sms(
    to: str,
    body: str,
    *,
    white_label: WhiteLabel,
    status_callback: Optional[str] = None,
) -> Optional[SentText]:
    """Send one Benji text on behalf of a screen, if every gate allows it.

    Returns what Twilio accepted, or None when refused. Passing None for
    ``white_label`` (say, from a nullable foreign key) refuses rather than skipping
    the flag. Raises ``BenjiSmsSendError`` if Twilio rejects the send.
    """
    return _send(to, body, white_label, screen_send=True, status_callback=status_callback)


def send_fixed_reply(to: str, body: str, *, status_callback: Optional[str] = None) -> Optional[SentText]:
    """Send a fixed reply that belongs to no white label, gated by the kill switch.

    Returns what Twilio accepted, or None when refused. Raises
    ``BenjiSmsSendError`` if Twilio rejects the send.
    """
    return _send(to, body, None, screen_send=False, status_callback=status_callback)


def _send(
    to: str,
    body: str,
    white_label: Optional[WhiteLabel],
    *,
    screen_send: bool,
    status_callback: Optional[str],
) -> Optional[SentText]:
    reason = _refusal_reason(white_label, screen_send=screen_send)
    if reason is not None:
        # In the message, not `extra`: no formatter here prints extras. WARNING because
        # this logger has no handler of its own and the root level drops INFO.
        logger.warning(
            "Benji SMS send refused: reason=%s white_label=%s",
            reason,
            white_label.code if white_label is not None else None,
        )
        return None

    # smart_encoded: Twilio swaps em dashes, curly quotes and other Unicode punctuation for
    # plain characters, so a text stays in GSM-7 and is not billed as about twice the
    # segments (MFB-3028). Accented letters outside GSM-7 (á, í, ó, ú) and emoji are not
    # swapped and still cost UCS-2. The string, not True: this SDK sends the value as
    # given, and "true" is what Twilio's API documents.
    kwargs = {"from_": settings.TWILIO_PHONE_NUMBER, "to": to, "body": body, "smart_encoded": "true"}
    if status_callback:
        kwargs["status_callback"] = status_callback

    # Outside the `try`: building the client sends nothing, so a failure here propagates
    # as itself and callers treat it as a failure before any request.
    client = twilio_client()
    try:
        message = client.messages.create(**kwargs)
    except ValueError as e:
        # The SDK decodes the 2xx body itself; an unreadable one (json.JSONDecodeError is
        # a ValueError) means Twilio answered and may have queued the text. The body is
        # never quoted.
        raise BenjiSmsDeliveryUnknown(type(e).__name__) from None
    except TwilioRestException as e:
        # Twilio's message can name the number ("The 'To' number +1... is not valid").
        # `from None` suppresses the chained original, which Sentry honours.
        raise BenjiSmsSendError(e.status, e.code) from None
    except requests.ConnectTimeout:
        # Never connected, so nothing was sent. Checked before ConnectionError,
        # which it subclasses.
        raise BenjiSmsSendError(None, None) from None
    except requests.RequestException as e:
        # Read timeout, or the connection dropped after the request went out: Twilio
        # may have queued the message.
        raise BenjiSmsDeliveryUnknown(type(e).__name__) from None
    except Exception as e:
        # Anything else can come after Twilio accepted the text, e.g. the SDK building
        # its MessageInstance from a 2xx body whose fields are not the types it expects.
        # So it may have gone out. Every failure of the request is therefore one of the
        # two errors, which is what lets the worker's turn treat anything else as a
        # failure before any request (MFB-2440).
        raise BenjiSmsDeliveryUnknown(type(e).__name__) from None
    if not message.sid:
        # Twilio answered 2xx but the SDK found no SID in the body: it may well have
        # queued the text, so this is not a refusal (which None means here).
        raise BenjiSmsDeliveryUnknown("no_sid")
    return SentText(sid=str(message.sid), segments=_segments(getattr(message, "num_segments", None)))


def delete_inbound_media(message_sid: str) -> int:
    """Delete every media file Twilio holds for one inbound message. Returns how many.

    Images are never stored (proposal v3, decision 7): Twilio keeps an inbound MMS's
    media until the account deletes it, so every inbound with media gets this, whoever
    sent it. Safe to repeat: media already gone, or a message that no longer exists,
    counts as done.

    Does nothing in DEBUG, where no real message exists. Raises `BenjiSmsMediaError`,
    which never carries the SID, when Twilio is not configured or refuses.
    """
    if settings.DEBUG:
        logger.warning("Benji SMS media deletion skipped: reason=debug")
        return 0
    if not (settings.TWILIO_SID and settings.TWILIO_TOKEN):
        raise BenjiSmsMediaError(None, None, MEDIA_NOT_CONFIGURED)

    deleted = 0
    try:
        for media in twilio_client().messages(message_sid).media.list():
            try:
                media.delete()
            except TwilioRestException as e:
                if e.status != 404:
                    raise
            deleted += 1
    except TwilioRestException as e:
        if e.status == 404:
            return deleted
        # Twilio's message can quote the request URL, which holds the SID.
        raise BenjiSmsMediaError(e.status, e.code) from None
    except TwilioException as e:
        # Listing raises this, not TwilioRestException, when a page comes back with any
        # status but 200; the response is its second argument. Never quoted: its body
        # and URL hold the SID.
        status = _response_status(e)
        if status == 404:
            return deleted
        raise BenjiSmsMediaError(status, None, type(e).__name__) from None
    except requests.RequestException as e:
        raise BenjiSmsMediaError(None, None, type(e).__name__) from None
    except ValueError as e:
        # A 200 whose body does not decode (json.JSONDecodeError is a ValueError): worth
        # another attempt, since the next list may well read.
        raise BenjiSmsMediaError(None, None, type(e).__name__) from None
    return deleted


@dataclass(frozen=True)
class InboundMessage:
    """One inbound text as Twilio holds it. `repr` hides both fields, so neither reaches
    a log line or an error report by way of this object."""

    sender: str = field(repr=False)
    body: str = field(repr=False)


def read_inbound(message_sid: str) -> InboundMessage:
    """Read one inbound text back from Twilio: who sent it, and what it says.

    The worker's turn starts here (MFB-2440). The reply goes to the inbound's `From`
    (proposal v3, decision 3), so the number never passes through our database or the
    queue. Once the turn redacts the body at Twilio (MFB-2648), a retry reads an empty
    body and the same `From`; ai-service replays the stored exchange by MessageSid, so
    the empty body is never answered.

    Raises `BenjiSmsReadError`, which never carries the SID, when Twilio is not
    configured, refuses, or holds no inbound text under this SID, and in DEBUG, where
    no real message exists.
    """
    if settings.DEBUG:
        raise BenjiSmsReadError(None, None, READ_DEBUG)
    if not (settings.TWILIO_SID and settings.TWILIO_TOKEN):
        raise BenjiSmsReadError(None, None, READ_NOT_CONFIGURED)
    try:
        message = twilio_client().messages(message_sid).fetch()
    except TwilioRestException as e:
        # Twilio's message can quote the request URL, which holds the SID.
        raise BenjiSmsReadError(e.status, e.code) from None
    except TwilioException as e:
        raise BenjiSmsReadError(_response_status(e), None, type(e).__name__) from None
    except requests.RequestException as e:
        raise BenjiSmsReadError(None, None, type(e).__name__) from None
    except ValueError as e:
        # A 200 whose body does not decode: worth another attempt.
        raise BenjiSmsReadError(None, None, type(e).__name__) from None
    # Only a text someone sent us has a `From` to answer. Anything else here is a bug
    # upstream, and answering it would text our own number or a stranger.
    if message.direction != "inbound" or not message.from_:
        raise BenjiSmsReadError(None, None, READ_NOT_INBOUND)
    return InboundMessage(sender=str(message.from_), body=str(message.body or ""))


def redact_inbound(message_sid: str) -> bool:
    """Blank one inbound text's body at Twilio. Returns whether a message was redacted.

    Once the worker's turn has finished with a text, Twilio has no reason to keep what
    the person wrote (privacy companion v3, item 6). Redaction keeps the envelope, so a
    later rerun still reads `From`; ai-service replays the stored exchange by MessageSid,
    so the empty body is never answered. Like media deletion it is not behind the kill
    switch or the flag: turning Benji off must not leave people's texts at Twilio.

    Safe to repeat: a body already blank is blanked again. Does nothing in DEBUG, where
    no real message exists, and returns False. Raises `BenjiSmsRedactError`, which never
    carries the SID, when Twilio is not configured or refuses.

    A 404 is raised, not taken as done (`BenjiSmsRedactError.not_found`). On staging,
    Twilio answered 404 to the update about two seconds after the text came in, while
    the same update minutes later blanked it. Nothing in our flow deletes a message, so a
    404 is far likelier to be "not yet" than "gone"; the job decides what to do with it.
    """
    if settings.DEBUG:
        logger.warning("Benji SMS inbound redaction skipped: reason=debug")
        return False
    if not (settings.TWILIO_SID and settings.TWILIO_TOKEN):
        raise BenjiSmsRedactError(None, None, MEDIA_NOT_CONFIGURED)
    try:
        twilio_client().messages(message_sid).update(body="")
    except TwilioRestException as e:
        # Twilio's message can quote the request URL, which holds the SID.
        raise BenjiSmsRedactError(e.status, e.code) from None
    except TwilioException as e:
        raise BenjiSmsRedactError(_response_status(e), None, type(e).__name__) from None
    except requests.RequestException as e:
        raise BenjiSmsRedactError(None, None, type(e).__name__) from None
    except ValueError as e:
        # A 200 whose body does not decode: the update may well have landed, and doing it
        # again is harmless.
        raise BenjiSmsRedactError(None, None, type(e).__name__) from None
    return True


@dataclass(frozen=True)
class WebhookErrors:
    """Twilio's error alerts for our webhooks in a range, by error code."""

    by_code: Counter
    # Every alert read, ours or not. At ALERT_READ_LIMIT the read stopped short, and
    # `by_code` is a floor.
    alerts_read: int

    @property
    def truncated(self) -> bool:
        return self.alerts_read >= ALERT_READ_LIMIT


def webhook_error_counts(since: datetime, until: datetime, paths: frozenset[str]) -> WebhookErrors:
    """How many error alerts Twilio raised for posts to our webhooks, by error code.

    Twilio raises an alert each time a post to a webhook fails (11200 for an HTTP error
    or timeout, 11205 for a connection failure, 11237 for a certificate problem, and so
    on) and keeps them in its Monitor log; this is the "Twilio webhook-error count" alarm
    (proposal v3, decisions 5 and 10). Only alerts whose request URL has one of `paths`
    count: the account's other webhooks are not Benji's. Reads at most ALERT_READ_LIMIT,
    of any kind; `WebhookErrors.truncated` says when that cut the read short.

    Each alert also carries the request Twilio sent, numbers and text included. Only the
    URL's path and the error code are read here, and neither leaves this function in any
    other form than a count.

    Raises `BenjiSmsAlertsError`, which never carries an alert's contents, in DEBUG (there
    is no real account to read), when Twilio is not configured, or when it refuses.
    """
    if settings.DEBUG:
        raise BenjiSmsAlertsError(None, None, READ_DEBUG)
    if not (settings.TWILIO_SID and settings.TWILIO_TOKEN):
        raise BenjiSmsAlertsError(None, None, MEDIA_NOT_CONFIGURED)
    counts: Counter[int] = Counter()
    read = 0
    try:
        alerts = twilio_client().monitor.v1.alerts.stream(
            log_level="error", start_date=since, end_date=until, limit=ALERT_READ_LIMIT
        )
        for alert in alerts:
            read += 1
            if urlparse(str(alert.request_url or "")).path in paths:
                counts[_error_code(alert.error_code)] += 1
    except TwilioRestException as e:
        raise BenjiSmsAlertsError(e.status, e.code) from None
    except TwilioException as e:
        raise BenjiSmsAlertsError(_response_status(e), None, type(e).__name__) from None
    except requests.RequestException as e:
        raise BenjiSmsAlertsError(None, None, type(e).__name__) from None
    except ValueError as e:
        raise BenjiSmsAlertsError(None, None, type(e).__name__) from None
    return WebhookErrors(by_code=counts, alerts_read=read)


def _error_code(value: Any) -> int:
    """An alert's error code (Twilio sends a string) as an int; 0 if it is not one."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _response_status(exc: TwilioException) -> Optional[int]:
    """The HTTP status of the response a `TwilioException` carries, or None."""
    response = exc.args[1] if len(exc.args) > 1 else None
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None
