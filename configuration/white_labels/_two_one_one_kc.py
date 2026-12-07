from typing import Any

# 2-1-1 Kansas, 2-1-1 Missouri and United Way of Greater Kansas City share one partner page design,
# copied from today's page: a "Dial 2-1-1" panel, then the state's about text and disclaimer. The
# panel reuses 2-1-1 Colorado's labels, as today's page does, which are already translated.
HELP_PANEL = {
    "heading": {
        "id": "footer-header",
        "defaultMessage": "Not finding what you are looking for? Try these other ways to get help:",
    },
    "items": [
        {
            "type": "phone",
            "label": {"id": "footer-dial-text", "defaultMessage": "Dial"},
            "text": {"id": "partnerInfo.211kc.dial", "defaultMessage": "Dial {dial211}"},
            "links": {"dial211": {"tel": "2-1-1"}},
        },
    ],
}


def partner_info(about: dict[str, str], disclaimer: dict[str, str]) -> dict[str, Any]:
    """The partner information section for one state's page, given its about text and disclaimer."""
    return {
        "helpPanel": HELP_PANEL,
        "blocks": [{"type": "text", "text": about}, {"type": "text", "text": disclaimer}],
    }
