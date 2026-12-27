#!/usr/bin/env python3

"""Generate the new fixed-supply Bakery package for an immutable order."""

import argparse
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

SUI_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = SUI_ROOT / "templates/fanz_bakery_coin"

DECIMALS = 6
GENESIS_SUPPLY_BASE_UNITS = 21_000_000_000_000


def generate(*, order_id, name, symbol, description,
             icon_url, recipient_address, output_root):

    identity = uuid.UUID(str(order_id)).hex

    name = name.strip()
    symbol = symbol.strip().upper()
    description = description.strip()
    recipient = recipient_address.strip().lower()

    if not 1 <= len(name) <= 64:
        raise ValueError("Invalid coin name")

    if not re.fullmatch(r"[A-Z0-9]{1,16}", symbol):
        raise ValueError("Invalid coin symbol")

    if len(description.encode("utf-8")) > 1024:
        raise ValueError("Description too long")

    parsed = urlsplit(icon_url)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or len(icon_url.encode("utf-8")) > 512
    ):
        raise ValueError("Invalid HTTPS coin artwork URL")

    if not re.fullmatch(r"0x[0-9a-f]{64}", recipient):
        raise ValueError("Invalid Sui receiving address")

    if int(recipient, 16) == 0:
        raise ValueError("Zero receiving address is forbidden")

    package = f"fanz_bakery_{identity}"
    module = f"coin_{identity}"

    mapping = {
        "__PACKAGE_NAME__": package,
        "__MODULE_NAME__": module,
        "__COIN_TYPE__": module.upper(),
        "__RECIPIENT_ADDRESS__": recipient,
        "__NAME_HEX__": name.encode("utf-8").hex(),
        "__SYMBOL_HEX__": symbol.encode("utf-8").hex(),
        "__DESCRIPTION_HEX__": description.encode("utf-8").hex(),
        "__ICON_URL_HEX__": icon_url.encode("utf-8").hex(),
    }

    source = (TEMPLATE / "creator_coin.move.template").read_text()
    manifest = (TEMPLATE / "Move.toml.template").read_text()

    for key, value in mapping.items():
        source = source.replace(key, value)
        manifest = manifest.replace(key, value)

    if re.search(r"__[A-Z_]+__", source + manifest):
        raise ValueError("Unresolved template placeholder")

    output = Path(output_root) / package
    output.mkdir(parents=True, exist_ok=False)
    (output / "sources").mkdir()

    (output / "Move.toml").write_text(manifest)
    (output / "sources" / f"{module}.move").write_text(source)

    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--description", default="")
    parser.add_argument("--icon-url", required=True)
    parser.add_argument("--recipient-address", required=True)
    parser.add_argument("--output-root", required=True)
    args = parser.parse_args()

    print(generate(**vars(args)))


if __name__ == "__main__":
    main()
