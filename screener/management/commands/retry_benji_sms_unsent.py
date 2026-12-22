"""Queue again the Benji SMS replies stored but never sent (MFB-2648). Run every 10
minutes by Heroku Scheduler.

A reply stored with no outbound SID is retryable, never lost (MFB-1916 proposal v3,
decision 5). The rules, and what is left alone, are in
integrations/services/communications/benji_sms_unsent.py. Prints one summary line, which
says so when outbound SMS is off: then nothing is queued.
"""

from typing import Any

from django.core.management.base import BaseCommand

from integrations.services.communications.benji_sms import outbound_enabled
from integrations.services.communications.benji_sms_unsent import retry_unsent


class Command(BaseCommand):
    help = "Queue the turn again for every Benji SMS reply stored but never sent in full."

    def handle(self, *args: Any, **options: Any) -> None:
        queued = retry_unsent()
        note = "" if outbound_enabled() else " (outbound SMS is off)"
        self.stdout.write(f"Benji SMS unsent retry: {queued} queued{note}.")
