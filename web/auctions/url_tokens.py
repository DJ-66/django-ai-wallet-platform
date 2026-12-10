"""Shared recognition of user-entered web URLs."""

import re

BARE_DOMAIN_PATTERN = (
    r"(?<![\w@=/:.\-])"
    r"(?![^\s<>\"\x27]*@)"
    r"(?![A-Za-z0-9-]+www\.)"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}"
    r"(?::[0-9]{1,5})?"
    r"(?:[/?#][^\s<>\"']*)?"
    r"(?![\w@:\-]|\.[\w.\-])"
)

BARE_DOMAIN_RE = re.compile(
    BARE_DOMAIN_PATTERN,
    re.IGNORECASE,
)


WEB_URL_TOKEN_RE = re.compile(
    r"https?://[^\s<>\"']+",
    re.IGNORECASE,
)


def exclude_url_tokens(value):
    """Exclude web URLs from hashtag extraction."""
    source = str(value or "")
    source = WEB_URL_TOKEN_RE.sub(" ", source)
    return BARE_DOMAIN_RE.sub(" ", source)
