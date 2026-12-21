"""Deterministic shuffled personality rotation for public AutoPoster."""

from hashlib import sha256

from auctions.ai_services.autopost_suffixes import PERSONALITIES


PERSONALITY_MARKERS = {
    "flirty": "💋",
    "snarky": "🙄",
    "savage": "🔥",
    "dominatrix": "👑",
    "friendly": "🌿",
}


def select_public_personality(*, account_id, sequence, configured):
    """Resolve a concrete personality once per reservation slot."""

    if configured in PERSONALITIES:
        return configured

    if configured != "random":
        raise ValueError("Unknown public AutoPost personality.")

    if sequence < 1:
        raise ValueError("Publication sequence must be positive.")

    count = len(PERSONALITIES)
    cycle, position = divmod(sequence - 1, count)

    ordered = sorted(
        PERSONALITIES,
        key=lambda personality: sha256(
            (
                f"fanz-public-personality-v1|"
                f"{account_id}|{cycle}|{personality}"
            ).encode("utf-8")
        ).digest(),
    )

    return ordered[position]


def mark_public_personality(*, personality, translations):
    """Use the same identifying emoji in every language."""

    marker = PERSONALITY_MARKERS[personality]

    return {
        language: f"{marker} {content}"
        for language, content in translations.items()
    }
