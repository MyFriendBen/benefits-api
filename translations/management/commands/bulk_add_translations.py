from collections import Counter
from django.core.management.base import BaseCommand, CommandError
from integrations.clients.google_translate import _ICU_RE, _PLACEHOLDER_RE
from translations.models import Translation
from django.conf import settings
from sys import stdin
import argparse
import json


def _placeholders(message: str) -> Counter:
    # "{ phone }" and "{phone}" are the same placeholder; "{ph one}" is a different one.
    return Counter("{" + match[1:-1].strip() + "}" for match in _PLACEHOLDER_RE.findall(message))


def placeholder_errors(data: dict) -> list[str]:
    """
    Every translation must keep its English text's placeholders, since the screener fills them
    by name ({phone} becomes the partner's call link). Pre-translated text skips the machine
    translation check that add_translations runs, so check it here. Empty translations and
    plural/select messages, whose forms differ by language, are skipped.
    """
    errors = []
    for label, details in data.items():
        english = details["langs"].get(settings.LANGUAGE_CODE, [""])[0] or ""
        if _ICU_RE.search(english):
            continue
        expected = _placeholders(english)
        for lang, (message, *_) in details["langs"].items():
            if lang == settings.LANGUAGE_CODE or not message or _ICU_RE.search(message):
                continue
            actual = _placeholders(message)
            if actual != expected:
                errors.append(
                    f"{label} ({lang}) has placeholders {sorted(actual.elements())}, "
                    f"but the English text has {sorted(expected.elements())}."
                )
    return errors


class Command(BaseCommand):
    help = "Add translation label records from a JSON file."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "data",
            nargs="?",
            type=argparse.FileType("r", encoding="utf-8"),
            default=stdin,
        )

    def handle(self, *args, **options) -> None:
        data = json.load(options["data"])

        errors = placeholder_errors(data)
        if errors:
            raise CommandError("Nothing was added.\n" + "\n".join(errors))

        for label, details in data.items():
            translation = Translation.objects.add_translation(
                label,
                details["langs"].get(settings.LANGUAGE_CODE, ["", False])[0],
                active=details["active"],
                no_auto=details["no_auto"],
            )

            for lang, message in details["langs"].items():
                Translation.objects.edit_translation_by_id(translation.id, lang, message[0], manual=message[1])

        self.stdout.write(self.style.SUCCESS("Successfully added translations."))
