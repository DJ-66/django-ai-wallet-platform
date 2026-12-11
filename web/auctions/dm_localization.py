"""Shared source-language detection for FANZ direct messages."""

import re
from collections import Counter

from langdetect import (
    DetectorFactory,
    LangDetectException,
    detect_langs,
)

from .post_localization import PROTECTED_TOKEN_RE

DetectorFactory.seed = 0

SUPPORTED_LANGUAGES = {"en", "es", "pt"}


def detect_dm_language(body, fallback=""):
    """Detect message language locally without external inference."""

    fallback = (fallback or "").lower().split("-")[0]

    if fallback not in SUPPORTED_LANGUAGES:
        fallback = ""

    text = PROTECTED_TOKEN_RE.sub(" ", body or "")
    text = text.strip()

    if sum(char.isalpha() for char in text) < 12:
        return fallback

    try:
        candidates = detect_langs(text)
    except LangDetectException:
        return fallback

    if not candidates:
        return fallback

    best = candidates[0]
    language = best.lang.lower().split("-")[0]

    if best.prob < 0.90:
        return fallback

    if language not in SUPPORTED_LANGUAGES:
        return ""

    return language


# Extend the existing FANZ token protection for private messages.
DM_PROTECTED_RE = re.compile(
    r"""https?://[^\s<>"']+"""
    + r"|(?<!\w)0x[0-9a-fA-F]{8,}(?!\w)"
    + "|" + PROTECTED_TOKEN_RE.pattern
    + r"|(?<!\w)\d+(?:[.,]\d+)*(?!\w)"
    + r"|[\U0001F000-\U0001FAFF\u2600-\u27BF]"
      r"[\ufe0e\ufe0f]?"
)

DM_PLACEHOLDER_RE = re.compile(
    r"FANZDMTOKEN\d+END"
)


def mask_dm_tokens(body):
    """Keep protected message values out of the inference prompt."""

    if "FANZDMTOKEN" in body:
        raise ValueError("Reserved DM placeholder in original")

    tokens = []

    def replace(match):
        placeholder = f"FANZDMTOKEN{len(tokens)}END"
        tokens.append(match.group(0))
        return placeholder

    return DM_PROTECTED_RE.sub(replace, body), tokens


def restore_dm_tokens(translated, tokens, original):
    """Reject missing, duplicate or unexpected protected placeholders."""

    expected = Counter(
        f"FANZDMTOKEN{i}END"
        for i in range(len(tokens))
    )

    actual = Counter(
        DM_PLACEHOLDER_RE.findall(translated)
    )

    if actual != expected:
        raise ValueError("DM protected placeholders changed")

    restored = DM_PLACEHOLDER_RE.sub(
        lambda match: tokens[
            int(match.group(0)[len("FANZDMTOKEN"):-3])
        ],
        translated,
    )

    if "FANZDMTOKEN" in restored:
        raise ValueError("Unexpected DM placeholder remains")

    original_tokens = Counter(
        DM_PROTECTED_RE.findall(original)
    )

    restored_tokens = Counter(
        DM_PROTECTED_RE.findall(restored)
    )

    if original_tokens != restored_tokens:
        raise ValueError("DM protected values changed")

    return restored


class DMTranslationBudget:
    """Bound uncached translation attempts within one page request."""

    def __init__(self, max_attempts=3, max_seconds=8):
        import time

        self.remaining_attempts = max_attempts
        self.deadline = time.monotonic() + max_seconds

    def remaining_seconds(self):
        import time

        return max(0, self.deadline - time.monotonic())

    def acquire(self):
        remaining = self.remaining_seconds()

        if self.remaining_attempts <= 0 or remaining <= 0:
            return 0

        self.remaining_attempts -= 1
        return remaining
