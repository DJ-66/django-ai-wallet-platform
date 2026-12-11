"""Shared source-language detection for FANZ direct messages."""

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
