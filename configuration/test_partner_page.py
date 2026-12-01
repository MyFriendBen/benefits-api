"""
The standard partner page settings in `referrer_data`: headerStyle, logoSize, headerLinks and
partnerInfo (documented in configuration/white_labels/_template.py).

The screener renders every co-branded page from these values, and a referrer's value replaces the
default rather than merging with it. So a malformed or partial entry would reach a partner's page
as a broken header or a missing panel, with no other check in between.
"""

import re
from typing import Any
from urllib.parse import urlparse

from django.test import SimpleTestCase

from configuration.white_labels import white_label_config

PARTNER_PAGE_KEYS = ("headerStyle", "logoSize", "headerLinks", "partnerInfo")

# These two don't use the shared page layout: "_default" backs the state picker, and "cesn" is the
# energy calculator with its own header and footer. Neither inherits base.py's referrer_data.
NOT_ON_PARTNER_LAYOUT = {"_default", "cesn"}

# A referrer listed under any of these keys has its own branding today, so it needs a deliberate
# header style on the shared layout rather than silently inheriting the default.
BRANDING_KEYS = ("theme", "logoSource", "logoAlt", "logoClass")

HEADER_STYLES = {"light", "dark"}
LOGO_SIZE_KEYS = {"maxHeight", "maxWidth", "mobileMaxWidth"}
PERCENT = re.compile(r"^(\d{1,2}(\.\d+)?|100)%$")
PERCENT_OR_VIEWPORT = re.compile(r"^(\d{1,2}(\.\d+)?|100)(%|vw)$")
HELP_ITEM_TYPES = {"phone", "text", "chat", "form"}
BLOCK_FIELDS = {
    "text": {"type", "text"},
    "link": {"type", "text", "url"},
    "image": {"type", "source", "alt"},
}


def _message_errors(value: Any, where: str) -> list[str]:
    if not isinstance(value, dict) or set(value) != {"id", "defaultMessage"}:
        return [f'{where} must be {{"id": ..., "defaultMessage": ...}}, got {value!r}.']
    if not all(isinstance(part, str) and part.strip() for part in value.values()):
        return [f"{where} needs a non-empty id and defaultMessage, got {value!r}."]
    return []


def _url_errors(value: Any, where: str, languages: set[str]) -> list[str]:
    if isinstance(value, dict):
        if not value:
            return [f"{where} has no links."]
        errors = []
        for language, url in value.items():
            if language not in languages:
                errors.append(f'{where} has a link for "{language}", which the white label does not offer.')
            errors += _url_errors(url, f"{where}[{language}]", languages)
        return errors

    parsed = urlparse(value) if isinstance(value, str) else None
    if parsed is None or parsed.scheme != "https" or not parsed.netloc:
        return [f"{where} must be an absolute https URL, got {value!r}."]
    return []


def _number_errors(value: Any, where: str, allowed_digit_counts: set[int]) -> list[str]:
    digits = re.sub(r"\D", "", value) if isinstance(value, str) else ""
    if len(digits) not in allowed_digit_counts or (len(digits) == 11 and not digits.startswith("1")):
        return [f"{where} is not a number that can be dialed or texted: {value!r}."]
    return []


def _logo_size_errors(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, dict) or not value or not set(value) <= LOGO_SIZE_KEYS:
        return [f"{where} must be None or a non-empty dict of {sorted(LOGO_SIZE_KEYS)}, got {value!r}."]

    errors = []
    for key, size in value.items():
        pattern = PERCENT_OR_VIEWPORT if key == "mobileMaxWidth" else PERCENT
        if not isinstance(size, str) or not pattern.match(size):
            errors.append(f"{where}.{key} must be a percentage up to 100% ({pattern.pattern}), got {size!r}.")
    return errors


def _header_links_errors(value: Any, where: str, languages: set[str]) -> list[str]:
    if not isinstance(value, list):
        return [f"{where} must be a list, got {value!r}."]

    errors = []
    for index, link in enumerate(value):
        here = f"{where}[{index}]"
        if not isinstance(link, dict) or set(link) != {"label", "url"}:
            errors.append(f'{here} must be {{"label": ..., "url": ...}}, got {link!r}.')
            continue
        errors += _message_errors(link["label"], f"{here}.label")
        errors += _url_errors(link["url"], f"{here}.url", languages)
    return errors


def _help_item_errors(item: Any, where: str, languages: set[str]) -> list[str]:
    if not isinstance(item, dict) or not {"type", "label", "value"} <= set(item) <= {"type", "label", "value", "note"}:
        return [f'{where} must have "type", "label" and "value", and optionally "note", got {item!r}.']
    if item["type"] not in HELP_ITEM_TYPES:
        return [f"{where}.type must be one of {sorted(HELP_ITEM_TYPES)}, got {item['type']!r}."]

    errors = _message_errors(item["label"], f"{where}.label")
    if "note" in item:
        errors += _message_errors(item["note"], f"{where}.note")

    if item["type"] == "phone":
        # 2-1-1 and other three-digit service numbers, or a full US number.
        errors += _number_errors(item["value"], f"{where}.value", {3, 10, 11})
    elif item["type"] == "text":
        # SMS short codes are five or six digits.
        errors += _number_errors(item["value"], f"{where}.value", {5, 6, 10, 11})
    else:
        errors += _url_errors(item["value"], f"{where}.value", languages)
    return errors


def _block_errors(block: Any, where: str, languages: set[str]) -> list[str]:
    block_type = block.get("type") if isinstance(block, dict) else None
    if block_type not in BLOCK_FIELDS:
        return [f"{where}.type must be one of {sorted(BLOCK_FIELDS)}, got {block!r}."]
    if set(block) != BLOCK_FIELDS[block_type]:
        return [f"{where} must have exactly {sorted(BLOCK_FIELDS[block_type])}, got {sorted(block)}."]

    if block_type == "image":
        errors = _message_errors(block["alt"], f"{where}.alt")
        if not isinstance(block["source"], str) or not block["source"].strip():
            errors.append(f"{where}.source must name a registered image, got {block['source']!r}.")
        return errors

    errors = _message_errors(block["text"], f"{where}.text")
    if block_type == "link":
        errors += _url_errors(block["url"], f"{where}.url", languages)
    return errors


def _partner_info_errors(value: Any, where: str, languages: set[str]) -> list[str]:
    if not isinstance(value, dict) or set(value) != {"helpPanel", "blocks"}:
        return [f'{where} must be {{"helpPanel": ..., "blocks": [...]}}, got {value!r}.']

    errors = []
    panel = value["helpPanel"]
    if panel is not None:
        if not isinstance(panel, dict) or set(panel) != {"heading", "items"}:
            errors.append(f'{where}.helpPanel must be None or {{"heading": ..., "items": [...]}}, got {panel!r}.')
        else:
            errors += _message_errors(panel["heading"], f"{where}.helpPanel.heading")
            if not isinstance(panel["items"], list) or not panel["items"]:
                errors.append(f"{where}.helpPanel.items must be a non-empty list; use None for no panel.")
            else:
                for index, item in enumerate(panel["items"]):
                    errors += _help_item_errors(item, f"{where}.helpPanel.items[{index}]", languages)

    if not isinstance(value["blocks"], list):
        errors.append(f"{where}.blocks must be a list, got {value['blocks']!r}.")
    else:
        for index, block in enumerate(value["blocks"]):
            errors += _block_errors(block, f"{where}.blocks[{index}]", languages)
    return errors


def partner_page_errors(referrer_data: dict[str, Any], languages: set[str]) -> list[str]:
    """Every problem with one white label's partner page settings, as readable messages."""
    errors = []

    for key in PARTNER_PAGE_KEYS:
        values = referrer_data.get(key)
        if not isinstance(values, dict) or "default" not in values:
            errors.append(f'"{key}" must be declared with a "default".')

    if errors:
        return errors

    for referrer, style in referrer_data["headerStyle"].items():
        if style not in HEADER_STYLES:
            errors.append(f'headerStyle["{referrer}"] must be one of {sorted(HEADER_STYLES)}, got {style!r}.')
    for referrer, size in referrer_data["logoSize"].items():
        errors += _logo_size_errors(size, f'logoSize["{referrer}"]')
    for referrer, links in referrer_data["headerLinks"].items():
        errors += _header_links_errors(links, f'headerLinks["{referrer}"]', languages)
    for referrer, info in referrer_data["partnerInfo"].items():
        errors += _partner_info_errors(info, f'partnerInfo["{referrer}"]', languages)

    # headerStyle is the one setting every partner declares, so a referrer named in another
    # partner page setting but missing here is almost certainly a typo'd code.
    known = set(referrer_data["headerStyle"])
    for key in PARTNER_PAGE_KEYS[1:]:
        for referrer in set(referrer_data[key]) - known:
            errors.append(f'"{key}" names "{referrer}", which has no headerStyle entry. Is the code misspelled?')

    return errors


def _branded_referrers(referrer_data: dict[str, Any]) -> set[str]:
    return {referrer for key in BRANDING_KEYS for referrer in referrer_data.get(key, {})} - {"default"}


class TestPartnerPageValidation(SimpleTestCase):
    """The checks themselves, against hand-made entries."""

    LANGUAGES = {"en-us", "es"}
    VALID = {
        "headerStyle": {"default": "dark", "partner": "light"},
        "logoSize": {"default": None, "partner": {"maxHeight": "80%", "mobileMaxWidth": "55vw"}},
        "headerLinks": {
            "default": [],
            "partner": [{"label": {"id": "partner.about", "defaultMessage": "About"}, "url": "https://example.org"}],
        },
        "partnerInfo": {
            "default": {"helpPanel": None, "blocks": []},
            "partner": {
                "helpPanel": {
                    "heading": {"id": "partner.help", "defaultMessage": "Other ways to get help"},
                    "items": [
                        {"type": "phone", "label": {"id": "partner.dial", "defaultMessage": "Dial"}, "value": "2-1-1"},
                        {
                            "type": "text",
                            "label": {"id": "partner.text", "defaultMessage": "Text"},
                            "value": "898-211",
                            "note": {"id": "partner.rates", "defaultMessage": "Message rates may apply."},
                        },
                        {
                            "type": "form",
                            "label": {"id": "partner.form", "defaultMessage": "Referral form"},
                            "value": {"en-us": "https://example.org/form", "es": "https://example.org/es/form"},
                        },
                    ],
                },
                "blocks": [
                    {"type": "text", "text": {"id": "partner.disclaimer", "defaultMessage": "Disclaimer."}},
                    {
                        "type": "link",
                        "text": {"id": "partner.privacy", "defaultMessage": "Privacy policy"},
                        "url": "https://example.org/privacy",
                    },
                    {
                        "type": "image",
                        "source": "Partner_Banner",
                        "alt": {"id": "partner.banner", "defaultMessage": "Banner"},
                    },
                ],
            },
        },
    }

    def _errors_with(self, key: str, referrer: str, value: Any) -> list[str]:
        data = {name: dict(values) for name, values in self.VALID.items()}
        data[key][referrer] = value
        return partner_page_errors(data, self.LANGUAGES)

    def test_accepts_a_complete_partner(self) -> None:
        self.assertEqual(partner_page_errors(self.VALID, self.LANGUAGES), [])

    def test_requires_every_setting_with_a_default(self) -> None:
        data = {key: values for key, values in self.VALID.items() if key != "partnerInfo"}
        self.assertEqual(
            partner_page_errors(data, self.LANGUAGES), ['"partnerInfo" must be declared with a "default".']
        )

    def test_rejects_an_unknown_header_style(self) -> None:
        self.assertEqual(len(self._errors_with("headerStyle", "partner", "black")), 1)

    def test_rejects_bad_logo_sizes(self) -> None:
        for size in ({}, {"height": "80%"}, {"maxHeight": "80px"}, {"maxHeight": "120%"}, {"maxWidth": "55vw"}):
            with self.subTest(size=size):
                self.assertEqual(len(self._errors_with("logoSize", "partner", size)), 1)

    def test_rejects_a_link_that_is_not_https(self) -> None:
        link = {"label": {"id": "partner.about", "defaultMessage": "About"}, "url": "http://example.org"}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_a_link_for_a_language_the_white_label_lacks(self) -> None:
        link = {"label": {"id": "partner.about", "defaultMessage": "About"}, "url": {"fr": "https://example.org"}}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_text_without_a_translation_id(self) -> None:
        link = {"label": "About", "url": "https://example.org"}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_an_unknown_help_panel_item_type(self) -> None:
        panel = {
            "heading": {"id": "partner.help", "defaultMessage": "Help"},
            "items": [{"type": "email", "label": {"id": "partner.email", "defaultMessage": "Email"}, "value": "x"}],
        }
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", {"helpPanel": panel, "blocks": []})), 1)

    def test_rejects_a_phone_number_that_cannot_be_dialed(self) -> None:
        panel = {
            "heading": {"id": "partner.help", "defaultMessage": "Help"},
            "items": [{"type": "phone", "label": {"id": "partner.dial", "defaultMessage": "Dial"}, "value": "555-01"}],
        }
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", {"helpPanel": panel, "blocks": []})), 1)

    def test_rejects_an_empty_help_panel(self) -> None:
        panel = {"heading": {"id": "partner.help", "defaultMessage": "Help"}, "items": []}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", {"helpPanel": panel, "blocks": []})), 1)

    def test_rejects_an_unknown_block_type(self) -> None:
        block = {"type": "video", "text": {"id": "partner.video", "defaultMessage": "Video"}}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", {"helpPanel": None, "blocks": [block]})), 1)

    def test_flags_a_referrer_with_no_header_style(self) -> None:
        errors = self._errors_with("logoSize", "partnr", {"maxHeight": "80%"})
        self.assertEqual(errors, ['"logoSize" names "partnr", which has no headerStyle entry. Is the code misspelled?'])


class TestPartnerPageConfiguration(SimpleTestCase):
    """The shipped white label configs."""

    def test_partner_page_settings_are_well_formed(self) -> None:
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            with self.subTest(white_label=code):
                languages = set(white_label_data.language_options)
                self.assertEqual(partner_page_errors(white_label_data.referrer_data, languages), [])

    def test_every_branded_referrer_declares_a_header_style(self) -> None:
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            referrer_data = white_label_data.referrer_data
            for referrer in sorted(_branded_referrers(referrer_data)):
                with self.subTest(white_label=code, referrer=referrer):
                    self.assertIn(
                        referrer,
                        referrer_data["headerStyle"],
                        f'"{referrer}" in white label "{code}" has its own branding but no headerStyle, so the '
                        "shared layout would give it the default header without anyone choosing that.",
                    )

    def test_every_custom_logo_size_has_a_logo_size_setting(self) -> None:
        """A logo sized by its own CSS class today has to keep that size on the shared layout."""
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            referrer_data = white_label_data.referrer_data
            for referrer, css_class in referrer_data.get("logoClass", {}).items():
                if referrer == "default" or css_class == "logo":
                    continue

                with self.subTest(white_label=code, referrer=referrer):
                    self.assertIsNotNone(
                        referrer_data["logoSize"].get(referrer),
                        f'"{referrer}" in white label "{code}" sizes its logo with "{css_class}" but has no '
                        "logoSize, so the shared layout would show it at the standard size.",
                    )
