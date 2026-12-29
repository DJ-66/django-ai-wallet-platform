"""Independent BTC/DOGE payment output verification.

RPC is supplied by a trusted server-side adapter.
No network configuration, signing or broadcasting here.
"""

import re
from decimal import Decimal, InvalidOperation


GENESIS = {
    "BTC-CHAIN":
        "000000000019d6689c085ae165831e934"
        "ff763ae46a2a6c172b3f1b60a8ce26f",

    "DOGE-CHAIN":
        "1a91e3dace36e2be3bf030a65679fe82"
        "1aa1d6ef92e7c9902eb318182c355691",
}


class ChainPaymentError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ChainPaymentError(message)


def units(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ChainPaymentError(
            "Invalid monetary amount"
        ) from exc

    require(
        result.is_finite() and result > 0,
        "Invalid monetary amount",
    )

    atomic = result * Decimal(100000000)

    require(
        atomic == atomic.to_integral_value(),
        "Invalid payment precision",
    )

    return int(atomic)


def identifier(value):
    require(
        isinstance(value, str)
        and bool(re.fullmatch(r"[0-9a-f]{64}", value)),
        "Invalid blockchain identifier",
    )

    return value


def outpoint(value):
    require(
        isinstance(value, str),
        "Invalid payment identity",
    )

    match = re.fullmatch(
        r"([0-9a-f]{64})-(0|[1-9][0-9]{0,9})",
        value,
    )

    if match is None:
        raise ChainPaymentError(
            "Unrecognized provider outpoint format"
        )

    index = int(match.group(2))

    require(
        index <= 2**32 - 1,
        "Invalid transaction output index",
    )

    return match.group(1), index


def output_address(output):
    script = output.get("scriptPubKey")

    require(
        isinstance(script, dict),
        "Missing output script",
    )

    current = script.get("address")
    legacy = script.get("addresses")

    if current:
        require(
            isinstance(current, str),
            "Invalid output address",
        )

        if legacy is not None:
            require(
                legacy == [current],
                "Conflicting output addresses",
            )

        return current

    require(
        isinstance(legacy, list)
        and len(legacy) == 1
        and isinstance(legacy[0], str),
        "Unrecognized output destination",
    )

    return legacy[0]


def active_block(rpc, block_hash, minimum):
    header = rpc("getblockheader", block_hash)

    require(
        header.get("hash") == block_hash,
        "Block header identity mismatch",
    )

    height = header.get("height")
    confirmations = header.get("confirmations")

    require(
        type(height) is int and height >= 0
        and type(confirmations) is int
        and confirmations >= minimum,
        "Insufficient block confirmations",
    )

    require(
        rpc("getblockhash", height) == block_hash,
        "Block is not on the active chain",
    )

    return height, confirmations


def verify_chain_outputs(
    rpc,
    *,
    provider_report,
    payment_methods,
    minimum_confirmations=1,
):
    """Verify exact provider payment outputs against a read-only node."""

    require(
        type(minimum_confirmations) is int
        and minimum_confirmations >= 1,
        "At least one confirmation required",
    )

    require(
        provider_report.get("provider_verified") is True
        and provider_report.get(
            "publication_authorized"
        ) is False,
        "Provider verification required",
    )

    rail = provider_report.get("rail")

    require(
        rail in GENESIS,
        "Unsupported blockchain payment rail",
    )

    require(
        rpc("getblockchaininfo").get("chain") == "main"
        and rpc("getblockhash", 0) == GENESIS[rail],
        "Incorrect blockchain network",
    )

    require(
        isinstance(payment_methods, list)
        and all(
            isinstance(m, dict)
            for m in payment_methods
        ),
        "Malformed payment methods",
    )

    selected = [
        m for m in payment_methods
        if m.get("paymentMethodId") == rail
    ]

    require(
        len(selected) == 1,
        "Ambiguous payment method",
    )

    method = selected[0]
    destination = method.get("destination")

    require(
        isinstance(destination, str)
        and bool(destination.strip()),
        "Invoice destination required",
    )

    payments = method.get("payments")

    require(
        isinstance(payments, list)
        and bool(payments),
        "Payment records required",
    )

    seen = set()
    total = 0
    receipts = []

    for payment in payments:
        require(
            isinstance(payment, dict)
            and payment.get("status") == "Settled",
            "Unsettled provider payment",
        )

        payment_id = payment.get("id")

        txid, index = outpoint(payment_id)

        require(
            payment_id not in seen,
            "Duplicate payment output",
        )

        seen.add(payment_id)

        require(
            payment.get("destination") == destination,
            "Provider destination mismatch",
        )

        expected = units(payment.get("value"))

        tx = rpc("getrawtransaction", txid, 1)

        require(
            tx.get("txid") == txid,
            "Transaction identity mismatch",
        )

        block_hash = identifier(tx.get("blockhash"))

        height, confirmations = active_block(
            rpc, block_hash, minimum_confirmations
        )

        outputs = [
            output for output in tx["vout"]
            if output.get("n") == index
        ]

        require(
            len(outputs) == 1,
            "Payment output missing or ambiguous",
        )

        output = outputs[0]

        require(
            output_address(output) == destination,
            "On-chain recipient mismatch",
        )

        require(
            units(output.get("value")) == expected,
            "On-chain amount mismatch",
        )

        block = rpc("getblock", block_hash, 1)

        require(
            block.get("hash") == block_hash
            and block.get("height") == height
            and isinstance(block.get("tx"), list)
            and block["tx"].count(txid) == 1,
            "Transaction not verified in block",
        )

        receipts.append({
            "payment_id": payment_id,
            "txid": txid,
            "vout": index,
            "destination": destination,
            "atomic_units": str(expected),
            "block_hash": block_hash,
            "block_height": height,
            "confirmations": confirmations,
        })

        total += expected

    require(
        sorted(seen)
            == provider_report.get("payment_ids")
        and total == units(
            provider_report.get("received")
        ),
        "Provider and blockchain totals mismatch",
    )

    # Recheck all blocks after verifying every payment.
    for receipt in receipts:
        height, confirmations = active_block(
            rpc,
            receipt["block_hash"],
            minimum_confirmations,
        )

        require(
            height == receipt["block_height"],
            "Chain changed during verification",
        )

        receipt["confirmations"] = confirmations

    return {
        **provider_report,
        "chain_verified": True,
        "confirmed_atomic_units": str(total),
        "payment_outputs": receipts,
        "publication_authorized": False,
    }


def verify_btcpay_chain_report(
    order,
    *,
    invoice,
    payment_methods,
    rpc,
    minimum_confirmations=1,
):
    """Bind qualified provider verification to node verification."""

    from .btc_forever_payment_verification import (
        verify_provider_report,
    )

    report = verify_provider_report(
        order, invoice, payment_methods
    )

    return verify_chain_outputs(
        rpc,
        provider_report=report,
        payment_methods=payment_methods,
        minimum_confirmations=minimum_confirmations,
    )
