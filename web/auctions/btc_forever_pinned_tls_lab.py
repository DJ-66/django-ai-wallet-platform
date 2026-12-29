"""Qualification-only pinned TLS transport.

Accepts only explicitly approved endpoints in the existing
disposable qualification subnet.

This is not a production endpoint client. The dedicated
lab gate defaults to disabled, and deployment approval is
not implemented by this module.
"""

import http.client
import ipaddress
import socket

from django.conf import settings

from .btc_forever_endpoint_policy import (
    ReadOnlyEndpointPolicy,
)
from .btc_forever_loopback_transport import (
    LoopbackRPCTransport,
    LoopbackBTCPayTransport,
    LoopbackSUITransport,
)
from .btc_forever_loopback_tls import (
    _LoopbackTLSMixin,
)
from .btc_forever_publication_prepare import require


QUALIFICATION_NETWORK = ipaddress.IPv4Network(
    "10.253.0.0/16"
)


def _lab_enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_PINNED_TLS_LAB_ENABLED",
            False,
        ) is True,
        "Pinned TLS lab transport disabled",
    )


class _PinnedTLSLabMixin(_LoopbackTLSMixin):

    def __init__(
        self,
        *,
        endpoint_policy,
        endpoint_role,
        ca_pem,
        **kwargs,
    ):
        _lab_enabled()

        require(
            type(endpoint_policy)
            is ReadOnlyEndpointPolicy,
            "Explicit endpoint policy required",
        )

        self._endpoint_policy = endpoint_policy
        self._endpoint_role = endpoint_role

        binding = endpoint_policy.resolve(
            endpoint_role
        )

        require(
            ipaddress.IPv4Address(
                binding.ipv4
            ) in QUALIFICATION_NETWORK,
            "Endpoint outside qualification network",
        )

        self._binding = binding

        super().__init__(
            port=binding.port,
            ca_pem=ca_pem,
            **kwargs,
        )

    def _check_transport_enabled(self):
        _lab_enabled()

        super()._check_transport_enabled()

        require(
            self._endpoint_policy.resolve(
                self._endpoint_role
            ) == self._binding,
            "Approved endpoint binding changed",
        )

    def _make_connection(self, timeout):
        self._check_transport_enabled()

        # The explicit hostname is used for HTTP authority.
        # No HTTPConnection default dial operation is allowed.
        connection = http.client.HTTPConnection(
            self._binding.hostname,
            self._binding.port,
            timeout=timeout,
        )

        connection.auto_open = 0

        return connection

    def _connect_socket(self, connection):
        self._check_transport_enabled()

        binding = self._binding

        require(
            connection.host == binding.hostname
            and connection.port == binding.port,
            "HTTP authority does not match approved endpoint",
        )

        require(
            ipaddress.IPv4Address(
                binding.ipv4
            ) in QUALIFICATION_NETWORK,
            "Endpoint outside qualification network",
        )

        # Numeric IPv4 connection only. No DNS or proxy
        # discovery, and no alternate connection attempt.
        raw = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        try:
            raw.settimeout(connection.timeout)

            raw.connect((
                binding.ipv4,
                binding.port,
            ))

            peer = raw.getpeername()

            require(
                peer == (
                    binding.ipv4,
                    binding.port,
                ),
                "Connected peer does not match approved pin",
            )

            # Preserve the approved logical hostname for
            # certificate validation and TLS SNI while dialing
            # only the independently approved numeric pin.
            connection.sock = (
                self._tls_context.wrap_socket(
                    raw,
                    server_hostname=binding.hostname,
                    do_handshake_on_connect=False,
                )
            )

        except BaseException:
            raw.close()
            raise

        # TLS handshake and HTTP response processing continue
        # under the shared monotonic request deadline.


class PinnedTLSLabRPCTransport(
    _PinnedTLSLabMixin,
    LoopbackRPCTransport,
):

    def __init__(
        self,
        *,
        endpoint_policy,
        role,
        ca_pem,
        wallet=None,
    ):
        require(
            role in {"publisher", "btc", "doge"},
            "Invalid pinned RPC role",
        )

        super().__init__(
            endpoint_policy=endpoint_policy,
            endpoint_role=role,
            role=role,
            wallet=wallet,
            ca_pem=ca_pem,
        )


class PinnedTLSLabBTCPayTransport(
    _PinnedTLSLabMixin,
    LoopbackBTCPayTransport,
):

    def __init__(
        self,
        *,
        endpoint_policy,
        store_id,
        ca_pem,
    ):
        super().__init__(
            endpoint_policy=endpoint_policy,
            endpoint_role="btcpay",
            store_id=store_id,
            ca_pem=ca_pem,
        )


class PinnedTLSLabSUITransport(
    _PinnedTLSLabMixin,
    LoopbackSUITransport,
):

    def __init__(
        self,
        *,
        endpoint_policy,
        ca_pem,
    ):
        super().__init__(
            endpoint_policy=endpoint_policy,
            endpoint_role="sui",
            ca_pem=ca_pem,
        )
