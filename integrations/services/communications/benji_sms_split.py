"""Where a long Benji SMS reply is cut, and what is held back for MORE (MFB-2646).

Design: MFB-1916 proposal v3, decision 6. Pure: text in, `(head, rest)` out, with no
database, settings or logging. The turn (benji_sms_turn.py) picks the limit, adds the
"reply MORE" line to the head and holds the rest on the delivery row.

WHERE THE CUT GOES, in order of preference:
1. Text that fits is returned whole.
2. The last sentence end that fits: ".", "!" or "?" (with any closing quote or bracket)
   before a space, or a line break. Taken only if it keeps at least half the limit, so
   a short first sentence followed by a long one does not leave a nearly empty text.
3. Otherwise the last space that fits, so a very long sentence still fills the text.
4. Never inside a link, an email address or a phone number, and never inside a
   navigator block (below). When nothing that fits is allowed, the head runs on to the
   first place a cut is allowed, past the limit (up to OVERFLOW_LIMIT), so the contact
   details arrive whole.
5. A run of characters with no space and nothing protected about it, or protected
   details running past OVERFLOW_LIMIT, is cut at the limit as it stands.

A NAVIGATOR BLOCK is a help-to-apply organization's contact details as the model writes
them: its name, phone and email in one sentence ("Call Denver Human Services at
(720) 944-3666 or email ..."), or on lines of their own. The SMS prompt (MFB-2443) fixes
no layout, so a block is recognized by shape. Every sentence or line holding a phone
number or an email address belongs to one, and so does the sentence or line just
before it when that one holds contact details too, or leads into them: it ends with a
colon, or ends its line with no sentence punctuation (a name on its own line). A cut
between two such pieces would put an organization's name in one text and its number in
the next.
"""

import re
from functools import cached_property

# No head is longer than this, protected details or not. Twilio's limit is 1,600
# characters a message; this leaves room for the MORE line.
OVERFLOW_LIMIT = 1000

# A link: a scheme or "www." up to the next space, or a bare domain on the endings
# Benji's links use. Kept in step with the contact-shaped pattern in programs/models.py.
_LINK = re.compile(
    r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:org|com|gov|net|us|edu|info)\b(?:/\S*)?",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A US number (10 digits, or 7, with or without separators) or an international one
# written with a leading +. Same shapes as programs/models.py's.
_PHONE = re.compile(
    r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"
    r"|(?<!\d)\d{3}[\s.-]?\d{4}(?!\d)"
    r"|\+\d[\d\s().-]{6,}\d"
)
# Sentence punctuation after a link is the sentence's, not the link's.
_LINK_TRAILING = ".,;:!?)]}'\""
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s)")
_SPACE = re.compile(r"\s+")
_ENDS_SENTENCE = (".", "!", "?")


def split_reply(text: str, limit: int) -> tuple[str, str]:
    """Split `text` into what fits in `limit` characters and the rest.

    Both parts are stripped. `rest` is "" when everything fits. The head can run past
    `limit` only to keep a link, a phone number, an email address or a navigator block
    whole (module docstring).
    """
    text = text.strip()
    if len(text) <= limit:
        return text, ""
    cut = _Layout(text).cut(limit)
    return text[:cut].rstrip(), text[cut:].lstrip()


class _Layout:
    """The places `text` may be cut, and the places it may not."""

    def __init__(self, text: str) -> None:
        self.text = text

    def cut(self, limit: int) -> int:
        sentence = max((i for i in self.boundaries if i <= limit and self.allowed(i)), default=0)
        if sentence >= limit // 2:
            return sentence
        word = max((i for i in self.spaces if i <= limit and self.allowed(i)), default=0)
        best = max(sentence, word)
        if best:
            return best
        if not self.protected(limit):
            # One unbroken run of characters, nothing protected about it.
            return limit
        # The start is protected past the limit: run on to where it ends.
        later = [i for i in sorted({*self.boundaries, *self.spaces}) if i > limit and self.allowed(i)]
        later.append(len(self.text))
        return later[0] if later[0] <= OVERFLOW_LIMIT else limit

    def allowed(self, i: int) -> bool:
        """Whether a cut may go at `i`, a sentence end, line break or space."""
        if i in self.boundary_set:
            return not self.in_token(i) and i not in self.joined
        return not self.protected(i)

    def protected(self, i: int) -> bool:
        """Whether `i` is inside a link, an email, a phone number or a navigator block."""
        return self.in_token(i) or self.in_block(i)

    def in_token(self, i: int) -> bool:
        return any(start < i < end for start, end in self.tokens)

    @cached_property
    def tokens(self) -> list[tuple[int, int]]:
        """Spans of links, emails and phone numbers."""
        spans = []
        for match in _LINK.finditer(self.text):
            end = match.end()
            while end > match.start() and self.text[end - 1] in _LINK_TRAILING:
                end -= 1
            spans.append((match.start(), end))
        spans.extend(m.span() for m in _EMAIL.finditer(self.text))
        spans.extend(m.span() for m in _PHONE.finditer(self.text))
        return spans

    @cached_property
    def contacts(self) -> list[tuple[int, int]]:
        """Spans of emails and phone numbers: what makes a sentence part of a navigator block."""
        return [m.span() for m in _EMAIL.finditer(self.text)] + [m.span() for m in _PHONE.finditer(self.text)]

    @cached_property
    def boundaries(self) -> list[int]:
        """Sentence ends and line breaks, as cut positions (the head ends there)."""
        ends = {m.end() for m in _SENTENCE_END.finditer(self.text)}
        breaks = {i for i, char in enumerate(self.text) if char == "\n"}
        return sorted(i for i in ends | breaks if 0 < i < len(self.text))

    @cached_property
    def boundary_set(self) -> set[int]:
        return set(self.boundaries)

    @cached_property
    def spaces(self) -> list[int]:
        return [m.start() for m in _SPACE.finditer(self.text) if m.start() > 0]

    @cached_property
    def units(self) -> list[tuple[int, int]]:
        """The text in sentences and lines: the spans between boundaries."""
        edges = [0, *self.boundaries, len(self.text)]
        return list(zip(edges, edges[1:]))

    @cached_property
    def block_units(self) -> list[bool]:
        """Whether each unit is part of a navigator block."""
        has_contact = [self._has_contact(unit) for unit in self.units]
        in_block = list(has_contact)
        for k in range(1, len(self.units)):
            if has_contact[k] and (has_contact[k - 1] or self._leads_in(self.units[k - 1])):
                in_block[k - 1] = True
        return in_block

    @cached_property
    def joined(self) -> set[int]:
        """Boundaries inside a navigator block: between a unit with contact details and
        the one before it, when that one has some too or leads into them."""
        joined = set()
        for k in range(1, len(self.units)):
            if self.block_units[k - 1] and self._has_contact(self.units[k]):
                joined.add(self.units[k][0])
        return joined

    def in_block(self, i: int) -> bool:
        return any(start < i < end and block for (start, end), block in zip(self.units, self.block_units))

    def _has_contact(self, unit: tuple[int, int]) -> bool:
        start, end = unit
        return any(s < end and e > start for s, e in self.contacts)

    def _leads_in(self, unit: tuple[int, int]) -> bool:
        """A colon at the end, or a line with no sentence punctuation (a name)."""
        start, end = unit
        piece = self.text[start:end].strip()
        if not piece:
            return False
        if piece.endswith(":"):
            return True
        return self.text[end : end + 1] == "\n" and not piece.endswith(_ENDS_SENTENCE)
