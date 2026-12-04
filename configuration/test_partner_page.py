"""
The standard partner page settings in `referrer_data`: headerStyle, logoSize, headerLinks and
partnerInfo (documented in configuration/white_labels/_template.py).

The screener renders every co-branded page from these values, and a referrer's value replaces the
default rather than merging with it. So a malformed or partial entry would reach a partner's page
as a broken header or a missing panel, with no other check in between.
"""

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from django.test import SimpleTestCase

from configuration.white_labels import white_label_config
from configuration.white_labels.base import ConfigurationData

PARTNER_PAGE_KEYS = ("headerStyle", "logoSize", "headerLinks", "partnerInfo")

# These two don't use the shared page layout: "_default" backs the state picker, and "cesn" is the
# energy calculator with its own header and footer. Neither inherits base.py's referrer_data.
NOT_ON_PARTNER_LAYOUT = {"_default", "cesn"}

# A referrer listed under any of these keys has its own branding today. Partner page settings list
# only referrers that differ from the default, so these are the codes they can legitimately name.
BRANDING_KEYS = ("theme", "logoSource", "logoAlt", "logoClass")

# Light-header partners whose co-branded logo is still hardcoded in a custom header component.
# Their migration registers the image in the screener and sets logoSource; until then the shared
# layout would show the default MyFriendBen logo, whose white wordmark vanishes on a white header.
# Remove each entry as its logoSource lands.
LIGHT_HEADER_LOGO_PENDING = {("co", "211co"), ("nc", "211nc")}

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
ITEM_LINK_TAG = {"phone": "tel", "text": "sms", "chat": "link", "form": "link"}
# Partner text can say {phone} to show the referrer's footerPhone, so each partner number is written
# down once.
PHONE_PLACEHOLDER = "{phone}"
# The react-intl syntax the screener can fill in partner information text: a plain {phone}, and
# these tags. <b> and <i> style text; <tel> and <sms> turn the number they wrap into a call or text
# link; <link> wraps the text that links to the item's url. Each text allows a subset (an image
# description allows none). Anything else react-intl can't fill or parse, so it would show the
# message wrong or as written.
STYLE_TAGS = {"b", "i"}
NUMBER_TAGS = {"tel", "sms"}
LINK_TAGS = NUMBER_TAGS | {"link"}
# The whitespace react-intl allows inside {phone}. Python's \s also matches a non-breaking space, which
# text pasted from a document often carries and react-intl rejects as a malformed argument.
ICU_SPACE = "[\t-\r \u0085\u200e\u200f\u2028\u2029]"
PLACEHOLDER = re.compile(rf"\{{{ICU_SPACE}*phone{ICU_SPACE}*\}}")
# react-intl reads "<" as an opening tag only when a letter follows it, so "< 200%" and "<18" are
# plain text, but any "</" starts a closing tag. A tag must then be exactly <name> or </name>.
TAG_START = re.compile(r"<(?:/|[A-Za-z])")
TAG = re.compile(r"<(/?)([A-Za-z][\w-]*)>")
USES_PHONE = re.compile(rf"\{{{ICU_SPACE}*phone{ICU_SPACE}*[,}}]")
# 2-1-1 and other three-digit service numbers or a full US number to call; SMS short codes are five
# or six digits.
NUMBER_DIGITS = {"tel": {3, 10, 11}, "sms": {5, 6, 10, 11}}
# Where 0 sits in each digit set the screener dials besides 0-9, the same list as OTHER_ZEROS in its
# src/Components/Referrer/footerPhone.ts. Machine translation writes numbers in a language's own digits:
# in December 2026, production translations did so in most Nepali and Burmese text with digits and in a
# few Arabic ones. Digits from any other set don't count, since the screener can't dial them.
OTHER_DIGIT_ZEROS = (
    "\u0660",  # Arabic-Indic (Arabic, Urdu)
    "\u0966",  # Devanagari (Nepali)
    "\u1040",  # Myanmar (Burmese)
)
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


def _parse_partner_text(message: str, where: str, allowed_tags: set[str], phone: str) -> tuple[list[str], set[str]]:
    """
    Read partner text the way react-intl does, returning its problems and the tags it uses.

    Tags must be allowed here, closed, and closed in the order they opened, and no link may sit
    inside another. A <tel> or <sms> holds only text and {phone}, no tags, so the screener reads
    its number straight from the text; bold goes outside it. That text, with {phone} filled in from
    the referrer's footerPhone, must be a number that can be called or texted, since the screener
    builds the link from those digits.
    """
    errors: list[str] = []
    used: set[str] = set()
    # Each open tag, with the text it wraps so far and whether that text uses {phone}.
    open_tags: list[tuple[str, list[str], list[bool]]] = []
    index = 0
    while index < len(message):
        char = message[index]
        piece = char
        uses_phone = False

        # '' is an escaped apostrophe: react-intl shows one ' and reads on normally.
        if message.startswith("''", index):
            piece = "'"
            index += 2
        elif char == "'" and message[index + 1 : index + 2] in ("{", "}", "<", ">"):
            errors.append(f"{where} has a ' right before {message[index + 1]}, which react-intl reads as quoting.")
            index += 1
            continue
        elif char == "{":
            match = PLACEHOLDER.match(message, index)
            if match is None:
                end = _closing_brace(message, index)
                errors.append(
                    f"{where} uses {message[index : end + 1 if end != -1 else None]!r}; "
                    f"only a plain {PHONE_PLACEHOLDER} works."
                )
                index = len(message) if end == -1 else end + 1
                continue
            piece, uses_phone = phone, True
            index = match.end()
        elif char == "}":
            errors.append(f"{where} has a }} with no {{ before it.")
            index += 1
            continue
        elif TAG_START.match(message, index):
            match = TAG.match(message, index)
            if match is None:
                errors.append(
                    f"{where} has an incomplete tag at {message[index : index + 12]!r}; write <tag> or </tag>."
                )
                index += 1
                continue
            closing, name = match.groups()
            used.add(name)
            # Each tag is judged once, at its opening; a close is only checked against what it closes.
            if not closing and name not in allowed_tags:
                allowed = ", ".join(f"<{tag}>" for tag in sorted(allowed_tags)) or "no tags"
                errors.append(f"{where} uses <{name}>, but this text allows {allowed}.")
            if not closing:
                number_tag = next((tag for tag, _, _ in open_tags if tag in NUMBER_TAGS), None)
                if number_tag:
                    errors.append(
                        f"{where} puts <{name}> inside <{number_tag}>, which holds only text and {PHONE_PLACEHOLDER}; "
                        f"put the tag outside it, as in <b><{number_tag}>2-1-1</{number_tag}></b>."
                    )
                elif name in LINK_TAGS and any(tag in LINK_TAGS for tag, _, _ in open_tags):
                    errors.append(f"{where} puts <{name}> inside another link, which can't hold a link.")
                open_tags.append((name, [], []))
            elif not open_tags or open_tags[-1][0] != name:
                errors.append(f"{where} closes </{name}> before the tags inside it, or without opening it.")
            else:
                tag, pieces, phone_uses = open_tags.pop()
                # A missing footerPhone is reported once for the whole partner, not per number.
                if tag in NUMBER_TAGS & allowed_tags and not (any(phone_uses) and not phone):
                    errors += _number_errors("".join(pieces), f"{where} <{tag}>", NUMBER_DIGITS[tag])
            index = match.end()
            continue
        else:
            index += 1

        for _, pieces, phone_uses in open_tags:
            pieces.append(piece)
            phone_uses.append(uses_phone)

    for tag, _, _ in open_tags:
        errors.append(f"{where} needs <{tag}> closed by a </{tag}>, or react-intl shows the tags as text.")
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


def _partner_text(value: Any, where: str, allowed_tags: set[str], phone: str) -> tuple[list[str], set[str]]:
    errors = _message_errors(value, where)
    if errors:
        return errors, set()
    return _parse_partner_text(value["defaultMessage"], where, allowed_tags, phone)


def _partner_text_errors(value: Any, where: str, allowed_tags: set[str], phone: str) -> list[str]:
    return _partner_text(value, where, allowed_tags, phone)[0]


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


def _dial_digits(value: str) -> str:
    """The digits the screener dials for a displayed number, as 0-9: "२-१-१" is 211."""
    digits = []
    for char in value:
        if char in "0123456789":
            digits.append(char)
            continue
        for zero in OTHER_DIGIT_ZEROS:
            if ord(zero) <= ord(char) <= ord(zero) + 9:
                digits.append(str(ord(char) - ord(zero)))
    return "".join(digits)


def _number_errors(value: Any, where: str, allowed_digit_counts: set[int]) -> list[str]:
    digits = _dial_digits(value) if isinstance(value, str) else ""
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
        errors += _message_errors(link["label"], f"{here}.label")
        errors += _url_errors(link["url"], f"{here}.url", languages)
    return errors


def _help_item_errors(item: Any, where: str, languages: set[str], phone: str) -> list[str]:
    if not isinstance(item, dict) or not {"type", "label", "text"} <= set(item) <= {
        "type",
        "label",
        "text",
        "url",
        "note",
    }:
        return [f'{where} must have "type", "label" and "text", and optionally "url" and "note", got {item!r}.']
    if not isinstance(item["type"], str) or item["type"] not in HELP_ITEM_TYPES:
        return [f"{where}.type must be one of {sorted(HELP_ITEM_TYPES)}, got {item['type']!r}."]

    errors = _partner_text_errors(item["label"], f"{where}.label", STYLE_TAGS, phone)
    text_errors, used = _partner_text(item["text"], f"{where}.text", STYLE_TAGS | LINK_TAGS, phone)
    errors += text_errors
    if "note" in item:
        errors += _partner_text_errors(item["note"], f"{where}.note", STYLE_TAGS | NUMBER_TAGS, phone)
    if errors:
        return errors

    link_tag = ITEM_LINK_TAG[item["type"]]
    if link_tag not in used:
        errors.append(f'{where}.text needs a <{link_tag}>...</{link_tag}> for its {item["type"]} link.')
    if ("link" in used) != ("url" in item):
        errors.append(f'{where} needs a "url" exactly when its text has a <link>.')
    elif "url" in item:
        errors += _url_errors(item["url"], f"{where}.url", languages)
    return errors


def _block_errors(block: Any, where: str, languages: set[str], phone: str) -> list[str]:
    block_type = block.get("type") if isinstance(block, dict) else None
    if not isinstance(block_type, str) or block_type not in BLOCK_FIELDS:
        return [f"{where}.type must be one of {sorted(BLOCK_FIELDS)}, got {block!r}."]
    if set(block) != BLOCK_FIELDS[block_type]:
        return [f"{where} must have exactly {sorted(BLOCK_FIELDS[block_type])}, got {sorted(block)}."]

    if block_type == "image":
        errors = _partner_text_errors(block["alt"], f"{where}.alt", set(), phone)
        if not isinstance(block["source"], str) or not block["source"].strip():
            errors.append(f"{where}.source must name a registered image, got {block['source']!r}.")
        return errors

    # A link block is already a link, so its text can't hold call or text links of its own.
    allowed_tags = STYLE_TAGS if block_type == "link" else STYLE_TAGS | NUMBER_TAGS
    errors = _partner_text_errors(block["text"], f"{where}.text", allowed_tags, phone)
    if block_type == "link":
        errors += _url_errors(block["url"], f"{where}.url", languages)
    return errors


def _partner_info_errors(value: Any, where: str, languages: set[str], phone: str) -> list[str]:
    if not isinstance(value, dict) or set(value) != {"helpPanel", "blocks"}:
        return [f'{where} must be {{"helpPanel": ..., "blocks": [...]}}, got {value!r}.']

    errors = []
    panel = value["helpPanel"]
    if panel is not None:
        if not isinstance(panel, dict) or set(panel) != {"heading", "items"}:
            errors.append(f'{where}.helpPanel must be None or {{"heading": ..., "items": [...]}}, got {panel!r}.')
        else:
            errors += _partner_text_errors(panel["heading"], f"{where}.helpPanel.heading", STYLE_TAGS, phone)
            if not isinstance(panel["items"], list) or not panel["items"]:
                errors.append(f"{where}.helpPanel.items must be a non-empty list; use None for no panel.")
            else:
                for index, item in enumerate(panel["items"]):
                    errors += _help_item_errors(item, f"{where}.helpPanel.items[{index}]", languages, phone)

    if not isinstance(value["blocks"], list):
        errors.append(f"{where}.blocks must be a list, got {value['blocks']!r}.")
    else:
        for index, block in enumerate(value["blocks"]):
            errors += _block_errors(block, f"{where}.blocks[{index}]", languages, phone)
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
        errors += _partner_info_errors(info, f'partnerInfo["{referrer}"]', languages, phone)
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
                            "text": {"id": "partner.dialText", "defaultMessage": "<tel>Dial 2-1-1</tel> or call us"},
                        },
                        {
                            "type": "text",
                            "label": {"id": "partner.text", "defaultMessage": "Text"},
                            "text": {
                                "id": "partner.textText",
                                "defaultMessage": "Text <b>ZIP CODE</b> to <sms>898-211*</sms>",
                            },
                            "note": {"id": "partner.rates", "defaultMessage": "*Message rates may apply."},
                        },
                        {
                            "type": "form",
                            "label": {"id": "partner.form", "defaultMessage": "Referral form"},
                            "text": {
                                "id": "partner.formText",
                                "defaultMessage": "Fill out the <link>referral form</link>",
                            },
                            "url": {"en-us": "https://example.org/form", "es": "https://example.org/es/form"},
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

    def test_rejects_item_and_block_types_that_are_not_strings(self) -> None:
        item = self._item("phone", "<tel>211</tel>") | {"type": ["phone"]}
        block = {"type": ["text"], "text": {"id": "partner.note", "defaultMessage": "Note"}}
        info = self._panel(item) | {"blocks": [block]}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", info)), 2)

    def test_rejects_an_unknown_help_panel_item_type(self) -> None:
        info = self._panel(self._item("email", "<link>Email us</link>", url="https://example.org"))
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", info)), 1)

    def test_rejects_the_old_value_field(self) -> None:
        item = {"type": "phone", "label": {"id": "partner.dial", "defaultMessage": "Dial"}, "value": "2-1-1"}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", self._panel(item))), 1)

    def test_requires_the_link_that_matches_the_item_type(self) -> None:
        items = (
            self._item("phone", "Dial 2-1-1"),
            self._item("text", "Text <tel>2-1-1</tel>"),
            self._item("chat", "Chat with us"),
            self._item("form", "<tel>2-1-1</tel>"),
        )
        for item in items:
            with self.subTest(item=item):
                errors = self._errors_with("partnerInfo", "partner", self._panel(item))
                self.assertTrue(any("for its" in error for error in errors), errors)

    def test_requires_a_url_exactly_when_the_text_has_a_link(self) -> None:
        items = (
            self._item("chat", "<link>Chat with us</link>"),
            self._item("phone", "<tel>2-1-1</tel>", url="https://example.org"),
        )
        for item in items:
            with self.subTest(item=item):
                self.assertEqual(len(self._errors_with("partnerInfo", "partner", self._panel(item))), 1)

    def test_rejects_numbers_that_cannot_be_dialed_or_texted(self) -> None:
        items = (
            self._item("phone", "Call <tel>555-01</tel>"),
            self._item("text", "Text <sms>211</sms>"),
            self._item("phone", "<tel>2-1-1</tel>", note={"id": "partner.n", "defaultMessage": "Or <tel>12345</tel>"}),
        )
        for item in items:
            with self.subTest(item=item):
                errors = self._errors_with("partnerInfo", "partner", self._panel(item))
                self.assertEqual(len(errors), 1)
                self.assertIn("is not a number that can be dialed or texted", errors[0])

    def test_accepts_the_footer_phone_placeholder(self) -> None:
        data = {name: dict(values) for name, values in self.VALID.items()}
        data["footerPhone"] = {"default": "", "partner": "(866) 760-6489"}
        item = self._item("phone", "<tel>Dial 2-1-1</tel> or <tel>{phone}</tel> toll free")
        block = {
            "type": "text",
            "text": {"id": "partner.call", "defaultMessage": "Call <b>2-1-1</b> or { phone }. It''s ''{phone}''."},
        }
        data["partnerInfo"]["partner"] = self._panel(item) | {"blocks": [block]}
        self.assertEqual(partner_page_errors(data, self.LANGUAGES), [])

    def test_rejects_the_phone_placeholder_without_a_footer_phone(self) -> None:
        item = self._item("phone", "<tel>2-1-1</tel> or <tel>{phone}</tel>")
        block = {"type": "text", "text": {"id": "partner.call", "defaultMessage": "Call { phone }."}}
        for info in (self._panel(item), {"helpPanel": None, "blocks": [block]}):
            with self.subTest(info=info):
                self.assertEqual(
                    self._errors_with("partnerInfo", "partner", info),
                    ['partnerInfo["partner"] uses {phone}, but "partner" has no footerPhone.'],
                )

    def test_limits_tags_to_where_they_work(self) -> None:
        cases = (
            ("heading", "<tel>2-1-1</tel>"),
            ("label", "<link>Chat</link>"),
            ("note", "<link>More</link>"),
            ("link block", "<tel>2-1-1</tel>"),
            ("text block", "<link>More</link>"),
        )
        for where, message in cases:
            with self.subTest(where=where):
                text = {"id": "partner.x", "defaultMessage": message}
                if where == "heading":
                    info = self._panel(self._item("phone", "<tel>211</tel>"))
                    info["helpPanel"]["heading"] = text
                elif where == "label":
                    info = self._panel(self._item("phone", "<tel>211</tel>") | {"label": text})
                elif where == "note":
                    info = self._panel(self._item("phone", "<tel>211</tel>", note=text))
                elif where == "link block":
                    info = {"helpPanel": None, "blocks": [{"type": "link", "text": text, "url": "https://example.org"}]}
                else:
                    info = {"helpPanel": None, "blocks": [{"type": "text", "text": text}]}
                self.assertEqual(len(self._errors_with("partnerInfo", "partner", info)), 1)

    def test_rejects_text_syntax_the_screener_cannot_fill(self) -> None:
        bad_messages = (
            "Call {number}.",
            "{count, plural, one {# office} other {# offices}}",
            "Call {phone, number} today.",
            "<u>Note</u>",
            "<a>Privacy</a>",
            "Text <b>ZIP CODE to 898-211",
            "Text <b/> to 898-211",
            "<i>Disclaimer",
            "Call <tel>2-1-1",
            "Households under <FPL limits qualify.",
            "Call {ph-one}.",
            "Call '{phone}' today.",
            "Call 2-1-1 }",
            "Free</b> legal help",
            "Call <tel\n>2-1-1",
            "Free help </>",
            "Free </ b> help",
            "Call 2-1-1 '> now",
            "Call {\u00a0phone} today.",
            "Call {phone\u3000} today.",
        )
        for message in bad_messages:
            with self.subTest(message=message):
                data = {name: dict(values) for name, values in self.VALID.items()}
                data["footerPhone"] = {"default": "", "partner": "(866) 760-6489"}
                block = {"type": "text", "text": {"id": "partner.note", "defaultMessage": message}}
                data["partnerInfo"]["partner"] = {"helpPanel": None, "blocks": [block]}
                self.assertEqual(len(partner_page_errors(data, self.LANGUAGES)), 1)

    def test_rejects_tags_react_intl_would_not_read(self) -> None:
        for message in ("<b><i>Free</b></i>", "Call <tel >2-1-1</tel>", "Call <tel>2-1-1</tel"):
            with self.subTest(message=message):
                block = {"type": "text", "text": {"id": "partner.note", "defaultMessage": message}}
                self.assertNotEqual(
                    self._errors_with("partnerInfo", "partner", {"helpPanel": None, "blocks": [block]}), []
                )

    def test_rejects_a_link_inside_another_link(self) -> None:
        item = self._item("chat", "<link>Chat, or call <tel>2-1-1</tel></link>", url="https://example.org")
        errors = self._errors_with("partnerInfo", "partner", self._panel(item))
        self.assertEqual(len(errors), 1)
        self.assertIn("inside another link", errors[0])

    def test_accepts_the_spaces_react_intl_allows_around_phone(self) -> None:
        for message in ("Call { phone } today.", "Call {\tphone\n} today.", "Call {\u2028phone} today."):
            with self.subTest(message=message):
                data = {name: dict(values) for name, values in self.VALID.items()}
                data["footerPhone"] = {"default": "", "partner": "(866) 760-6489"}
                block = {"type": "text", "text": {"id": "partner.call", "defaultMessage": message}}
                data["partnerInfo"]["partner"] = {"helpPanel": None, "blocks": [block]}
                self.assertEqual(partner_page_errors(data, self.LANGUAGES), [])

    def test_counts_digits_in_the_scripts_the_screener_dials(self) -> None:
        cases = (
            ("phone", "<tel>२-१-१</tel>", []),
            ("phone", "<tel>१-८६६-७६०-६४८९</tel>", []),
            ("text", "<sms>٨٩٨٢١١</sms>", []),
            ("text", "<sms>၈၉၈-၂၁၁</sms>", []),
            ("phone", "<tel>২-১-১</tel>", ["is not a number that can be dialed or texted"]),
            ("phone", "<tel>२-८६६-७६०-६४८९</tel>", ["is not a number that can be dialed or texted"]),
        )
        for item_type, text, expected in cases:
            with self.subTest(text=text):
                errors = self._errors_with("partnerInfo", "partner", self._panel(self._item(item_type, text)))
                self.assertEqual(len(errors), len(expected), errors)
                for error, fragment in zip(errors, expected):
                    self.assertIn(fragment, error)

    def test_keeps_tags_out_of_call_and_text_links(self) -> None:
        cases = (
            ("phone", "Call <tel><b>2-1-1</b></tel>"),
            ("text", "Text <sms><i>898-211</i></sms>"),
            ("phone", "Call <tel>2-1-1 <link>here</link></tel>"),
        )
        for item_type, text in cases:
            with self.subTest(text=text):
                item = self._item(item_type, text, **({"url": "https://example.org"} if "<link>" in text else {}))
                errors = self._errors_with("partnerInfo", "partner", self._panel(item))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("holds only text", errors[0])

    def test_accepts_bold_around_a_call_or_text_link(self) -> None:
        for item_type, text in (("phone", "Call <b><tel>2-1-1</tel></b>"), ("text", "Text <b><sms>898-211</sms></b>")):
            with self.subTest(text=text):
                self.assertEqual(
                    self._errors_with("partnerInfo", "partner", self._panel(self._item(item_type, text))), []
                )

    def test_checks_the_number_a_tag_wraps_with_the_footer_phone_filled_in(self) -> None:
        cases = (
            ("<tel>Call {phone}</tel>", []),
            ("<tel>Dial 2-1-1 or {phone}</tel> toll free", ["is not a number that can be dialed or texted"]),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                data = {name: dict(values) for name, values in self.VALID.items()}
                data["footerPhone"] = {"default": "", "partner": "(866) 760-6489"}
                data["partnerInfo"]["partner"] = self._panel(self._item("phone", text))
                errors = partner_page_errors(data, self.LANGUAGES)
                self.assertEqual(len(errors), len(expected), errors)
                for error, fragment in zip(errors, expected):
                    self.assertIn(fragment, error)

    def test_accepts_a_less_than_sign_in_text(self) -> None:
        for message in ("Households earning < 200% FPL qualify.", "Ages <18 and up."):
            with self.subTest(message=message):
                block = {"type": "text", "text": {"id": "partner.note", "defaultMessage": message}}
                self.assertEqual(
                    self._errors_with("partnerInfo", "partner", {"helpPanel": None, "blocks": [block]}), []
                )

    def test_counts_a_formatted_phone_as_using_the_footer_phone(self) -> None:
        block = {"type": "text", "text": {"id": "partner.call", "defaultMessage": "Call {phone, number}."}}
        errors = self._errors_with("partnerInfo", "partner", {"helpPanel": None, "blocks": [block]})
        self.assertIn('partnerInfo["partner"] uses {phone}, but "partner" has no footerPhone.', errors)

    def test_rejects_bold_in_an_image_description(self) -> None:
        block = {
            "type": "image",
            "source": "Partner_Banner",
            "alt": {"id": "partner.banner", "defaultMessage": "<b>Banner</b>"},
        }
        info = {"helpPanel": None, "blocks": [block]}
        self.assertEqual(len(self._errors_with("partnerInfo", "partner", info)), 1)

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
                    has_logo = referrer in referrer_data.get("logoSource", {})
                    if (code, referrer) in LIGHT_HEADER_LOGO_PENDING:
                        self.assertFalse(
                            has_logo,
                            f'"{referrer}" in white label "{code}" now has a logoSource; remove it from '
                            "LIGHT_HEADER_LOGO_PENDING.",
                        )
                    else:
                        self.assertTrue(
                            has_logo,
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
