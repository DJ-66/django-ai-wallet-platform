"""Balanced randomized media rotation for continuous AutoPost."""

from hashlib import sha256
from random import Random


def choose_public_media_id(
    *,
    eligible_ids,
    publication_counts,
    previous_id,
    publication_key,
):
    """Prefer least-used eligible media and avoid consecutive repeats."""

    candidates = sorted(set(eligible_ids))

    if not candidates:
        raise ValueError("No eligible AutoPost images available.")

    if len(candidates) > 1 and previous_id in candidates:
        candidates.remove(previous_id)

    least_used = min(
        publication_counts.get(media_id, 0)
        for media_id in candidates
    )

    preferred = [
        media_id for media_id in candidates
        if publication_counts.get(media_id, 0) == least_used
    ]

    seed = sha256(publication_key.encode("utf-8")).digest()

    return Random(seed).choice(preferred)
