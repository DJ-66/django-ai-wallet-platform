"""Disconnected development HTTP transports for read-only qualification.

All connections are hard-bound to numeric IPv4 loopback. There is
no external endpoint, HTTPS production client, DNS-based endpoint
selection, environment credential discovery, redirect or proxy support.

Connect/read inactivity timeouts are enforced by HTTPConnection.
A monotonic absolute I/O deadline shuts down the connected socket.
Local processing is deadline-checked, not preemptively interrupted.
"""

import http.client
import json
import re
import socket
import time
import uuid

from decimal import Decimal
from threading import Event, Timer

from django.conf import settings

from .btc_forever_mainnet_observation import OBSERVATION_METHODS
from .btc_forever_payment_reverification import PAYMENT_RPC_METHODS
from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_readonly_runtime import (
    IDENTIFIER,
    SUI_ADDRESS,
    SUI_DIGEST,
    ReadOnlyRuntimeError,
)
from .btc_forever_publication_prepare import require


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 30


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_DISCONNECTED_TRANSPORT_ENABLED",
            False,
        ) is True,
        "Disconnected transport disabled",
    )

    require(
        getattr(
            settings,
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            False,
        ) is True,
        "Read-only runtime disabled",
    )

    require(
        getattr(settings, "BTC_FOREVER_ENABLED", False) is True,
        "Bitcoin Forever disabled",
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


class _LoopbackHTTP:

    def __init__(self, *, port, authorization=None):
        _enabled()

        require(
            type(port) is int and 1 <= port <= 65535,
            "Invalid loopback port",
        )

        require(
            authorization is None
            or (
                isinstance(authorization, str)
                and 1 <= len(authorization) <= 1024
                and authorization.isascii()
                and all(
                    32 <= ord(char) <= 126
                    for char in authorization
                )
            ),
            "Invalid explicit authorization header",
        )

        self._port = port
        self._authorization = authorization

    def _check_transport_enabled(self):
        _enabled()

    def _make_connection(self, timeout):
        return http.client.HTTPConnection(
            "127.0.0.1",
            self._port,
            timeout=timeout,
        )

    def _connect_socket(self, connection):
        connection.connect()

    def _deadline_socket(self, connected_socket):
        return connected_socket

    def _complete_connection(self, connection, remaining):
        pass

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
            "Invalid loopback transport timeout",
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

            timer.name = "btc-forever-loopback-deadline"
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
                "Disconnected HTTP transport failed"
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


class LoopbackRPCTransport(_LoopbackHTTP):

    def __init__(
        self,
        *,
        port,
        role,
        wallet=None,
        authorization=None,
    ):
        super().__init__(
            port=port,
            authorization=authorization,
        )

        require(
            isinstance(role, str)
            and role in {"publisher", "btc", "doge"},
            "Unsupported loopback RPC role",
        )

        require(
            wallet is None
            or (
                role == "publisher"
                and isinstance(wallet, str)
                and IDENTIFIER.fullmatch(wallet) is not None
            ),
            "Invalid loopback wallet scope",
        )

        self._methods = (
            OBSERVATION_METHODS
            if role == "publisher"
            else PAYMENT_RPC_METHODS
        )

        self._path = (
            "/wallet/" + wallet
            if wallet is not None
            else "/"
        )

    def __call__(self, *, method, params, timeout_seconds):
        _enabled()

        require(
            isinstance(method, str)
            and method in self._methods,
            "Loopback RPC method prohibited",
        )

        require(
            isinstance(params, (tuple, list)),
            "Invalid RPC parameters",
        )

        request_id = uuid.uuid4().hex

        status, result = self._request(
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
            isinstance(result, dict)
            and result.get("id") == request_id
            and "result" in result
            and "error" in result,
            "Invalid JSON-RPC response correlation",
        )

        error = result["error"]

        if error is not None:
            require(
                isinstance(error, dict)
                and type(error.get("code")) is int
                and -(2 ** 31) <= error["code"] < 2 ** 31
                and result["result"] is None,
                "Invalid JSON-RPC error",
            )

            raise BitcoinRPCError(error["code"])

        require(
            status == 200,
            "Invalid JSON-RPC success status",
        )

        return result["result"]


class LoopbackBTCPayTransport(_LoopbackHTTP):

    def __init__(self, *, port, store_id, authorization=None):
        super().__init__(
            port=port,
            authorization=authorization,
        )

        require(
            isinstance(store_id, str)
            and IDENTIFIER.fullmatch(store_id) is not None
            and store_id == getattr(
                settings, "BTCPAY_STORE_ID", None
            ),
            "Invalid explicit BTCPay store",
        )

        self._store_id = store_id

    def __call__(self, *, method, path, timeout_seconds):
        _enabled()

        require(
            self._store_id == getattr(
                settings, "BTCPAY_STORE_ID", None
            ),
            "Configured BTCPay store changed",
        )

        prefix = (
            "/api/v1/stores/"
            + self._store_id
            + "/invoices/"
        )

        permitted = (
            isinstance(path, str)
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
            )
        )

        require(
            method == "GET" and permitted,
            "BTCPay loopback operation prohibited",
        )

        _, result = self._request(
            method="GET",
            path=path,
            timeout_seconds=timeout_seconds,
        )

        return result


class LoopbackSUITransport(_LoopbackHTTP):

    def __call__(
        self,
        *,
        tx_digest,
        recipient_address,
        minimum_amount_mist,
        require_checkpoint,
        timeout_seconds,
    ):
        _enabled()

        require(
            isinstance(tx_digest, str)
            and SUI_DIGEST.fullmatch(tx_digest) is not None
            and isinstance(recipient_address, str)
            and SUI_ADDRESS.fullmatch(recipient_address) is not None
            and type(minimum_amount_mist) is int
            and minimum_amount_mist > 0
            and require_checkpoint is True,
            "Invalid SUI checkpoint transport request",
        )

        _, result = self._request(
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
            isinstance(result, dict),
            "Invalid checkpoint transport response",
        )

        return result
