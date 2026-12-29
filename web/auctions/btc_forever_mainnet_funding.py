"""Internal controlled funding and signing.

Disabled by default. Requires trusted server-side RPC and
payment verifier. Never broadcasts or returns signed bytes.
"""

import re
from decimal import Decimal

from django.conf import settings
from django.db import transaction

from .btc_forever_contract import op_return_script

from .btc_forever_publication_prepare import (
    require,
    sats,
    wallet_owned,
)

from .btc_forever_publication_journal import (
    lock_order,
    check_payment,
)

from .btc_forever_mainnet_publisher import (
    READ_ONLY_METHODS,
    _snapshot,
)

from .btc_forever_mainnet_journal import (
    _enabled as journal_enabled,
    _lock_mainnet_publisher,
    _prepare_locked_mainnet_publication,
)

from .models import (
    BTCForeverPublication,
    BTCForeverPublicationInput,
)


FUNDING_METHODS = READ_ONLY_METHODS | frozenset({
    "listunspent",
    "getrawchangeaddress",
    "createrawtransaction",
    "signrawtransactionwithwallet",
})


class _FundingRPC:

    def __init__(self, rpc):
        require(callable(rpc), "Trusted RPC required")
        self._rpc = rpc

    def __call__(self, method, *args):
        require(
            method in FUNDING_METHODS,
            "Funding RPC method prohibited",
        )
        return self._rpc(method, *args)


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_MAINNET_FUNDING_ENABLED",
            False,
        ) is True,
        "Mainnet controlled funding disabled",
    )

    journal_enabled()


def _hex(value):
    require(
        isinstance(value, str)
        and len(value) <= 20000
        and bool(re.fullmatch(r"(?:[0-9a-f]{2})+", value)),
        "Invalid transaction bytes",
    )
    return value


def _shape(decoded):
    require(
        isinstance(decoded, dict)
        and type(decoded.get("version")) is int
        and decoded.get("locktime") == 0
        and len(decoded.get("vin", [])) == 1
        and len(decoded.get("vout", [])) == 2,
        "Unexpected funded transaction shape",
    )

    incoming = decoded["vin"][0]

    return (
        decoded["version"],
        decoded["locktime"],
        (
            incoming["txid"],
            incoming["vout"],
            incoming["sequence"],
        ),
        tuple(
            (
                output["n"],
                sats(output["value"]),
                output["scriptPubKey"]["hex"],
            )
            for output in decoded["vout"]
        ),
    )


@transaction.atomic(durable=True)
def fund_and_prepare_mainnet_publication(
    *,
    order_id,
    rpc,
    reverify_payment,
    expected_wallet,
    fee_sats,
    max_fee_sats,
    max_fee_rate_sat_vb,
    min_input_confirmations,
    min_change_sats,
):
    _enabled()

    require(
        isinstance(expected_wallet, str)
        and bool(expected_wallet)
        and expected_wallet == expected_wallet.strip(),
        "Invalid expected publisher wallet",
    )

    require(
        all(
            type(value) is int and value > 0
            for value in (
                fee_sats,
                max_fee_sats,
                max_fee_rate_sat_vb,
                min_input_confirmations,
                min_change_sats,
            )
        )
        and fee_sats <= max_fee_sats,
        "Invalid funding policy",
    )

    _lock_mainnet_publisher()

    order, intent = lock_order(order_id)

    check_payment(order, intent, reverify_payment)

    require(
        order.status == "paid"
        and not BTCForeverPublication.objects.filter(
            order=order
        ).exists(),
        "Existing publication or invalid funding state",
    )

    rpc = _FundingRPC(rpc)

    tip = _snapshot(rpc, expected_wallet)

    reserved = set(
        BTCForeverPublicationInput.objects.filter(
            network="main"
        ).values_list(
            "previous_txid", "previous_vout"
        )
    )

    unspent = rpc(
        "listunspent",
        min_input_confirmations,
        9999999,
        [],
        False,
    )

    require(
        isinstance(unspent, list),
        "Malformed unspent output response",
    )

    candidates = []
    seen = set()

    for item in unspent:
        require(
            isinstance(item, dict)
            and isinstance(item.get("txid"), str)
            and bool(re.fullmatch(
                r"[0-9a-f]{64}",
                item["txid"],
            ))
            and type(item.get("vout")) is int
            and item["vout"] >= 0,
            "Malformed funding outpoint",
        )

        key = (item["txid"], item["vout"])

        require(key not in seen, "Duplicate funding outpoint")
        seen.add(key)

        if key in reserved:
            continue

        if (
            item.get("spendable") is not True
            or item.get("solvable") is not True
            or item.get("safe") is not True
            or type(item.get("confirmations")) is not int
            or item["confirmations"] < min_input_confirmations
        ):
            continue

        amount = sats(item["amount"])

        if amount - fee_sats < min_change_sats:
            continue

        candidates.append((
            amount,
            key[0],
            key[1],
        ))

    require(
        bool(candidates),
        "No eligible unreserved funding input",
    )

    # Deterministic smallest suitable single output.
    amount, txid, vout = min(candidates)

    previous = rpc("gettxout", txid, vout, True)

    require(
        isinstance(previous, dict)
        and previous.get("bestblock") == tip
        and sats(previous["value"]) == amount
        and type(previous.get("confirmations")) is int
        and previous["confirmations"] >= min_input_confirmations
        and type(previous.get("coinbase")) is bool
        and (
            not previous["coinbase"]
            or previous["confirmations"] >= 101
        )
        and wallet_owned(
            rpc, previous["scriptPubKey"]
        ),
        "Selected funding input not independently validated",
    )

    change = rpc("getrawchangeaddress")

    require(
        isinstance(change, str)
        and bool(change)
        and wallet_owned(rpc, {"address": change}),
        "Invalid publisher change address",
    )

    change_sats = amount - fee_sats

    message_script = op_return_script(
        order.message
    ).hex()

    raw = _hex(rpc(
        "createrawtransaction",
        [{
            "txid": txid,
            "vout": vout,
            "sequence": 0xfffffffe,
        }],
        [
            {"data": order.message.encode("utf-8").hex()},
            {
                change: format(
                    Decimal(change_sats) / 100000000,
                    ".8f",
                )
            },
        ],
        0,
        False,
    ))

    unsigned = rpc("decoderawtransaction", raw)
    unsigned_shape = _shape(unsigned)

    require(
        unsigned_shape[2] == (
            txid, vout, 0xfffffffe
        ),
        "Unsigned funding input mismatch",
    )

    outputs = unsigned["vout"]

    require(
        [item["n"] for item in outputs] == [0, 1],
        "Unexpected unsigned output indexes",
    )

    carriers = [
        item for item in outputs
        if item["scriptPubKey"]["hex"].startswith("6a")
    ]

    require(
        len(carriers) == 1
        and carriers[0]["scriptPubKey"]["hex"]
            == message_script
        and sats(carriers[0]["value"]) == 0,
        "Unsigned publication message mismatch",
    )

    change_output = next(
        item for item in outputs
        if item is not carriers[0]
    )

    require(
        change_output["scriptPubKey"].get("address")
            == change
        and sats(change_output["value"]) == change_sats,
        "Unsigned change output mismatch",
    )

    require(
        _snapshot(rpc, expected_wallet) == tip,
        "Chain tip changed before signing",
    )

    # Reverify payment immediately before the signing call.
    check_payment(order, intent, reverify_payment)

    result = rpc("signrawtransactionwithwallet", raw)

    require(
        isinstance(result, dict)
        and result.get("complete") is True,
        "Publisher signing incomplete",
    )

    signed = _hex(result.get("hex"))

    def checked_rpc(method, *args):
        response = rpc(method, *args)

        if method == "decoderawtransaction":
            require(
                args == (signed,)
                and _shape(response) == unsigned_shape,
                "Signed transaction changed funding contents",
            )

        return response

    journal_id = _prepare_locked_mainnet_publication(
        order=order,
        rpc=checked_rpc,
        signed_hex=signed,
        expected_wallet=expected_wallet,
        max_fee_sats=max_fee_sats,
        max_fee_rate_sat_vb=max_fee_rate_sat_vb,
        min_input_confirmations=min_input_confirmations,
    )

    row = BTCForeverPublication.objects.get(pk=journal_id)

    require(
        row.fee_sats == fee_sats
        and list(row.inputs.values_list(
            "network",
            "previous_txid",
            "previous_vout",
        )) == [("main", txid, vout)],
        "Persisted funding binding mismatch",
    )

    # Only return the database identity after durable commit.
    return journal_id
