from django.urls import include, path
from rest_framework import routers
from . import views
from . import assistant
from . import benji_sms_inbound, benji_sms_onramp, benji_sms_status

router = routers.DefaultRouter()
router.register(r"screens", views.ScreenViewSet)
router.register(r"messages", views.MessageViewSet)

urlpatterns = [
    path("", views.index, name="index"),
    path("", include(router.urls)),
    path("api-auth/", include("rest_framework.urls", namespace="rest_framework")),
    path("eligibility/<id>", views.EligibilityTranslationView.as_view(), name="translated screen eligibility endpoint"),
    path("screens/<uuid:screen_uuid>/nps/", views.NPSScoreView.as_view(), name="nps-score"),
    # Single-benefit toggle for the results-page "already have this" control.
    path(
        "screens/<uuid:screen_uuid>/current-benefits/",
        views.ScreenCurrentBenefitsView.as_view(),
        name="screen-current-benefits",
    ),
    # Benbot assistant — proxies to mfb-ai-service; gated by the 'benbot' feature flag.
    # The conversations path takes both verbs: POST opens/resumes (a write, which
    # refreshes the stored context), GET reads an existing transcript back (creating
    # nothing). They are throttled separately; see AssistantStartView.get_throttles.
    path(
        "screens/<uuid:screen_uuid>/assistant/conversations/",
        assistant.AssistantStartView.as_view(),
        name="assistant-start",
    ),
    path(
        "screens/<uuid:screen_uuid>/assistant/conversations/<str:conversation_id>/messages/",
        assistant.AssistantMessageView.as_view(),
        name="assistant-message",
    ),
    # Rating one assistant reply (MFB-1915). NOT a proxy — benefits-api owns this
    # table, and a rating needs nothing ai-service does; see the view's docstring.
    #
    # `uuid:` on both ids rather than `str:` (as the messages path above uses): this
    # view puts them straight into a queryset against two uuid columns, where a
    # malformed id is a ValidationError and therefore a 500. The converter turns it
    # into the 404 it should be, before the view runs.
    path(
        "screens/<uuid:screen_uuid>/assistant/conversations/<uuid:conversation_id>/messages/"
        "<uuid:message_id>/rating/",
        assistant.AssistantMessageRatingView.as_view(),
        name="assistant-message-rating",
    ),
    # Benji over SMS (MFB-2439): where Twilio posts inbound texts. Authenticated by
    # Twilio's request signature, nothing else. The fallback URL is the one Twilio
    # tries after the first fails. Both are set on the number: docs/BENJI_SMS_INBOUND.md.
    path(
        "assistant/sms/inbound/",
        benji_sms_inbound.BenjiSmsInboundView.as_view(),
        name="benji-sms-inbound",
    ),
    path(
        "assistant/sms/inbound/fallback/",
        benji_sms_inbound.BenjiSmsInboundView.as_view(fallback=True),
        name="benji-sms-inbound-fallback",
    ),
    # Where Twilio reports each Benji text's delivery status (MFB-2441). Every send asks
    # for it by this name (benji_sms.status_callback_url), so it is never set on the number.
    path(
        "assistant/sms/status/",
        benji_sms_status.BenjiSmsStatusView.as_view(),
        name="benji-sms-status",
    ),
    # The Benji SMS on-ramp (MFB-3059): the results page links a phone to the screen and
    # MyFriendBen texts the invitation. Under assistant/sms/ so Sentry drops its body,
    # which holds the number (benefits/sentry_scrub.py).
    path(
        "assistant/sms/onramp/",
        benji_sms_onramp.BenjiSmsOnrampView.as_view(),
        name="benji-sms-onramp",
    ),
    path(
        "screener-options/<str:white_label>/has-benefits-programs/",
        views.HasBenefitsProgramsView.as_view(),
        name="has-benefits-programs",
    ),
    path(
        "screener-options/<str:white_label>/referral-options/",
        views.ReferralSourcesView.as_view(),
        name="referral-options",
    ),
    path(
        "screener-options/<str:white_label>/rem-impact/",
        views.RemImpactView.as_view(),
        name="rem-impact",
    ),
    path(
        "places/autocomplete/",
        views.PlacesAutocompleteView.as_view(),
        name="places-autocomplete",
    ),
]
