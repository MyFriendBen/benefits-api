"""The Benji SMS status callback: where Twilio reports what happened to each text we sent (MFB-2441).

Design: MFB-1916 proposal v3, decisions 5 and 10. Runbook: docs/BENJI_SMS_INBOUND.md.

"Sent" means Twilio accepted the text, not that it reached the phone. Carrier filtering
and unreachable numbers show up only here, as `undelivered` or `failed` with Twilio's
error code (30007 for carrier filtering). Every Benji send asks for this callback
(`benji_sms.status_callback_url`), and each post updates the delivery row with that
outbound SID: `delivery_status`, `delivery_error_code` and `status_at`
(`BenjiSmsDelivery.objects.record_status`, which also keeps callbacks that arrive out of
order from moving a row backwards).

Same signature check as the inbound webhook, before anything is read from the database.
Every post Twilio signed is answered 200 unless recording it failed (503): there is
nothing for Twilio to retry about a SID we have no row for.

NOTHING HERE LOGS THE NUMBER OR THE SID. Twilio's callback carries `To` and `From`, and
the SID resolves to the number at Twilio; log lines carry the delivery row's id, the
status and the error code. Sentry events from these URLs lose the request body and stack
locals (benefits/sentry_scrub.py).
"""

import logging
import re
from typing import Any, Optional

from django.http import HttpResponse
from rest_framework import parsers, views
from rest_framework.request import Request
from sentry_sdk import capture_exception

from integrations.services.communications.twilio_signature import SignedByTwilio

from .models import BENJI_SMS_NOT_DELIVERED, BenjiSmsDelivery, BenjiSmsStatusUpdate
from .tasks import MESSAGE_SID_RE

logger = logging.getLogger(__name__)

# Twilio's statuses are lowercase words with underscores (`partially_delivered`). The
# column takes 32 characters; anything else is not a status Twilio sent.
STATUS_RE = re.compile(r"^[a-z_]{1,32}$")


def _positive_int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class BenjiSmsStatusView(views.APIView):
    """`POST /api/assistant/sms/status/`. Twilio's signature is the only credential."""

    authentication_classes: list = []
    permission_classes = [SignedByTwilio]
    parser_classes = [parsers.FormParser]
    throttle_classes: list = []

    def post(self, request: Request) -> HttpResponse:
        data = request.data
        sid = str(data.get("MessageSid") or data.get("SmsSid") or "")
        status = str(data.get("MessageStatus") or data.get("SmsStatus") or "")
        if not MESSAGE_SID_RE.match(sid) or not STATUS_RE.match(status):
            # Signed by Twilio but not a status callback. Nothing a retry would fix.
            logger.error("Benji SMS status callback: signed request without a MessageSid or a status.")
            return HttpResponse(status=400)

        error_code = _positive_int(data.get("ErrorCode"))
        # Not documented on status callbacks, so only used if it is there; the send's
        # answer is where the count normally comes from (benji_sms.SentText).
        segments = _positive_int(data.get("NumSegments"))
        if segments is not None and segments >= 1000:
            segments = None
        try:
            update, delivery_id = BenjiSmsDelivery.objects.record_status(sid, status, error_code, segments)
        except Exception as exc:
            # As in the inbound webhook: one Sentry event with the traceback and without
            # this view's locals, a WARNING with the class only for staging, and a 503.
            logger.warning("Benji SMS status callback failed: %s", f"{type(exc).__module__}.{type(exc).__qualname__}")
            capture_exception(exc)
            return HttpResponse(status=503)

        # A text that did not reach the phone is worth seeing in the log as it happens,
        # once (a repeated callback is DUPLICATE and logs at INFO); the daily check (check_benji_sms_delivery --daily) is the alarm on the rate.
        failed = update == BenjiSmsStatusUpdate.RECORDED and status in BENJI_SMS_NOT_DELIVERED
        log = logger.warning if failed else logger.info
        log(
            "Benji SMS status: outcome=%s delivery=%s status=%s error_code=%s",
            update.value,
            delivery_id,
            status,
            error_code,
        )
        return HttpResponse(status=200)
