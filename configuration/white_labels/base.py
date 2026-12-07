from screener.models import WhiteLabel

"""
Base Configuration for MyFriendBen White Labels

This class provides default configuration values that all white labels inherit.
When creating a new white label, override only the fields you need to customize.

For detailed documentation on how to configure each section, see:
    configuration/white_labels/_template.py
    configuration/white_labels/README.md
"""


class ConfigurationData:
    is_default = False

    # Whether this white label is a state screener the state dropdown can offer.
    is_state = True

    # Whether this state appears in the public state dropdown, as opposed to being reachable only
    # by link. Opt in, so a state under construction cannot reach the public dropdown by omission:
    # a launched state missing from the dropdown is reported quickly, while a pre-launch state
    # exposed there sends real users into an unfinished screener.
    publicly_launched = False

    @classmethod
    def get_white_label(self) -> WhiteLabel:
        raise NotImplemented()

    # State name for display (override in your white label config)
    state = {"name": ""}

    # Banner messages displayed at top of screener (optional)
    banner_messages = []

    # Public charge information. The disclaimer step renders this as <a href={link}>{text}</a>
    # unconditionally, so every white label must set both keys in its own config; "text" is
    # deliberately absent here so a white label that forgets it fails the config test rather
    # than shipping an anchor with an empty label.
    public_charge_rule = {"link": ""}

    # Resources shown on the Immediate Help tab (e.g., 2-1-1, state help lines). Empty by
    # default rather than a placeholder entry: this now renders as a permanent tab (was
    # previously only reachable via a button), so a placeholder with blank name/link would
    # show an empty resource card to anyone on a white label that doesn't override this.
    more_help_options = {"moreHelpOptions": []}

    # Urgent needs shown in "acuteHHConditions" step (customize or set to {} if not used)
    acute_condition_options = {
        "food": {
            "icon": {"_icon": "Food", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.food",
                "_default_message": "Food or groceries",
            },
        },
        "babySupplies": {
            "icon": {"_icon": "Baby_supplies", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.babySupplies",
                "_default_message": "Diapers and other baby supplies",
            },
        },
        "housing": {
            "icon": {"_icon": "Housing", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.housing",
                "_default_message": "Help with managing your mortgage, rent, or utilities",
            },
        },
        "support": {
            "icon": {"_icon": "Support", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.support",
                "_default_message": "Mental health support",
            },
        },
        "childDevelopment": {
            "icon": {"_icon": "Child_development", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.childDevelopment",
                "_default_message": "Concern about your child's development",
            },
        },
        "familyPlanning": {
            "icon": {"_icon": "Family_planning", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.familyPlanning",
                "_default_message": "Family planning or birth control",
            },
        },
        "jobResources": {
            "icon": {"_icon": "Job_resources", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.jobResources",
                "_default_message": "Finding a job",
            },
        },
        "dentalCare": {
            "icon": {"_icon": "Dental_care", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.dentalCare",
                "_default_message": "Low-cost dental care",
            },
        },
        "legalServices": {
            "icon": {"_icon": "Legal_services", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.legalServices",
                "_default_message": "Free or low-cost help with civil legal needs or identity documents",
            },
        },
        "medicalExpensesAndDebt": {
            "icon": {"_icon": "Medical_expenses_and_debt", "_classname": "option-card-icon"},
            "text": {
                "_label": "acuteConditionOptions.medicalExpensesAndDebt",
                "_default_message": "Medical Expenses & Debt",
            },
        },
    }

    # Consent options on sign-up page
    sign_up_options = {
        "sendUpdates": {
            "_label": "signUpOptions.sendUpdates",
            "_default_message": "Please notify me when new benefits become available to me that I am likely eligible for based on the information I have provided.",
        },
        "sendOffers": {
            "_label": "signUpOptions.sendOffers",
            "_default_message": "Please notify me about other programs or opportunities, including feedback on MyFriendBen.",
        },
    }

    # Household relationship options
    relationship_options = {
        "child": {"_label": "relationshipOptions.child", "_default_message": "Child"},
        "fosterChild": {
            "_label": "relationshipOptions.fosterChildOrKinshipChild",
            "_default_message": "Foster Child / Kinship Care",
        },
        "stepChild": {"_label": "relationshipOptions.stepChild", "_default_message": "Step-child"},
        "grandChild": {"_label": "relationshipOptions.grandChild", "_default_message": "Grandchild"},
        "spouse": {"_label": "relationshipOptions.spouse", "_default_message": "Spouse"},
        "parent": {"_label": "relationshipOptions.parent", "_default_message": "Parent"},
        "fosterParent": {"_label": "relationshipOptions.fosterParent", "_default_message": "Foster Parent"},
        "stepParent": {"_label": "relationshipOptions.stepParent", "_default_message": "Step-parent"},
        "grandParent": {"_label": "relationshipOptions.grandParent", "_default_message": "Grandparent"},
        "sisterOrBrother": {"_label": "relationshipOptions.sisterOrBrother", "_default_message": "Sister/Brother"},
        "stepSisterOrBrother": {
            "_label": "relationshipOptions.stepSisterOrBrother",
            "_default_message": "Step-sister/Step-brother",
        },
        "boyfriendOrGirlfriend": {
            "_label": "relationshipOptions.boyfriendOrGirlfriend",
            "_default_message": "Boyfriend/Girlfriend",
        },
        "domesticPartner": {"_label": "relationshipOptions.domesticPartner", "_default_message": "Domestic Partner"},
        "roommate": {"_label": "relationshipOptions.roommate", "_default_message": "Roommate"},
        "relatedOther": {
            "_label": "relationshipOptions.relatedOther",
            "_default_message": "Other relative (aunt, uncle, cousin, in-law, etc.)",
        },
    }

    # Languages available for translation (add/remove as needed for your state)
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
        "pt-br": "Português Brasileiro",
        "ht": "Kreyòl",
    }

    # Types of income to collect (customize for state-specific income types)
    # Organized by category for two-level dropdown selection.
    #
    # CONTRACT: the frontend reconstructs the three income-question answers from
    # income streams and relies on these exact keys — the "employment" category
    # and its "wages" / "selfEmployment" sources (see benefits-calculator
    # utils/helpers.ts `deriveIncomeAnswers` and utils/constants EMPLOYMENT_CATEGORY
    # / WAGES_SOURCE / SELF_EMPLOYMENT_SOURCE). Renaming these keys will break that
    # reconstruction; coordinate any change with the frontend.
    income_categories = {
        "employment": {"_label": "incomeCategories.employment", "_default_message": "Work & Self-Employment Income"},
        "government": {"_label": "incomeCategories.government", "_default_message": "Government Benefits"},
        "investment": {"_label": "incomeCategories.investment", "_default_message": "Investment & Retirement"},
        "property": {"_label": "incomeCategories.property", "_default_message": "Property Income"},
        "support": {"_label": "incomeCategories.support", "_default_message": "Child Support, Alimony & Gifts"},
    }

    # Nested income options organized by category
    income_options_by_category = {
        "employment": {
            "wages": {"_label": "incomeOptions.wages", "_default_message": "Wages, salaries, or tips"},
            "selfEmployment": {
                "_label": "incomeOptions.selfEmployment",
                "_default_message": "Self-employment, freelance, gig, or contract work",
            },
        },
        "government": {
            "sSDisability": {
                "_label": "incomeOptions.sSDisability",
                "_default_message": "Social Security Disability Benefits",
            },
            "sSRetirement": {
                "_label": "incomeOptions.sSRetirement",
                "_default_message": "Social Security Retirement Benefits",
            },
            "sSI": {"_label": "incomeOptions.sSI", "_default_message": "Supplemental Security Income (SSI)"},
            "sSSurvivor": {
                "_label": "incomeOptions.sSSurvivor",
                "_default_message": "Social Security Survivor's Benefits (Widowed)",
            },
            "sSDependent": {
                "_label": "incomeOptions.sSDependent",
                "_default_message": "Social Security Dependent Benefits (retirement, disability, or survivors)",
            },
            "unemployment": {"_label": "incomeOptions.unemployment", "_default_message": "Unemployment Benefits"},
            # Two adjacent options so the screener can tell the household's own TANF grant from
            # any other cash aid. `cashAssistance` is the TANF field (PE excludes it from TANF's
            # own gates); `cashAssistanceOther` is ordinary countable unearned income.
            "cashAssistance": {
                "_label": "incomeOptions.cashAssistanceTanf",
                "_default_message": "Cash Assistance - TANF",
            },
            "cashAssistanceOther": {
                "_label": "incomeOptions.cashAssistanceOther",
                "_default_message": "Cash Assistance - Other",
            },
            "workersComp": {"_label": "incomeOptions.workersComp", "_default_message": "Worker's Compensation"},
            "veteran": {"_label": "incomeOptions.veteran", "_default_message": "Veteran's Pension or Benefits"},
        },
        "investment": {
            "pension": {
                "_label": "incomeOptions.pension",
                "_default_message": "Military, Government, or Private Pension (including PERA)",
            },
            "investment": {
                "_label": "incomeOptions.investment",
                "_default_message": "Investment Income (interest, dividends, and profit from selling stocks)",
            },
            "deferredComp": {
                "_label": "incomeOptions.deferredComp",
                "_default_message": "Withdrawals from Deferred Compensation (IRA, Keogh, etc.)",
            },
        },
        "property": {
            "rental": {"_label": "incomeOptions.rental", "_default_message": "Rental Income"},
            "boarder": {"_label": "incomeOptions.boarder", "_default_message": "Boarder or Lodger Income"},
        },
        "support": {
            "childSupport": {"_label": "incomeOptions.childSupport", "_default_message": "Child Support (Received)"},
            "alimony": {"_label": "incomeOptions.alimony", "_default_message": "Alimony (Received)"},
            "gifts": {"_label": "incomeOptions.gifts", "_default_message": "Gifts or Contributions (Received)"},
        },
    }

    # Health insurance options (customize for state-specific programs)
    health_insurance_options = {
        "you": {
            "none": {
                "icon": {"_icon": "None", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.none-dont-know-I",
                    "_default_message": "I don't have or know if I have health insurance",
                },
            },
            "employer": {
                "icon": {"_icon": "Employer", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.employer",
                    "_default_message": "Employer-provided health insurance",
                },
            },
            "private": {
                "icon": {"_icon": "PrivateInsurance", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.private",
                    "_default_message": "Private (student or non-employer) health insurance",
                },
            },
            "medicare": {
                "icon": {"_icon": "Medicare", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.medicare",
                    "_default_message": "Medicare",
                },
            },
            "va": {
                "icon": {"_icon": "VA", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.va",
                    "_default_message": "VA health care benefits",
                },
            },
        },
        "them": {
            "none": {
                "icon": {"_icon": "None", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.none-dont-know-they",
                    "_default_message": "They don't have or know if they have health insurance",
                },
            },
            "employer": {
                "icon": {"_icon": "Employer", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.employer",
                    "_default_message": "Employer-provided health insurance",
                },
            },
            "private": {
                "icon": {"_icon": "PrivateInsurance", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.private",
                    "_default_message": "Private (student or non-employer) health insurance",
                },
            },
            "medicare": {
                "icon": {"_icon": "Medicare", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.medicare",
                    "_default_message": "Medicare",
                },
            },
            "va": {
                "icon": {"_icon": "VA", "_classname": "option-card-icon"},
                "text": {
                    "_label": "healthInsuranceOptions.va",
                    "_default_message": "VA health care benefits",
                },
            },
        },
    }

    # Income frequency options
    frequency_options = {
        "yearly": {"_label": "frequencyOptions.yearly", "_default_message": "annually"},
        "monthly": {"_label": "frequencyOptions.monthly", "_default_message": "every month"},
        "semimonthly": {"_label": "frequencyOptions.semimonthly", "_default_message": "twice a month"},
        "biweekly": {"_label": "frequencyOptions.biweekly", "_default_message": "every 2 weeks"},
        "weekly": {"_label": "frequencyOptions.weekly", "_default_message": "every week"},
        "hourly": {"_label": "frequencyOptions.hourly", "_default_message": "hourly"},
    }

    expense_categories = {
        "housing": {"_label": "expenseCategories.housing", "_default_message": "Housing"},
        "utilities": {"_label": "expenseCategories.utilities", "_default_message": "Utilities"},
        "healthcare": {"_label": "expenseCategories.healthcare", "_default_message": "Healthcare"},
        "dependentCare": {"_label": "expenseCategories.dependentCare", "_default_message": "Dependent Care"},
    }

    expense_options_by_category = {
        "housing": {
            "rent": {"_label": "expenseOptions.rent", "_default_message": "Rent"},
            "mortgage": {"_label": "expenseOptions.mortgage", "_default_message": "Mortgage"},
            "propertyTax": {"_label": "expenseOptions.propertyTax", "_default_message": "Property Taxes"},
            "hoa": {
                "_label": "expenseOptions.hoa",
                "_default_message": "Homeowners or Condo Association Fees and Dues",
            },
            "homeownersInsurance": {
                "_label": "expenseOptions.homeownersInsurance",
                "_default_message": "Homeowners Insurance",
            },
        },
        "utilities": {
            "heating": {"_label": "expenseOptions.heating", "_default_message": "Heating"},
            "cooling": {"_label": "expenseOptions.cooling", "_default_message": "Cooling"},
            "telephone": {"_label": "expenseOptions.telephone", "_default_message": "Telephone"},
            "internet": {"_label": "expenseOptions.internet", "_default_message": "Internet"},
            "otherUtilities": {"_label": "expenseOptions.otherUtilities", "_default_message": "Other Utilities"},
        },
        "healthcare": {
            "medical": {"_label": "expenseOptions.medical", "_default_message": "Medical Insurance Premium &/or Bills"},
        },
        "dependentCare": {
            "childCare": {"_label": "expenseOptions.childCare", "_default_message": "Child Care"},
            "childSupport": {"_label": "expenseOptions.childSupport", "_default_message": "Child Support (Paid)"},
            "dependentCare": {"_label": "expenseOptions.dependentCare", "_default_message": "Dependent Care"},
        },
    }

    # The utility expenses the energy calculator asks about, as option cards. Only a white label that
    # runs the energy calculator sets them (see cesn.py); any screen may carry one.
    energy_calculator_expense_options = {}

    # Household member condition options
    condition_options = {
        "you": {
            "student": {
                "icon": {"_icon": "Student", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.student",
                    "_default_message": "Student at a college, university, or other post-secondary institution like a job-training program",
                },
            },
            "pregnant": {
                "icon": {"_icon": "Pregnant", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.pregnant",
                    "_default_message": "Pregnant",
                },
            },
            "blindOrVisuallyImpaired": {
                "icon": {"_icon": "BlindOrVisuallyImpaired", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.blindOrVisuallyImpaired",
                    "_default_message": "Blind or visually impaired",
                },
            },
            "disabled": {
                "icon": {"_icon": "Disabled", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.disabled",
                    "_default_message": "Currently have any disabilities that make you unable to work now or in the future",
                },
            },
            "longTermDisability": {
                "icon": {"_icon": "LongTermDisability", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.longTermDisability",
                    "_default_message": "Any medical or developmental condition that has lasted, or is expected to last, more than 12 months",
                },
            },
            "fosterCare": {
                "icon": {"_icon": "FosterCare", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.fosterCare",
                    "_default_message": "Ever in foster care, even briefly",
                },
            },
        },
        "them": {
            "student": {
                "icon": {"_icon": "Student", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.student",
                    "_default_message": "Student at a college, university, or other post-secondary institution like a job-training program",
                },
            },
            "pregnant": {
                "icon": {"_icon": "Pregnant", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.pregnant",
                    "_default_message": "Pregnant",
                },
            },
            "blindOrVisuallyImpaired": {
                "icon": {"_icon": "BlindOrVisuallyImpaired", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.blindOrVisuallyImpaired",
                    "_default_message": "Blind or visually impaired",
                },
            },
            "disabled": {
                "icon": {"_icon": "Disabled", "_classname": "option-card-icon"},
                "text": {
                    # Distinct label from the "you" page: Translation.label is globally
                    # unique, so sharing one label makes both pages render whichever
                    # pronoun that single row happens to hold.
                    "_label": "conditionOptions.disabled.them",
                    "_default_message": "Currently have any disabilities that make them unable to work now or in the future",
                },
            },
            "longTermDisability": {
                "icon": {"_icon": "LongTermDisability", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.longTermDisability",
                    "_default_message": "Any medical or developmental condition that has lasted, or is expected to last, more than 12 months",
                },
            },
            "fosterCare": {
                "icon": {"_icon": "FosterCare", "_classname": "option-card-icon"},
                "text": {
                    "_label": "conditionOptions.fosterCare",
                    "_default_message": "Ever in foster care, even briefly",
                },
            },
        },
    }

    # Mapping of zip codes to counties for your state (required)
    # Example: {"80202": {"Denver County": "Denver County"}}
    counties_by_zipcode = {}

    # Links to consent/terms pages, keyed by language code.
    consent_to_contact = {
        "en-us": "https://www.myfriendben.org/terms-and-conditions/",
        "es": "https://www.myfriendben.org/terminos-condiciones/",
    }

    # Links to privacy policy, keyed by language code.
    privacy_policy = {
        "en-us": "https://www.myfriendben.org/privacy-policy/",
        "es": "https://www.myfriendben.org/privacidad/",
    }

    # Configuration for branding, logos, steps, and UI options
    # See template for detailed documentation on each field
    # Only "default" values live here so state configs can safely inherit via
    # `**ConfigurationData.referrer_data`. To add a referrer-specific override
    # (e.g. a partner code), add that key alongside "default" in the state config;
    # see _template.py for the referrer-key naming convention.
    referrer_data = {
        "theme": {"default": "default"},
        "logoSource": {
            "default": "MFB_Logo",
        },
        "faviconSource": {
            "default": "favicon.ico",
        },
        "logoAlt": {
            "default": {"id": "referrerHook.logoAlts.default", "defaultMessage": "MyFriendBen home page button"},
        },
        "logoFooterSource": {"default": "MFB_Logo"},
        "logoFooterAlt": {
            "default": {"id": "footer.logo.alt", "defaultMessage": "MFB Logo"},
        },
        "logoClass": {"default": "logo"},
        "shareLink": {
            "default": "",
        },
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
            ],
        },
        "uiOptions": {"default": []},
        # State codes this referrer's dropdown offers; empty means every publicly launched state.
        "stateOptions": {"default": []},
        "defaultLanguage": {"default": "en-us"},
        "stateName": {"default": ""},
        # Partner phone number shown in a referrer's branded footer, formatted for display; the
        # frontend builds the tel: link from its digits. Empty hides the footer's phone link.
        # On the standard layout, partnerInfo shows it through the {phone} placeholder.
        "footerPhone": {"default": ""},
        # Standard partner page layout. The screener's shared layout reads these, so a partner
        # page is set up here rather than in custom frontend code. Partners still on a custom page
        # keep it until their group's standard_layout_* feature flag is on.
        # Shapes are documented in _template.py and checked by configuration/test_partner_page.py.
        # "light" is the white header, "dark" the MyFriendBen navy one.
        "headerStyle": {"default": "dark"},
        # None keeps the layout's standard logo size; a dict replaces it entirely.
        "logoSize": {"default": None},
        "headerLinks": {"default": []},
        "partnerInfo": {"default": {"helpPanel": None, "blocks": []}},
        # The default does not mention the Immediate Help tab, because most states hide it
        # (`no_results_more_help` in uiOptions). A config that shows the tab should override this
        # with a message that points at it. configuration/tests.py fails any referrer that hides the
        # tab but resolves to a message naming it.
        "noResultMessage": {
            "default": {
                "_label": "noResultMessage.noImmediateHelp",
                "_default_message": "It looks like you may not qualify for benefits included in MyFriendBen at this time. You can find other support matched to your needs in the Additional Resources tab.",
            },
        },
    }

    # A/B test experiments with multi-variant support (each maps to a list of active variants)
    # Frontend uses UUID hash to deterministically assign a variant
    experiments = {}

    # Footer contact information
    footer_data = {
        "email": "hello@myfriendben.org",
    }

    # Links for users to provide feedback
    feedback_links = {
        "email": "mailto:hello@myfriendben.org",
        "survey": "https://myfriendben.fillout.com/report-an-issue",
    }

    # Results-page feedback survey (shown when the `nc_results_survey` flag is on); empty link = not shown.
    results_survey = {
        "link": "",
        "intro": {
            "_label": "resultsSurvey.intro",
            "_default_message": "Help us improve MyFriendBen — tell us about your experience.",
        },
        "button": {
            "_label": "resultsSurvey.button",
            "_default_message": "Share your feedback",
        },
    }

    # Text for "Current Benefits" page
    current_benefits = {
        "title": {
            "_label": "currentBenefits.pg-header",
            "_default_message": "Government Benefits, Nonprofit Programs and Tax Credits in MyFriendBen",
        },
        "program_heading": {"_label": "currentBenefits.long-term-benefits", "_default_message": "LONG-TERM BENEFITS"},
        "urgent_need_heading": {
            "_label": "currentBenefits.near-term-benefits",
            "_default_message": "NEAR-TERM BENEFITS",
        },
    }

    # Custom translation overrides for specific text strings (optional)
    # should follow format {"<key>": {"_label": "<label>", "_default_message": "<text>"}}
    override_text = {}

    # Email and SMS communication configuration
    communications = {
        "save_results": {
            "from_name": {
                "_label": "sendResults.email-fromName",
                "_default_message": "screener",
            },
            "subject": {
                "_label": "sendResults.email-subject",
                "_default_message": "Benefits Results from MyFriendBen",
            },
            "body": {
                "_label": "sendResults.email",
                "_default_message": "Thank you for using MyFriendBen. Click here to review your results.",
            },
        }
    }
