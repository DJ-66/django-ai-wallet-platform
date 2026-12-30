"""Explicit production transport construction.

No credential discovery, DNS fallback, scheduler registration,
automatic retry, or financial operation at construction.

Production approvals are separate from disconnected lab approvals.
"""

import copy
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import uuid

from dataclasses import dataclass
from decimal import Decimal
from threading import Event, Timer
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PublicKey,
)
from django.conf import settings

from .btc_forever_commercial_config import (
    check_commercial_configuration,
    funding_policy,
)
from .btc_forever_endpoint_policy import (
    ReadOnlyEndpointPolicy,
    ROLES,
)
from .btc_forever_mainnet_funding import FUNDING_METHODS
from .btc_forever_mainnet_observation import OBSERVATION_METHODS
from .btc_forever_mainnet_publisher import READ_ONLY_METHODS
from .btc_forever_payment_reverification import PAYMENT_RPC_METHODS
from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_publication_prepare import require
from .btc_forever_readonly_runtime import (
    IDENTIFIER,
    SUI_ADDRESS,
    SUI_DIGEST,
    ReadOnlyRuntime,
    ReadOnlyRuntimeError,
)

PURPOSE = "fanz-btc-forever-production-transport-v1"

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 30
MAX_APPROVAL_BYTES = 16384
MAX_APPROVAL_LIFETIME = 31 * 86400

PRIVATE_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)


def enabled():
    for name in (
        "BTC_FOREVER_ENABLED",
        "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
        "BTC_FOREVER_ENDPOINT_POLICY_ENABLED",
        "BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED",
    ):
        require(
            getattr(settings, name, False) is True,
            "Production transport disabled",
        )


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON property")

        result[key] = value

    return result


def _reject_constant(value):
    raise ValueError("Nonfinite JSON number")


@dataclass(frozen=True)
class ProductionEndpoint:
    hostname: str
    ipv4: str
    port: int
    scheme: str


class ProductionApproval:
    """Verify independent, signed production endpoint authorization."""

    def __init__(
        self,
        *,
        manifest_bytes,
        signature,
        trusted_public_key,
        trusted_revision_reader,
        requested_bindings,
    ):
        require(
            type(manifest_bytes) is bytes
            and 0 < len(manifest_bytes) <= MAX_APPROVAL_BYTES
            and type(signature) is bytes
            and len(signature) == 64
            and type(trusted_public_key) is bytes
            and len(trusted_public_key) == 32
            and callable(trusted_revision_reader),
            "Invalid production approval dependencies",
        )

        self._manifest = manifest_bytes
        self._signature = signature
        self._key = trusted_public_key
        self._revision_reader = trusted_revision_reader
        self._requested = copy.deepcopy(requested_bindings)

    def verify(self):
        enabled()

        try:
            Ed25519PublicKey.from_public_bytes(
                self._key
            ).verify(
                self._signature,
                self._manifest,
            )

            document = json.loads(
                self._manifest.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )

            require(
                type(document) is dict
                and set(document) == {
                    "schema", "purpose", "revision",
                    "valid_from", "expires_at",
                    "bindings", "wallet", "store_id",
                    "sui_recipient",
                },
                "Invalid production approval schema",
            )

            revision = self._revision_reader()

            require(
                type(document["schema"]) is int
                and document["schema"] == 1
                and document["purpose"] == PURPOSE
                and type(revision) is int
                and revision > 0
                and type(document["revision"]) is int
                and document["revision"] == revision,
                "Invalid production approval revision",
            )

            start = document["valid_from"]
            end = document["expires_at"]

            require(
                type(start) is int
                and type(end) is int
                and 0 < end - start <= MAX_APPROVAL_LIFETIME
                and start <= time.time() < end,
                "Production approval expired or unavailable",
            )

            require(
                document["wallet"] == getattr(
                    settings,
                    "BTC_FOREVER_PUBLISHER_WALLET",
                    None,
                )
                and document["store_id"] == getattr(
                    settings, "BTCPAY_STORE_ID", None
                )
                and document["sui_recipient"] == getattr(
                    settings,
                    "BTC_FOREVER_SUI_RECIPIENT_ADDRESS",
                    None,
                ),
                "Production settlement identity changed",
            )

            approved = document["bindings"]

            require(
                type(approved) is dict
                and set(approved) == set(ROLES)
                and approved == self._requested,
                "Production endpoints not approved",
            )

            pins = {}
            schemes = {}

            for role, item in approved.items():

                require(
                    type(item) is dict
                    and set(item) == {
                        "hostname", "ipv4", "port", "scheme"
                    },
                    "Invalid production endpoint",
                )

                scheme = item["scheme"]

                require(
                    scheme in {"https", "http"},
                    "Unsupported production endpoint scheme",
                )

                address = ipaddress.IPv4Address(item["ipv4"])

                # Public endpoints must use verified TLS.
                # Plain HTTP is accepted only when explicitly
                # approved for a private IPv4 destination.
                require(
                    scheme == "https"
                    or any(
                        address in network
                        for network in PRIVATE_NETWORKS
                    ),
                    "Public plaintext transport prohibited",
                )

                pins[role] = {
                    key: item[key]
                    for key in ("hostname", "ipv4", "port")
                }

                schemes[role] = scheme

            policy = ReadOnlyEndpointPolicy(
                approved_bindings=pins,
                requested_bindings=copy.deepcopy(pins),
            )

            result = {}

            for role in ROLES:
                pin = policy.resolve(role)

                result[role] = ProductionEndpoint(
                    hostname=pin.hostname,
                    ipv4=pin.ipv4,
                    port=pin.port,
                    scheme=schemes[role],
                )

            return result

        except Exception:
            raise ReadOnlyRuntimeError(
                "Production endpoint approval rejected"
            ) from None


class ProductionHTTP:

    def __init__(
        self,
        *,
        approval,
        role,
        authorization,
        ca_pem=None,
    ):
        require(
            isinstance(approval, ProductionApproval)
            and role in ROLES,
            "Trusted production approval required",
        )

        require(
            isinstance(authorization, str)
            and authorization.isascii()
            and 1 <= len(authorization) <= 1024
            and all(
                32 <= ord(char) <= 126
                for char in authorization
            ),
            "Invalid production authorization",
        )

        self._approval = approval
        self._role = role
        self._binding = approval.verify()[role]
        self._authorization = authorization
        self._tls_context = None

        if self._binding.scheme == "https":

            require(
                isinstance(ca_pem, str)
                and bool(ca_pem)
                and len(ca_pem) <= 65536,
                "Explicit TLS trust material required",
            )

            try:
                context = ssl.SSLContext(
                    ssl.PROTOCOL_TLS_CLIENT
                )

                context.minimum_version = (
                    ssl.TLSVersion.TLSv1_2
                )

                context.load_verify_locations(
                    cadata=ca_pem
                )

                self._tls_context = context

            except Exception:
                raise ReadOnlyRuntimeError(
                    "Invalid production TLS trust"
                ) from None

        else:
            require(
                ca_pem is None,
                "Unexpected plaintext TLS material",
            )

    def _check_transport_enabled(self):
        enabled()

        require(
            self._approval.verify()[self._role]
            == self._binding,
            "Production binding changed",
        )

    def _make_connection(self, timeout):
        self._check_transport_enabled()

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

        raw = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        try:
            raw.settimeout(connection.timeout)

            raw.connect((binding.ipv4, binding.port))

            require(
                raw.getpeername()
                == (binding.ipv4, binding.port),
                "Production peer pin mismatch",
            )

            if self._tls_context is None:
                connection.sock = raw

            else:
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

    def _deadline_socket(self, connected_socket):
        if self._tls_context is None:
            return connected_socket

        return socket.fromfd(
            connected_socket.fileno(),
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

    def _complete_connection(self, connection, remaining):
        if self._tls_context is None:
            return

        secured = connection.sock
        secured.settimeout(remaining())
        secured.do_handshake()

        require(
            secured.version() in {"TLSv1.2", "TLSv1.3"}
            and bool(secured.getpeercert()),
            "Production TLS verification required",
        )

        secured.settimeout(remaining())

    def _request(
        self,
        *,
        method,
        path,
        timeout_seconds,
        payload=None,
        rpc=False,
    ):
        self._check_transport_enabled()

        require(
            type(timeout_seconds) is int
            and 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS,
            "Invalid production transport timeout",
        )

        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }

        if self._authorization is not None:
            headers["Authorization"] = self._authorization

        body = None
        connection = None
        response = None
        timer = None
        deadline_socket = None
        connected_socket = None

        deadline = time.monotonic() + timeout_seconds
        expired = Event()

        def remaining():
            seconds = deadline - time.monotonic()

            if expired.is_set() or seconds <= 0:
                raise TimeoutError("Transport deadline exceeded")

            return seconds

        def interrupt_socket(connected_socket):
            expired.set()

            try:
                connected_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        try:
            if payload is not None:
                body = json.dumps(
                    payload,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode("utf-8")

                headers["Content-Type"] = "application/json"

            connection = self._make_connection(
                remaining()
            )

            self._connect_socket(connection)

            connected_socket = connection.sock

            if connected_socket is None:
                raise OSError("Missing connected socket")

            deadline_socket = self._deadline_socket(
                connected_socket
            )

            timer = Timer(
                remaining(),
                interrupt_socket,
                args=(deadline_socket,),
            )

            timer.name = "btc-forever-production-deadline"
            timer.daemon = True
            timer.start()

            connected_socket.settimeout(remaining())

            self._complete_connection(
                connection,
                remaining,
            )

            remaining()

            connection.request(
                method,
                path,
                body=body,
                headers=headers,
            )

            remaining()

            response = connection.getresponse()

            remaining()

            accepted_status = (
                response.status == 200
                or (
                    rpc
                    and response.status in {400, 404, 500}
                )
            )

            if not accepted_status:
                raise ValueError("Unsupported HTTP status")

            content_type = (
                response.getheader("Content-Type") or ""
            ).split(";", 1)[0].strip().lower()

            if content_type != "application/json":
                raise ValueError("Unexpected response content type")

            encoding = (
                response.getheader("Content-Encoding") or "identity"
            ).lower()

            if encoding != "identity":
                raise ValueError("Unexpected response encoding")

            length = response.getheader("Content-Length")

            if length is not None:
                if not (
                    length.isascii()
                    and length.isdecimal()
                    and int(length) <= MAX_RESPONSE_BYTES
                ):
                    raise ValueError("Response size limit exceeded")

            raw = response.read(MAX_RESPONSE_BYTES + 1)

            remaining()

            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("Response size limit exceeded")

            if length is not None and len(raw) != int(length):
                raise ValueError("Incomplete response body")

            parsed = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_float=Decimal,
                parse_constant=_reject_constant,
            )

            remaining()

            return response.status, parsed

        except Exception:
            raise ReadOnlyRuntimeError(
                "Production HTTP transport failed"
            ) from None

        finally:
            if timer is not None:
                timer.cancel()

                if timer.ident is not None:
                    timer.join()

            if (
                deadline_socket is not None
                and deadline_socket is not connected_socket
            ):
                deadline_socket.close()

            if response is not None:
                response.close()

            if connection is not None:
                connection.close()


class ProductionRPC(ProductionHTTP):

    def __init__(self, *, wallet=None, publisher_write=False, **kwargs):
        super().__init__(**kwargs)

        require(
            self._role in {"publisher", "btc", "doge"},
            "Invalid production RPC role",
        )

        require(
            type(publisher_write) is bool,
            "Invalid publisher execution mode",
        )

        if self._role == "publisher":

            require(
                isinstance(wallet, str)
                and IDENTIFIER.fullmatch(wallet) is not None
                and wallet == settings.BTC_FOREVER_PUBLISHER_WALLET,
                "Invalid publisher wallet binding",
            )

            self._path = "/wallet/" + wallet

        else:

            require(
                wallet is None and publisher_write is False,
                "Payment RPC must be read-only",
            )

            self._path = "/"

        self._publisher_write = publisher_write

    def __call__(self, *, method, params, timeout_seconds):
        self._check_transport_enabled()

        if self._role != "publisher":

            require(
                method in PAYMENT_RPC_METHODS,
                "Payment RPC method prohibited",
            )

        elif not self._publisher_write:

            require(
                method in OBSERVATION_METHODS,
                "Publisher observation method prohibited",
            )

        else:

            require(
                method in (
                    FUNDING_METHODS
                    | OBSERVATION_METHODS
                    | {"sendrawtransaction"}
                ),
                "Publisher RPC method prohibited",
            )

            require(
                getattr(
                    settings,
                    "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED",
                    False,
                ) is True
                and getattr(
                    settings,
                    "BTC_FOREVER_PUBLICATION_ENABLED",
                    False,
                ) is True,
                "Publisher execution disabled",
            )

            if method in FUNDING_METHODS - READ_ONLY_METHODS:

                require(
                    getattr(
                        settings,
                        "BTC_FOREVER_MAINNET_FUNDING_ENABLED",
                        False,
                    ) is True,
                    "Publisher funding disabled",
                )

            if method == "sendrawtransaction":

                require(
                    getattr(
                        settings,
                        "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED",
                        False,
                    ) is True,
                    "Publisher submission disabled",
                )

        require(
            isinstance(params, (tuple, list)),
            "Invalid production RPC parameters",
        )

        request_id = uuid.uuid4().hex

        status, response = self._request(
            method="POST",
            path=self._path,
            timeout_seconds=timeout_seconds,
            payload={
                "jsonrpc": "1.0",
                "id": request_id,
                "method": method,
                "params": list(params),
            },
            rpc=True,
        )

        require(
            type(response) is dict
            and response.get("id") == request_id
            and "result" in response
            and "error" in response,
            "Invalid production RPC correlation",
        )

        error = response["error"]

        if error is not None:

            require(
                type(error) is dict
                and type(error.get("code")) is int
                and -(2 ** 31) <= error["code"] < 2 ** 31
                and response["result"] is None,
                "Invalid production RPC error",
            )

            raise BitcoinRPCError(error["code"])

        require(
            status == 200,
            "Invalid production RPC success status",
        )

        return response["result"]


class ProductionBTCPay(ProductionHTTP):

    def __call__(self, *, method, path, timeout_seconds):
        self._check_transport_enabled()

        require(
            self._role == "btcpay",
            "Invalid BTCPay role",
        )

        prefix = (
            "/api/v1/stores/"
            + settings.BTCPAY_STORE_ID
            + "/invoices/"
        )

        require(
            method == "GET"
            and isinstance(path, str)
            and (
                (
                    path.startswith(prefix)
                    and IDENTIFIER.fullmatch(
                        path[len(prefix):]
                    ) is not None
                )
                or re.fullmatch(
                    r"/api/v1/invoices/[A-Za-z0-9_-]{1,128}"
                    r"/payment-methods",
                    path,
                ) is not None
            ),
            "Production BTCPay operation prohibited",
        )

        _, response = self._request(
            method="GET",
            path=path,
            timeout_seconds=timeout_seconds,
        )

        return response


class ProductionSUI(ProductionHTTP):

    def __call__(
        self,
        *,
        tx_digest,
        recipient_address,
        minimum_amount_mist,
        require_checkpoint,
        timeout_seconds,
    ):
        self._check_transport_enabled()

        require(
            self._role == "sui"
            and isinstance(tx_digest, str)
            and SUI_DIGEST.fullmatch(tx_digest) is not None
            and isinstance(recipient_address, str)
            and SUI_ADDRESS.fullmatch(recipient_address) is not None
            and recipient_address
                == settings.BTC_FOREVER_SUI_RECIPIENT_ADDRESS
            and type(minimum_amount_mist) is int
            and minimum_amount_mist > 0
            and require_checkpoint is True,
            "Invalid production checkpoint request",
        )

        _, response = self._request(
            method="POST",
            path="/v1/payments/verify",
            timeout_seconds=timeout_seconds,
            payload={
                "tx_digest": tx_digest,
                "recipient_address": recipient_address,
                "minimum_amount_mist": str(minimum_amount_mist),
                "require_checkpoint": True,
            },
        )

        require(
            type(response) is dict,
            "Invalid production checkpoint response",
        )

        return response


def check_provider_origin(url, endpoint):
    try:
        parsed = urlsplit(url)

        port = parsed.port or (
            443 if parsed.scheme == "https" else 80
        )

        require(
            parsed.scheme == endpoint.scheme
            and parsed.hostname == endpoint.hostname
            and port == endpoint.port
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment,
            "Configured provider origin not approved",
        )

    except Exception:
        raise ReadOnlyRuntimeError(
            "Production provider origin mismatch"
        ) from None


@dataclass(frozen=True)
class ProductionRuntime:
    runtime: ReadOnlyRuntime
    publisher_rpc: object
    policy: object


def build_production_runtime(
    *,
    approval,
    rpc_authorizations,
    ca_by_role,
    timeout_seconds=10,
):
    """Construct role-specific clients without opening connections."""

    enabled()
    check_commercial_configuration()

    require(
        isinstance(approval, ProductionApproval)
        and type(rpc_authorizations) is dict
        and set(rpc_authorizations)
            == {"publisher", "btc", "doge"}
        and type(ca_by_role) is dict
        and set(ca_by_role) == set(ROLES)
        and type(timeout_seconds) is int
        and 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS,
        "Invalid production runtime configuration",
    )

    bindings = approval.verify()

    check_provider_origin(
        settings.BTCPAY_URL,
        bindings["btcpay"],
    )

    check_provider_origin(
        settings.FANZ_SUI_URL,
        bindings["sui"],
    )

    wallet = settings.BTC_FOREVER_PUBLISHER_WALLET

    def rpc(role, *, execution=False):
        return ProductionRPC(
            approval=approval,
            role=role,
            wallet=wallet if role == "publisher" else None,
            publisher_write=execution,
            authorization=rpc_authorizations[role],
            ca_pem=ca_by_role[role],
        )

    observer = rpc("publisher")
    executor = rpc("publisher", execution=True)

    readonly = ReadOnlyRuntime(
        publisher_transport=observer,
        btc_payment_transport=rpc("btc"),
        doge_payment_transport=rpc("doge"),
        btcpay_transport=ProductionBTCPay(
            approval=approval,
            role="btcpay",
            authorization="token " + settings.BTCPAY_API_KEY,
            ca_pem=ca_by_role["btcpay"],
        ),
        sui_checkpoint_transport=ProductionSUI(
            approval=approval,
            role="sui",
            authorization="Bearer " + settings.FANZ_SUI_API_TOKEN,
            ca_pem=ca_by_role["sui"],
        ),
        store_id=settings.BTCPAY_STORE_ID,
        expected_wallet=wallet,
        timeout_seconds=timeout_seconds,
    )

    def publisher_rpc(method, *args):
        return executor(
            method=method,
            params=args,
            timeout_seconds=timeout_seconds,
        )

    return ProductionRuntime(
        runtime=readonly,
        publisher_rpc=publisher_rpc,
        policy=funding_policy(),
    )
