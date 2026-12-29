"""Explorer URLs for independently verified receipt identifiers."""

import re
from urllib.parse import urlsplit


def explorer_links(base_url, txid, block_hash):

    base = urlsplit(base_url)

    if (
        base.scheme != "https"
        or not base.hostname
        or base.username is not None
        or base.password is not None
        or base.query
        or base.fragment
    ):
        raise ValueError("Invalid configured explorer base")

    for value in (txid, block_hash):
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[0-9a-f]{64}", value)
        ):
            raise ValueError("Invalid Bitcoin identifier")

    root = base_url.rstrip("/")

    return {
        "transaction_url": f"{root}/tx/{txid}",
        "block_url": f"{root}/block/{block_hash}",
    }
