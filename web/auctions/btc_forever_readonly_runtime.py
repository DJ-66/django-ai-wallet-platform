"""Explicit trusted read-only runtime composition for Bitcoin Forever.

No live client construction, endpoint discovery, credential discovery,
signing, funding, submission, initial release or scheduler registration.

Injected transports must enforce the supplied timeout themselves.
This module never retries transport calls.
"""

import re

from django.conf import settings

from .btc_forever_mainnet_observation import OBSERVATION_METHODS
from .btc_forever_payment_reverification import (
    PAYMENT_RPC_METHODS,
    reverify_authorized_payment,
)
from .btc_forever_publication_prepare import require
from .btc_forever_publication_transport import BitcoinRPCError
from .btc_forever_receipt_refresh import (
    DEFAULT_BATCH_LIMIT,
    refresh_due_public_receipts,
)
from .btc_forever_services import BTCForeverError


DEFAULT_TIMEOUT_SECONDS = 10
MAX_TIMEOUT_SECONDS = 30

IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
SUI_DIGEST = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
SUI_ADDRESS = re.compile(r"0x[0-9a-f]{64}")


class ReadOnlyRuntimeError(BTCForeverError):
    """Sanitized trusted-transport failure."""


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            False,
        ) is True
        and getattr(
            settings,
            "BTC_FOREVER_ENABLED",
            False,
        ) is True,
        "Read-only runtime disabled",
    )


def _safe_identifier(value):
    return (
        isinstance(value, str)
        and IDENTIFIER.fullmatch(value) is not None
    )


def _call(transport, *, timeout_seconds, **kwargs):
    """Exactly one injected transport call with sanitized exceptions."""

    try:
        return transport(
            timeout_seconds=timeout_seconds,
            **kwargs,
        )

    except BitcoinRPCError as exc:
        # Preserve the existing observation protocol's numeric
        # RPC errors, including -5 for an optional missing lookup.
        if (
            type(exc.code) is int
            and -(2 ** 31) <= exc.code < 2 ** 31
        ):
            raise BitcoinRPCError(exc.code) from None

        raise ReadOnlyRuntimeError(
            "Invalid RPC error response"
        ) from None

    except Exception:
        # Do not expose URLs, credentials, response bodies,
        # provider exceptions or signed transaction material.
        raise ReadOnlyRuntimeError(
            "Trusted read-only transport failed"
        ) from None


class ReadOnlyRuntime:

    def __init__(
        self,
        *,
        publisher_transport,
        btc_payment_transport,
        doge_payment_transport,
        btcpay_transport,
        sui_checkpoint_transport,
        store_id,
        expected_wallet,
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
    ):
        _enabled()

        transports = (
            publisher_transport,
            btc_payment_transport,
            doge_payment_transport,
            btcpay_transport,
            sui_checkpoint_transport,
        )

        require(
            all(callable(item) for item in transports),
            "Explicit trusted transports required",
        )

        require(
            len({id(item) for item in transports}) == len(transports),
            "Separate trusted transport dependencies required",
        )

        require(
            _safe_identifier(store_id)
            and store_id == getattr(settings, "BTCPAY_STORE_ID", None),
            "Invalid explicit BTCPay store binding",
        )

        require(
            isinstance(expected_wallet, str)
            and 1 <= len(expected_wallet) <= 128
            and expected_wallet == expected_wallet.strip()
            and all(
                char.isprintable()
                for char in expected_wallet
            ),
            "Invalid expected publisher wallet",
        )

        require(
            type(timeout_seconds) is int
            and 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS,
            "Invalid read-only transport timeout",
        )

        self._publisher = publisher_transport

        self._payment_transports = {
            "BTC-CHAIN": btc_payment_transport,
            "DOGE-CHAIN": doge_payment_transport,
        }

        self._btcpay = btcpay_transport
        self._sui = sui_checkpoint_transport
        self._store_id = store_id
        self._expected_wallet = expected_wallet
        self._timeout_seconds = timeout_seconds

    def publisher_rpc(self, method, *args):
        _enabled()

        require(
            isinstance(method, str)
            and method in OBSERVATION_METHODS,
            "Publisher runtime RPC method prohibited",
        )

        return _call(
            self._publisher,
            timeout_seconds=self._timeout_seconds,
            method=method,
            params=args,
        )

    def payment_rpc(self, rail, method, *args):
        _enabled()

        require(
            isinstance(rail, str)
            and rail in self._payment_transports,
            "Unsupported payment chain",
        )

        require(
            isinstance(method, str)
            and method in PAYMENT_RPC_METHODS,
            "Payment runtime RPC method prohibited",
        )

        return _call(
            self._payment_transports[rail],
            timeout_seconds=self._timeout_seconds,
            method=method,
            params=args,
        )

    def _invoice_path(self, invoice_id):
        _enabled()

        require(
            self._store_id == getattr(
                settings,
                "BTCPAY_STORE_ID",
                None,
            ),
            "Configured BTCPay store changed",
        )

        require(
            _safe_identifier(invoice_id),
            "Invalid BTCPay invoice identifier",
        )

        return (
            "/api/v1/stores/"
            + self._store_id
            + "/invoices/"
            + invoice_id
        )

    def invoice(self, invoice_id):
        result = _call(
            self._btcpay,
            timeout_seconds=self._timeout_seconds,
            method="GET",
            path=self._invoice_path(invoice_id),
        )

        require(
            isinstance(result, dict)
            and result.get("id") == invoice_id
            and result.get("storeId") == self._store_id,
            "BTCPay runtime invoice binding mismatch",
        )

        return result

    def payment_methods(self, invoice_id):
        self._invoice_path(invoice_id)

        result = _call(
            self._btcpay,
            timeout_seconds=self._timeout_seconds,
            method="GET",
            path=(
                "/api/v1/invoices/"
                + invoice_id
                + "/payment-methods"
            ),
        )

        require(
            isinstance(result, list),
            "Invalid BTCPay payment-method response",
        )

        return result

    def checkpoint(
        self,
        *,
        tx_digest,
        recipient_address,
        minimum_amount_mist,
        require_checkpoint,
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
            "Invalid SUI checkpoint read request",
        )

        result = _call(
            self._sui,
            timeout_seconds=self._timeout_seconds,
            tx_digest=tx_digest,
            recipient_address=recipient_address,
            minimum_amount_mist=minimum_amount_mist,
            require_checkpoint=True,
        )

        require(
            isinstance(result, dict),
            "Invalid SUI checkpoint response",
        )

        return result

    def authorize_reported_btcpay(self, *, order_id):
        """Independently verify reported BTC/DOGE settlement.

        Existing durable authorization records payment claims.
        Provider settlement alone is insufficient.

        No invoice creation, signing, funding or publication.
        """
        _enabled()

        from .btc_forever_authorization import (
            authorize_btcpay,
        )

        return authorize_btcpay(
            order_id=order_id,
            rpc=None,
            _runtime=self,
        )

    def reverify_payment(self, order):
        _enabled()

        return reverify_authorized_payment(
            order,
            invoice_reader=self.invoice,
            methods_reader=self.payment_methods,
            chain_rpcs={
                "BTC-CHAIN": lambda method, *args:
                    self.payment_rpc(
                        "BTC-CHAIN",
                        method,
                        *args,
                    ),
                "DOGE-CHAIN": lambda method, *args:
                    self.payment_rpc(
                        "DOGE-CHAIN",
                        method,
                        *args,
                    ),
            },
            sui_checkpoint_reader=self.checkpoint,
        )

    def refresh_due(
        self,
        *,
        limit=DEFAULT_BATCH_LIMIT,
        refresh_after_seconds=None,
    ):
        _enabled()

        # The independent automatic-refresh gate, visibility
        # version guard and per-publication durable transactions
        # remain enforced by the existing qualified service.
        return refresh_due_public_receipts(
            rpc=self.publisher_rpc,
            reverify_payment=self.reverify_payment,
            expected_wallet=self._expected_wallet,
            limit=limit,
            refresh_after_seconds=refresh_after_seconds,
        )
