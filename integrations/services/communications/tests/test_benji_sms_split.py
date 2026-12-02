"""Where a long Benji SMS reply is cut for MORE (MFB-2646).

What these pin: text that fits is untouched; a cut falls at a sentence end when one keeps
at least half the limit, else at a space; it never falls inside a link, an email, a
phone number or a navigator block, even when that means running past the limit; and
cutting the rest again and again (chained MORE) loses nothing.
"""

import re
from unittest import TestCase

from integrations.services.communications.benji_sms_split import OVERFLOW_LIMIT, split_reply

LIMIT = 100


def words(text: str) -> list[str]:
    return text.split()


def filler(length: int, word: str = "word") -> str:
    """Plain words with no sentence end, exactly `length` characters long."""
    text = " ".join([word] * (length // (len(word) + 1) + 1))
    return text[:length].rstrip() + "x" * (length - len(text[:length].rstrip()))


class FitsTest(TestCase):
    def test_text_that_fits_is_returned_whole(self) -> None:
        self.assertEqual(split_reply("  Short answer.  ", LIMIT), ("Short answer.", ""))

    def test_text_exactly_at_the_limit_fits(self) -> None:
        text = "a" * LIMIT
        self.assertEqual(split_reply(text, LIMIT), (text, ""))


class SentenceBoundaryTest(TestCase):
    def test_the_cut_is_at_the_last_sentence_end_that_fits(self) -> None:
        first = "SNAP helps with groceries for your family each month."  # 53
        second = "You can apply online today."  # 27, ends at 81
        third = "It takes about thirty minutes to finish the whole form."
        head, rest = split_reply(f"{first} {second} {third}", LIMIT)

        self.assertEqual(head, f"{first} {second}")
        self.assertEqual(rest, third)

    def test_question_and_exclamation_marks_end_sentences(self) -> None:
        text = "Do you rent or own your home, or live with family? " + "Good news! " + filler(80)
        head, _ = split_reply(text, LIMIT)
        self.assertEqual(head, "Do you rent or own your home, or live with family? Good news!")

    def test_a_closing_quote_or_bracket_stays_with_its_sentence(self) -> None:
        text = 'The form asks for "household income." (Include every job.) ' + filler(80)
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, 'The form asks for "household income." (Include every job.)')
        self.assertTrue(rest.startswith("word"))

    def test_a_line_break_is_a_boundary(self) -> None:
        text = "First, gather your pay stubs from the last month and your ID\n" + filler(80)
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, "First, gather your pay stubs from the last month and your ID")
        self.assertTrue(rest.startswith("word"))

    def test_a_period_inside_a_number_is_not_a_sentence_end(self) -> None:
        text = "The benefit is $1,234.56 a year for a family of three in your county, and it is paid " + filler(60)
        head, _ = split_reply(text, LIMIT)
        self.assertIn("$1,234.56 a year", head)

    def test_a_lone_capital_ends_a_sentence(self) -> None:
        # The only sentence end that fits: without it the cut would fall at a space.
        first = f"{filler(50)} with Medicare Part A."
        head, _ = split_reply(f"{first} {filler(80)}", LIMIT)
        self.assertEqual(head, first)

    def test_initials_and_list_markers_end_no_sentence(self) -> None:
        text = "Bring proof you have lived in the U.S. for five years, e.g. a lease, and an ID card. " + filler(80)
        head, _ = split_reply(text, LIMIT)
        self.assertEqual(head, "Bring proof you have lived in the U.S. for five years, e.g. a lease, and an ID card.")


class VeryLongSentenceTest(TestCase):
    def test_a_sentence_longer_than_the_limit_is_cut_at_a_space(self) -> None:
        text = filler(250)
        head, rest = split_reply(text, LIMIT)

        self.assertLessEqual(len(head), LIMIT)
        self.assertGreater(len(head), LIMIT - len("word "))
        self.assertEqual(words(head) + words(rest), words(text))

    def test_a_short_first_sentence_does_not_leave_a_nearly_empty_text(self) -> None:
        # The only sentence end keeps under half the limit: fill the text instead.
        text = "Yes. " + filler(250)
        head, rest = split_reply(text, LIMIT)

        self.assertGreater(len(head), LIMIT // 2)
        self.assertEqual(words(head) + words(rest), words(text))

    def test_a_sentence_end_that_keeps_half_the_limit_is_preferred_to_a_fuller_cut(self) -> None:
        first = filler(60) + "."
        text = f"{first} {filler(250)}"
        self.assertEqual(split_reply(text, LIMIT)[0], first)

    def test_one_unbroken_word_longer_than_the_limit_is_cut_at_the_limit(self) -> None:
        text = "x" * 250
        self.assertEqual(split_reply(text, LIMIT), ("x" * LIMIT, "x" * 150))


class LinkTest(TestCase):
    def test_a_link_across_the_limit_moves_whole_to_the_rest(self) -> None:
        link = "https://www.colorado.gov/pacific/cdhs/food-assistance-program-application"
        text = f"{filler(60)} {link} and more words after it."
        head, rest = split_reply(text, LIMIT)

        self.assertNotIn("https", head)
        self.assertTrue(rest.startswith(link))

    def test_a_link_ending_a_sentence_keeps_its_period_out_of_the_link(self) -> None:
        link = "https://screener.myfriendben.org/results/abc123"
        text = f"Open {link}. {filler(150)}"
        head, _ = split_reply(text, LIMIT)
        self.assertEqual(head, f"Open {link}.")

    def test_www_and_bare_domains_are_links_too(self) -> None:
        for link in ["www.peak.colorado.gov/apply-now/today", "colorado.gov/pacific/cdhs/snap-apply"]:
            with self.subTest(link=link):
                text = f"{filler(80)} {link} {filler(60)}"
                head, rest = split_reply(text, LIMIT)
                self.assertNotIn(link.split("/")[0], head)
                self.assertTrue(rest.startswith(link))

    def test_a_link_too_long_for_the_limit_is_sent_whole_past_it(self) -> None:
        link = "https://example.org/" + "a" * 150
        head, rest = split_reply(f"{link} then the rest.", LIMIT)
        self.assertEqual((head, rest), (link, "then the rest."))

    def test_a_reply_that_is_only_a_long_link_is_sent_whole(self) -> None:
        link = "https://example.org/" + "a" * 150
        self.assertEqual(split_reply(link, LIMIT), (link, ""))


class ContactDetailsTest(TestCase):
    """A sentence holding a phone number or an email is a navigator block on its own."""

    def test_a_sentence_with_a_phone_number_in_any_shape_moves_whole(self) -> None:
        for phone in ["(720) 944 3666", "+1 720 944 3666", "720.944.3666", "944-3666", "+52 55 1234 5678"]:
            with self.subTest(phone=phone):
                sentence = f"Call the county office at {phone} on any weekday morning before noon."
                text = f"{filler(60)}. {sentence} {filler(60)}"
                head, rest = split_reply(text, LIMIT)
                self.assertEqual(head, filler(60) + ".")
                self.assertTrue(rest.startswith(sentence))

    def test_a_sentence_with_an_email_moves_whole(self) -> None:
        sentence = "Write to food.help@denvergov.org with your case number and a phone number."
        text = f"{filler(60)}. {sentence} {filler(60)}"
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, filler(60) + ".")
        self.assertTrue(rest.startswith(sentence))

    def test_a_sentence_with_a_number_too_long_to_fit_is_cut_at_a_space_not_in_the_number(self) -> None:
        text = f"Call {filler(40)} at 720 944 3666 and {filler(120)}."
        head, rest = split_reply(text, LIMIT)
        self.assertLessEqual(len(head), LIMIT)
        self.assertIn("720 944 3666", head)
        self.assertEqual(words(head) + words(rest), words(text))

    def test_two_numbers_on_consecutive_lines_are_two_numbers(self) -> None:
        # A line break is never part of a number, so the cut between them stays open.
        text = f"{filler(70)}\n+1 720 944 3666\n2. Apply at the county office {filler(60)}"
        head, rest = split_reply(text, LIMIT)
        self.assertTrue(head.endswith("+1 720 944 3666"), head)
        self.assertTrue(rest.startswith("2. Apply"))


class NavigatorBlockTest(TestCase):
    def assertWhole(self, block: str, head: str, rest: str) -> None:
        self.assertTrue(block in head or block in rest, f"block was split:\nHEAD: {head!r}\nREST: {rest!r}")

    def test_a_navigator_sentence_is_never_cut_at_a_space(self) -> None:
        block = "Call Denver Human Services at (720) 944-3666 or email help@denvergov.org for help applying."
        text = f"SNAP can help. {block} {filler(80)}"
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, "SNAP can help.")
        self.assertTrue(rest.startswith(block))

    def test_a_navigator_on_lines_of_its_own_stays_together(self) -> None:
        block = "Denver Human Services\n(720) 944-3666\nhelp@denvergov.org"
        text = f"{filler(60)}.\n{block}\n{filler(60)}"
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, filler(60) + ".")
        self.assertTrue(rest.startswith(block))

    def test_a_line_leading_into_the_details_stays_with_them(self) -> None:
        block = "For help applying, call:\n(720) 944-3666"
        text = f"{filler(70)}.\n{block}\n{filler(60)}"
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, filler(70) + ".")
        self.assertTrue(rest.startswith(block))

    def test_two_sentences_of_contact_details_stay_together(self) -> None:
        block = "Call them at 720-944-3666. Or email help@denvergov.org."
        text = f"{filler(70)}. {block} {filler(60)}"
        head, rest = split_reply(text, LIMIT)
        self.assertWhole(block, head, rest)

    def test_a_sentence_before_the_details_that_does_not_lead_into_them_can_be_cut_off(self) -> None:
        text = f"{filler(70)}. You can also get help. Call 720-944-3666 today. {filler(60)}"
        head, _ = split_reply(text, LIMIT)
        self.assertEqual(head, f"{filler(70)}. You can also get help.")

    def test_a_block_longer_than_the_limit_is_cut_at_a_line_end_never_in_a_number(self) -> None:
        # It cannot go whole in any text, so the cap wins; the details stay intact.
        name = "Denver Department of Human Services, Food and Cash Assistance Division"
        text = f"{name}\n(720) 944-3666\nfood.assistance.help@denvergov.org\n{filler(60)}"
        head, rest = split_reply(text, LIMIT)
        self.assertEqual(head, f"{name}\n(720) 944-3666")
        self.assertTrue(rest.startswith("food.assistance.help@denvergov.org"))

    def test_two_navigators_can_go_in_different_texts(self) -> None:
        first = "Denver Human Services\n(720) 944-3666\nhelp@denvergov.org"
        second = "Mile High United Way\n(303) 433-8383\ninfo@unitedwaydenver.org"
        head, rest = split_reply(f"{first}\n{second}", LIMIT)
        self.assertEqual((head, rest), (first, second))

    def test_a_name_line_that_fills_the_limit_alone_is_cut_from_its_number(self) -> None:
        # Name and number cannot share one text, so the cap wins at the line end; the
        # number itself is never cut, and arrives whole in the next text.
        name = "N" * LIMIT
        head, rest = split_reply(f"{name}\n(720) 944-3666\n{filler(40)}", LIMIT)
        self.assertEqual(head, name)
        self.assertTrue(rest.startswith("(720) 944-3666"))

    def test_a_list_of_organizations_is_cut_between_them_and_every_part_fits(self) -> None:
        # One line each, name and details together: by shape they run into one block,
        # far longer than a text. Every part fits and ends on a whole line.
        lines = [f"Org {i}: (303) 555-{1000 + i}, org{i}@example.org" for i in range(30)]
        rest = "\n".join(lines)
        limit = 424
        while rest:
            head, rest = split_reply(rest, limit)
            self.assertLessEqual(len(head), limit)
            self.assertTrue(head.endswith(".org"), head[-30:])
            self.assertTrue(not rest or rest.startswith("Org "), rest[:30])

    def test_a_short_answer_before_a_long_list_does_not_go_out_alone(self) -> None:
        navigators = "\n".join(
            f"Call Org {i} at (720) 944-{3600 + i} or email help{i}@denvergov.org." for i in range(8)
        )
        head, _ = split_reply(f"Yes, you may qualify. {navigators}", 424)
        self.assertGreater(len(head), 424 // 2)
        self.assertLessEqual(len(head), 424)

    def test_one_long_link_past_overflow_limit_is_cut_at_the_limit(self) -> None:
        link = "https://example.org/" + "a" * OVERFLOW_LIMIT
        head, rest = split_reply(f"{link} and more.", LIMIT)
        self.assertEqual(len(head), LIMIT)
        self.assertTrue(rest)


class ChainedMoreTest(TestCase):
    """MORE after MORE: cutting the rest again until nothing is left."""

    REPLY = (
        "You may qualify for SNAP, which helps pay for groceries. Apply at https://peak.colorado.gov/apply. "
        "You will need pay stubs from the last 30 days, a photo ID and a bill with your address. "
        "If you want help applying, Denver Human Services can help:\n"
        "Denver Human Services\n(720) 944-3666\nhelp@denvergov.org\n"
        "They are open Monday to Friday. You may also qualify for WIC, which helps with food for "
        "children under five, and for the Child Tax Credit when you file your taxes next year. " + filler(300)
    )

    def parts(self, text: str, limit: int) -> list[str]:
        parts = []
        rest = text
        while rest:
            head, rest = split_reply(rest, limit)
            parts.append(head)
            self.assertLess(len(parts), 50, "never finishes")
        return parts

    def test_every_part_fits_and_nothing_is_lost(self) -> None:
        for limit in [100, 160, 300, 450]:
            with self.subTest(limit=limit):
                parts = self.parts(self.REPLY, limit)
                self.assertGreater(len(parts), 1)
                for part in parts:
                    self.assertLessEqual(len(part), limit)
                    self.assertEqual(part, part.strip())
                self.assertEqual(words(" ".join(parts)), words(self.REPLY))

    def test_no_part_splits_the_link_or_the_navigator(self) -> None:
        for limit in [100, 160, 300, 450]:
            with self.subTest(limit=limit):
                parts = self.parts(self.REPLY, limit)
                self.assertTrue(any("https://peak.colorado.gov/apply." in part for part in parts))
                self.assertTrue(
                    any(re.search(r"Denver Human Services\n\(720\) 944-3666\nhelp@denvergov\.org", p) for p in parts)
                )


class RandomRepliesTest(TestCase):
    """Replies built at random from the pieces Benji writes: nothing is lost, no part
    runs over the limit unless one link is too long to fit, no cut splits a number."""

    PIECES = [
        "SNAP helps with groceries.",
        "You may qualify for WIC, which helps with food for children under five and pregnant women.",
        "Apply at https://peak.colorado.gov/apply.",
        "Visit www.benefits.gov/benefit/361 to learn more.",
        "Call Denver Human Services at (720) 944-3666 or email help@denvergov.org.",
        "Denver Human Services\n(720) 944-3666\nhelp@denvergov.org",
        "For help applying, call:\n303-555-0100",
        "1. Gather your pay stubs.\n2. Bring an ID.",
        "The benefit is about $1,234.56 a year, paid on 12/01 to ZIP 80014-1234.",
        "Bring proof you live in the U.S., e.g. a lease.",
        " ".join(["word"] * 120),
        "Questions?",
    ]

    def test_random_replies(self) -> None:
        import random

        rng = random.Random(2646)
        for _ in range(500):
            text = rng.choice([" ", "\n"]).join(rng.choice(self.PIECES) for _ in range(rng.randint(2, 12)))
            limit = rng.choice([160, 300, 424])
            rest = text.strip()
            parts = []
            while rest:
                head, rest = split_reply(rest, limit)
                parts.append(head)
                self.assertLessEqual(len(head), limit, head)
            self.assertEqual(words(" ".join(parts)), words(text))
            for detail in re.findall(r"\(\d{3}\) \d{3}-\d{4}|\d{3}-\d{3}-\d{4}|\S+@\S+\.org|https://\S+", text):
                self.assertTrue(any(detail in part for part in parts), detail)
