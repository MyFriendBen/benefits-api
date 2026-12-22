"""The Benji SMS on-ramp: link a phone to a screen and text the invitation (MFB-3059).

Design: MFB-1916 proposal v3, decisions 1, 3, 4 and 10. Runbook: docs/BENJI_SMS_ONRAMP.md.

The results page posts a +1 number with the Benji consent sentence ticked. This is the
only way a phone becomes bound to a screen. The number is hashed (`BenjiSmsPhone`) and
used once, to send this text: it is never written to our database, the queue or a log.

What the number gets depends on the state of its hash, decided in this order:

  revoked            refused until the person texts START (`BenjiSmsPhone.revoke`); the
                     view answers it as an untextable number, so it cannot be probed
  shared             the results link without the invitation; no binding
  third screen       marked shared for SHARED_WINDOW, then as "shared"
  bound here         the invitation again, on the binding it has
  anything else      a new binding and SMS conversation, then the invitation

Opening a new binding closes, unseeded, any binding that is in its way: the phone's
binding on another screen (the newer screen wins), and another phone's binding on this
screen (the newer phone wins). A conversation belongs to one phone for good
(`BenjiSmsBinding`), so the newer phone always gets a new conversation.

The send is synchronous, so the number never enters the job queue. If nothing went out,
what this request did is taken back: the conversation it opened, the binding, the
delivery row, a phone row it created, and the bindings it closed on the way, which
reopen (`_undo`). A send whose outcome is unknown keeps all of it, since the person may
have the text and their reply has to route.

The kill switch, the `benji_sms` flag, the test-screen refusal, the daily cap and the
throttles are the view's (screener/benji_sms_onramp.py): they refuse before anything
here runs.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Callable, Optional

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from screener.models import (
    AssistantChannel,
    AssistantConversation,
    AssistantConversationStatus,
    BenjiSmsBinding,
    BenjiSmsDelivery,
    BenjiSmsDeliveryKind,
    BenjiSmsPhone,
    Screen,
)

from . import benji_sms
from .benji_sms_hash import phone_hash
from .benji_sms_replies import ONRAMP_INVITATION, reply_text
from .message import UNTEXTABLE_NUMBER_CODES, MessageUser

logger = logging.getLogger(__name__)

# What the person agreed to: the consent sentence's translation label in the frontend
# (benefits-calculator), plus a revision. Bumped when legal changes the wording (MFB-2431),
# so the exact words behind each binding can be reproduced. The client only says the
# box was ticked; it never chooses this.
CONSENT_VERSION = "saveMyResults.benjiConsent:draft-1"

# The shared-phone guard (proposal v3, decision 3; working figures, MFB-2442 settles
# them): a phone on-ramped from SHARED_SCREENS distinct screens within SHARED_WINDOW is
# marked shared for SHARED_WINDOW.
SHARED_SCREENS = 3
SHARED_WINDOW = timedelta(days=30)

# ai-service's start call. It runs inside a request behind Heroku's 30-second router
# timeout, before a Twilio send of up to 10 seconds (twilio_client.TIMEOUT_SECONDS), so it
# gets less than the chat's 25: a request the router cuts off can still send its text,
# and the person who retries gets a second one.
_START_PATH = "/v1/conversations"
_START_TIMEOUT = 15


class Outcome(str, Enum):
    """What one on-ramp request did. The value is what the view returns."""

    INVITED = "invited"  # a new binding, and the results link with the invitation
    RESENT = "resent"  # the same screen again: the invitation on the binding it has
    RESULTS_ONLY = "results_only"  # a shared phone: the results link, no invitation
    REVOKED = "revoked"  # the number said STOP: nothing sent


class OnrampError(Exception):
    """Nothing was sent. `code` is what the view answers with."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"Benji SMS on-ramp failed: {code}")


# `OnrampError.code` values.
UNTEXTABLE = "untextable_number"  # Twilio refused the number itself; retrying won't help
SEND_FAILED = "send_failed"  # Twilio refused or was unreachable; retrying may work
SEND_UNKNOWN = "send_unknown"  # it may have gone out (BenjiSmsDeliveryUnknown)
DISABLED = "onramp_disabled"  # a send gate refused (the switch or flag changed mid-request)
UPSTREAM = "ai_upstream_error"  # ai-service did not open the conversation
CONFLICT = "onramp_conflict"  # a concurrent on-ramp took the phone or the conversation


@dataclass(frozen=True)
class Result:
    outcome: Outcome

    @property
    def invited(self) -> bool:
        return self.outcome in (Outcome.INVITED, Outcome.RESENT)


def onramp(
    screen: Screen,
    number: str,
    locale: str,
    context: Callable[[], dict],
    now: Optional[datetime] = None,
) -> Result:
    """Run one on-ramp for `screen` and the E.164 `number`. Raises `OnrampError`.

    `locale` is a supported language code, used for the conversation and both texts.
    `context` builds the screen context ai-service starts the conversation with
    (`screener.assistant._build_context`); it is called only when a conversation opens.
    """
    now = now or timezone.now()
    created_phone, phone = _phone_for(number, now)

    closed: list[BenjiSmsBinding] = []
    marked_from: Optional[tuple[Optional[datetime], Optional[datetime]]] = None
    try:
        with transaction.atomic():
            locked = BenjiSmsPhone.objects.select_for_update().filter(pk=phone.pk).first()
            if locked is None:
                # A concurrent on-ramp for this number failed and took back the row it made.
                raise OnrampError(CONFLICT)
            phone = locked
            if phone.revoked_at is not None:
                return Result(Outcome.REVOKED)

            current = phone.bindings.select_for_update().filter(status=AssistantConversationStatus.ACTIVE).first()
            if current is not None and current.is_quiet(now):
                # Expired already, in all but status (the nightly sweep, MFB-2442, would
                # end it): the next inbound text would. Re-sending on it would invite a
                # reply that gets "This conversation has ended", so it ends now and this
                # on-ramp starts afresh.
                current.end(AssistantConversationStatus.EXPIRED)
                current = None
            here = current is not None and current.conversation.screen_uuid == screen.uuid
            mark = not here and not phone.is_shared(now) and _screens_within(phone, screen, now) >= SHARED_SCREENS
            shared = mark or phone.is_shared(now)

            if shared:
                # Applied now, and taken back if nothing goes out (`_take_back_shared`):
                # once the text is out there is nothing left to write that could fail.
                if mark:
                    marked_from = (phone.shared_until, phone.shared_at)
                    phone.mark_shared(now + SHARED_WINDOW, now)
                # The phone moved to another screen, so the one it was on is done with; a
                # binding left active would route its texts there when the mark lapses.
                if current is not None:
                    current.end(AssistantConversationStatus.CLOSED)
                    closed.append(current)
            else:
                if current is not None and not here:
                    current.end(AssistantConversationStatus.CLOSED)
                    closed.append(current)
                if not here:
                    other = _close_other_phone_here(phone, screen)
                    if other is not None:
                        closed.append(other)
    except Exception as error:
        # Nothing was sent: a phone row this request made must not outlive it.
        if created_phone and not (isinstance(error, OnrampError) and error.code == CONFLICT):
            _undo(None, phone, [])
        raise

    # Each send re-reads the revocation: a STOP that committed after the check above
    # must not be answered with a text (proposal v3, decision 4).
    if shared:
        if phone.is_revoked_now():
            _take_back_shared(phone, marked_from, closed)
            return Result(Outcome.REVOKED)
        try:
            _send(screen, number, locale, binding=None, invitation=False)
        except OnrampError as error:
            if error.code != SEND_UNKNOWN:
                _take_back_shared(phone, marked_from, closed)
            raise
        except Exception:
            _take_back_shared(phone, marked_from, closed)
            raise
        return Result(Outcome.RESULTS_ONLY)
    if here:
        _refresh_context(screen, locale, context, current)
        if phone.is_revoked_now():
            return Result(Outcome.REVOKED)
        try:
            _send(screen, number, locale, binding=current, invitation=True)
        except OnrampError as error:
            if error.code == SEND_UNKNOWN:
                _renew(current, locale, now)
            raise
        _renew(current, locale, now)
        return Result(Outcome.RESENT)

    created = phone if created_phone else None
    try:
        conversation, opened = _start_conversation(screen, locale, context)
    except Exception:
        _undo(None, created, closed)
        raise
    mine = conversation if opened else None
    try:
        binding = _bind(phone, screen, conversation, now)
    except Exception:
        _undo(mine, created, closed)
        raise
    if phone.is_revoked_now():
        # A STOP that committed before `_bind`: `revoke` found no binding to close, so
        # this one is taken back here. The phone row stays: it holds the revocation.
        _undo(mine, None, closed, binding=binding)
        return Result(Outcome.REVOKED)
    try:
        _send(screen, number, locale, binding=binding, invitation=True)
    except OnrampError as error:
        if error.code != SEND_UNKNOWN:
            _undo(mine, created, closed, binding=binding)
        raise
    except Exception:
        # Raised before any request reached Twilio (benji_sms._send): nothing went out.
        _undo(mine, created, closed, binding=binding)
        raise
    return Result(Outcome.INVITED)


def _take_back_shared(
    phone: BenjiSmsPhone,
    marked_from: Optional[tuple[Optional[datetime], Optional[datetime]]],
    closed: list[BenjiSmsBinding],
) -> None:
    """Undo a shared-path on-ramp that sent nothing: restore the mark as it was before
    this request set it, then reopen the binding it closed (`_reopen`)."""
    if marked_from is not None:
        shared_until, shared_at = marked_from
        BenjiSmsPhone.objects.filter(pk=phone.pk).update(shared_until=shared_until, shared_at=shared_at)
    for previous in closed:
        _reopen(previous)


def _renew(binding: BenjiSmsBinding, locale: str, now: datetime) -> None:
    """After a re-sent invitation went out (or may have), restart the binding's quiet
    clock and move its conversation to the language the person used this time.

    The clock: `is_quiet` measures from `last_inbound_at`, else the first on-ramp. A
    re-sent invitation asks for a reply, so it counts as activity; otherwise one re-sent
    at day 89 invites a reply that, at day 91, gets "This conversation has ended".

    The language: ai-service's start call refreshes only the context of a conversation it
    already has, and the worker's disclosure and fixed replies follow the conversation's
    locale (`benji_sms_turn`), so the texts and Benji agree with the page that sent them.
    """
    try:
        BenjiSmsBinding.objects.filter(pk=binding.pk).filter(
            Q(last_inbound_at__isnull=True) | Q(last_inbound_at__lt=now)
        ).update(last_inbound_at=now)
        AssistantConversation.objects.filter(pk=binding.conversation_id).exclude(locale=locale).update(locale=locale)
    except Exception as e:
        # Best effort: the text is out (or may be), and that outcome is what the view
        # must report and charge for.
        logger.warning("Benji SMS on-ramp: binding %s not renewed (%s)", binding.pk, type(e).__name__)


def _refresh_context(screen: Screen, locale: str, context: Callable[[], dict], current: BenjiSmsBinding) -> None:
    """Send the screen's context to ai-service again for a re-sent invitation, so Benji
    answers from the results the person sees now, not the ones from the first on-ramp
    (the worker leaves this to the on-ramp, `benji_sms_turn`). ai-service's start call
    returns the active conversation and refreshes its stored context.

    Best effort: the re-sent text is still worth sending when ai-service is down, and the
    conversation keeps the context it had."""
    try:
        conversation, opened = _start_conversation(screen, locale, context)
    except Exception:  # noqa: BLE001 - best effort: building the context may fail too
        logger.warning("Benji SMS on-ramp: context not refreshed for binding %s", current.pk)
        return
    if conversation.pk != current.conversation_id:
        # Not the bound conversation: nothing routes to it. One this call opened goes.
        logger.warning("Benji SMS on-ramp: ai-service answered another conversation for binding %s", current.pk)
        if opened:
            _undo(conversation, None, [])


def _phone_for(number: str, now: datetime) -> tuple[bool, BenjiSmsPhone]:
    """The number's phone row, creating it if this is its first on-ramp. Returns
    (created, row)."""
    hashed = phone_hash(number)
    try:
        with transaction.atomic():
            phone, created = BenjiSmsPhone.objects.get_or_create(phone_hash=hashed, defaults={"created_at": now})
    except IntegrityError:
        # A concurrent first on-ramp for the same number created it between the read
        # and the insert.
        phone, created = BenjiSmsPhone.objects.get(phone_hash=hashed), False
    return created, phone


def _screens_within(phone: BenjiSmsPhone, screen: Screen, now: datetime) -> int:
    """Distinct screens this phone was on-ramped from within SHARED_WINDOW, this one
    included."""
    since = now - SHARED_WINDOW
    screens = set(phone.bindings.filter(created_at__gte=since).values_list("conversation__screen_uuid", flat=True))
    screens.add(screen.uuid)
    return len(screens)


def _close_other_phone_here(phone: BenjiSmsPhone, screen: Screen) -> Optional[BenjiSmsBinding]:
    """Close another phone's active binding on this screen: the newer phone wins.
    Returns the binding it closed, if any.

    ai-service hands back the screen's active SMS conversation, and that one belongs to
    the other phone for good, so it has to end before a new one can open.
    """
    other = (
        BenjiSmsBinding.objects.select_for_update()
        .filter(
            status=AssistantConversationStatus.ACTIVE,
            conversation__screen_uuid=screen.uuid,
            conversation__channel=AssistantChannel.SMS,
        )
        .exclude(phone=phone)
        .first()
    )
    if other is not None:
        other.end(AssistantConversationStatus.CLOSED)
    return other


def _start_conversation(screen: Screen, locale: str, context: Callable[[], dict]) -> tuple[AssistantConversation, bool]:
    """Open the screen's SMS conversation in ai-service. Returns (conversation, opened),
    where `opened` says whether this call created it (ai-service returns an active one
    if the screen has it, and it is never ours to delete then)."""
    # Imported here: screener.assistant pulls in the programs stack.
    from screener.assistant import ai_service_request

    existing = set(
        AssistantConversation.objects.filter(
            screen_uuid=screen.uuid, channel=AssistantChannel.SMS, status=AssistantConversationStatus.ACTIVE
        ).values_list("pk", flat=True)
    )
    payload = {
        "screen_uuid": str(screen.uuid),
        "white_label": screen.white_label.code,
        "locale": locale,
        "context": context(),
        "channel": AssistantChannel.SMS.value,
    }
    try:
        response = ai_service_request("POST", _START_PATH, json_body=payload, timeout=_START_TIMEOUT)
        response.raise_for_status()
        conversation_id = response.json().get("conversation_id")
    except (requests.RequestException, ValueError, AttributeError) as e:
        # The class only: an error's text can quote the URL or the body.
        logger.warning("Benji SMS on-ramp: ai-service did not open a conversation (%s)", type(e).__name__)
        raise OnrampError(UPSTREAM) from None

    conversation = AssistantConversation.objects.filter(pk=conversation_id).first() if conversation_id else None
    if conversation is None or conversation.channel != AssistantChannel.SMS:
        logger.warning("Benji SMS on-ramp: ai-service answered without a usable SMS conversation")
        raise OnrampError(UPSTREAM)
    return conversation, conversation.pk not in existing


def _bind(phone: BenjiSmsPhone, screen: Screen, conversation: AssistantConversation, now: datetime) -> BenjiSmsBinding:
    """Create the binding, with its consent record. Raises `OnrampError(CONFLICT)` when
    the database refuses it: a concurrent on-ramp bound the phone or this conversation
    first."""
    try:
        with transaction.atomic():
            return BenjiSmsBinding.objects.create(
                phone=phone,
                white_label=screen.white_label,
                conversation=conversation,
                consented_at=now,
                consent_version=CONSENT_VERSION,
                created_at=now,
            )
    except IntegrityError:
        logger.warning("Benji SMS on-ramp: binding refused by the database (concurrent on-ramp)")
        raise OnrampError(CONFLICT) from None


def _body(screen: Screen, locale: str, *, invitation: bool) -> str:
    """The results text Save My Results sends, with the invitation after a blank line."""
    results = MessageUser(screen, locale).text_body()
    if not invitation:
        return results
    return f"{results}\n\n{reply_text(ONRAMP_INVITATION, locale)}"


def _send(
    screen: Screen,
    number: str,
    locale: str,
    *,
    binding: Optional[BenjiSmsBinding],
    invitation: bool,
) -> None:
    """Send the on-ramp text and record it. Raises `OnrampError` if nothing went out,
    or `OnrampError(SEND_UNKNOWN)` if it may have.

    The delivery row is written before the send and completed after it, as the fixed
    replies are (benji_sms_inbound._deliver): a row with an `outbound_sid` is a text
    Twilio accepted, which the on-ramp alarm counts. The daily cap counts every row
    (`sent_today`), since one in flight or with an unknown outcome may go out too.
    """
    body = _body(screen, locale, invitation=invitation)
    delivery = BenjiSmsDelivery.objects.create(kind=BenjiSmsDeliveryKind.ONRAMP, binding=binding)
    try:
        sent = benji_sms.send_screen_sms(
            number, body, white_label=screen.white_label, status_callback=benji_sms.status_callback_url()
        )
    except benji_sms.BenjiSmsSendError as e:
        delivery.delete()
        if e.code in UNTEXTABLE_NUMBER_CODES:
            logger.info("Benji SMS on-ramp: Twilio refused the number (error %s)", e.code)
            raise OnrampError(UNTEXTABLE) from None
        logger.warning("Benji SMS on-ramp: send failed: status=%s code=%s", e.status, e.code)
        raise OnrampError(SEND_FAILED) from None
    except benji_sms.BenjiSmsDeliveryUnknown as e:
        # Kept, with `sent_at` and no SID: it may have gone out, and the binding stays
        # so the person's reply routes.
        try:
            BenjiSmsDelivery.objects.filter(pk=delivery.pk).update(sent_at=timezone.now())
        except Exception as record_error:
            # Still unknown: a failed write must not turn it into "nothing went out".
            logger.error("Benji SMS on-ramp: unknown outcome not recorded (%s)", type(record_error).__name__)
        logger.error("Benji SMS on-ramp: send outcome unknown (%s), delivery %s", e.cause, delivery.pk)
        raise OnrampError(SEND_UNKNOWN) from None
    except Exception:
        delivery.delete()
        raise
    if sent is None:
        # A gate refused after the view's check: the switch or the flag changed.
        delivery.delete()
        raise OnrampError(DISABLED)
    try:
        BenjiSmsDelivery.objects.filter(pk=delivery.pk).update(
            outbound_sid=sent.sid, segments=sent.segments, sent_at=timezone.now()
        )
    except Exception as e:
        # Twilio accepted the text, so nothing may be taken back: report it as an
        # unknown outcome, which keeps the binding so the reply routes.
        logger.error("Benji SMS on-ramp: text sent but not recorded (%s), delivery %s", type(e).__name__, delivery.pk)
        raise OnrampError(SEND_UNKNOWN) from None


def _undo(
    conversation: Optional[AssistantConversation],
    phone: Optional[BenjiSmsPhone],
    closed: list[BenjiSmsBinding],
    *,
    binding: Optional[BenjiSmsBinding] = None,
) -> None:
    """Take back what an on-ramp that sent nothing did.

    The conversation it opened is deleted, with its binding and delivery rows (they
    cascade), but only while nothing else is bound to it: a concurrent on-ramp for the
    same screen can be handed the same conversation by ai-service and bind it first. A
    binding on a conversation that is not ours to delete is ended instead.

    The bindings it closed on the way (`closed`) are reopened, so a mistyped or
    untextable number never ends someone else's conversation (`_reopen`).

    A phone row created by this request goes too, if nothing points at it: a hash kept
    for a number we never texted is retention with no purpose. Decided under the row's
    lock, so a concurrent on-ramp that bound it first keeps it.
    """
    with transaction.atomic():
        if conversation is not None:
            locked = AssistantConversation.objects.select_for_update().filter(pk=conversation.pk).first()
            others = BenjiSmsBinding.objects.filter(conversation_id=conversation.pk)
            if binding is not None:
                others = others.exclude(pk=binding.pk)
            if locked is not None and not others.exists() and not locked.messages.exists():
                locked.delete()
                binding = None
        if binding is not None:
            binding.end(AssistantConversationStatus.CLOSED)
            # The ended binding stays, and is the phone's newest: reopening an older one
            # of the same phone would break the rule inbound routing relies on, that only
            # the newest binding can be active (`newest_binding`). Its texts get the
            # re-entry reply, and the person taps again.
            closed = [previous for previous in closed if previous.phone_id != binding.phone_id]
        for previous in closed:
            _reopen(previous)
        if phone is not None:
            stored = BenjiSmsPhone.objects.select_for_update().filter(pk=phone.pk).first()
            # A revoked row stays: it holds a STOP that came in while this request ran.
            if stored is not None and stored.revoked_at is None and not stored.bindings.exists():
                stored.delete()


def _reopen(binding: BenjiSmsBinding) -> None:
    """Reopen a binding this on-ramp closed, with its conversation, if nothing has
    taken its place since. The database decides: a newer active binding for the phone,
    or a newer active SMS conversation on the screen, refuses it, and it stays closed. So
    does one whose phone sent STOP in the meantime.
    """
    active = AssistantConversationStatus.ACTIVE
    closed = AssistantConversationStatus.CLOSED
    try:
        with transaction.atomic():
            # A phone that sent STOP while this request ran stays closed: a revoked phone
            # with an active binding is a state `revoke` exists to prevent.
            phone = BenjiSmsPhone.objects.select_for_update().filter(pk=binding.phone_id).first()
            if phone is None or phone.revoked_at is not None:
                return
            if BenjiSmsBinding.objects.filter(pk=binding.pk, status=closed).update(status=active):
                AssistantConversation.objects.filter(pk=binding.conversation_id, status=closed).update(status=active)
    except IntegrityError:
        logger.warning("Benji SMS on-ramp: binding %s not reopened; something replaced it", binding.pk)


DEFAULT_DAILY_CAP = 500


def daily_cap() -> int:
    """The most on-ramp texts sent per UTC day (`BENJI_SMS_ONRAMP_DAILY_CAP`).

    A blank, negative or unreadable value falls back to DEFAULT_DAILY_CAP with a warning,
    as the throttle rates do (benefits/throttle_config.py): a typo in config must not
    take the endpoint down, nor lift the cap.
    """
    raw = str(getattr(settings, "BENJI_SMS_ONRAMP_DAILY_CAP", "")).strip()
    if raw.isascii() and raw.isdigit():
        return int(raw)
    if raw:
        logger.warning("BENJI_SMS_ONRAMP_DAILY_CAP is not a whole number; using %d", DEFAULT_DAILY_CAP)
    return DEFAULT_DAILY_CAP


def sent_today(now: Optional[datetime] = None) -> int:
    """On-ramp texts started since midnight UTC: sent, with an unknown outcome, or in
    flight. A row is written before the Twilio call and deleted if nothing went out, so
    counting by `created_at` sees a text that another request is sending right now.

    Counted from the delivery rows, in Postgres, not a cache counter: the cache is
    configured to swallow outages, and a cap that vanishes when Redis is unhealthy is
    not a cap (the same reasoning as the stranger rows, proposal v3, decision 10).
    """
    now = now or timezone.now()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return BenjiSmsDelivery.objects.filter(kind=BenjiSmsDeliveryKind.ONRAMP, created_at__gte=midnight).count()


def allows_test_screens() -> bool:
    """Whether test screens may on-ramp here (`BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS`).

    Read fail-closed, like the kill switch: unset or unrecognised refuses them. Set it
    on staging, where QA uses test screens and staff numbers; never in production.
    """
    raw = getattr(settings, "BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS", "")
    return str(raw).strip().lower() in benji_sms._TRUE_VALUES
