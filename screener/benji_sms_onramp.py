"""The Benji SMS on-ramp endpoint: `POST /api/assistant/sms/onramp/` (MFB-3059).

Design: MFB-1916 proposal v3, decisions 1, 3, 4 and 10. Runbook: docs/BENJI_SMS_ONRAMP.md.

This module is the HTTP edge: the request body, the gates that refuse before anything is
created, and the status code and `code` the results page sees. What the number gets is
decided in `integrations.services.communications.benji_sms_onramp.onramp`.

Gates, in order, each refusing with nothing created:

  1. The throttles, per IP and per number (`BenjiOnrampRateThrottle`).
  2. A JSON object with `consent: true`, a +1 number and a known screen.
  3. The kill switch, the white label's `benji_sms` flag and Twilio's configuration
     (`benji_sms.can_send_for_screen`).
  4. Test screens, unless `BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS` (staging only).
  5. The daily cap on on-ramp texts, which also logs an alarm.

Refusals answer `{"code": ...}`, except DRF's own answers: 400 for a body that is not a
JSON object or not valid JSON, 415 for another content type, and 404 `{"detail": ...}`
for an unknown screen; success answers
`{"outcome": ..., "invited": ...}`.
NOTHING HERE LOGS THE NUMBER OR ITS HASH. Sentry events from this URL lose the request
body and stack locals (benefits/sentry_scrub.py, SMS_WEBHOOK_ENDPOINT_RE).
"""

import logging
import math
import random
import time
import uuid
from collections.abc import Mapping
from typing import Optional

from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from rest_framework import exceptions, parsers, status, views
from rest_framework.request import Request
from rest_framework.response import Response

from integrations.services.communications import benji_sms
from integrations.services.communications import benji_sms_onramp as service
from integrations.services.communications.benji_sms_hash import InvalidPhoneNumber

from .assistant import CONTEXT_PREFETCH, _build_context, _visible_programs
from .models import Screen
from .throttles import BenjiOnrampRateThrottle, save_results_phone

logger = logging.getLogger(__name__)

# Logged at ERROR once per refused request past the cap, so Sentry raises one issue.
ALARM_PREFIX = "Benji SMS on-ramp alarm (daily cap)"

# `code` values the results page reads.
CONSENT_REQUIRED = "consent_required"
INVALID_PHONE = "invalid_phone"
TEST_SCREEN = "test_screen"
DAILY_CAP = "onramp_daily_cap"
THROTTLED = "onramp_throttled"

_ERROR_STATUS = {
    service.UNTEXTABLE: status.HTTP_422_UNPROCESSABLE_ENTITY,
    service.SEND_FAILED: status.HTTP_502_BAD_GATEWAY,
    service.SEND_UNKNOWN: status.HTTP_502_BAD_GATEWAY,
    service.DISABLED: status.HTTP_403_FORBIDDEN,
    service.UPSTREAM: status.HTTP_502_BAD_GATEWAY,
    service.CONFLICT: status.HTTP_409_CONFLICT,
}


# How long an untextable number's refusal takes, roughly: context, the ai-service start
# call, the Twilio round trip and the undo. A revoked number's refusal waits about as
# long, at random, so its timing does not tell it apart. Approximate on purpose: the
# point is that a fast 422 no longer means "opted out".
_SEND_LIKE_SECONDS = (0.8, 2.0)


def _wait_like_a_send() -> None:
    time.sleep(random.uniform(*_SEND_LIKE_SECONDS))


def _refuse(code: str, http_status: int, headers: Optional[dict] = None) -> Response:
    return Response({"code": code}, status=http_status, headers=headers)


def _screen_uuid(value: object) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


class BenjiSmsOnrampView(views.APIView):
    """Link a +1 number to a screen's Benji SMS conversation and text the invitation.

    Authenticated with the frontend's API token, as Save My Results is. That token
    ships in the JS bundle, so it proves nothing about the caller: the throttles and the
    daily cap are what bound abuse.
    """

    parser_classes = [parsers.JSONParser]
    throttle_classes = [BenjiOnrampRateThrottle]

    def handle_exception(self, exc: Exception) -> Response:
        # A throttle answers in the same shape as every other refusal here, so the page
        # can tell it from the daily cap. Not through the project handler: a throttle
        # working is not a Sentry event (benefits.views.drf_exception_handler).
        if isinstance(exc, exceptions.Throttled):
            headers = {"Retry-After": str(math.ceil(exc.wait))} if exc.wait is not None else None
            return _refuse(THROTTLED, status.HTTP_429_TOO_MANY_REQUESTS, headers)
        return super().handle_exception(exc)

    def post(self, request: Request) -> Response:
        # The phone slots the throttle took are given back unless a text went out (or
        # may have), so a refusal never spends the number's budget.
        texted = False
        try:
            response, texted = self._onramp(request)
            return response
        finally:
            if not texted:
                BenjiOnrampRateThrottle.release_text(request)

    def _onramp(self, request: Request) -> tuple[Response, bool]:
        body = request.data
        if not isinstance(body, Mapping):
            raise exceptions.ValidationError("Expected a JSON object.")
        # `is True`: the box was ticked. A string "true" or a 1 is not consent.
        if body.get("consent") is not True:
            return _refuse(CONSENT_REQUIRED, status.HTTP_400_BAD_REQUEST), False
        try:
            number = save_results_phone(body)
        except InvalidPhoneNumber:
            number = None
        # US numbers only (the form forces +1; Twilio's geo-permissions agree).
        if number is None or not number.startswith("+1"):
            return _refuse(INVALID_PHONE, status.HTTP_400_BAD_REQUEST), False

        screen_uuid = _screen_uuid(body.get("screen"))
        if screen_uuid is None:
            raise exceptions.NotFound()
        screen = get_object_or_404(
            Screen.objects.select_related("white_label").prefetch_related(*CONTEXT_PREFETCH),
            uuid=screen_uuid,
        )

        if not benji_sms.can_send_for_screen(screen.white_label):
            return _refuse(service.DISABLED, status.HTTP_403_FORBIDDEN), False
        if screen.is_test_data and not service.allows_test_screens():
            return _refuse(TEST_SCREEN, status.HTTP_403_FORBIDDEN), False

        cap = service.daily_cap()
        sent = service.sent_today()
        if sent >= cap:
            # Counts only: no number, hash or screen.
            logger.error(f"{ALARM_PREFIX}: %d on-ramp texts sent today (UTC), cap %d; refusing.", sent, cap)
            return _refuse(DAILY_CAP, status.HTTP_429_TOO_MANY_REQUESTS), False

        locale = screen.supported_language_code(body.get("language"))
        visible = _visible_programs(body)
        try:
            result = service.onramp(screen, number, locale, lambda: _build_context(screen, visible))
        except ImproperlyConfigured:
            # BENJI_SMS_HASH_KEY missing or short (benji_sms_hash): the channel cannot
            # work here, which is "disabled", not a crash per request.
            logger.error("Benji SMS on-ramp refused: BENJI_SMS_HASH_KEY is not configured.")
            return _refuse(service.DISABLED, status.HTTP_403_FORBIDDEN), False
        except service.OnrampError as error:
            texted = error.code == service.SEND_UNKNOWN
            return _refuse(error.code, _ERROR_STATUS[error.code]), texted

        if result.outcome == service.Outcome.REVOKED:
            # Answered exactly as a number Twilio refuses: a distinct answer would let
            # anyone with a results link learn which numbers opted out of Benji, without
            # a text ever reaching them. Nothing was sent, so the slot goes back, as it
            # does for an untextable number.
            # The body alone would still leave the timing: an untextable number goes
            # through ai-service and Twilio first, so a fast refusal would give it away.
            _wait_like_a_send()
            return _refuse(service.UNTEXTABLE, _ERROR_STATUS[service.UNTEXTABLE]), False
        # INFO: the outcome only. This logger has its own handler (settings.LOGGING).
        logger.info("Benji SMS on-ramp: outcome=%s white_label=%s", result.outcome.value, screen.white_label.code)
        return Response({"outcome": result.outcome.value, "invited": result.invited}, status.HTTP_201_CREATED), True
