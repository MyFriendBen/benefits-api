"""
Feature Flags for WhiteLabel-level feature toggles.

To add a new flag:
    1. Add an entry to WHITELABEL_FEATURE_FLAGS below
    2. Run `python manage.py sync_feature_flags` (runs automatically on deploy)
    3. Toggle in Admin > General Settings > Feature Flags

To remove a flag:
    1. Remove the entry from WHITELABEL_FEATURE_FLAGS
    2. Run `python manage.py sync_feature_flags` (runs automatically on deploy)

Use `--dry-run` to preview changes without modifying the database.

Scope:
    - "frontend": Returned via /api/config endpoint for use in benefits-calculator
    - "backend": Only available server-side via method white_label.has_feature()
    - "both": Available in both frontend and backend

Usage Example:
    Backend:  white_label.has_feature("nps_survey")
    Frontend: useFeatureFlag('nps_survey')
"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FeatureFlagConfig:
    label: str
    description: str
    scope: Literal["frontend", "backend", "both"]
    default: bool = False


def _standard_layout_flag(partners: str, where: str) -> FeatureFlagConfig:
    return FeatureFlagConfig(
        label=f"Standard Layout: {partners}",
        description=(
            f"Use the standard partner page layout for {partners} instead of their current page. "
            f"Turn on {where}. Off keeps today's page: leave it off in production until every partner "
            "in the group approves the staging page."
        ),
        scope="frontend",
    )


WHITELABEL_FEATURE_FLAGS: dict[str, FeatureFlagConfig] = {
    "nps_survey": FeatureFlagConfig(
        label="NPS Survey",
        description="Show Net Promoter Score survey to users after completing a screen.",
        scope="frontend",
    ),
    "eligibility_tags": FeatureFlagConfig(
        label="Eligibility Tags",
        description="Display member-level eligibility status tags on program cards in results.",
        scope="frontend",
    ),
    "benbot": FeatureFlagConfig(
        # The assistant was renamed Benji (MFB-1737); the flag KEY stays 'benbot'
        # so existing white-label configs keep working.
        label="Benji AI Assistant",
        description=(
            "Show the Benji AI assistant on the results page and enable the "
            "mfb-ai-service proxy endpoints for guided benefit applications."
        ),
        scope="both",  # frontend renders the widget; backend gates the proxy endpoints
    ),
    "benji_sms": FeatureFlagConfig(
        label="Benji over SMS",
        description=(
            "Offer Benji by text message from the results page, and let benefits-api send "
            "Benji SMS for this white label's screens. Dark-launch gate: off until launch. "
            "Sends also need the BENJI_SMS_OUTBOUND_ENABLED config var."
        ),
        scope="both",  # frontend shows the on-ramp; backend checks it before every per-screen send
    ),
    "share_popup": FeatureFlagConfig(
        label="Share Popup",
        description="Show a popup in results that lets users share MyFriendBen with friends via email, SMS, or link.",
        scope="frontend",
    ),
    "cesn_heat_pump_journey": FeatureFlagConfig(
        label="CESN Heat Pump Journey",
        description=(
            "Show the 3-card heat pump journey section "
            "(Why get a heat pump? / Will it impact my bills? / Whom should I hire?) "
            "on the water heater results page."
        ),
        scope="frontend",
    ),
    "nc_results_survey": FeatureFlagConfig(
        label="NC Results Survey",
        description="Show a general feedback survey on the results page after a user completes a screen.",
        scope="frontend",
    ),
    # Partners move to the standard partner page layout one group at a time, each after approving its
    # staging page. Pages outside these groups use the standard layout with no flag. The screener matches
    # these keys in src/Components/Referrer/standardLayoutRollout.ts. Once every group is live, delete
    # them with _standard_layout_flag, after the screener release that stops reading them: a flag the
    # API drops while the screener still reads it reads as off, which brings back the old partner page.
    "standard_layout_ccla_lanc": _standard_layout_flag("CCLA and LANC", "in the NC white label"),
    "standard_layout_211_kc": _standard_layout_flag(
        "KS/MO 2-1-1 and United Way of Greater KC",
        "in both the KS and MO white labels",
    ),
    "standard_layout_211co": _standard_layout_flag("2-1-1 Colorado", "in the CO white label"),
    "standard_layout_211nc": _standard_layout_flag("NC 211", "in the NC white label"),
    "standard_layout_hfed": _standard_layout_flag("Hispanic Federation (Salud NC)", "in the NC white label"),
    "standard_layout_211_metro_chicago": _standard_layout_flag("211 Metro Chicago", "in the IL white label"),
    "standard_layout_cudenver": _standard_layout_flag("CU Denver", "in the CO white label"),
}
