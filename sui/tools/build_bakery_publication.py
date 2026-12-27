#!/usr/bin/env python3

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--compiler-sha256", required=True)
    parser.add_argument("--compiler-home", required=True, type=Path)
    args = parser.parse_args()

    request = json.loads(args.request.read_text())
    supplied = request.pop("request_sha256")
    computed = sha(json.dumps(
        request, sort_keys=True, separators=(",", ":")
    ).encode())

    assert supplied == computed, "Publication request checksum mismatch"

    request["request_sha256"] = supplied

    assert request["schema"] == "fanz-bakery-publication-request-v1"
    assert request["policy"] == "bakery-v2"
    assert request["supply_base_units"] == "21000000000000"
    assert request["decimals"] == 6
    assert request["network"] == "mainnet"
    assert request["chain"] == "sui"

    compiler = args.compiler.resolve()
    compiler_hash = sha(compiler.read_bytes())

    assert compiler_hash == args.compiler_sha256

    home = args.compiler_home.resolve()
    assert home != Path.home().resolve(), "Use an isolated compiler home"

    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }

    version = subprocess.check_output(
        [str(compiler), "--version"], env=env, text=True,
    ).strip()

    root = args.output_root.resolve()
    root.mkdir(mode=0o700, exist_ok=False)

    tools = Path(__file__).resolve().parent

    subprocess.run([
        sys.executable, str(tools / "generate_bakery_coin.py"),
        "--order-id", request["order_id"],
        "--name", request["name"],
        "--symbol", request["symbol"],
        "--description", request["description"],
        "--icon-url", request["icon_url"],
        "--recipient-address", request["recipient_address"],
        "--output-root", str(root),
    ], check=True)

    packages = list(root.glob("*/Move.toml"))
    assert len(packages) == 1

    package = packages[0].parent

    subprocess.run([
        sys.executable, str(tools / "validate_creator_coin.py"),
        str(package), "--policy", "bakery-v2",
    ], check=True)

    subprocess.run([
        str(compiler), "move", "build",
        "--path", str(package),
        "--build-env", "mainnet",
    ], env=env, stdin=subprocess.DEVNULL, check=True)

    artifact_file = root / "artifact.json"

    subprocess.run([
        sys.executable, str(tools / "build_creator_publication.py"),
        str(package),
        "--publication-key", request["publication_key"],
        "--network", "mainnet",
        "--recipient-address", request["recipient_address"],
        "--output", str(artifact_file),
    ], check=True)

    artifact = json.loads(artifact_file.read_text())
    source_path = package / "sources" / (request["module_name"] + ".move")
    source = source_path.read_text()

    assert sha(source.encode()) == artifact["source_sha256"]

    bundle = {
        "request": request,
        "artifact": artifact,
        "source": source,
        "compiler": {
            "version": version,
            "sha256": compiler_hash,
        },
    }

    output = root / "publication-bundle.json"
    output.write_text(json.dumps(bundle, sort_keys=True, indent=2) + "\n")

    print("PUBLICATION BUNDLE:", output)
    print("Blockchain broadcasts: NONE")


if __name__ == "__main__":
    main()
