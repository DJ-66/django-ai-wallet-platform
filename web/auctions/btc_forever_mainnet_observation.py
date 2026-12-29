"""Private mainnet observation and durable reconciliation.

Only trusted injected read-only Bitcoin RPC is permitted.
No funding, signing, submission, public visibility activation,
network client, public endpoint or autonomous worker.
"""

import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .btc_forever_contract import (
    message_digest,
    op_return_script,
)

from .btc_forever_mainnet_journal import (
    _enabled as journal_enabled,
)

from .btc_forever_mainnet_publisher import _snapshot

from .btc_forever_publication_journal import lock_order

from .btc_forever_publication_prepare import (
    PublicationPreparationError,
    require,
)

from .btc_forever_publication_transport import (
    optional_lookup,
)

from .btc_forever_receipts import (
    ReceiptVerificationError,
    verify_receipt,
)

from .models import BTCForeverPublication


OBSERVATION_METHODS = frozenset({
    "getblockchaininfo",
    "getblockhash",
    "getwalletinfo",
    "decoderawtransaction",
    "gettransaction",
    "getmempoolentry",
    "getrawtransaction",
    "getblockheader",
    "getblock",
})


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_MAINNET_OBSERVATION_ENABLED",
            False,
        ) is True,
        "Mainnet publication observation disabled",
    )

    journal_enabled()


def _identifier(value):
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"[0-9a-f]{64}", value))
    )


def _signed_bytes(value):
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"(?:[0-9a-fA-F]{2})+", value))
    )


def _same_bytes(first, second):
    return (
        _signed_bytes(first)
        and _signed_bytes(second)
        and first.lower() == second.lower()
    )


class _ObservationRPC:
    """Explicit observation-only RPC boundary."""

    def __init__(self, rpc):
        require(callable(rpc), "Trusted observation RPC required")
        self._rpc = rpc

    def __call__(self, method, *args):
        require(
            method in OBSERVATION_METHODS,
            "Mainnet observation RPC method prohibited",
        )

        result = self._rpc(method, *args)

        if method == "getblockhash":
            require(
                _identifier(result),
                "Malformed block identifier",
            )

        elif method == "getblockheader":
            require(
                isinstance(result, dict)
                and result.get("hash") == args[0]
                and type(result.get("height")) is int
                and result["height"] >= 0
                and type(result.get("confirmations")) is int,
                "Malformed observation block header",
            )

        elif method == "getblock":
            require(
                isinstance(result, dict)
                and result.get("hash") == args[0]
                and type(result.get("height")) is int
                and result["height"] >= 0
                and isinstance(result.get("tx"), list)
                and bool(result["tx"])
                and all(_identifier(txid) for txid in result["tx"])
                and type(result.get("nTx")) is int
                and result["nTx"] == len(result["tx"]),
                "Malformed observation block",
            )

        elif method == "getrawtransaction":
            require(
                _signed_bytes(result),
                "Malformed observed transaction bytes",
            )

        return result


def _check_journal(order, row):
    require(
        row.network == "main"
        and row.binding_sha256 == order.binding_sha256
        and row.message_sha256 == message_digest(order.message)
        and row.status == order.status
        and row.status in {
            "prepared", "submitted", "confirmed", "reorg",
        }
        and row.visible is False
        and _identifier(row.txid)
        and _signed_bytes(row.signed_hex)
        and type(row.fee_sats) is int
        and row.fee_sats > 0,
        "Mainnet observation journal binding mismatch",
    )

    if row.status == "confirmed":
        require(
            _identifier(row.block_hash)
            and type(row.block_height) is int
            and row.block_height >= 0
            and type(row.block_transaction_count) is int
            and row.block_transaction_count > 0
            and type(row.block_tx_index) is int
            and 0 <= row.block_tx_index < row.block_transaction_count
            and row.confirmations > 0
            and row.verified_at is not None,
            "Invalid stored confirmation",
        )


def _check_signed_transaction(rpc, order, row):
    decoded = rpc("decoderawtransaction", row.signed_hex)

    require(
        isinstance(decoded, dict)
        and decoded.get("txid") == row.txid
        and isinstance(decoded.get("vin"), list)
        and bool(decoded["vin"])
        and isinstance(decoded.get("vout"), list)
        and len(decoded["vout"]) == 2,
        "Observed transaction identity mismatch",
    )

    expected = []

    for item in decoded["vin"]:
        require(
            isinstance(item, dict)
            and _identifier(item.get("txid"))
            and type(item.get("vout")) is int
            and 0 <= item["vout"] <= 0xffffffff
            and "coinbase" not in item,
            "Malformed reserved transaction input",
        )

        expected.append((
            "main",
            item["txid"],
            item["vout"],
        ))

    actual = sorted(
        row.inputs.select_for_update().values_list(
            "network",
            "previous_txid",
            "previous_vout",
        )
    )

    require(
        len(expected) == len(set(expected))
        and sorted(expected) == actual,
        "Mainnet observation input reservation mismatch",
    )

    outputs = decoded["vout"]

    require(
        all(
            isinstance(output, dict)
            and type(output.get("n")) is int
            and isinstance(output.get("scriptPubKey"), dict)
            and isinstance(
                output["scriptPubKey"].get("hex"), str
            )
            for output in outputs
        )
        and {output["n"] for output in outputs} == {0, 1},
        "Malformed observed transaction outputs",
    )

    carriers = [
        output
        for output in outputs
        if output["scriptPubKey"]["hex"].lower().startswith("6a")
    ]

    require(
        len(carriers) == 1,
        "Exactly one OP_RETURN required",
    )

    carrier = carriers[0]

    require(
        carrier["n"] == row.op_return_vout
        and carrier["scriptPubKey"]["hex"].lower()
            == op_return_script(order.message).hex()
        and Decimal(str(carrier["value"])) == 0,
        "Observed publication payload mismatch",
    )


def _observe(rpc, order, row):
    wallet_tx = optional_lookup(
        rpc, "gettransaction", row.txid,
    )

    if wallet_tx is not None:
        require(
            isinstance(wallet_tx, dict)
            and wallet_tx.get("txid") == row.txid
            and _same_bytes(
                wallet_tx.get("hex"), row.signed_hex
            )
            and type(wallet_tx.get("confirmations")) is int,
            "Wallet transaction observation mismatch",
        )

        confirmations = wallet_tx["confirmations"]

        if confirmations < 0:
            return {"status": "conflicted"}

        if confirmations > 0:
            require(
                _identifier(wallet_tx.get("blockhash")),
                "Missing wallet confirmation block",
            )

            receipt = verify_receipt(
                rpc,
                network="main",
                txid=row.txid,
                block_hash=wallet_tx["blockhash"],
                signed_hex=row.signed_hex,
                message=order.message,
            )

            require(
                receipt["network"] == "main"
                and receipt["txid"] == row.txid
                and receipt["op_return_vout"] == row.op_return_vout
                and receipt["confirmations"] == confirmations,
                "Independent confirmation proof mismatch",
            )

            return {
                "status": "confirmed",
                "receipt": receipt,
            }

    entry = optional_lookup(
        rpc, "getmempoolentry", row.txid,
    )

    if entry is not None:
        require(
            isinstance(entry, dict) and bool(entry),
            "Malformed mempool observation",
        )

        actual = rpc("getrawtransaction", row.txid, False)

        require(
            _same_bytes(actual, row.signed_hex),
            "Mempool transaction bytes mismatch",
        )

        return {"status": "submitted"}

    return {"status": "unknown"}


def _apply_observation(order, row, observed):
    status = observed["status"]

    if status == "confirmed":
        receipt = observed["receipt"]

        row.status = "confirmed"
        row.block_height = receipt["block_height"]
        row.block_hash = receipt["block_hash"]
        row.block_transaction_count = receipt[
            "block_transaction_count"
        ]
        row.block_tx_index = receipt["block_tx_index"]
        row.confirmations = receipt["confirmations"]
        row.verified_at = timezone.now()

    else:
        if (
            row.status in {"confirmed", "reorg"}
            or status == "conflicted"
        ):
            row.status = "reorg"

        elif status == "submitted":
            row.status = "submitted"

        # An absent transaction does not prove it was never sent.
        # Preserve an existing submitted state and its reservation.

        row.block_height = None
        row.block_hash = ""
        row.block_transaction_count = None
        row.block_tx_index = None
        row.confirmations = 0
        row.verified_at = None

    # Public release requires a separate qualified service.
    row.visible = False

    row.save(update_fields=[
        "status",
        "block_height",
        "block_hash",
        "block_transaction_count",
        "block_tx_index",
        "confirmations",
        "verified_at",
        "visible",
        "updated_at",
    ])

    order.status = row.status
    order.save(update_fields=["status", "updated_at"])

    return row.status


@transaction.atomic(durable=True)
def reconcile_mainnet_publication(
    *,
    order_id,
    rpc,
    expected_wallet,
):
    """Observe an existing private journal without spending funds."""

    _enabled()

    require(
        isinstance(expected_wallet, str)
        and bool(expected_wallet)
        and expected_wallet == expected_wallet.strip(),
        "Invalid expected observation wallet",
    )

    order, _intent = lock_order(order_id)

    row = (
        BTCForeverPublication.objects.select_for_update()
        .filter(order=order)
        .first()
    )

    require(row is not None, "Durable publication journal required")

    _check_journal(order, row)

    readonly = _ObservationRPC(rpc)

    try:
        tip = _snapshot(readonly, expected_wallet)

        _check_signed_transaction(readonly, order, row)

        observed = _observe(readonly, order, row)

        if (
            row.status == "confirmed"
            and observed["status"] != "confirmed"
        ):
            # Require independent evidence of displacement.
            # Wallet absence alone does not prove a reorganization.
            require(
                readonly("getblockhash", row.block_height)
                    != row.block_hash,
                "Stored confirmation remains on active chain",
            )

        require(
            _snapshot(readonly, expected_wallet) == tip,
            "Bitcoin chain tip changed during observation",
        )

    except PublicationPreparationError:
        raise

    except (
        ReceiptVerificationError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ValueError,
        OverflowError,
        InvalidOperation,
    ):
        raise PublicationPreparationError(
            "Invalid mainnet publication observation"
        ) from None

    return _apply_observation(order, row, observed)
