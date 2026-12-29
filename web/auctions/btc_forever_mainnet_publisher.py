"""Internal, read-only mainnet publication validation.

No network client, wallet creation, signing, submission,
database writes or public entry point.
"""

import re

from django.conf import settings

from .btc_forever_chain_verification import GENESIS
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
    _validate_transaction_contents,
    require,
)


MAINNET_GENESIS = GENESIS["BTC-CHAIN"]

READ_ONLY_METHODS = frozenset({
    "getblockchaininfo",
    "getblockhash",
    "getwalletinfo",
    "decoderawtransaction",
    "getaddressinfo",
    "gettxout",
    "testmempoolaccept",
})


class _ReadOnlyRPC:
    """Restrict the methods used on a trusted injected RPC."""

    def __init__(self, rpc):
        require(callable(rpc), "Trusted RPC required")
        self._rpc = rpc

    def __call__(self, method, *args):
        require(
            method in READ_ONLY_METHODS,
            "Publisher RPC method prohibited",
        )
        return self._rpc(method, *args)


def _enabled():
    require(
        getattr(settings, "BTC_FOREVER_ENABLED", False)
        is True
        and getattr(
            settings,
            "BTC_FOREVER_PUBLICATION_ENABLED",
            False,
        ) is True
        and getattr(
            settings,
            "BTC_FOREVER_MAINNET_PUBLISHER_VALIDATION_ENABLED",
            False,
        ) is True,
        "Mainnet publisher validation disabled",
    )


def _snapshot(rpc, expected_wallet):
    chain = rpc("getblockchaininfo")

    require(
        isinstance(chain, dict)
        and chain.get("chain") == "main",
        "Bitcoin mainnet required",
    )

    require(
        rpc("getblockhash", 0) == MAINNET_GENESIS,
        "Unexpected Bitcoin mainnet genesis",
    )

    require(
        chain.get("initialblockdownload") is False
        and type(chain.get("blocks")) is int
        and type(chain.get("headers")) is int
        and chain["blocks"] > 0
        and chain["blocks"] == chain["headers"],
        "Bitcoin node not synchronized",
    )

    tip = chain.get("bestblockhash")

    require(
        isinstance(tip, str)
        and bool(re.fullmatch(r"[0-9a-f]{64}", tip)),
        "Invalid Bitcoin chain tip",
    )

    wallet = rpc("getwalletinfo")

    require(
        isinstance(wallet, dict)
        and wallet.get("walletname") == expected_wallet
        and wallet.get("private_keys_enabled") is True
        and wallet.get("descriptors") is True
        and wallet.get("scanning") is False,
        "Unexpected or unavailable publisher wallet",
    )

    return tip


def validate_mainnet_prepared_transaction(
    rpc,
    *,
    signed_hex,
    message,
    expected_wallet,
    max_fee_sats,
    max_fee_rate_sat_vb,
    min_input_confirmations,
):
    """Validate signed bytes through trusted read-only RPC.

    The caller provides explicit server-side policy values.
    This cannot authorize, reserve, sign or broadcast funds.
    """
    _enabled()

    require(
        isinstance(expected_wallet, str)
        and bool(expected_wallet)
        and expected_wallet == expected_wallet.strip(),
        "Invalid expected wallet",
    )

    require(
        all(
            type(value) is int and value > 0
            for value in (
                max_fee_sats,
                max_fee_rate_sat_vb,
                min_input_confirmations,
            )
        ),
        "Invalid publisher policy",
    )

    readonly = _ReadOnlyRPC(rpc)

    try:
        tip = _snapshot(readonly, expected_wallet)
        vsize = None

        def checked(method, *args):
            nonlocal vsize

            result = readonly(method, *args)

            if method == "decoderawtransaction":
                require(
                    isinstance(result, dict)
                    and type(result.get("vsize")) is int
                    and result["vsize"] > 0,
                    "Invalid transaction virtual size",
                )
                vsize = result["vsize"]

            elif method == "gettxout":
                require(
                    isinstance(result, dict)
                    and result.get("bestblock") == tip
                    and type(
                        result.get("confirmations")
                    ) is int
                    and result["confirmations"]
                        >= min_input_confirmations
                    and type(result.get("coinbase")) is bool,
                    "Unavailable or insufficiently confirmed input",
                )

                require(
                    not result["coinbase"]
                    or result["confirmations"] >= 101,
                    "Immature coinbase input",
                )

            elif method == "getaddressinfo":
                require(
                    isinstance(result, dict)
                    and result.get("solvable") is True,
                    "Unsolvable wallet output",
                )

            elif method == "testmempoolaccept":
                if (
                    isinstance(result, list)
                    and len(result) == 1
                    and isinstance(result[0], dict)
                    and result[0].get("allowed") is True
                ):
                    require(
                        type(result[0].get("vsize")) is int
                        and result[0]["vsize"] == vsize,
                        "Independent virtual size mismatch",
                    )

            return result

        proof = _validate_transaction_contents(
            checked,
            signed_hex=signed_hex,
            message=message,
            max_fee_sats=max_fee_sats,
        )

        require(
            type(vsize) is int and vsize > 0
            and proof["fee_sats"]
                <= max_fee_rate_sat_vb * vsize,
            "Transaction fee rate outside permitted limit",
        )

        require(
            _snapshot(readonly, expected_wallet) == tip,
            "Bitcoin chain tip changed during validation",
        )

    except PublicationPreparationError:
        raise
    except (
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ValueError,
        OverflowError,
    ):
        raise PublicationPreparationError(
            "Malformed publisher validation response"
        ) from None

    return {
        "network": "main",
        **proof,
        "vsize": vsize,
        "validated_tip": tip,
    }
