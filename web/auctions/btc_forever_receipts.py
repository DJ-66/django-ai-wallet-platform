"""Independent Bitcoin receipt verification; no broadcast operations."""

import re
from decimal import Decimal

from .btc_forever_contract import op_return_script


class ReceiptVerificationError(ValueError):
    pass


class ReceiptNotConfirmed(ReceiptVerificationError):
    pass


def require(condition, message):
    if not condition:
        raise ReceiptVerificationError(message)


def verify_receipt(
    rpc, *, network, txid, block_hash, signed_hex, message
):
    require(network in {"main", "regtest"}, "Unsupported network")

    require(
        rpc("getblockchaininfo")["chain"] == network,
        "Wrong Bitcoin network",
    )

    for value in (txid, block_hash):
        require(
            isinstance(value, str)
            and re.fullmatch(r"[0-9a-f]{64}", value),
            "Invalid Bitcoin identifier",
        )

    expected_script = op_return_script(message).hex()

    header = rpc("getblockheader", block_hash)

    if header["confirmations"] < 1:
        raise ReceiptNotConfirmed("Block not on active chain")

    height = header["height"]

    if rpc("getblockhash", height) != block_hash:
        raise ReceiptNotConfirmed("Block displaced")

    decoded = rpc("decoderawtransaction", signed_hex)

    require(decoded["txid"] == txid, "Transaction ID mismatch")

    outputs = decoded["vout"]

    require(len(outputs) == 2, "Unexpected output count")

    carriers = [
        output for output in outputs
        if output["scriptPubKey"]["hex"].lower().startswith("6a")
    ]

    require(len(carriers) == 1, "Expected exactly one OP_RETURN")

    carrier = carriers[0]

    require(
        carrier["scriptPubKey"]["hex"].lower() == expected_script,
        "Message mismatch",
    )

    require(
        Decimal(str(carrier["value"])) == 0,
        "Nonzero OP_RETURN output",
    )

    actual_hex = rpc("getrawtransaction", txid, False, block_hash)

    require(
        actual_hex.lower() == signed_hex.lower(),
        "Signed transaction mismatch",
    )

    block = rpc("getblock", block_hash, 1)

    require(block["hash"] == block_hash, "Block hash mismatch")
    require(block["height"] == height, "Block height mismatch")
    require(block["nTx"] == len(block["tx"]), "Block count mismatch")
    require(block["tx"].count(txid) == 1, "Transaction membership mismatch")

    final_header = rpc("getblockheader", block_hash)

    if (
        final_header["confirmations"] < 1
        or rpc("getblockhash", height) != block_hash
    ):
        raise ReceiptNotConfirmed("Chain changed during verification")

    return {
        "network": network,
        "txid": txid,
        "op_return_vout": carrier["n"],
        "block_height": height,
        "block_hash": block_hash,
        "block_transaction_count": len(block["tx"]),
        "block_tx_index": block["tx"].index(txid),
        "confirmations": final_header["confirmations"],
    }
