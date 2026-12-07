from django.core.management.base import BaseCommand, CommandError
from translations.models import Translation
from translations.placeholders import placeholder_diff
from django.conf import settings
from sys import stdin
import argparse
import json


def entry_errors(data: dict) -> list[str]:
    """
    Every entry needs an en-us entry: without one, add_translation would overwrite the stored
    English with "". A blank en-us value is written as given, as bulk_export writes it (many
    labels, such as optional program fields, have blank English). And every translation must keep the English text's placeholders, since the
    screener fills them by name ({phone} becomes the partner's call link). Pre-translated text skips
    the machine translation check that add_translations runs, so check it here. Empty translations
    are skipped.
    """
    errors = []
    for label, details in data.items():
        if settings.LANGUAGE_CODE not in details["langs"]:
            errors.append(f"{label} has no {settings.LANGUAGE_CODE} entry; include the English text.")
            continue
        english = details["langs"][settings.LANGUAGE_CODE][0] or ""
        for lang, (message, *_) in details["langs"].items():
            if lang == settings.LANGUAGE_CODE or not message:
                continue
            diff = placeholder_diff(english, message)
            if diff:
                missing, extra = diff
                errors.append(
                    f"{label} ({lang}) is missing placeholders {sorted(missing)} and has extra {sorted(extra)}."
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

        errors = entry_errors(data)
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
