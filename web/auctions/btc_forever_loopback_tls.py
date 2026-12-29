"""Explicit disconnected HTTPS transport.

No external destination configuration, credential discovery,
system CA discovery, redirects, proxy fallback, or plaintext
fallback is provided.

The numeric loopback IP is both the connection destination
and the certificate verification identity.
"""

import socket
import ssl

from django.conf import settings

from .btc_forever_loopback_transport import (
    LoopbackRPCTransport,
    LoopbackBTCPayTransport,
    LoopbackSUITransport,
    _enabled,
)
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
    require,
)


MAX_CA_PEM_BYTES = 65536


def _tls_enabled():
    _enabled()

    require(
        getattr(
            settings,
            "BTC_FOREVER_DISCONNECTED_TLS_ENABLED",
            False,
        ) is True,
        "Disconnected TLS transport disabled",
    )


def _explicit_tls_context(ca_pem):
    require(
        isinstance(ca_pem, str)
        and ca_pem.isascii()
        and 0 < len(ca_pem) <= MAX_CA_PEM_BYTES
        and "-----BEGIN CERTIFICATE-----" in ca_pem
        and "-----END CERTIFICATE-----" in ca_pem,
        "Invalid explicit TLS trust configuration",
    )

    try:
        context = ssl.SSLContext(
            ssl.PROTOCOL_TLS_CLIENT
        )

        context.minimum_version = (
            ssl.TLSVersion.TLSv1_2
        )

        # A fresh SSLContext with explicit cadata does not load
        # system or environment-selected certificate authorities.
        context.load_verify_locations(
            cadata=ca_pem
        )

        require(
            context.verify_mode == ssl.CERT_REQUIRED
            and context.check_hostname is True,
            "Invalid TLS verification policy",
        )

        return context

    except Exception:
        raise PublicationPreparationError(
            "Invalid explicit TLS trust configuration"
        ) from None


class _LoopbackTLSMixin:

    def __init__(self, *, ca_pem, **kwargs):
        _tls_enabled()

        super().__init__(**kwargs)

        self._tls_context = _explicit_tls_context(
            ca_pem
        )

    def _check_transport_enabled(self):
        _tls_enabled()

        super()._check_transport_enabled()

        require(
            self._tls_context.verify_mode
            == ssl.CERT_REQUIRED
            and self._tls_context.check_hostname is True,
            "TLS certificate verification required",
        )

    def _connect_socket(self, connection):
        # The shared client always connects directly to the
        # numeric IPv4 loopback address.
        require(
            connection.host == "127.0.0.1",
            "TLS destination prohibited",
        )

        super()._connect_socket(connection)

        raw = connection.sock

        require(
            raw is not None,
            "Missing TLS connection socket",
        )

        # Construct the SSL socket without performing its
        # handshake yet. The shared monotonic deadline timer
        # must be armed before the handshake begins.
        connection.sock = (
            self._tls_context.wrap_socket(
                raw,
                server_hostname="127.0.0.1",
                do_handshake_on_connect=False,
            )
        )

        # Prevent HTTPConnection from opening a second,
        # potentially unencrypted socket after a failure.
        connection.auto_open = 0

    def _deadline_socket(self, connected_socket):
        # A duplicate plain socket descriptor allows the timer
        # to shut down the TCP connection without manipulating
        # the SSL object's OpenSSL state from another thread.
        return socket.fromfd(
            connected_socket.fileno(),
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

    def _complete_connection(self, connection, remaining):
        secured = connection.sock

        secured.settimeout(remaining())

        secured.do_handshake()

        remaining()

        require(
            secured.version() in {
                "TLSv1.2",
                "TLSv1.3",
            },
            "Unsupported TLS protocol",
        )

        require(
            bool(secured.getpeercert()),
            "Verified TLS peer certificate required",
        )

        secured.settimeout(remaining())


class LoopbackTLSRPCTransport(
    _LoopbackTLSMixin,
    LoopbackRPCTransport,
):
    """Read-only publisher, BTC or DOGE RPC over TLS."""


class LoopbackTLSBTCPayTransport(
    _LoopbackTLSMixin,
    LoopbackBTCPayTransport,
):
    """Fixed BTCPay read-only GET routes over TLS."""


class LoopbackTLSSUITransport(
    _LoopbackTLSMixin,
    LoopbackSUITransport,
):
    """SUI checkpoint verification-only operation over TLS."""
