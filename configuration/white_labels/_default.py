from .base import ConfigurationData
from screener.models import WhiteLabel

"""
Default White Label Configuration

This is the fallback white label used when no specific state is selected.
It is used in the frontend when whiteLabel is undefined or set to "_default".

Purpose:
    - Provides generic MyFriendBen branding and links
    - Used for direct access to screener.myfriendben.org without a state-specific path
    - Excluded from white label selection lists in admin interfaces

Note: This is NOT a template for creating new white labels.
For creating a new white label, see: benefits-api/configuration/white_labels/_template.py
"""


class DefaultConfigurationData(ConfigurationData):
    is_default = True

    @classmethod
    def get_white_label(self) -> WhiteLabel:
        return WhiteLabel.objects.get(code="_default")

    referrer_data = {
        "theme": {"default": "default"},
        "logoSource": {"default": ""},
        "logoAlt": {
            "default": {"id": "referrerHook.logoAlts.default", "defaultMessage": "MyFriendBen home page button"}
        },
        "logoFooterSource": {"default": "MFB_Logo"},
        "logoFooterAlt": {"default": {"id": "footer.logo.alt", "defaultMessage": "MFB Logo"}},
        "logoClass": {"default": "logo"},
        "twoOneOneLink": {
            "default": 'https://www.211colorado.org/?utm_source=myfriendben&utm_medium=inlink&utm_campaign=organic&utm_id="211mfb"'
        },
        "shareLink": {"default": "https://screener.myfriendben.org"},
        "stepDirectory": {
            "default": [
                "zipcode",
                # the hhSize and hhData have to be consecutive
                "householdSize",
                "householdData",
                "hasExpenses",
                "householdAssets",
                "hasBenefits",
                "acuteHHConditions",
                "referralSource",
                "signUpInfo",
            ]
        },
        "uiOptions": {"default": []},
        # Empty means every publicly launched state. Referrers that narrow the dropdown declare it
        # in the config for the state path they are handed out under, not here.
        "stateOptions": {"default": []},
        # This config's uiOptions leave the Immediate Help tab showing, so it keeps the message that
        # points at the tab. The base default assumes the tab is hidden.
        "noResultMessage": {
            "default": {
                "_label": "noResultMessage",
                "_default_message": "It looks like you may not qualify for benefits included in MyFriendBen at this time. You can find other support matched to your needs in the Additional Resources tab. If you need help right away, go to the Immediate Help tab",
            },
        },
        "defaultLanguage": {"default": "en-us"},
    }

    footer_data = {
        "address_one": "1705 17th St.",
        "address_two": "Suite 200",
        "city": "Denver",
        "state": "CO",
        "zip_code": "80202",
        "email": "hello@myfriendben.org",
    }

    language_options = {
        "en-us": "English",
        "es": "Español",
        "vi": "Tiếng Việt",
        "fr": "Français",
        "am": "አማርኛ",
        "so": "Soomaali",
        "ru": "Русский",
        "ne": "नेपाली",
        "my": "မြန်မာဘာသာစကား",
        "zh-hans": "中文 (简体)",
        "ar": "عربي",
        "sw": "Kiswahili",
        "pl": "Polski",
        "tl": "Tagalog",
        "ko": "한국어",
        "ur": "اردو",
        "pt-br": "Português Brasileiro",
        "ht": "Kreyòl",
    }

    override_text = {}

    consent_to_contact = {
        "en-us": "https://www.myfriendben.org/terms-and-conditions/",
        "es": "https://www.myfriendben.org/terminos-condiciones/",
    }

    privacy_policy = {
        "en-us": "https://www.myfriendben.org/privacy-policy/",
        "es": "https://www.myfriendben.org/privacidad/",
    }
