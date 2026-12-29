"""Offline verification of independently signed lab endpoint approvals.

This module does not discover credentials, load key files, create
signatures, resolve DNS, open sockets, or activate production transports.

Successful verification supplies the already existing endpoint policy
with independently authenticated bindings.

Callers must obtain a fresh verification before using an approval.
No persistent approval cache, scheduler, or live transport wiring is
implemented here.
"""

import ipaddress
import json
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PublicKey,
)

from django.conf import settings

from .btc_forever_endpoint_policy import ReadOnlyEndpointPolicy


class SignedEndpointApprovalError(ValueError):
    """Sanitized approval rejection."""


PURPOSE = "fanz-btc-forever-readonly-endpoints-v1"
SCOPE = "disconnected-lab"

MAX_MANIFEST_BYTES = 16384
MAX_VALIDITY_SECONDS = 86400
MAX_REVISION = 2**63 - 1

LAB_NETWORK = ipaddress.ip_network("10.253.0.0/16")

ROLES = frozenset({
    "publisher",
    "btc",
    "doge",
    "btcpay",
    "sui",
})

MANIFEST_FIELDS = frozenset({
    "schema",
    "purpose",
    "scope",
    "revision",
    "valid_from",
    "expires_at",
    "bindings",
})

BINDING_FIELDS = frozenset({
    "hostname",
    "ipv4",
    "port",
})


def reject():
    raise SignedEndpointApprovalError(
        "Signed endpoint approval rejected"
    )


def require(condition):
    if not condition:
        reject()


def enabled():
    return (
        getattr(
            settings,
            "BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED",
            False,
        )
        is True
    )


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        require(key not in result)
        result[key] = value

    return result


def reject_constant(_value):
    reject()


def canonical_manifest_bytes(value):
    """Define the exact canonical signed JSON representation."""

    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")

    except (
        TypeError,
        ValueError,
        UnicodeError,
        RecursionError,
    ):
        reject()


def parse_manifest(raw):
    require(type(raw) is bytes)
    require(0 < len(raw) <= MAX_MANIFEST_BYTES)

    try:
        value = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )

    except (
        ValueError,
        UnicodeError,
        RecursionError,
    ):
        reject()

    require(type(value) is dict)
    require(set(value) == MANIFEST_FIELDS)

    require(canonical_manifest_bytes(value) == raw)

    return value


def validate_bindings(bindings):
    require(type(bindings) is dict)
    require(set(bindings) == ROLES)

    snapshot = {}

    for role in sorted(ROLES):
        binding = bindings[role]

        require(type(binding) is dict)
        require(set(binding) == BINDING_FIELDS)

        hostname = binding["hostname"]
        address = binding["ipv4"]
        port = binding["port"]

        require(type(hostname) is str)
        require(0 < len(hostname) <= 253)

        require(type(address) is str)
        require(type(port) is int)
        require(1 <= port <= 65535)

        try:
            parsed = ipaddress.IPv4Address(address)

        except (TypeError, ValueError):
            reject()

        require(str(parsed) == address)

        # This iteration is intentionally restricted to
        # the established disposable qualification range.
        require(parsed in LAB_NETWORK)

        snapshot[role] = {
            "hostname": hostname,
            "ipv4": address,
            "port": port,
        }

    return snapshot


def verify_signed_endpoint_approval(
    *,
    manifest_bytes,
    signature,
    trusted_public_key,
    expected_revision,
    requested_bindings,
):
    """Verify a detached Ed25519 signature and exact endpoint approval.

    The public key and expected revision must originate independently
    from the signed document and requested endpoint configuration.

    The trusted revision is exact, not merely a lower bound.
    This prevents accepting another signed revision implicitly.

    A fresh wall-clock validity check runs on every invocation.

    Verification is limited to disconnected lab approvals.
    It does not authorize a live endpoint or a financial operation.
    """

    require(enabled())

    require(type(trusted_public_key) is bytes)
    require(len(trusted_public_key) == 32)

    require(type(signature) is bytes)
    require(len(signature) == 64)

    require(type(expected_revision) is int)
    require(1 <= expected_revision <= MAX_REVISION)

    require(type(manifest_bytes) is bytes)
    require(0 < len(manifest_bytes) <= MAX_MANIFEST_BYTES)

    try:
        key = Ed25519PublicKey.from_public_bytes(
            trusted_public_key
        )

        key.verify(signature, manifest_bytes)

    except (
        InvalidSignature,
        TypeError,
        ValueError,
    ):
        reject()

    manifest = parse_manifest(manifest_bytes)

    require(type(manifest["schema"]) is int)
    require(manifest["schema"] == 1)

    require(manifest["purpose"] == PURPOSE)
    require(manifest["scope"] == SCOPE)

    revision = manifest["revision"]

    require(type(revision) is int)
    require(revision == expected_revision)

    valid_from = manifest["valid_from"]
    expires_at = manifest["expires_at"]

    require(type(valid_from) is int)
    require(type(expires_at) is int)

    require(0 <= valid_from < expires_at <= MAX_REVISION)

    require(
        expires_at - valid_from <= MAX_VALIDITY_SECONDS
    )

    now = time.time()

    require(valid_from <= now < expires_at)

    approved = validate_bindings(manifest["bindings"])
    requested = validate_bindings(requested_bindings)

    require(approved == requested)

    # Preserve existing endpoint validation, independent gates,
    # role separation, canonical hostname checks, and pin checks.
    try:
        policy = ReadOnlyEndpointPolicy(
            approved_bindings=approved,
            requested_bindings=requested,
        )

    except Exception:
        raise SignedEndpointApprovalError(
            "Signed endpoint approval rejected"
        ) from None

    # Recheck the independent approval gate and validity before
    # returning the policy. No cached authorization is retained.
    require(enabled())
    require(valid_from <= time.time() < expires_at)

    return policy
