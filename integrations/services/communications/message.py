from typing import Literal
from translations.models import Translation
from screener.models import Message, Screen
import sendgrid
from sendgrid.helpers.mail import Mail, Email, To, Content
from decouple import config
from django.conf import settings
from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client
from django.utils import timezone
from configuration.white_labels import white_label_config

# Twilio errors that say the recipient's number can't take a text from us: invalid,
# unreachable, not a mobile (a landline), or a number that replied STOP. Retrying the
# same number won't help. Errors that can be about our own account or sender stay
# unexpected errors, so they reach Sentry: auth, the From number, rate limiting,
# Twilio being down, and also 21407 (often our From number lacking SMS), 21408 (a
# region our account hasn't enabled) and 21612 (a To/From combination Twilio can't
# route, which can be our sender).
# https://www.twilio.com/docs/api/errors
UNTEXTABLE_NUMBER_CODES = frozenset(
    {
        21211,  # Invalid 'To' phone number
        21214,  # 'To' phone number cannot be reached
        21217,  # Phone number does not appear to be valid
        21610,  # The number replied STOP (unsubscribed)
        21614,  # 'To' number is not a valid mobile number
    }
)


class UntextableNumber(Exception):
    """Twilio refused a text because of the recipient's number (`UNTEXTABLE_NUMBER_CODES`).

    Carries Twilio's error code and never the number: Twilio's own message quotes it.
    """

    def __init__(self, code: int) -> None:
        super().__init__(f"Twilio refused the number (error {code})")
        self.code = code


class MessageUser:
    front_end_domain: str = str(config("FRONTEND_DOMAIN", default="http://localhost:3000"))

    cell_account_sid: str = str(config("TWILIO_SID", default=""))
    cell_auth_token: str = str(config("TWILIO_TOKEN", default=""))
    cell_from_phone_number: str = str(config("TWILIO_PHONE_NUMBER", default=""))

    email_from: str = str(config("EMAIL_FROM", default=""))
    email_api_key: str = str(config("SENDGRID", default=""))

    def __init__(self, screen: Screen, lang: str) -> None:
        self.screen = screen
        self.lang = lang

    def should_send(self) -> bool:
        if settings.DEBUG:
            return False

        if self.screen.is_test_data:
            return False

        return True

    def email(self, email: str, send_tests=False):
        if not self.should_send() and not send_tests:
            return

        sg = self._email_client()
        from_name = self._from_name()
        if from_name:
            from_email = Email(self.email_from, from_name)
        else:
            from_email = Email(self.email_from)
        to_email = To(email)  # Change to your recipient
        subject = self._email_subject()
        content = Content("text/html", self._email_body())
        mail = Mail(from_email, to_email, subject, content)

        sg.client.mail.send.post(request_body=mail.get())

        self.log("emailScreen")

    def _email_client(self):
        return sendgrid.SendGridAPIClient(api_key=self.email_api_key)

    def _email_subject(self):
        return self._get_text("subject")

    def _email_body(self):
        words = self._get_text("body") or ""
        url = self._generate_link()

        return words + f' <a href="{url}">{url}</a>'

    def text(self, cell: str, send_tests=False):
        if self.send_text(cell, send_tests=send_tests):
            self.log("textScreen")

    def send_text(self, cell: str, send_tests: bool = False) -> bool:
        """Send the results text through Twilio, without logging it; True if sent.

        Applies the same guard as `text`: nothing is sent in DEBUG or for a test
        screen unless `send_tests`. Separate from `text` so a caller can act on
        Twilio's acceptance before the database writes in `log`, which can fail after
        the text has already gone.

        Raises `UntextableNumber` when Twilio refuses the number itself; any other
        Twilio error propagates unchanged.
        """
        if not self.should_send() and not send_tests:
            return False

        try:
            self._cell_client().messages.create(
                from_=self.cell_from_phone_number,
                body=self._text_body(),
                to=cell,
            )
        except TwilioRestException as e:
            if e.code not in UNTEXTABLE_NUMBER_CODES:
                raise
            # `from None`: the Twilio error's message quotes the number.
            raise UntextableNumber(e.code) from None
        return True

    def _text_body(self):
        return self.text_body()

    def text_body(self) -> str:
        """The results text: the white label's words, then the results link. The Benji
        SMS on-ramp sends it too, so both texts start the same way."""
        words = self._get_text("body") or ""
        url = self._generate_link()

        return f"{words} {url}"

    def _get_text(self, field: Literal["subject", "body", "from_name"]):
        wl_config = white_label_config.get(self.screen.white_label.code) or white_label_config.get("_default")
        comm_config = (getattr(wl_config, "communications", {}) or {}).get("save_results", {}).get(field)

        if comm_config is None:
            return ""

        if isinstance(comm_config, dict) and "_label" in comm_config:
            try:
                trans = Translation.objects.get(label=comm_config["_label"]).get_lang(self.lang)
                if trans and trans.text:
                    return trans.text
            except (Translation.DoesNotExist, AttributeError):
                pass
            return comm_config.get("_default_message", "")

        return str(comm_config)

    def _from_name(self):
        return self._get_text("from_name")

    def _cell_client(self):
        return Client(self.cell_account_sid, self.cell_auth_token)

    def _generate_link(self):
        return f"{self.front_end_domain}/{self.screen.white_label.code}/{self.screen.uuid}/results/benefits"

    def log(self, type: Literal["emailScreen", "textScreen"]):
        self.screen.last_email_request_date = timezone.now()
        self.screen.save()

        Message.objects.create(
            type=type,
            screen=self.screen,
        )
