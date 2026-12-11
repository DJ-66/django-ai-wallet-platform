"""Conservative synchronization of standalone YouTube URL lines."""

from auctions.youtube_embeds import parse_youtube_url


class MediaSynchronizationError(ValueError):
    """Media replacement requires explicit review."""


def standalone_media_url(value):
    """Recognize a standalone YouTube URL, including bare domains."""
    candidate = str(value or "").strip()

    if not candidate:
        return None

    if not candidate.startswith(("https://", "http://")):
        candidate = "https://" + candidate

    return parse_youtube_url(candidate)


def media_lines(content):
    """Return recognized standalone media lines."""
    results = []
    fence = None

    for index, line in enumerate(
        str(content or "").splitlines(keepends=True)
    ):
        stripped = line.strip()

        if fence is not None:
            if (
                stripped.startswith(fence)
                and not stripped.rstrip(fence[0])
            ):
                fence = None
            continue

        if stripped.startswith(("```", "~~~")):
            marker = stripped[0]
            length = len(stripped) - len(stripped.lstrip(marker))
            fence = marker * length
            continue

        media = standalone_media_url(line)

        if media:
            results.append((index, media))

    return results


def synchronize_media_line(
    content,
    *,
    old_media,
    new_media,
):
    """Replace one matching URL while preserving surrounding text."""
    source = str(content or "")

    matches = media_lines(source)

    if len(matches) != 1:
        raise MediaSynchronizationError(
            "Expected one standalone YouTube URL."
        )

    index, current = matches[0]

    if current["embed_url"] == new_media["embed_url"]:
        return source

    if current["embed_url"] != old_media["embed_url"]:
        raise MediaSynchronizationError(
            "Localized YouTube URL requires manual review."
        )

    lines = source.splitlines(keepends=True)
    previous = lines[index]

    leading = previous[:len(previous) - len(previous.lstrip())]
    trailing = previous[len(previous.rstrip()):]

    lines[index] = (
        leading
        + new_media["url"]
        + trailing
    )

    return "".join(lines)
