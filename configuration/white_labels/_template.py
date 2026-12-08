from .base import ConfigurationData
from screener.models import WhiteLabel

"""
====================================================================================================
WHITE LABEL CONFIGURATION TEMPLATE
====================================================================================================

This template follows the same structure as base.py for easy reference.

IMPORTANT: Only override fields that need to be different from base.py defaults.
Commented sections can be uncommented if customization is needed.

TEMPLATE USAGE:
1. Copy this file: cp configuration/white_labels/_template.py configuration/white_labels/{state_code}.py
2. Rename the class to: {StateCode}ConfigurationData (e.g., CoConfigurationData)
3. Update the white label code in get_white_label() method
4. Fill in all uncommented TODO sections below
5. Uncomment and customize optional sections as needed

COMPLETE SETUP PROCESS:
For the full white label setup process including database configuration, HubSpot integration,
and feedback form setup, see: configuration/white_labels/README.md

For reference examples, see: co.py, il.py, nc.py
For detailed field documentation, see: base.py and README.md
====================================================================================================
"""


# TODO: Update class name (e.g., CoConfigurationData, IlConfigurationData)
class {{code_capitalize}}ConfigurationData(ConfigurationData):
    @classmethod
    def get_white_label(self) -> WhiteLabel:
        # TODO: Update code to match your white label's database entry
        return WhiteLabel.objects.get(code="{{code}}")

    # ==========================================================================================
    # BASIC INFORMATION
    # ==========================================================================================

    # TODO: Set your state/region name
    # TODO: Flip to True only when the state is ready for the public dropdown. Until then it stays
    # reachable by direct link and by any referrer that names it in "stateOptions".
    publicly_launched = False

    state = {"name": "{{name}}"}

    # Banner messages (optional - uncomment if needed)
    # banner_messages = []

    # TODO: Add public charge information. Both keys are required: "text" is the visible link
    # label, and the disclaimer step renders an empty anchor without it. The label suffix is the
    # uppercased code (e.g. "landingPage.publicChargeLinkTX" for code "tx").
    public_charge_rule = {
        "link": "",
        "text": {
            "_label": "landingPage.publicChargeLink{{code_capitalize}}",
            "_default_message": "",
        },
    }

    # TODO: Add help resources shown on the "Immediate Help" tab of the results page
    more_help_options = {"moreHelpOptions": []}

    # ==========================================================================================
    # ACUTE CONDITION OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Urgent needs in "Additional Resources" step
    # Icons must be defined in: benefits-calculator/src/Components/Results/helpers.ts (ICON_OPTIONS_MAP)
    # Set to {} to disable, or uncomment and customize specific options below
    # ==========================================================================================
    # acute_condition_options = {
    #     "food": {
    #         "icon": {"_icon": "Food", "_classname": "option-card-icon"},
    #         "text": {"_label": "acuteConditionOptions.food", "_default_message": "Food or groceries"},
    #     },
    #     "babySupplies": {
    #         "icon": {"_icon": "Baby_supplies", "_classname": "option-card-icon"},
    #         "text": {"_label": "acuteConditionOptions.babySupplies", "_default_message": "Diapers and other baby supplies"},
    #     },
    #     # ... see base.py for full list
    # }

    # ==========================================================================================
    # SIGN UP OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Consent checkboxes on sign-up page - usually inherited from base.py
    # ==========================================================================================
    # sign_up_options = {
    #     "sendUpdates": {
    #         "_label": "signUpOptions.sendUpdates",
    #         "_default_message": "Please notify me when new benefits become available...",
    #     },
    #     "sendOffers": {
    #         "_label": "signUpOptions.sendOffers",
    #         "_default_message": "Please notify me about other programs...",
    #     },
    # }

    # ==========================================================================================
    # RELATIONSHIP OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Household member relationships - usually inherited from base.py
    # ==========================================================================================
    # relationship_options = {
    #     "child": {"_label": "relationshipOptions.child", "_default_message": "Child"},
    #     "spouse": {"_label": "relationshipOptions.spouse", "_default_message": "Spouse"},
    #     # ... see base.py for full list
    # }

    # ==========================================================================================
    # ==========================================================================================
    # LANGUAGE OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Available translations - must have corresponding translation files in frontend
    # Usually inherited from base.py unless you need to add/remove specific languages
    # ==========================================================================================
    # language_options = {
    #     "en-us": "English",
    #     "es": "Español",
    #     "vi": "Tiếng Việt",
    #     # ... see base.py for full list
    # }

    # ==========================================================================================
    # INCOME OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Types of income to collect
    # Only override if your state has unique income types (e.g., state-specific disability benefits)
    # ==========================================================================================

    # income_categories and income_options_by_category are usually inherited from base.py.
    # Override income_options_by_category using the spread pattern to add state-specific options:
    # income_options_by_category = {
    #     **ConfigurationData.income_options_by_category,
    #     "government": {
    #         **ConfigurationData.income_options_by_category["government"],
    #         "stateDisability": {"_label": "incomeOptions.stateDisability", "_default_message": "State Disability"},
    #     },
    # }

    # ==========================================================================================
    # HEALTH INSURANCE OPTIONS - Usually customized
    # ==========================================================================================
    # Customize with state-specific program names if needed (e.g., your state's Medicaid name)
    # Has "you" (first person) and "them" (third person) sections
    # ==========================================================================================

    # TODO: Uncomment and customize with state-specific health insurance program names
    # health_insurance_options = {
    #     "you": {
    #         "none": {
    #             "icon": {"_icon": "None", "_classname": "option-card-icon"},
    #             "text": {
    #                 "_label": "healthInsuranceOptions.none-dont-know-I",
    #                 "_default_message": "I don't have or know if I have health insurance",
    #             },
    #         },
    #         "medicaid": {
    #             "icon": {"_icon": "Medicaid", "_classname": "option-card-icon"},
    #             "text": {
    #                 "_label": "healthInsuranceOptions.medicaid",
    #                 "_default_message": "[YOUR STATE MEDICAID NAME]",  # ← Customize!
    #             },
    #         },
    #         # ... see base.py for full list
    #     },
    #     "them": {
    #         # ... mirror "you" section with "them" pronouns
    #     },
    # }

    # ==========================================================================================
    # FREQUENCY OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Income frequency options - usually inherited from base.py
    # ==========================================================================================
    # frequency_options = {
    #     "weekly": {"_label": "frequencyOptions.weekly", "_default_message": "every week"},
    #     "monthly": {"_label": "frequencyOptions.monthly", "_default_message": "every month"},
    #     # ... see base.py for full list
    # }

    # ==========================================================================================
    # EXPENSE OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # expense_categories and expense_options_by_category are usually inherited from base.py.
    # Override expense_options_by_category using the spread pattern to add state-specific options.
    # ==========================================================================================
    # expense_options_by_category = {
    #     **ConfigurationData.expense_options_by_category,
    #     "housing": {
    #         **ConfigurationData.expense_options_by_category["housing"],
    #         "rent": {"_label": "expenseOptions.nonSubsidizedRent", "_default_message": "Rent (Non-Subsidized)"},
    #         "subsidizedRent": {"_label": "expenseOptions.subsidizedRent", "_default_message": "Rent (Public / Subsidized Housing)"},
    #     },
    # }

    # energy_calculator_expense_options: the utility expenses the energy calculator asks about, as
    # option cards. Only a white label that runs the energy calculator sets it (see cesn.py).

    # ==========================================================================================
    # CONDITION OPTIONS - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Household member conditions - usually inherited from base.py
    # ==========================================================================================
    # condition_options = {
    #     "you": {
    #         "student": { ... },
    #         "pregnant": { ... },
    #         # ... see base.py for full list
    #     },
    #     "them": {
    #         # ... mirror "you" section with "them" pronouns
    #     },
    # }

    # ==========================================================================================
    # COUNTIES BY ZIPCODE - Always customized
    # ==========================================================================================
    # Map zip codes to counties for program eligibility
    #
    # Format: {"zipcode": {"County Name": "County Name"}}
    # Note: Some zip codes span multiple counties, hence the dictionary value
    #
    # Example:
    #   "80202": {"Denver County": "Denver County"}
    #   "80863": {"Park County": "Park County", "Teller County": "Teller County"}
    #
    # HOW TO GENERATE:
    #   1. Register/log in at HUD USPS Crosswalk: https://www.huduser.gov/apps/public/uspscrosswalk/login
    #   2. Download the latest ZIP-County crosswalk file for your state
    #   3. Upload the file to Claude Code in VSCode
    #   4. Ask Claude to generate the counties_by_zipcode dictionary from the file
    # ==========================================================================================

    # TODO: Add your state's zip code to county mappings
    counties_by_zipcode = {}


    # ==========================================================================================
    # CONSENT & PRIVACY - Usually inherited
    # ==========================================================================================

    # consent_to_contact and privacy_policy are inherited from base.py, which points at the
    # generic MyFriendBen terms and privacy pages (en-us and es). Leave them out unless this
    # white label has its own policy pages, then override with a key per translated page:
    # consent_to_contact = {
    #     "en-us": "https://example.org/terms-and-conditions/",
    #     "es": "https://example.org/terminos-condiciones/",
    # }
    #
    # privacy_policy = {
    #     "en-us": "https://example.org/privacy-policy/",
    #     "es": "https://example.org/privacidad/",
    # }

    # ==========================================================================================
    # REFERRER DATA - Always customized
    # ==========================================================================================
    # Controls branding, logos, step flow, and optional features
    #
    # Field descriptions:
    #
    # theme: CSS theme name (usually "default")
    #   - Used to apply custom styling/themes
    #   - The available names are the keys of `themes` in the frontend's
    #     src/Assets/styleController.ts; an unlisted name silently falls back to "default"
    #
    # logoSource: Logo filename from public/locales folder
    #   - Displayed in header throughout screener
    #   - Example: "MFB_Logo", "CO_Logo"
    #
    # logoAlt: Alt text for logo (accessibility)
    #   - Used for screen readers
    #   - Format: {"id": "translation.key", "defaultMessage": "Alt text"}
    #
    # logoFooterSource: Footer logo filename
    #   - Displayed in footer (can be same as header logo)
    #
    # logoFooterAlt: Alt text for footer logo
    #
    # logoClass: CSS class for header logo styling
    #   - Usually "logo", can customize for specific styling needs
    #
    # shareLink: URL used when users share the screener
    #   - Used in Share components
    #   - Example: "https://screener.myfriendben.org"
    #
    # stepDirectory: Defines the screener flow (ORDER MATTERS!)
    #   - Array of step names that appear in order
    #   - householdSize and householdData MUST be consecutive
    #   - "hasBenefits" lists Programs with show_in_has_benefits_step=True (database-driven)
    #   - "acuteHHConditions" is the Additional Resources step
    #   - Can have multiple directories keyed by path for different flows
    #
    # uiOptions: Array of UI option strings to enable optional UI customizations
    #   - Examples:
    #     * "211co" - Enable 2-1-1 Colorado specific branding
    #     * "211nc" - Enable 2-1-1 North Carolina specific branding
    #     * "lanc" - Enable LANC specific branding
    #     * "nc_show_211_link" - Show 2-1-1 link in NC
    #     * "dont_show_category_values" - Hide dollar amounts on category headings
    #
    # stateOptions: State codes this referrer's "What is your state?" dropdown offers
    #   - Empty list = every publicly launched state (see publicly_launched below)
    #   - A non-empty list may name states that are not public yet, e.g.
    #     {"uwgkc": ["ks", "mo"]} for a referrer serving both sides of the KS/MO line
    #   - The dropdown reads whichever config is loaded, so a referrer reachable from more than
    #     one state path needs the same entry in each of those states' configs. Keep partner
    #     entries out of "_default", which stays the generic every-public-state list
    #
    # noResultMessage: Message shown when user has no eligible programs
    #   - Format: {"_label": "translation.key", "_default_message": "Message text"}
    #   - The message must match the Immediate Help tab. The base default (used when a config
    #     spreads ConfigurationData.referrer_data) does not mention the tab, so it suits referrers
    #     that hide it with "no_results_more_help" in uiOptions. This template does not spread base
    #     and leaves the tab showing, so it carries the message that points at the tab. If you add
    #     "no_results_more_help", switch to label "noResultMessage.noImmediateHelp".
    #     configuration/tests.py fails a referrer that hides the tab but names it
    #   - The message is chosen per referrer: a referrer-code key overrides "default"
    #
    # defaultLanguage: Default language code
    #   - Example: "en-us", "es"
    #   - Must match a key in language_options
    #
    # stateName: Name of the state for display in the application
    #   - Example: "Colorado", "Texas", "Illinois"
    #   - Used in the header and other UI elements to identify the state
    #
    # footerPhone: A partner's own phone number, formatted for display ("(866) 760-6489")
    #   - A full US number: 10 digits, or 11 starting with 1
    #   - partnerInfo shows it through "{phone}"; text that says {phone} needs one, or the config check fails
    #
    # Standard partner page layout (headerStyle, logoSize, headerLinks, partnerInfo):
    #   Every co-branded page is built from the same layout plus these settings, together with
    #   logoSource/logoAlt (header logo), logoFooterSource/logoFooterAlt (footer logo) and
    #   defaultLanguage. List only the referrers that differ from base.py's default, and keep that
    #   default by spreading it, e.g.
    #     "headerStyle": {**ConfigurationData.referrer_data["headerStyle"], "partner": "light"}
    #   A referrer's value replaces the default rather than merging with it, so a partner entry
    #   must be complete. Text is always {"id": ..., "defaultMessage": ...}; load the
    #   partner's own wording for other languages with bulk_add_translations, because
    #   add_translations machine-translates. Links are absolute https URLs, either one string or
    #   one per language code ({"en-us": ..., "es": ...}).
    #
    # headerStyle: "light" (white header) or "dark" (MyFriendBen navy header)
    #
    # logoSize: None for the standard logo size, or a dict that replaces it entirely, with any of
    #   - "maxHeight": share of the header height, e.g. "80%"
    #   - "maxWidth": share of the header width, e.g. "95%"
    #   - "mobileMaxWidth": width cap on phone-width screens, e.g. "55vw"
    #   A width key left out falls back to the room the header leaves the logo; a left-out maxHeight
    #   sets no limit. Use it for logos whose shape or built-in padding makes them
    #   too small or too wide at the standard size.
    #
    # headerLinks: Links to the partner's own website shown in the header (folded into a menu
    #   on phones). Keep the list short.
    #   - Format: [{"label": {"id": ..., "defaultMessage": ...}, "url": "https://..."}]
    #
    # partnerInfo: The partner information section between the screener and the footer
    #   - All text here is plain: no HTML or other tags. Styling lives in the screener, and calls,
    #     texts and web links are declared in "links" and placed in the text with {name}, so a
    #     translation can reword around them but can't break them.
    #   - "links": {name: link}, where a link is {"tel": "2-1-1"} (call), {"sms": "898-211"} (text),
    #     or {"url": link, "text": text} (web link). Every link must be placed, and every {name} in
    #     the text must be a link. The name "phone" is taken: {phone} shows the referrer's
    #     footerPhone as a call link.
    #   - "helpPanel": None, or {"heading": text, "items": [...]}. Each item is
    #     {"type": ..., "label": text, "text": text} plus optional "note": text and "links".
    #     The type picks the icon; the label is the small heading above the item's text. The item's
    #     text must place a link of its kind:
    #     * "phone": a "tel" link or {phone}: "Dial {dial211} or call {phone} toll free" with
    #       "links": {"dial211": {"tel": "2-1-1"}}
    #     * "text": an "sms" link: "Text ZIP CODE to {textNumber}" with
    #       "links": {"textNumber": {"sms": "898-211*"}}
    #     * "chat" and "form": a web link: "Fill out the {form}" with
    #       "links": {"form": {"url": "https://...", "text": {"id": ..., "defaultMessage": "referral form"}}}
    #   - "blocks": shown below the panel, in order. Each is one of
    #     * {"type": "text", "text": text}, plus optional "links"
    #     * {"type": "link", "text": text, "url": link}
    #     * {"type": "image", "source": "<registered image name>", "alt": text}, where the name is a
    #       key of logoMap in the screener's src/Components/Referrer/referrerDataInfo.tsx
    #   - Only item text, notes and text blocks take placeholders. Headings, labels, link text and
    #     image "alt" hold none.
    # ==========================================================================================

    # TODO: Configure branding, step flow, and features
    referrer_data = {
        "theme": {"default": "default"},
        "logoSource": {"default": "MFB_Logo"},
        "logoAlt": {
            "default": {"id": "referrerHook.logoAlts.default", "defaultMessage": "MyFriendBen home page button"}
        },
        "logoFooterSource": {"default": "MFB_Logo"},
        "logoFooterAlt": {"default": {"id": "footer.logo.alt", "defaultMessage": "MFB Logo"}},
        "logoClass": {"default": "logo"},
        "shareLink": {"default": ""},
        "stepDirectory": {
            "default": [
                "zipcode",
                "householdSize",  # Must be consecutive with householdData
                "householdData",
                "hasExpenses",
                "householdAssets",
                "hasBenefits",  # Programs with show_in_has_benefits_step=True
                "acuteHHConditions",  # Additional Resources step
                "referralSource",
                "signUpInfo",
            ]
        },
        "uiOptions": {"default": []},
        "noResultMessage": {
            "default": {
                "_label": "noResultMessage",
                "_default_message": "It looks like you may not qualify for benefits included in MyFriendBen at this time. You can find other support matched to your needs in the Additional Resources tab. If you need help right away, go to the Immediate Help tab",
            },
        },
        "defaultLanguage": {"default": "en-us"},
        "stateName": {"default": ""},
        "footerPhone": {"default": ""},
        "headerStyle": {"default": "dark"},
        "logoSize": {"default": None},
        "headerLinks": {"default": []},
        "partnerInfo": {"default": {"helpPanel": None, "blocks": []}},
    }

    # ==========================================================================================
    # FOOTER & FEEDBACK - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Most white labels inherit these values from base.py without needing to override.
    # Only override if you need different contact information than the default MyFriendBen contacts.
    #
    # footer_data: Contact email shown in the footer under "Questions? Contact"
    # feedback_links:
    #   - email: Linked when user selects "CONTACT US"
    #   - survey: Linked when user selects "REPORT AN ISSUE"
    # ==========================================================================================

    # Uncomment and customize only if needed:
    # footer_data = {
    #     "email": "yourstate@example.org",
    # }

    # feedback_links = {
    #     "email": "feedback@yourstate.org",
    #     "survey": "https://forms.gle/your-feedback-form",
    # }

    # ==========================================================================================
    # CURRENT BENEFITS PAGE - Usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Text for the "Current Benefits" catalog page (/:whiteLabel/current-benefits)
    # This is a standalone directory page showing ALL available programs in the system,
    # separate from the personalized results page users get after completing the screener.
    #
    # Contains:
    #   - title: Page header
    #   - program_heading: Heading for long-term benefits section
    #   - urgent_need_heading: Heading for near-term benefits section
    # ==========================================================================================
    # current_benefits = {
    #     "title": {"_label": "currentBenefits.pg-header", "_default_message": "Government Benefits..."},
    #     "program_heading": {"_label": "currentBenefits.long-term-benefits", "_default_message": "LONG-TERM BENEFITS"},
    #     "urgent_need_heading": {"_label": "currentBenefits.near-term-benefits", "_default_message": "NEAR-TERM BENEFITS"},
    # }

    # ==========================================================================================
    # COMMUNICATIONS - Optional, usually inherited as is from ConfigurationData
    # ==========================================================================================
    # Text for "Save Results" email and SMS communications.
    # Standard labels are registered in the translation system.
    # Override if you need custom sender names, subjects, or bodies.
    # ==========================================================================================
    # communications = {
    #     "save_results": {
    #         "from_name": {
    #             "_label": "sendResults.email-fromName",
    #             "_default_message": "screener",
    #         },
    #         "subject": {
    #             "_label": "sendResults.email-subject",
    #             "_default_message": "Benefits Results from MyFriendBen",
    #         },
    #         "body": {
    #             "_label": "sendResults.email",
    #             "_default_message": "Thank you for using MyFriendBen. Click here to review your results.",
    #         },
    #     }
    # }

    # ==========================================================================================
    # OVERRIDE TEXT - Optional, delete if not needed
    # ==========================================================================================
    # Custom translation overrides for specific text strings
    # Only use this if you need to override specific translation strings for your state
    # that can't be handled through the standard translation system.
    # Most white labels do not use this - delete this section if not needed.
    # ==========================================================================================
    # override_text = {"my_custom_key": {"_label": "myLabel", "_default_message": "My custom text"}}

    # ==========================================================================================
    # EXPERIMENTS (A/B TESTING) - Usually inherited from base.py
    # ==========================================================================================
    # Controls A/B test variants. Frontend uses UUID hash to assign each user a variant.
    # Override to change which variants are active for this white label.
    # See README.md for full documentation.
    # ==========================================================================================
    # experiments = {
    #     "exampleExperiment": {"variants": ["A", "B"]},
    # }
