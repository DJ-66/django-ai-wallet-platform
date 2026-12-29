"""Offline endpoint configuration policy for read-only services.

This module never resolves DNS, opens a socket, constructs an
HTTP client, obtains credentials, or authorizes funds movement.

The deployment boundary must independently provide trusted
approved bindings. Matching configuration is not itself live
production authorization.

V1 deliberately accepts only canonical IPv4 destination pins
and explicit ASCII TLS identities.
"""

import ipaddress
import re

from dataclasses import dataclass
from types import MappingProxyType

from django.conf import settings

from .btc_forever_publication_prepare import require


ROLES = (
    "publisher",
    "btc",
    "doge",
    "btcpay",
    "sui",
)

BINDING_FIELDS = {
    "hostname",
    "ipv4",
    "port",
}

DNS_LABEL = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_ENABLED",
            False,
        ) is True
        and getattr(
            settings,
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            False,
        ) is True
        and getattr(
            settings,
            "BTC_FOREVER_ENDPOINT_POLICY_ENABLED",
            False,
        ) is True,
        "Read-only endpoint policy disabled",
    )


@dataclass(frozen=True, slots=True)
class EndpointBinding:
    role: str
    hostname: str
    ipv4: str
    port: int


def _parse_ipv4(value):
    require(
        isinstance(value, str)
        and value.isascii()
        and 1 <= len(value) <= 15,
        "Invalid explicit IPv4 destination",
    )

    try:
        parsed = ipaddress.IPv4Address(value)

    except ValueError:
        parsed = None

    require(
        parsed is not None
        and str(parsed) == value,
        "Invalid explicit IPv4 destination",
    )

    require(
        not parsed.is_unspecified
        and not parsed.is_loopback
        and not parsed.is_link_local
        and not parsed.is_multicast
        and not parsed.is_reserved
        and parsed.packed[0] != 0
        and value != "255.255.255.255",
        "Prohibited endpoint destination",
    )

    return parsed


def _parse_hostname(value, address):
    require(
        isinstance(value, str)
        and value.isascii()
        and 1 <= len(value) <= 253
        and value == value.lower()
        and value == value.strip(),
        "Invalid explicit TLS hostname",
    )

    try:
        literal = ipaddress.IPv4Address(value)

    except ValueError:
        literal = None

    if literal is not None:
        require(
            str(literal) == value
            and literal == address,
            "TLS IP identity does not match destination pin",
        )

        return value

    labels = value.split(".")

    require(
        len(labels) >= 2
        and all(
            DNS_LABEL.fullmatch(label)
            is not None
            for label in labels
        )
        and any(
            "a" <= char <= "z"
            for char in labels[-1]
        ),
        "Invalid explicit TLS hostname",
    )

    return value


def _parse_binding(role, value):
    require(
        type(value) is dict
        and set(value) == BINDING_FIELDS,
        "Invalid endpoint binding fields",
    )

    port = value["port"]

    require(
        type(port) is int
        and 1 <= port <= 65535,
        "Invalid explicit TLS port",
    )

    address = _parse_ipv4(
        value["ipv4"]
    )

    hostname = _parse_hostname(
        value["hostname"],
        address,
    )

    return EndpointBinding(
        role=role,
        hostname=hostname,
        ipv4=str(address),
        port=port,
    )


def _parse_bindings(values):
    require(
        type(values) is dict
        and set(values) == set(ROLES),
        "Exact read-only endpoint roles required",
    )

    bindings = {
        role: _parse_binding(
            role, values[role]
        )
        for role in ROLES
    }

    require(
        len({
            (item.hostname, item.ipv4, item.port)
            for item in bindings.values()
        }) == len(ROLES),
        "Endpoint roles must have separate bindings",
    )

    # Conservative independence policy: publisher, BTC and DOGE
    # cannot share an identical pinned network destination.
    chain_destinations = {
        (
            bindings[role].ipv4,
            bindings[role].port,
        )
        for role in ("publisher", "btc", "doge")
    }

    require(
        len(chain_destinations) == 3,
        "Publisher and payment chain destinations must be distinct",
    )

    return bindings


@dataclass(frozen=True, slots=True, init=False)
class ReadOnlyEndpointPolicy:

    _bindings: object

    def __init__(
        self,
        *,
        approved_bindings,
        requested_bindings,
    ):
        _enabled()

        approved = _parse_bindings(
            approved_bindings
        )

        requested = _parse_bindings(
            requested_bindings
        )

        require(
            requested == approved,
            "Requested endpoint binding not approved",
        )

        object.__setattr__(
            self,
            "_bindings",
            MappingProxyType(
                dict(requested)
            ),
        )

    def resolve(self, role):
        _enabled()

        require(
            isinstance(role, str)
            and role in ROLES,
            "Unsupported read-only endpoint role",
        )

        return self._bindings[role]
