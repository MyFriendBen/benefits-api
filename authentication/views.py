from collections.abc import Mapping
import logging
from typing import Any, Optional

from sentry_sdk import capture_exception
from authentication.models import User
from integrations.services.cms_integration import get_cms_integration
from integrations.services.communications import MessageUser, UntextableNumber
from integrations.services.communications.benji_sms_hash import InvalidPhoneNumber
from screener.models import Screen
from screener.throttles import SignUpRateThrottle, save_results_phone
from rest_framework import viewsets, permissions, mixins
from rest_framework.generics import get_object_or_404
from rest_framework.request import Request
from rest_framework.response import Response
from authentication.serializers import UserSerializer, UserOffersSerializer

logger = logging.getLogger(__name__)


class UserViewSet(mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """
    API endpoint that allows users to be viewed or edited.

    A new sign-up is emailed and texted its results at the address and number the
    caller supplies, behind the frontend's shared token, so the endpoint is
    throttled per IP and per phone number with the Save My Results counters. The
    rules are in `SignUpRateThrottle`; the rates are in `DEFAULT_THROTTLE_RATES`.
    """

    queryset = User.objects.all().order_by("-email_or_cell")
    serializer_class = UserSerializer
    permission_classes = [permissions.DjangoModelPermissions]
    throttle_classes = [SignUpRateThrottle]
    # PUT is the sign-up step. PATCH (`partial_update`) would reach the same sending
    # code without the throttle, which only counts PUT, so it isn't routed.
    http_method_names = ["put", "options"]

    def update(self, request: Request, pk: Optional[str] = None) -> Response:
        if pk is None:
            return Response("Must have an associated screen", status=400)

        # The throttle took a slot from the number's budget. It is given back unless
        # Twilio accepts the text, so a request that sends nothing (an unknown screen,
        # a returning user, an invalid sign-up, a failed send) doesn't spend it.
        text_sent = False
        try:
            screen: Screen = get_object_or_404(Screen, uuid=pk)
            user = screen.user
            # Only a user this request creates is texted: the throttle keyed on the
            # request's `cell`, and an existing user's stored number may differ.
            new_user = user is None

            if new_user and not self._blank_cell(request.data):
                # The throttle keys on this parse of `cell`. A number it can't read has
                # no phone budget, so it isn't saved or texted either. A blank `cell` is
                # no number at all (`User.save` stores it as NULL), as `null` is.
                try:
                    save_results_phone(request.data, SignUpRateThrottle.PHONE_FIELD)
                except InvalidPhoneNumber:
                    return Response({"cell": ["Enter a valid phone number."]}, status=400)

            serializer = UserOffersSerializer(user, data=request.data) if user else UserSerializer(data=request.data)
            if not serializer.is_valid():
                return Response(serializer.errors, status=400)

            screen.user = serializer.save()
            screen.save()
            user: User = screen.user

            try:
                Integration = get_cms_integration(screen.white_label)
                integration = Integration(user, screen)
                message = MessageUser(screen, screen.get_language_code())

                if user and user.external_id:
                    integration.update()
                elif integration.should_add():
                    external_id = integration.add()

                    # don't delete the user if there is an error sending a text/email
                    try:
                        if screen.user.email is not None:
                            message.email(screen.user.email)
                        if new_user and screen.user.cell is not None:
                            text_sent = message.send_text(str(screen.user.cell))
                            if text_sent:
                                message.log("textScreen")
                    except UntextableNumber as e:
                        # A landline or a number that replied STOP: nothing for us to fix,
                        # so logged by Twilio code rather than sent to Sentry.
                        logger.info("Sign-up: %s", e)
                    except Exception as e:
                        capture_exception(e, level="error")
                    finally:
                        user.anonomize(external_id)
                else:
                    if not user.is_staff and not user.is_superuser:
                        # you should not be able to create a user with an admin email,
                        # but just incase you can this prevents admin acounts from being deleted
                        user.delete()

            except Exception as e:
                if not user.is_staff and not user.is_superuser:
                    user.delete()
                raise e
        finally:
            if not text_sent:
                SignUpRateThrottle.release_text(request)

        return Response(status=204)

    @staticmethod
    def _blank_cell(data: Any) -> bool:
        cell = data.get(SignUpRateThrottle.PHONE_FIELD) if isinstance(data, Mapping) else None
        # DRF trims a CharField's whitespace, so "  " saves as blank too.
        return isinstance(cell, str) and not cell.strip()
