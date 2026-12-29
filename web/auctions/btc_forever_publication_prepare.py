"""Regtest-only signed Bitcoin publication validation.

No wallet creation, signing, broadcasting or database writes.
RPC must be supplied by trusted server-side qualification code.
"""

import re
from decimal import Decimal, InvalidOperation

from .btc_forever_contract import (
    message_digest,
    op_return_script,
)


REGTEST_GENESIS = (
    "0f9188f13cb7b2c71f2a335e3a4fc328"
    "bf5beb436012afca590b1a11466e2206"
)


class PublicationPreparationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise PublicationPreparationError(message)


def sats(value):
    try:
        result = Decimal(str(value)) * 100000000
        require(
            result.is_finite()
            and result >= 0
            and result == result.to_integral_value(),
            "Invalid Bitcoin amount",
        )
        return int(result)
    except (InvalidOperation, TypeError, OverflowError):
        raise PublicationPreparationError(
            "Invalid Bitcoin amount"
        ) from None


def wallet_owned(rpc, script):
    address = script.get("address")
    require(
        isinstance(address, str) and bool(address),
        "Missing wallet address",
    )
    info = rpc("getaddressinfo", address)
    return (
        info.get("ismine") is True
        and info.get("iswatchonly") is False
    )


def validate_prepared_transaction(
    rpc, *, signed_hex, message, max_fee_sats
):
    """Validate exact signed bytes without submitting them."""

    require(
        rpc("getblockchaininfo").get("chain") == "regtest",
        "Only regtest is permitted",
    )
    require(
        rpc("getblockhash", 0) == REGTEST_GENESIS,
        "Unexpected regtest genesis",
    )
    return {
        "network": "regtest",
        **_validate_transaction_contents(
            rpc,
            signed_hex=signed_hex,
            message=message,
            max_fee_sats=max_fee_sats,
        ),
    }


def _validate_transaction_contents(
    rpc, *, signed_hex, message, max_fee_sats
):
    """Shared validation; caller must enforce network identity."""
    require(
        type(max_fee_sats) is int and max_fee_sats > 0,
        "Invalid fee limit",
    )
    require(
        isinstance(signed_hex, str)
        and len(signed_hex) <= 20000
        and re.fullmatch(r"(?:[0-9a-f]{2})+", signed_hex),
        "Invalid signed transaction",
    )

    expected_script = op_return_script(message).hex()
    decoded = rpc("decoderawtransaction", signed_hex)
    txid = decoded["txid"]

    require(
        isinstance(txid, str)
        and re.fullmatch(r"[0-9a-f]{64}", txid),
        "Invalid transaction identifier",
    )

    outputs = decoded["vout"]
    require(len(outputs) == 2, "Expected two outputs")
    require(
        [out["n"] for out in outputs] == [0, 1],
        "Unexpected output indexes",
    )

    carriers = [
        out for out in outputs
        if out["scriptPubKey"]["hex"].startswith("6a")
    ]
    require(
        len(carriers) == 1,
        "Expected one OP_RETURN",
    )

    carrier = carriers[0]

    require(
        carrier["scriptPubKey"]["hex"] == expected_script,
        "Publication message mismatch",
    )
    require(
        sats(carrier["value"]) == 0,
        "OP_RETURN must have zero value",
    )

    change = [
        out for out in outputs
        if out["n"] != carrier["n"]
    ][0]

    require(
        sats(change["value"]) > 0,
        "Invalid change value",
    )
    require(
        wallet_owned(rpc, change["scriptPubKey"]),
        "Change is not wallet owned",
    )

    inputs = decoded["vin"]
    require(bool(inputs), "Transaction has no inputs")

    seen = set()
    total_input = 0

    for item in inputs:
        require(
            type(item.get("sequence")) is int
            and 0xfffffffe <= item["sequence"] <= 0xffffffff,
            "Replaceable transaction rejected",
        )

        previous_txid = item.get("txid")
        previous_index = item.get("vout")

        require(
            isinstance(previous_txid, str)
            and re.fullmatch(r"[0-9a-f]{64}", previous_txid)
            and type(previous_index) is int
            and previous_index >= 0,
            "Invalid transaction input",
        )

        key = (previous_txid, previous_index)
        require(key not in seen, "Duplicate input")
        seen.add(key)

        previous = rpc(
            "gettxout", previous_txid, previous_index, True
        )
        require(
            isinstance(previous, dict),
            "Input unavailable or already spent",
        )
        require(
            wallet_owned(rpc, previous["scriptPubKey"]),
            "Input is not wallet owned",
        )

        total_input += sats(previous["value"])

    total_output = sum(sats(out["value"]) for out in outputs)
    fee = total_input - total_output

    require(
        0 < fee <= max_fee_sats,
        "Transaction fee outside permitted limit",
    )

    acceptance = rpc("testmempoolaccept", [signed_hex])

    require(
        isinstance(acceptance, list)
        and len(acceptance) == 1,
        "Unexpected mempool validation response",
    )

    result = acceptance[0]

    require(
        result.get("txid") == txid
        and result.get("allowed") is True,
        "Signed transaction rejected by mempool validation",
    )
    require(
        sats(result.get("fees", {}).get("base")) == fee,
        "Independent fee mismatch",
    )

    return {
        "txid": txid,
        "message_sha256": message_digest(message),
        "op_return_vout": carrier["n"],
        "fee_sats": fee,
        "inputs": [
            {"txid": txid, "vout": index}
            for txid, index in sorted(seen)
        ],
        "signed_hex": signed_hex,
    }
