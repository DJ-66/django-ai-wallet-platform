"""Internal regtest-only publication transport."""

from .btc_forever_publication_prepare import (
    REGTEST_GENESIS,
    require,
    validate_prepared_transaction,
)

from .btc_forever_receipts import verify_receipt


class BitcoinRPCError(RuntimeError):

    def __init__(self, code):
        self.code = code
        super().__init__("Bitcoin RPC error: " + str(code))


def check_network(rpc):
    require(
        rpc("getblockchaininfo").get("chain") == "regtest",
        "Only regtest publication permitted",
    )
    require(
        rpc("getblockhash", 0) == REGTEST_GENESIS,
        "Unexpected Bitcoin genesis",
    )


def optional_lookup(rpc, method, *args):
    try:
        return rpc(method, *args)
    except BitcoinRPCError as exc:
        if exc.code == -5:
            return None
        raise


def observe_signed(rpc, *, txid, signed_hex, message):
    check_network(rpc)

    decoded = rpc("decoderawtransaction", signed_hex)

    require(
        decoded["txid"] == txid,
        "Journal transaction mismatch",
    )

    wallet_tx = optional_lookup(
        rpc, "gettransaction", txid
    )

    if wallet_tx is not None:
        require(
            wallet_tx.get("hex") == signed_hex,
            "Wallet signed bytes mismatch",
        )

        confirmations = wallet_tx["confirmations"]

        if confirmations < 0:
            return {"status": "conflicted"}

        if confirmations > 0:
            receipt = verify_receipt(
                rpc,
                network="regtest",
                txid=txid,
                block_hash=wallet_tx["blockhash"],
                signed_hex=signed_hex,
                message=message,
            )
            return {
                "status": "confirmed",
                "receipt": receipt,
            }

    entry = optional_lookup(
        rpc, "getmempoolentry", txid
    )

    if entry is not None:
        actual = rpc("getrawtransaction", txid, False)

        require(
            actual == signed_hex,
            "Mempool signed bytes mismatch",
        )

        return {"status": "submitted"}

    return {"status": "unknown"}


def submit_signed(
    rpc, *, txid, signed_hex, message, max_fee_sats
):
    """Reconcile first; never sign or replace a transaction."""

    observed = observe_signed(
        rpc,
        txid=txid,
        signed_hex=signed_hex,
        message=message,
    )

    if observed["status"] != "unknown":
        return observed

    proof = validate_prepared_transaction(
        rpc,
        signed_hex=signed_hex,
        message=message,
        max_fee_sats=max_fee_sats,
    )

    require(
        proof["txid"] == txid,
        "Prepared transaction identity mismatch",
    )

    require(
        rpc("sendrawtransaction", signed_hex) == txid,
        "Unexpected submitted transaction identifier",
    )

    return observe_signed(
        rpc,
        txid=txid,
        signed_hex=signed_hex,
        message=message,
    )
