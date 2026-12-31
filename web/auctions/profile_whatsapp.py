"""Safe WhatsApp links for public FANZ profiles."""

import re
from urllib.parse import urlsplit


def whatsapp_profile_url(value):
    """Return an approved WhatsApp HTTPS URL or an empty string."""
    if not isinstance(value, str):
        return ""

    value = value.strip()

    if not value or len(value) > 255:
        return ""

    # Preserve international telephone-number support.
    if re.fullmatch(r"\+?[0-9 ().-]+", value):
        digits = re.sub(r"[^0-9]", "", value)

        if 1 <= len(digits) <= 15:
            return "https://wa.me/" + digits

        return ""

    # Reject ambiguous URL parsing and unsafe characters.
    if any(
        char.isspace() or ord(char) < 32 or ord(char) == 127
        for char in value
    ) or "\\" in value:
        return ""

    try:
        parts = urlsplit(value)
    except ValueError:
        return ""

    if parts.scheme.lower() != "https" or parts.fragment:
        return ""

    host = parts.netloc.lower()

    if host == "chat.whatsapp.com":
        if re.fullmatch(r"/[A-Za-z0-9_-]+/?", parts.path):
            return value

    if host == "wa.me":
        if re.fullmatch(r"/[0-9]{1,15}/?", parts.path):
            return value

    return ""
