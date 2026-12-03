"""Twilio's request signature: how the Benji SMS webhooks know a request is Twilio's.

Twilio signs each webhook with the account's auth token, over the URL it was told to
post to and the form fields it sends (``X-Twilio-Signature``). The inbound webhook
(MFB-2439), its fallback, and the status callback (MFB-2441) all use this check, and
reject an unsigned request before any lookup.

THE URL IS THE PUBLIC ONE. Behind the Heroku router the dyno sees plain http and an
internal host, so the request as Django sees it is not what Twilio signed. The URL is
rebuilt from ``BACKEND_DOMAIN`` and the request's path and query string, never from the
``Host`` or ``X-Forwarded-*`` headers, which the caller controls. ``BACKEND_DOMAIN``
must therefore be the public https origin configured on the Twilio number, in every
environment (docs/BENJI_SMS_INBOUND.md).

The connection-override fragment on the configured URL (``#rc=2&rp=ct,rt,5xx``) is not part of
the signature, and never reaches the server, so nothing here handles it.

WITHOUT A TOKEN, NOTHING IS SIGNED. An unset ``TWILIO_TOKEN`` refuses every request
rather than validating against an empty key, which anyone could compute.

EVERY REFUSAL IS AN ALARM (MFB-2441). One ERROR line per refused request, naming the
webhook and why, which Sentry counts as one issue: a burst is someone probing the URLs,
and a steady stream is a misconfiguration (a rotated token, a ``BACKEND_DOMAIN`` that
does not match the URL on the number) that is dropping every text. Nothing from the
request is logged.
"""

import logging
from typing import Optional

from django.conf import settings
from django.http import QueryDict
from rest_framework import permissions
from rest_framework.exceptions import ParseError, UnsupportedMediaType
from rest_framework.request import Request
from rest_framework.views import APIView
from twilio.request_validator import RequestValidator

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-Twilio-Signature"
ALARM_PREFIX = "Benji SMS webhook alarm (twilio_signature)"


def public_url(request: Request) -> str:
    """The URL Twilio posted to, as Twilio wrote it: public origin, path and query."""
    return str(settings.BACKEND_DOMAIN).rstrip("/") + request.get_full_path()


def refusal_reason(request: Request) -> Optional[str]:
    """Why the request is not Twilio's, or None if it carries a valid Twilio signature
    for its URL and form fields."""
    token = str(settings.TWILIO_TOKEN or "")
    if not token:
        return "no_token"
    signature = request.headers.get(SIGNATURE_HEADER, "")
    if not signature:
        return "no_signature"
    try:
        data = request.data
    except (ParseError, UnsupportedMediaType):
        # A body the view's form parser refuses (JSON, multipart): not Twilio's. Refused
        # here rather than left to raise, so it is a 403 with its alarm line, not a 415
        # with none.
        return "not_a_form"
    # Twilio posts a form. Anything else is not Twilio's, whatever its signature header says.
    if not isinstance(data, QueryDict):
        return "not_a_form"
    if not RequestValidator(token).validate(public_url(request), data.dict(), signature):
        return "mismatch"
    return None


def is_signed_by_twilio(request: Request) -> bool:
    """Whether the request carries a valid Twilio signature for its URL and form fields."""
    return refusal_reason(request) is None


class SignedByTwilio(permissions.BasePermission):
    """DRF permission: the request is Twilio's. Runs before the view touches the database.

    A refusal logs the alarm line (module docstring)."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        reason = refusal_reason(request)
        if reason is None:
            return True
        match = getattr(request, "resolver_match", None)
        logger.error(
            f"{ALARM_PREFIX}: signature check failed: webhook=%s reason=%s",
            match.url_name if match is not None else None,
            reason,
        )
        return False
