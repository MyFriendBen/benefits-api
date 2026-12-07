"""
The standard partner page settings in `referrer_data`: headerStyle, logoSize, headerLinks and
partnerInfo (documented in configuration/white_labels/_template.py).

The screener renders every co-branded page from these values, and a referrer's value replaces the
default rather than merging with it. So a malformed or partial entry would reach a partner's page
as a broken header or a missing panel, with no other check in between.
"""

import json
import re
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

from django.test import SimpleTestCase

from configuration.white_labels import white_label_config
from configuration.white_labels.base import ConfigurationData
from translations.management.commands.bulk_add_translations import entry_errors

PARTNER_PAGE_KEYS = ("headerStyle", "logoSize", "headerLinks", "partnerInfo")

# These two don't use the shared page layout: "_default" backs the state picker, and "cesn" is the
# energy calculator with its own header and footer. Neither inherits base.py's referrer_data.
NOT_ON_PARTNER_LAYOUT = {"_default", "cesn"}

# A referrer listed under any of these keys has its own branding today. Partner page settings list
# only referrers that differ from the default, so these are the codes they can legitimately name.
BRANDING_KEYS = ("theme", "logoSource", "logoAlt", "logoClass")

# The uiOptions flags that give a referrer a white header today: "white_header" on the standard
# header, and the flags that pick a custom white header component (BrandedHeader in the screener's
# src/Components/Referrer/Referrer.tsx). headerStyle has to agree with them until both are retired.
WHITE_HEADER_UI_OPTIONS = {"white_header", "211co", "211nc", "ccla", "lanc"}

HEADER_STYLES = {"light", "dark"}
LOGO_SIZE_KEYS = {"maxHeight", "maxWidth", "mobileMaxWidth"}
CSS_SIZE = re.compile(r"(\d{1,3}(?:\.\d+)?)(%|vw)")
# The one language every white label offers, so a per-language link map must cover it.
BASE_LANGUAGE = "en-us"
# Each help panel item's type picks its icon, and its text must carry the matching link.
HELP_ITEM_TYPES = {"phone", "text", "chat", "form"}
ITEM_LINK_KIND = {"phone": "tel", "text": "sms", "chat": "url", "form": "url"}
# Partner text is plain text: no markup, which a translation could rewrite or drop. Call, text and web
# links are declared in an item's or text block's "links" and placed with a {name} placeholder; the
# screener builds each link from that config. {phone} is always available there and becomes a call link
# to the referrer's footerPhone, so each partner number is written down once.
PHONE_PLACEHOLDER = "{phone}"
PHONE = "phone"
LINK_KINDS = {"tel": {"tel"}, "sms": {"sms"}, "url": {"url", "text"}}
# The whitespace react-intl allows inside a placeholder. Python's \s also matches a non-breaking space,
# which text pasted from a document often carries and react-intl rejects as a malformed argument.
ICU_SPACE = "[\t-\r \u0085\u200e\u200f\u2028\u2029]"
LINK_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
PLACEHOLDER = re.compile(rf"\{{{ICU_SPACE}*({LINK_NAME.pattern}){ICU_SPACE}*\}}")
# react-intl reads "<" as the start of a tag when a letter or "/" follows it, so "< 200%" and "<18" are
# plain text but "<b>" or "</" is markup.
TAG_START = re.compile(r"<(?:/|[A-Za-z])")
USES_PHONE = re.compile(rf"\{{{ICU_SPACE}*phone{ICU_SPACE}*[,}}]")
# 2-1-1 and other three-digit service numbers or a full US number to call; SMS short codes are five
# or six digits.
NUMBER_DIGITS = {"tel": {3, 10, 11}, "sms": {5, 6, 10, 11}}
BLOCK_FIELDS = {
    "text": ({"type", "text"}, {"links"}),
    "link": ({"type", "text", "url"}, set()),
    "image": ({"type", "source", "alt"}, set()),
}
ITEM_FIELDS = ({"type", "label", "text"}, {"note", "links"})


def _message_errors(value: Any, where: str) -> list[str]:
    if not isinstance(value, dict) or set(value) != {"id", "defaultMessage"}:
        return [f'{where} must be {{"id": ..., "defaultMessage": ...}}, got {value!r}.']
    if not all(isinstance(part, str) and part.strip() for part in value.values()):
        return [f"{where} needs a non-empty id and defaultMessage, got {value!r}."]
    return []


def _parse_partner_text(message: str, where: str, placeholders: set[str]) -> tuple[list[str], set[str]]:
    """
    Read partner text the way react-intl does, returning its problems and the placeholders it uses.

    The text must be plain: no markup, and only plain {name} placeholders from `placeholders` (empty
    for text that can't hold any).
    """
    errors: list[str] = []
    used: set[str] = set()
    index = 0
    while index < len(message):
        char = message[index]
        # '' is an escaped apostrophe: react-intl shows one ' and reads on normally.
        if message.startswith("''", index):
            index += 2
        elif char == "'" and message[index + 1 : index + 2] in ("{", "}", "<", ">"):
            errors.append(f"{where} has a ' right before {message[index + 1]}, which react-intl reads as quoting.")
            index += 1
        elif char == "{":
            match = PLACEHOLDER.match(message, index)
            end = _closing_brace(message, index)
            if match is None:
                errors.append(
                    f"{where} uses {message[index : end + 1 if end != -1 else None]!r}; only a plain {{name}} works."
                )
                index = len(message) if end == -1 else end + 1
                continue
            name = match.group(1)
            used.add(name)
            if not placeholders:
                errors.append(f"{where} can't hold placeholders, got {{{name}}}.")
            elif name not in placeholders:
                allowed = ", ".join(f"{{{option}}}" for option in sorted(placeholders))
                errors.append(f'{where} uses {{{name}}}, which isn\'t one of its "links" ({allowed}).')
            index = match.end()
        elif char == "}":
            errors.append(f"{where} has a }} with no {{ before it.")
            index += 1
        elif TAG_START.match(message, index):
            errors.append(
                f"{where} has markup at {message[index : index + 12]!r}. Partner text is plain text: declare a "
                'call, text or web link in "links" and place it with {name}.'
            )
            index += 1
        else:
            index += 1
    return errors, used


def _closing_brace(message: str, start: int) -> int:
    """The index of the } that closes the { at start, counting nested braces; -1 if it never closes."""
    depth = 0
    for index in range(start, len(message)):
        if message[index] == "{":
            depth += 1
        elif message[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _partner_text(value: Any, where: str, placeholders: set[str]) -> tuple[list[str], set[str]]:
    errors = _message_errors(value, where)
    if errors:
        return errors, set()
    return _parse_partner_text(value["defaultMessage"], where, placeholders)


def _plain_text_errors(value: Any, where: str) -> list[str]:
    """Text that holds no placeholders: headings, labels, link text and image descriptions."""
    return _partner_text(value, where, set())[0]


def _uses_phone(value: Any) -> bool:
    if isinstance(value, str):
        return bool(USES_PHONE.search(value))
    if isinstance(value, dict):
        return any(_uses_phone(part) for part in value.values())
    if isinstance(value, list):
        return any(_uses_phone(part) for part in value)
    return False


def _https_url_errors(value: Any, where: str) -> list[str]:
    parsed = urlparse(value) if isinstance(value, str) else None
    if parsed is None or parsed.scheme != "https" or not parsed.netloc:
        return [f"{where} must be an absolute https URL, got {value!r}."]
    return []


def _url_errors(value: Any, where: str, languages: set[str]) -> list[str]:
    """One https URL, or one per language code that must include the base language."""
    if not isinstance(value, dict):
        return _https_url_errors(value, where)

    errors = []
    if BASE_LANGUAGE not in value:
        errors.append(f'{where} needs a "{BASE_LANGUAGE}" link, or visitors in other languages get none.')
    for language, url in value.items():
        if language not in languages:
            errors.append(f'{where} has a link for "{language}", which the white label does not offer.')
        errors += _https_url_errors(url, f"{where}[{language}]")
    return errors


def _number_errors(value: Any, where: str, allowed_digit_counts: set[int]) -> list[str]:
    """A number written in config, which the screener shows as written and dials by its 0-9 digits."""
    digits = re.sub(r"[^0-9]", "", value) if isinstance(value, str) else ""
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
        units = {"%", "vw"} if key == "mobileMaxWidth" else {"%"}
        match = CSS_SIZE.fullmatch(size) if isinstance(size, str) else None
        if match is None or match.group(2) not in units or not 0 < float(match.group(1)) <= 100:
            errors.append(f"{where}.{key} must be above 0 and at most 100 in {sorted(units)}, got {size!r}.")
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
        errors += _plain_text_errors(link["label"], f"{here}.label")
        errors += _url_errors(link["url"], f"{here}.url", languages)
    return errors


def _links_errors(links: Any, where: str, languages: set[str]) -> tuple[list[str], dict[str, str]]:
    """Problems with a "links" map, and the kind of each link it declares ("tel", "sms" or "url")."""
    if not isinstance(links, dict) or not links:
        return [f'{where} must be a non-empty dict of {{name: link}}; leave "links" out when there are none.'], {}

    errors: list[str] = []
    kinds: dict[str, str] = {}
    for name, link in links.items():
        here = f"{where}.{name}"
        if not isinstance(name, str) or not LINK_NAME.fullmatch(name) or name == PHONE:
            errors.append(f"{here}: a link name is a letter then letters, digits or _, and not {PHONE!r}.")
            continue
        kind = next(
            (kind for kind, fields in LINK_KINDS.items() if isinstance(link, dict) and set(link) == fields), None
        )
        if kind is None:
            errors.append(
                f'{here} must be {{"tel": ...}}, {{"sms": ...}} or {{"url": ..., "text": ...}}, got {link!r}.'
            )
            continue
        kinds[name] = kind
        if kind == "url":
            errors += _url_errors(link["url"], f"{here}.url", languages)
            errors += _plain_text_errors(link["text"], f"{here}.text")
        else:
            errors += _number_errors(link[kind], f"{here}.{kind}", NUMBER_DIGITS[kind])
    return errors, kinds


def _fields_errors(value: dict, where: str, fields: tuple[set[str], set[str]]) -> list[str]:
    required, optional = fields
    if required <= set(value) <= required | optional:
        return []
    message = f"{where} must have {sorted(required)}"
    if optional:
        message += f" and may have {sorted(optional)}"
    return [f"{message}, got {sorted(value)}."]


def _texts_with_links_errors(
    owner: dict, texts: list[tuple[str, Any]], where: str, languages: set[str]
) -> tuple[list[str], set[str], dict[str, str]]:
    """Check text that can place links, against its owner's "links"; returns errors, used names and kinds."""
    errors: list[str] = []
    kinds: dict[str, str] = {}
    if "links" in owner:
        errors, kinds = _links_errors(owner["links"], f"{where}.links", languages)

    used: set[str] = set()
    for field, text in texts:
        text_errors, text_used = _partner_text(text, f"{where}.{field}", set(kinds) | {PHONE})
        errors += text_errors
        used |= text_used
    for name in sorted(set(kinds) - used):
        errors.append(f"{where}.links.{name} is never placed; use {{{name}}} in the text or remove it.")
    return errors, used, kinds


def _help_item_errors(item: Any, where: str, languages: set[str]) -> list[str]:
    if not isinstance(item, dict):
        return [f"{where} must be a dict, got {item!r}."]
    errors = _fields_errors(item, where, ITEM_FIELDS)
    if errors:
        return errors
    if not isinstance(item["type"], str) or item["type"] not in HELP_ITEM_TYPES:
        return [f"{where}.type must be one of {sorted(HELP_ITEM_TYPES)}, got {item['type']!r}."]

    errors = _plain_text_errors(item["label"], f"{where}.label")
    texts = [("text", item["text"])] + ([("note", item["note"])] if "note" in item else [])
    text_errors, _, kinds = _texts_with_links_errors(item, texts, where, languages)
    errors += text_errors
    if errors:
        return errors

    # The item's own link has to be in its text, not only in its note.
    _, text_used = _partner_text(item["text"], f"{where}.text", set(kinds) | {PHONE})
    kind = ITEM_LINK_KIND[item["type"]]
    has_link = any(kinds.get(name) == kind for name in text_used) or (kind == "tel" and PHONE in text_used)
    if not has_link:
        place = f"{PHONE_PLACEHOLDER} or a " if kind == "tel" else "a "
        errors.append(f'{where}.text needs {place}"{kind}" link for its {item["type"]} item.')
    return errors


def _block_errors(block: Any, where: str, languages: set[str]) -> list[str]:
    block_type = block.get("type") if isinstance(block, dict) else None
    if not isinstance(block_type, str) or block_type not in BLOCK_FIELDS:
        return [f"{where}.type must be one of {sorted(BLOCK_FIELDS)}, got {block!r}."]
    errors = _fields_errors(block, where, BLOCK_FIELDS[block_type])
    if errors:
        return errors

    if block_type == "image":
        errors = _plain_text_errors(block["alt"], f"{where}.alt")
        if not isinstance(block["source"], str) or not block["source"].strip():
            errors.append(f"{where}.source must name a registered image, got {block['source']!r}.")
        return errors
    if block_type == "link":
        # A link block is already a link, so its text can't place links of its own.
        return _plain_text_errors(block["text"], f"{where}.text") + _url_errors(block["url"], f"{where}.url", languages)
    return _texts_with_links_errors(block, [("text", block["text"])], where, languages)[0]


def _partner_info_errors(value: Any, where: str, languages: set[str]) -> list[str]:
    if not isinstance(value, dict) or set(value) != {"helpPanel", "blocks"}:
        return [f'{where} must be {{"helpPanel": ..., "blocks": [...]}}, got {value!r}.']

    errors = []
    panel = value["helpPanel"]
    if panel is not None:
        if not isinstance(panel, dict) or set(panel) != {"heading", "items"}:
            errors.append(f'{where}.helpPanel must be None or {{"heading": ..., "items": [...]}}, got {panel!r}.')
        else:
            errors += _plain_text_errors(panel["heading"], f"{where}.helpPanel.heading")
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
        if not isinstance(style, str) or style not in HEADER_STYLES:
            errors.append(f'headerStyle["{referrer}"] must be one of {sorted(HEADER_STYLES)}, got {style!r}.')
    for referrer, size in referrer_data["logoSize"].items():
        errors += _logo_size_errors(size, f'logoSize["{referrer}"]')
    for referrer, links in referrer_data["headerLinks"].items():
        errors += _header_links_errors(links, f'headerLinks["{referrer}"]', languages)
    footer_phones = referrer_data.get("footerPhone", {"default": ""})
    for referrer, info in referrer_data["partnerInfo"].items():
        phone = resolve(footer_phones, referrer)
        errors += _partner_info_errors(info, f'partnerInfo["{referrer}"]', languages)
        if _uses_phone(info) and not phone:
            errors.append(f'partnerInfo["{referrer}"] uses {PHONE_PLACEHOLDER}, but "{referrer}" has no footerPhone.')

    # A partner named in a page setting either has branding of its own or a non-default header
    # style. A code that has neither is almost certainly misspelled, and would be silently ignored.
    known = _branded_referrers(referrer_data) | set(referrer_data["headerStyle"])
    for key in PARTNER_PAGE_KEYS:
        for referrer in sorted(set(referrer_data[key]) - known):
            errors.append(
                f'"{key}" names "{referrer}", which has no branding of its own or header style. '
                "Is the code misspelled?"
            )

    return errors


def _branded_referrers(referrer_data: dict[str, Any]) -> set[str]:
    return {referrer for key in BRANDING_KEYS for referrer in referrer_data.get(key, {})} - {"default"}


def resolve(values: dict[str, Any], referrer: str) -> Any:
    """The value the screener uses for a referrer: `referrerData[key][referrer] ?? referrerData[key].default`."""
    value = values.get(referrer)
    return values["default"] if value is None else value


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
                        {
                            "type": "phone",
                            "label": {"id": "partner.dial", "defaultMessage": "Dial"},
                            "text": {"id": "partner.dialText", "defaultMessage": "Dial {dial211} or call us"},
                            "links": {"dial211": {"tel": "2-1-1"}},
                        },
                        {
                            "type": "text",
                            "label": {"id": "partner.text", "defaultMessage": "Text"},
                            "text": {"id": "partner.textText", "defaultMessage": "Text ZIP CODE to {textNumber}"},
                            "note": {"id": "partner.rates", "defaultMessage": "*Message rates may apply."},
                            "links": {"textNumber": {"sms": "898-211*"}},
                        },
                        {
                            "type": "form",
                            "label": {"id": "partner.form", "defaultMessage": "Referral form"},
                            "text": {"id": "partner.formText", "defaultMessage": "Fill out the {form}"},
                            "links": {
                                "form": {
                                    "url": {"en-us": "https://example.org/form", "es": "https://example.org/es/form"},
                                    "text": {"id": "partner.formLink", "defaultMessage": "referral form"},
                                }
                            },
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

    def test_rejects_a_header_style_that_is_not_a_string(self) -> None:
        self.assertEqual(len(self._errors_with("headerStyle", "partner", ["light"])), 1)

    def test_rejects_bad_logo_sizes(self) -> None:
        bad_sizes = (
            {},
            {"height": "80%"},
            {"maxHeight": "80px"},
            {"maxHeight": "120%"},
            {"maxHeight": "0%"},
            {"maxHeight": "80%\n"},
            {"maxWidth": "55vw"},
        )
        for size in bad_sizes:
            with self.subTest(size=size):
                self.assertEqual(len(self._errors_with("logoSize", "partner", size)), 1)

    def test_rejects_a_link_that_is_not_https(self) -> None:
        link = {"label": {"id": "partner.about", "defaultMessage": "About"}, "url": "http://example.org"}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_a_link_for_a_language_the_white_label_lacks(self) -> None:
        url = {"en-us": "https://example.org", "fr": "https://example.org/fr"}
        link = {"label": {"id": "partner.about", "defaultMessage": "About"}, "url": url}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_per_language_links_without_the_base_language(self) -> None:
        link = {"label": {"id": "partner.about", "defaultMessage": "About"}, "url": {"es": "https://example.org"}}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_nested_per_language_links(self) -> None:
        url = {"en-us": {"es": "https://example.org"}}
        link = {"label": {"id": "partner.about", "defaultMessage": "About"}, "url": url}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def test_rejects_text_without_a_translation_id(self) -> None:
        link = {"label": "About", "url": "https://example.org"}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 1)

    def _panel(self, *items: dict) -> dict:
        return {
            "helpPanel": {"heading": {"id": "partner.help", "defaultMessage": "Help"}, "items": list(items)},
            "blocks": [],
        }

    def _item(self, item_type: str, text: str, **extra: Any) -> dict:
        label = {"id": "partner.label", "defaultMessage": "Label"}
        return {"type": item_type, "label": label, "text": {"id": "partner.text", "defaultMessage": text}, **extra}

    def _text_block(self, text: str, **extra: Any) -> dict:
        return {"type": "text", "text": {"id": "partner.note", "defaultMessage": text}, **extra}

    def _blocks(self, *blocks: dict) -> dict:
        return {"helpPanel": None, "blocks": list(blocks)}

    def _errors_with_phone(self, info: dict) -> list[str]:
        data = {name: dict(values) for name, values in self.VALID.items()}
        data["footerPhone"] = {"default": "", "partner": "(866) 760-6489"}
        data["partnerInfo"]["partner"] = info
        return partner_page_errors(data, self.LANGUAGES)

    DIAL = {"dial211": {"tel": "2-1-1"}}
    CHAT = {"chat": {"url": "https://example.org/chat", "text": {"id": "partner.chatLink", "defaultMessage": "Chat"}}}

    def test_rejects_item_and_block_types_that_are_not_strings(self) -> None:
        item = self._item("phone", "{dial211}", links=self.DIAL) | {"type": ["phone"]}
        block = {"type": ["text"], "text": {"id": "partner.note", "defaultMessage": "Note"}}
        info = self._panel(item) | {"blocks": [block]}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", info)), 2)

    def test_rejects_an_unknown_help_panel_item_type(self) -> None:
        info = self._panel(self._item("email", "{chat}", links=self.CHAT))
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", info)), 1)

    def test_rejects_fields_the_screener_does_not_read(self) -> None:
        items = (
            {"type": "phone", "label": {"id": "partner.dial", "defaultMessage": "Dial"}, "value": "2-1-1"},
            self._item("chat", "{chat}", links=self.CHAT, url="https://example.org/chat"),
        )
        for item in items:
            with self.subTest(item=item):
                self.assertEqual(len(self._errors_with("partnerInfo", "partner", self._panel(item))), 1)
        block = {"type": "link", "text": {"id": "partner.x", "defaultMessage": "Privacy"}, "url": "https://example.org"}
        block["links"] = self.DIAL
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", self._blocks(block))), 1)

    def test_requires_the_link_that_matches_the_item_type(self) -> None:
        items = (
            self._item("phone", "Dial 2-1-1"),
            self._item("text", "Text {dial211}", links=self.DIAL),
            self._item("chat", "Chat with us"),
            self._item("form", "{dial211}", links=self.DIAL),
            # The item's own link belongs in its text, not only its note.
            self._item("chat", "Chat with us", note={"id": "partner.n", "defaultMessage": "{chat}"}, links=self.CHAT),
        )
        for item in items:
            with self.subTest(item=item):
                errors = self._errors_with("partnerInfo", "partner", self._panel(item))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("for its", errors[0])

    def test_accepts_the_footer_phone_as_a_phone_item_link(self) -> None:
        item = self._item("phone", "Dial {dial211} or {phone} toll free", links=self.DIAL)
        self.assertEqual(self._errors_with_phone(self._panel(self._item("phone", "Call {phone}"))), [])
        self.assertEqual(self._errors_with_phone(self._panel(item)), [])

    def test_rejects_numbers_that_cannot_be_dialed_or_texted(self) -> None:
        cases = (
            self._item("phone", "Call {office}", links={"office": {"tel": "555-01"}}),
            self._item("text", "Text {code}", links={"code": {"sms": "211"}}),
            self._item("phone", "Call {office}", links={"office": {"tel": "2-866-760-6489"}}),
            self._item("phone", "Call {office}", links={"office": {"tel": "२-१-१"}}),
        )
        for item in cases:
            with self.subTest(item=item):
                errors = self._errors_with("partnerInfo", "partner", self._panel(item))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("is not a number that can be dialed or texted", errors[0])

    def test_rejects_malformed_links(self) -> None:
        bad_links = (
            {},
            {"phone": {"tel": "2-1-1"}},
            {"2nd": {"tel": "2-1-1"}},
            {"dial-211": {"tel": "2-1-1"}},
            {"office": {"tel": "2-1-1", "sms": "898-211"}},
            {"office": {"url": "https://example.org"}},
            {"office": {"url": "http://example.org", "text": {"id": "partner.x", "defaultMessage": "Office"}}},
            {"office": {"url": "https://example.org", "text": "Office"}},
            {"office": "2-1-1"},
        )
        for links in bad_links:
            with self.subTest(links=links):
                block = self._text_block("Call us.", links=links)
                errors = self._errors_with("partnerInfo", "partner", self._blocks(block))
                self.assertTrue(errors)

    def test_rejects_a_placeholder_with_no_link(self) -> None:
        cases = (self._text_block("Call {office}."), self._text_block("Call {office}.", links=self.DIAL))
        for block in cases:
            with self.subTest(block=block):
                errors = self._errors_with("partnerInfo", "partner", self._blocks(block))
                self.assertTrue(any("isn't one of its" in error for error in errors), errors)

    def test_rejects_a_link_that_is_never_placed(self) -> None:
        block = self._text_block("Call us.", links=self.DIAL)
        self.assertEqual(
            self._errors_with("partnerInfo", "partner", self._blocks(block)),
            ['partnerInfo["partner"].blocks[0].links.dial211 is never placed; use {dial211} in the text or remove it.'],
        )

    def test_accepts_links_placed_in_a_note_or_more_than_once(self) -> None:
        note = {"id": "partner.n", "defaultMessage": "Or text {textNumber}."}
        item = self._item("phone", "Dial {dial211}, {dial211}", links=self.DIAL | {"textNumber": {"sms": "898-211"}})
        self.assertEqual(self._errors_with("partnerInfo", "partner", self._panel(item | {"note": note})), [])

    def test_rejects_markup_in_every_text(self) -> None:
        markup = "<b>Free</b> help"
        text = {"id": "partner.x", "defaultMessage": markup}
        dial = self._item("phone", "{dial211}", links=self.DIAL)
        cases = {
            "heading": self._panel(dial) | {"helpPanel": {"heading": text, "items": [dial]}},
            "label": self._panel(dial | {"label": text}),
            "item text": self._panel(self._item("phone", "{dial211} " + markup, links=self.DIAL)),
            "note": self._panel(dial | {"note": text}),
            "link text": self._panel(
                self._item("chat", "{chat}", links={"chat": {"url": "https://example.org", "text": text}})
            ),
            "text block": self._blocks(self._text_block(markup)),
            "link block": self._blocks({"type": "link", "text": text, "url": "https://example.org"}),
            "image": self._blocks({"type": "image", "source": "Partner_Banner", "alt": text}),
        }
        for where, info in cases.items():
            with self.subTest(where=where):
                errors = self._errors_with("partnerInfo", "partner", info)
                self.assertTrue(errors)
                self.assertTrue(all("has markup" in error for error in errors), errors)
        link = {"label": text, "url": "https://example.org"}
        self.assertEqual(len(self._errors_with("headerLinks", "partner", [link])), 2)

    def test_rejects_every_kind_of_tag(self) -> None:
        for message in ("Call <tel>2-1-1</tel>", "<link>Chat</link>", "<i>Note", "Free</b> help", "Free </ b> help"):
            with self.subTest(message=message):
                errors = self._errors_with("partnerInfo", "partner", self._blocks(self._text_block(message)))
                self.assertTrue(errors)
                self.assertTrue(all("has markup" in error for error in errors), errors)

    def test_rejects_placeholders_where_text_holds_none(self) -> None:
        text = {"id": "partner.x", "defaultMessage": "Call {phone}"}
        dial = self._item("phone", "{dial211}", links=self.DIAL)
        cases = {
            "heading": self._panel(dial) | {"helpPanel": {"heading": text, "items": [dial]}},
            "label": self._panel(dial | {"label": text}),
            "link block": self._blocks({"type": "link", "text": text, "url": "https://example.org"}),
            "image": self._blocks({"type": "image", "source": "Partner_Banner", "alt": text}),
        }
        for where, info in cases.items():
            with self.subTest(where=where):
                errors = self._errors_with_phone(info)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("can't hold placeholders", errors[0])

    def test_rejects_the_phone_placeholder_without_a_footer_phone(self) -> None:
        for info in (
            self._panel(self._item("phone", "Call {phone}")),
            self._blocks(self._text_block("Call { phone }.")),
        ):
            with self.subTest(info=info):
                self.assertEqual(
                    self._errors_with("partnerInfo", "partner", info),
                    ['partnerInfo["partner"] uses {phone}, but "partner" has no footerPhone.'],
                )

    def test_rejects_text_syntax_the_screener_cannot_fill(self) -> None:
        bad_messages = (
            "{count, plural, one {# office} other {# offices}}",
            "Call {phone, number} today.",
            "Call {ph-one}.",
            "Call '{phone}' today.",
            "Call 2-1-1 }",
            "Call 2-1-1 '> now",
            "Call {\u00a0phone} today.",
            "Call {phone\u3000} today.",
        )
        for message in bad_messages:
            with self.subTest(message=message):
                self.assertEqual(len(self._errors_with_phone(self._blocks(self._text_block(message)))), 1)

    def test_accepts_the_spaces_react_intl_allows_around_placeholders(self) -> None:
        messages = ("Call { phone } today.", "Call {\tphone\n} today.", "Call {\u2028dial211} today.")
        for message in messages:
            with self.subTest(message=message):
                block = self._text_block(message, **({"links": self.DIAL} if "dial211" in message else {}))
                self.assertEqual(self._errors_with_phone(self._blocks(block)), [])

    def test_accepts_quoted_apostrophes(self) -> None:
        block = self._text_block("It''s free. Call {phone}.")
        self.assertEqual(self._errors_with_phone(self._blocks(block)), [])

    def test_accepts_a_less_than_sign_in_text(self) -> None:
        for message in ("Households earning < 200% FPL qualify.", "Ages <18 and up."):
            with self.subTest(message=message):
                self.assertEqual(
                    self._errors_with("partnerInfo", "partner", self._blocks(self._text_block(message))), []
                )

    def test_counts_a_formatted_phone_as_using_the_footer_phone(self) -> None:
        errors = self._errors_with("partnerInfo", "partner", self._blocks(self._text_block("Call {phone, number}.")))
        self.assertIn('partnerInfo["partner"] uses {phone}, but "partner" has no footerPhone.', errors)

    def test_rejects_an_empty_help_panel(self) -> None:
        panel = {"heading": {"id": "partner.help", "defaultMessage": "Help"}, "items": []}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", {"helpPanel": panel, "blocks": []})), 1)

    def test_rejects_an_unknown_block_type(self) -> None:
        block = {"type": "video", "text": {"id": "partner.video", "defaultMessage": "Video"}}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", {"helpPanel": None, "blocks": [block]})), 1)

    def test_flags_a_misspelled_referrer_code(self) -> None:
        errors = self._errors_with("logoSize", "partnr", {"maxHeight": "80%"})
        self.assertEqual(
            errors,
            ['"logoSize" names "partnr", which has no branding of its own or header style. Is the code misspelled?'],
        )

    def test_accepts_a_branded_referrer_without_a_header_style(self) -> None:
        data = {name: dict(values) for name, values in self.VALID.items()}
        data["logoSource"] = {"default": "MFB_Logo", "logo_only": "Logo_Only"}
        data["logoSize"]["logo_only"] = {"maxHeight": "90%"}
        self.assertEqual(partner_page_errors(data, self.LANGUAGES), [])

    def test_resolve_falls_back_to_the_default(self) -> None:
        values = {"default": "dark", "partner": "light", "unset": None}
        self.assertEqual(resolve(values, "partner"), "light")
        self.assertEqual(resolve(values, "unset"), "dark")
        self.assertEqual(resolve(values, "unlisted"), "dark")


class TestPartnerPageConfiguration(SimpleTestCase):
    """The shipped white label configs."""

    def test_partner_page_settings_are_well_formed(self) -> None:
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            with self.subTest(white_label=code):
                languages = set(white_label_data.language_options)
                self.assertEqual(partner_page_errors(white_label_data.referrer_data, languages), [])

    def test_partner_share_links_open_the_partners_page(self) -> None:
        """
        The screener's share modal sends a partner page's shareLink when it names a referrer, so the
        person it's shared with lands on the partner's page. A link without the white label's path opens
        the generic language and state pickers instead, and one naming another referrer credits the
        wrong partner.
        """
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            for referrer, link in white_label_data.referrer_data.get("shareLink", {}).items():
                url = urlparse(link)
                shared_referrer = parse_qs(url.query).get("referrer")
                if not shared_referrer:
                    continue

                with self.subTest(white_label=code, referrer=referrer):
                    self.assertEqual(url.scheme, "https", link)
                    self.assertEqual(url.netloc, "screener.myfriendben.org", link)
                    self.assertTrue(
                        url.path == f"/{code}" or url.path.startswith(f"/{code}/"),
                        f"{link} must open the {code} screener (/{code}/step-1?referrer=...).",
                    )
                    self.assertEqual(shared_referrer, [referrer], link)

    def test_state_overrides_keep_the_base_defaults(self) -> None:
        """
        A state that lists partners under a setting replaces the whole setting, so it has to carry
        base.py's default along (by spreading it). Otherwise every referrer it doesn't list loses the
        default, and the standard page in that state changes with it.
        """
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            for key in PARTNER_PAGE_KEYS:
                with self.subTest(white_label=code, key=key):
                    values = white_label_data.referrer_data.get(key, {})
                    self.assertIn("default", values, f'White label "{code}" drops the "default" for "{key}".')
                    self.assertEqual(
                        values["default"],
                        ConfigurationData.referrer_data[key]["default"],
                        f'White label "{code}" changes the "{key}" default. Spread '
                        f'**ConfigurationData.referrer_data["{key}"] and list only the partners that differ.',
                    )

    def test_unlisted_referrers_get_the_default(self) -> None:
        """
        Every branded referrer a setting doesn't list, and any code the config has never heard of,
        resolves to base.py's default the way the screener reads it. Listed referrers keep their own value.
        """
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            referrer_data = white_label_data.referrer_data
            referrers = _branded_referrers(referrer_data) | {"not-a-referrer-code"}
            for key in PARTNER_PAGE_KEYS:
                values = referrer_data[key]
                base_default = ConfigurationData.referrer_data[key]["default"]
                for referrer in sorted(referrers):
                    with self.subTest(white_label=code, key=key, referrer=referrer):
                        expected = values[referrer] if values.get(referrer) is not None else base_default
                        self.assertEqual(resolve(values, referrer), expected)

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

    def test_every_light_header_referrer_has_its_own_logo(self) -> None:
        """The default MyFriendBen logo has a white wordmark, which is invisible on a light header."""
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            referrer_data = white_label_data.referrer_data
            for referrer, style in referrer_data["headerStyle"].items():
                if style != "light":
                    continue

                with self.subTest(white_label=code, referrer=referrer):
                    self.assertIn(
                        referrer,
                        referrer_data.get("logoSource", {}),
                        f'"{referrer}" in white label "{code}" has a light header but no logoSource, so it '
                        "would show the default logo, whose white wordmark is invisible on a white header.",
                    )

    def test_header_style_matches_todays_header(self) -> None:
        """
        Until the old partner headers are retired, a partner's header colour is set in two places:
        today's uiOptions flags and the new headerStyle. A partner added or changed the old way would
        otherwise land on the shared layout with the wrong header.
        """
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue

            referrer_data = white_label_data.referrer_data
            ui_options = referrer_data.get("uiOptions", {"default": []})
            referrers = (
                _branded_referrers(referrer_data) | set(ui_options) | set(referrer_data["headerStyle"]) | {"default"}
            )
            for referrer in sorted(referrers):
                with self.subTest(white_label=code, referrer=referrer):
                    white_today = bool(set(resolve(ui_options, referrer)) & WHITE_HEADER_UI_OPTIONS)
                    light = resolve(referrer_data["headerStyle"], referrer) == "light"
                    self.assertEqual(
                        light,
                        white_today,
                        f'"{referrer}" in white label "{code}" has a {"white" if white_today else "navy"} header '
                        f'today but headerStyle "{resolve(referrer_data["headerStyle"], referrer)}". Set headerStyle '
                        'to "light" for a white header, or leave the referrer out of headerStyle for the default '
                        "dark one.",
                    )


# Translations for partner page text IDs that today's pages don't have, loaded with bulk_add_translations.
PARTNER_PAGE_TRANSLATIONS = Path(__file__).parent / "partner_page_translations.json"

# Legal notices shown in English, as on today's pages, until legal approves translations.
ENGLISH_ONLY_PARTNER_TEXT = {
    "partnerInfo.ccla.disclaimer",
    "partnerInfo.ccla.legalNotice",
    "partnerInfo.lanc.disclaimer",
    "partnerInfo.lanc.legalNotice",
}


def _messages(value: Any) -> Iterator[dict[str, str]]:
    """Every {"id", "defaultMessage"} text in a config value."""
    if isinstance(value, dict):
        if set(value) == {"id", "defaultMessage"}:
            yield value
            return
        for item in value.values():
            yield from _messages(item)
    elif isinstance(value, list):
        for item in value:
            yield from _messages(item)


class TestPartnerPageTranslations(SimpleTestCase):
    """The translations file stays loadable and matches the partner page text it translates."""

    def setUp(self) -> None:
        self.translations = json.loads(PARTNER_PAGE_TRANSLATIONS.read_text(encoding="utf-8"))
        self.english = {}
        for code, white_label_data in white_label_config.items():
            if code in NOT_ON_PARTNER_LAYOUT:
                continue
            for key in ("partnerInfo", "headerLinks"):
                for message in _messages(white_label_data.referrer_data[key]):
                    self.english[message["id"]] = message["defaultMessage"]

    def test_bulk_add_translations_accepts_it(self) -> None:
        self.assertEqual(entry_errors(self.translations), [])

    def test_it_has_every_new_partner_page_text(self) -> None:
        """New partner page text gets a partnerInfo.* ID; text reused from today's pages keeps its own ID."""
        for label in sorted(self.english):
            if label.startswith("partnerInfo.") and label not in ENGLISH_ONLY_PARTNER_TEXT:
                with self.subTest(label=label):
                    self.assertIn(
                        label, self.translations, f"{label} has no entry in {PARTNER_PAGE_TRANSLATIONS.name}."
                    )

    def test_its_english_is_the_config_text(self) -> None:
        for label, details in self.translations.items():
            with self.subTest(label=label):
                self.assertIn(label, self.english, f"{label} is not partner page text in any white label.")
                self.assertEqual(details["langs"]["en-us"][0], self.english[label])
