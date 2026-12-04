"""Presentation-only YouTube URL recognition."""

import re
from urllib.parse import parse_qs, urlsplit

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{10,128}")

HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
}


def parse_youtube_url(value):
    """Return canonical player data, or None."""

    if not isinstance(value, str) or len(value) > 2048:
        return None

    if any(ord(c) <= 32 or ord(c) == 127 for c in value):
        return None

    if "\\" in value:
        return None

    try:
        url = urlsplit(value)

        if (
            url.scheme != "https"
            or url.netloc.lower() not in HOSTS
            or url.username is not None
            or url.password is not None
            or url.port is not None
        ):
            return None

        query = parse_qs(
            url.query,
            keep_blank_values=True,
            max_num_fields=32,
        )

    except ValueError:
        return None

    video_id = None
    playlist_id = None

    def single_parameter(name):
        values = query.get(name, [])
        return values[0] if len(values) == 1 else None

    if url.hostname == "youtu.be":
        video_id = url.path.removeprefix("/")

    elif url.path == "/watch":
        video_id = single_parameter("v")

    elif url.path.startswith("/shorts/"):
        video_id = url.path.removeprefix("/shorts/")

    elif url.path == "/playlist":
        playlist_id = single_parameter("list")

    # Preserve playlist context for watch and short video URLs.
    selected_list = single_parameter("list")

    if (
        video_id
        and VIDEO_ID.fullmatch(video_id)
        and selected_list
        and PLAYLIST_ID.fullmatch(selected_list)
    ):
        return {
            "kind": "playlist",
            "id": selected_list,
            "url": (
                "https://www.youtube.com/watch?v="
                + video_id
                + "&list="
                + selected_list
            ),
            "embed_url": (
                "https://www.youtube-nocookie.com/embed/"
                + video_id
                + "?listType=playlist&list="
                + selected_list
                + "&autoplay=0&playsinline=1"
            ),
        }

    if video_id and VIDEO_ID.fullmatch(video_id):
        return {
            "kind": "video",
            "id": video_id,
            "url": (
                "https://www.youtube.com/watch?v="
                + video_id
            ),
            "embed_url": (
                "https://www.youtube-nocookie.com/embed/"
                + video_id
                + "?autoplay=0&playsinline=1"
            ),
        }

    if playlist_id and PLAYLIST_ID.fullmatch(playlist_id):
        return {
            "kind": "playlist",
            "id": playlist_id,
            "url": (
                "https://www.youtube.com/playlist?list="
                + playlist_id
            ),
            "embed_url": (
                "https://www.youtube-nocookie.com/embed"
                "?listType=playlist&list="
                + playlist_id
                + "&autoplay=0&playsinline=1"
            ),
        }

    return None
