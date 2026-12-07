"""Where a long Benji SMS reply is cut into texts (MFB-2646).

Design: MFB-1916 proposal v3, decision 6. Pure: text in, texts out, with no database,
settings or logging. The turn (benji_sms_turn.py) picks the limit and sends every text,
one after another.

WHERE THE CUT GOES, in order of preference:
1. Text that fits is returned whole.
2. The last sentence end that fits: ".", "!" or "?" (with any closing quote or bracket)
   before a space, or a line break; not a list marker ("2.") or dotted initials
   ("U.S."). Taken only if it keeps at least half the limit, so a short first sentence
   followed by a long one does not leave a nearly empty text. (The exception: a
   navigator block that fits in a text but not after the sentence before it moves whole
   to the next text, and the sentence goes alone.)
3. Otherwise the last space that fits, so a very long sentence still fills the text.
4. Never inside a link, an email address or a phone number, and never inside a
   navigator block (below) that fits in the limit. A block longer than the limit
   cannot go whole whatever the cut, so it is cut like any other text, at a sentence or
   line end inside it where one fits: the cut still never splits a number or an address.
5. The head runs past the limit only for one link (or number, or address) too long to
   fit, up to OVERFLOW_LIMIT, so it arrives whole. Past that, or for a run of characters
   with no space and nothing protected about it, the text is cut at the limit.

A NAVIGATOR BLOCK is a help-to-apply organization's contact details as the model writes
them: its name, phone and email in one sentence ("Call Denver Human Services at
(720) 944-3666 or email ..."), or on lines of their own. The SMS prompt (MFB-2443) fixes
no layout, so a block is recognized by shape. Every sentence or line holding a phone
number or an email address belongs to one, and so does the sentence or line just
before it when that one holds contact details too, or leads into them: it ends with a
colon, or ends its line with no sentence punctuation (a name on its own line). A cut
between two such pieces would put an organization's name in one text and its number in
the next. Lines of several organizations' details run together into one block by this
rule; such a block is usually longer than the limit, and then rule 4 cuts it between
lines.
"""

import re
from functools import cached_property

# The longest text allowed, for one link too long to fit the limit. Links in Benji's
# context are at most 500 characters (screener.assistant.MAX_URL_LEN); Twilio takes 1,600.
OVERFLOW_LIMIT = 600

# A link: a scheme or "www." up to the next space, or a bare domain on the endings
# Benji's links use. Kept in step with the contact-shaped pattern in programs/models.py.
_LINK = re.compile(
    r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:org|com|gov|net|us|edu|info)\b(?:/\S*)?",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A US number (10 digits, or 7, with or without separators) or an international one
# written with a leading + (up to 15 digits). The shapes of programs/models.py's, but a
# separator is one space, dot, dash or bracket, never a line break: two numbers on
# consecutive lines are two numbers.
_PHONE = re.compile(
    r"(?<!\d)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\d)"
    r"|(?<!\d)\d{3}[ .-]?\d{4}(?!\d)"
    r"|\+\d(?:[ ().-]?\d){6,14}(?!\d)"
)
# Sentence punctuation after a link is the sentence's, not the link's.
_LINK_TRAILING = ".,;:!?)]}'\""
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s)")
_SPACE = re.compile(r"\s+")
_ENDS_SENTENCE = (".", "!", "?")


def split_all(text: str, limit: int) -> list[str]:
    """`text` as the texts it goes out in, in order, each cut where `split_reply` says.
    Nothing is lost but the spaces at each cut."""
    parts = []
    rest = text.strip()
    while rest:
        head, rest = split_reply(rest, limit)
        parts.append(head)
    return parts


def split_reply(text: str, limit: int) -> tuple[str, str]:
    """Split `text` into what fits in `limit` characters and the rest.

    Both parts are stripped. `rest` is "" when everything fits. The head runs past
    `limit` only to keep one link, number or address whole (module docstring, rule 5).
    """
    text = text.strip()
    if len(text) <= limit:
        return text, ""
    cut = _Layout(text, limit).cut()
    return text[:cut].rstrip(), text[cut:].lstrip()


class _Layout:
    """The places `text` may be cut for a head of at most `limit`, and the places it
    may not."""

    def __init__(self, text: str, limit: int) -> None:
        self.text = text
        self.limit = limit

    def cut(self) -> int:
        limit = self.limit
        sentence = max((i for i in self.boundaries if i <= limit and self.allowed(i)), default=0)
        if sentence >= limit // 2:
            return sentence
        word = max((i for i in self.spaces if i <= limit and self.allowed(i)), default=0)
        best = max(sentence, word)
        if best:
            return best
        if not self.in_token(limit):
            # One unbroken run of characters, nothing protected about it.
            return limit
        # One link, number or address runs past the limit: let it finish.
        later = [i for i in sorted({*self.boundaries, *self.spaces}) if i > limit and self.allowed(i)]
        later.append(len(self.text))
        return later[0] if later[0] <= OVERFLOW_LIMIT else limit

    def allowed(self, i: int) -> bool:
        """Whether a cut may go at `i`, a sentence end, line break or space."""
        if self.in_token(i):
            return False
        return not any(start < i < end for start, end in self.kept_blocks)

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
        return spans + self.contacts

    @cached_property
    def contacts(self) -> list[tuple[int, int]]:
        """Spans of emails and phone numbers: what makes a sentence part of a navigator block."""
        return [m.span() for m in _EMAIL.finditer(self.text)] + [m.span() for m in _PHONE.finditer(self.text)]

    @cached_property
    def boundaries(self) -> list[int]:
        """Sentence ends and line breaks, as cut positions (the head ends there)."""
        ends = {m.end() for m in _SENTENCE_END.finditer(self.text) if not self._not_a_sentence_end(m.start())}
        breaks = {i for i, char in enumerate(self.text) if char == "\n"}
        return sorted(i for i in ends | breaks if 0 < i < len(self.text))

    @cached_property
    def spaces(self) -> list[int]:
        return [m.start() for m in _SPACE.finditer(self.text) if m.start() > 0]

    @cached_property
    def units(self) -> list[tuple[int, int]]:
        """The text in sentences and lines: the spans between boundaries."""
        edges = [0, *self.boundaries, len(self.text)]
        return list(zip(edges, edges[1:]))

    @cached_property
    def blocks(self) -> list[tuple[int, int]]:
        """Spans of navigator blocks: runs of units with contact details, each joined to
        the one before when that one has some too or leads into them."""
        has_contact = [self._has_contact(unit) for unit in self.units]
        blocks: list[tuple[int, int]] = []
        for k, (start, end) in enumerate(self.units):
            if not has_contact[k]:
                continue
            previous = self.units[k - 1] if k else None
            joins = previous is not None and (has_contact[k - 1] or self._leads_in(previous))
            if joins and blocks and blocks[-1][1] == start:
                blocks[-1] = (blocks[-1][0], end)
            elif joins and previous is not None:
                blocks.append((previous[0], end))
            else:
                blocks.append((start, end))
        return blocks

    @cached_property
    def kept_blocks(self) -> list[tuple[int, int]]:
        """The blocks that can go whole: those that fit in the limit."""
        return [(start, end) for start, end in self.blocks if len(self.text[start:end].strip()) <= self.limit]

    def _not_a_sentence_end(self, dot: int) -> bool:
        """A list marker ("2. Apply") or the end of dotted initials ("e.g.", "U.S."): a
        period that ends no sentence. A lone capital ends one ("Medicare Part A.")."""
        line = self.text[self.text.rfind("\n", 0, dot) + 1 : dot].strip()
        if line.isdigit():
            return True
        return dot >= 2 and self.text[dot - 1].isalpha() and self.text[dot - 2] == "."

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
